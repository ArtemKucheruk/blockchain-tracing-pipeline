"""Cleaner Lambda: raw API responses -> Parquet tables in clean/. Raw files are only read.

Every rule (C1-C12) counts the rows it touches; the counts go to clean/_quality/.
"""
import csv
import io
import json
import os
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

import boto3
import pandas as pd
from botocore.config import Config

BUCKET = os.environ.get("BUCKET", "bybit-trace")
MAX_BTC = int(os.environ.get("MAX_BTC", "200"))  # Bitcoin addresses to look up afterwards
DUST_USD = 1
MAX_FILL_HOURS = 3
ABSURD_AMOUNT = 10**20  # does not fit decimal(38,18); only spam tokens get here

# Real token contracts -> (symbol, asset used for the price).
# ponytail: mETH, cmETH are priced as ETH, a few percent too low; add their own price feed if it matters
TOKENS = {
    "0xae7ab96520de3a18e5e111b5eaab095312d7fe84": ("stETH", "ETH"),
    "0xd5f7838f5c461feff7fe49ea5ebaf7728bb0adfa": ("mETH", "ETH"),
    "0xe6829d9a7ee3040e1276fa75293bde931859e8fa": ("cmETH", "ETH"),
    "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": ("WETH", "ETH"),
    "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599": ("WBTC", "BTC"),
    "0xdac17f958d2ee523a2206206994597c13d831ec7": ("USDT", "USD"),
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": ("USDC", "USD"),
    "0x6b175474e89094c44da98b954eedeac495271d0f": ("DAI", "USD"),
}
COUNTS = """
    C1_no_value_moved C3_seeds_bad_checksum C3_seeds_checked C4_duplicates C5_failed
    C6_lookalike_addresses C6_scam_token C6_zero_value_spam C7_absurd_amount C8_dust_flagged
    C9_memos_decoded C10_no_price C10_valued C11_timestamps C12_duplicate_candles C12_filled_hours
    C12_long_gap_hours
""".split()
KINDS = {"txlist": "native", "txlistinternal": "internal", "tokentx": "token"}

s3 = boto3.client("s3", region_name="us-east-1", config=Config(max_pool_connections=16))


# --- S3 ---

def list_keys(prefix):
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix)
    return [o["Key"] for page in pages for o in page.get("Contents", [])]


def read(key):
    return s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()


def read_jsons(keys):
    """Yield (key, parsed JSON), downloading in parallel but only a batch at a time."""
    with ThreadPoolExecutor(16) as pool:
        for i in range(0, len(keys), 64):
            batch = keys[i:i + 64]
            for key, body in zip(batch, pool.map(read, batch)):
                yield key, json.loads(body)


def write_table(name, df):
    buffer = io.BytesIO()
    df.to_parquet(buffer, index=False)
    s3.put_object(Bucket=BUCKET, Key=f"clean/{name}/data.parquet", Body=buffer.getvalue())


# --- C3: EIP-55 checksums (Ethereum's Keccak-256 differs from hashlib's sha3_256) ---

def keccak256(data):
    mask = (1 << 64) - 1

    def rol(x, n):
        n %= 64
        return ((x << n) | (x >> (64 - n))) & mask

    rate = 136
    data = bytearray(data) + b"\x01" + b"\x00" * (rate - 1 - len(data) % rate)
    data[-1] |= 0x80
    a = [[0] * 5 for _ in range(5)]
    for offset in range(0, len(data), rate):
        for i in range(rate // 8):
            a[i % 5][i // 5] ^= int.from_bytes(data[offset + 8 * i:offset + 8 * i + 8], "little")
        lfsr = 1
        for _ in range(24):
            c = [a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4] for x in range(5)]
            d = [c[(x - 1) % 5] ^ rol(c[(x + 1) % 5], 1) for x in range(5)]
            a = [[a[x][y] ^ d[x] for y in range(5)] for x in range(5)]
            x, y, current = 1, 0, a[1][0]
            for t in range(24):
                x, y = y, (2 * x + 3 * y) % 5
                current, a[x][y] = a[x][y], rol(current, (t + 1) * (t + 2) // 2)
            for y in range(5):
                row = [a[x][y] for x in range(5)]
                for x in range(5):
                    a[x][y] = row[x] ^ (~row[(x + 1) % 5] & mask & row[(x + 2) % 5])
            for j in range(7):
                if lfsr & 1:
                    a[0][0] ^= 1 << ((1 << j) - 1)
                lfsr = (lfsr << 1) ^ (0x171 if lfsr & 0x80 else 0)
    return b"".join(a[i % 5][i // 5].to_bytes(8, "little") for i in range(4))


def checksum_ok(address):
    body = address[2:]
    digest = keccak256(body.lower().encode()).hex()
    return all(ch == (ch.upper() if int(h, 16) >= 8 else ch.lower()) for ch, h in zip(body, digest))


# --- C9: THORChain memo, e.g. "=:BTC.BTC:bc1q...:limit" or the short form "=:b:bc1q.../refund" ---

MEMO = re.compile(rb"(?:=|SWAP|swap|s):([A-Za-z]+)(?:[.~/-][A-Za-z0-9-]+)?:([A-Za-z0-9]{20,90})[ -~]*")
CHAINS = {"b": "BTC", "e": "ETH", "d": "DOGE", "l": "LTC", "c": "BCH", "a": "AVAX", "g": "GAIA", "r": "THOR",
          "s": "BSC", "f": "BASE", "x": "XRP"}
BTC_ADDRESS = re.compile(r"bc1[a-z0-9]{20,87}|[13][A-Za-z0-9]{25,34}")


def decode_memo(call_input):
    """Return (chain, destination address, memo), or None if the call has no swap memo."""
    if len(call_input) < 10:
        return None
    try:
        match = MEMO.search(bytes.fromhex(call_input[2:]))
    except ValueError:
        return None
    if not match:
        return None
    chain, dest = match[1].decode(), match[2].decode()
    chain = CHAINS.get(chain.lower(), chain.upper())
    if chain == "BTC" and not BTC_ADDRESS.fullmatch(dest):
        return None
    return chain, dest, match[0].decode()


# --- Transfers ---

def merge_pages(pages):
    """Pages are (start_block, rows). The next page repeats the last block of a full page
    completely, so rows from that block on are taken from the next page only."""
    pages = sorted(pages, key=lambda p: p[0])
    rows, overlap = [], 0
    for i, (_, page) in enumerate(pages):
        limit = pages[i + 1][0] if i + 1 < len(pages) else float("inf")
        kept = [r for r in page if int(r["blockNumber"]) < limit]
        overlap += len(page) - len(kept)
        rows += kept
    return rows, overlap


def clean_history(action, rows, seen, stats):
    """Apply the row rules to one address's history. Yields (transfer or None, bridge exit or None)."""
    occurrence = Counter()
    for r in rows:
        stats["rows_raw"] += 1
        stats[f"C1_{action}"] += 1
        if r.get("isError") == "1" or r.get("txreceipt_status") == "0":
            stats["C5_failed"] += 1
            continue
        frm, to = r["from"].lower(), r["to"].lower()
        token = r["contractAddress"].lower() if action == "tokentx" else None
        raw = int(r["value"])

        # The API gives no log index, so identical transfers inside one transaction are numbered.
        # A copy seen from the other wallet gets the same number and is recognised as a duplicate.
        base = (r["hash"], action, r.get("traceId", ""), frm, to, token, raw)
        occurrence[base] += 1
        key = (*base, occurrence[base])
        if key in seen:
            stats["C4_duplicates"] += 1
            continue
        seen.add(key)

        ts = int(r["timeStamp"])
        exit_ = None
        if action == "txlist":
            memo = decode_memo(r.get("input", ""))
            if memo:
                stats["C9_memos_decoded"] += 1
                exit_ = {"tx_hash": r["hash"], "ts": ts, "from_addr": frm, "to_addr": to, "amount_eth": raw / 1e18,
                         "dest_chain": memo[0], "dest_address": memo[1], "memo": memo[2]}

        transfer, decimals = None, 18
        if token:
            decimals = int(r.get("tokenDecimal") or 0)
        amount = Decimal(raw) / Decimal(10) ** decimals
        if token and amount >= ABSURD_AMOUNT:
            stats["C7_absurd_amount"] += 1
        elif token and token not in TOKENS:
            stats["C6_scam_token"] += 1
        elif token and raw == 0:
            stats["C6_zero_value_spam"] += 1
        elif raw == 0 or not to:
            stats["C1_no_value_moved"] += 1  # plain contract calls and contract creations
        else:
            asset, price_asset = TOKENS[token] if token else ("ETH", "ETH")
            transfer = {
                "tx_hash": r["hash"], "kind": KINDS[action], "log_index": occurrence[base],
                "trace_id": r.get("traceId", ""), "block": int(r["blockNumber"]), "ts": ts, "from_addr": frm,
                "to_addr": to, "asset": asset, "price_asset": price_asset, "token_contract": token,
                "amount_raw": str(raw), "amount": float(amount),
                "method": (r.get("functionName") or "").split("(")[0],
            }
        yield transfer, exit_


def load_frontier():
    """Every wallet the current crawl followed -> its hop."""
    hops = {}
    for n in range(100):
        keys = list_keys(f"pipeline/frontier/hop-{n}.json")
        level = json.loads(read(keys[0])) if keys else []
        if not level:  # the crawl always ends with an empty list
            break
        hops.update({i["address"]: n for i in level})
    return hops


def load_transfers(crawled, stats):
    pages = defaultdict(list)
    # Earlier runs with other limits may have stored more wallets: use only those of the current crawl.
    keys = [k for a in KINDS for k in list_keys(f"secured-api/etherscan/{a}/") if k.split("/")[3] in crawled]
    files = defaultdict(list)
    for key in keys:
        _, _, action, address, name = key.split("/")
        files[(action, address)].append((int(name[len("from-"):-len(".json")]), key))
    expected = {who: len(f) for who, f in files.items()}

    transfers, exits, seen = [], [], set()
    for key, body in read_jsons([k for f in files.values() for _, k in f]):
        _, _, action, address, name = key.split("/")
        who = (action, address)
        pages[who].append((int(name[len("from-"):-len(".json")]), body["result"]))
        if len(pages[who]) < expected[who]:
            continue
        rows, overlap = merge_pages(pages.pop(who))  # complete: clean it and free the memory
        stats["rows_raw"] += overlap
        stats["C4_duplicates"] += overlap
        for transfer, exit_ in clean_history(action, rows, seen, stats):
            if transfer:
                transfers.append(transfer)
            if exit_:
                exits.append(exit_)
    return pd.DataFrame(transfers), pd.DataFrame(exits, columns=[
        "tx_hash", "ts", "from_addr", "to_addr", "amount_eth", "dest_chain", "dest_address", "memo"])


# --- C12: prices ---

def load_prices(stats):
    tables = []
    for asset in ("ETH", "BTC"):
        candles = [c for _, body in read_jsons(list_keys(f"public-api/coinbase/{asset}-USD/")) for c in body]
        close = pd.Series({c[0]: float(c[4]) for c in candles}).sort_index()
        stats["C12_duplicate_candles"] += len(candles) - len(close)
        hours = range(int(close.index[0]), int(close.index[-1]) + 1, 3600)
        full = close.reindex(hours)
        # Fill only gaps of at most MAX_FILL_HOURS; longer gaps stay empty.
        gap = full.isna()
        gap_length = gap.groupby((~gap).cumsum()).transform("sum")
        filled = full.ffill().where(~gap | (gap_length <= MAX_FILL_HOURS))
        stats["C12_filled_hours"] += int((gap & filled.notna()).sum())
        stats["C12_long_gap_hours"] += int(filled.isna().sum())
        tables.append(pd.DataFrame({"asset": asset, "hour": filled.index, "close_usd": filled.values,
                                    "filled": (gap & filled.notna()).values}))
    return pd.concat(tables, ignore_index=True)


# --- Addresses ---

def load_addresses(hops, transfers, exits, stats):
    crawled = set(hops)
    for key, node in read_jsons(list_keys("pipeline/nodes/")):
        if node["address"] in crawled:
            for sink in node["sinks"]:
                hops[sink] = min(hops.get(sink, 99), hops[node["address"]] + 1)

    contracts = set()
    for key, body in read_jsons(list_keys("secured-api/etherscan/getcode/")):
        code = body["result"]
        if code != "0x" and not code.startswith("0xef0100"):
            contracts.add(key.split("/")[-1][:-len(".json")])

    services = {r["address"].lower(): (r["name"], r["type"])
                for r in csv.DictReader(read("seeds/known_services.csv").decode().splitlines())}
    for to in exits["to_addr"].unique():
        services.setdefault(to, ("THORChain", "bridge"))

    # Lookalikes: same first and last 4 hex characters as a wallet we follow, but another address.
    ends = {a[2:6] + a[-4:]: a for a in crawled}
    addresses = sorted(set(transfers["from_addr"]) | set(transfers["to_addr"]) | crawled)
    table = pd.DataFrame([{
        "address": a, "is_seed": hops.get(a) == 0, "crawled": a in crawled, "hop": hops.get(a),
        "is_contract": a in contracts, "service": services.get(a, (None, None))[0],
        "service_type": services.get(a, (None, None))[1],
        "is_lookalike": a not in crawled and a[2:6] + a[-4:] in ends,
    } for a in addresses])
    table["hop"] = table["hop"].astype("Int64")
    stats["C6_lookalike_addresses"] = int(table["is_lookalike"].sum())
    return table


def lambda_handler(event, context):
    stats = Counter(dict.fromkeys(COUNTS, 0))  # a rule that finds nothing is reported as 0
    seeds = read("seeds/fbi_psa_250226_eth_addresses.txt").decode().split()
    stats["C3_seeds_checked"] = len(seeds)
    stats["C3_seeds_bad_checksum"] = sum(not checksum_ok(s) for s in seeds)

    hops = load_frontier()
    transfers, exits = load_transfers(set(hops), stats)
    if transfers.empty:
        raise ValueError("no transfers found: did the crawl run?")
    prices = load_prices(stats)
    addresses = load_addresses(hops, transfers, exits, stats)
    crawled = set(addresses.loc[addresses["crawled"], "address"])
    exits = exits[exits["from_addr"].isin(crawled)].copy()

    # C10: value every transfer with the price of its hour.
    transfers["hour"] = transfers["ts"] // 3600 * 3600
    usd = transfers.merge(prices, how="left", left_on=["price_asset", "hour"], right_on=["asset", "hour"])["close_usd"]
    usd = usd.where(transfers["price_asset"] != "USD", 1.0)
    transfers["amount_usd"] = transfers["amount"] * usd
    stats["C10_valued"] = int(transfers["amount_usd"].notna().sum())
    stats["C10_no_price"] = int(transfers["amount_usd"].isna().sum())

    # C8 and C11.
    transfers["is_dust"] = transfers["amount_usd"] < DUST_USD
    stats["C8_dust_flagged"] = int(transfers["is_dust"].sum())
    transfers["ts_utc"] = pd.to_datetime(transfers["ts"], unit="s", utc=True)
    transfers["date"] = transfers["ts_utc"].dt.strftime("%Y-%m-%d")
    exits["ts_utc"] = pd.to_datetime(exits["ts"], unit="s", utc=True)
    prices["hour_utc"] = pd.to_datetime(prices["hour"], unit="s", utc=True)
    stats["C11_timestamps"] = len(transfers)
    stats["rows_clean"] = len(transfers)

    write_table("transfers", transfers.drop(columns=["ts", "hour", "price_asset"]))
    write_table("bridge_exits", exits.drop(columns="ts"))
    write_table("prices", prices.drop(columns="hour"))
    write_table("addresses", addresses)

    btc = exits[exits["dest_chain"] == "BTC"].groupby("dest_address")["amount_eth"].sum()
    btc = btc.sort_values(ascending=False).index[:MAX_BTC].tolist()
    s3.put_object(Bucket=BUCKET, Key="pipeline/btc_addresses.json", Body=json.dumps(btc))
    run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    s3.put_object(Bucket=BUCKET, Key=f"clean/_quality/report-{run}.json", Body=json.dumps(dict(stats)))
    return dict(stats)
