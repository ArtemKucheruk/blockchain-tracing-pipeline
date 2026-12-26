"""Crawler Lambda: follows stolen ETH from wallet to wallet, one hop at a time.

Two kinds of events, both sent by the Step Functions state machine:
  {"mode": "frontier", "hop": n}             -> write the list of addresses to crawl in hop n
  {"address": "0x..", "hop": n, "parent": x} -> crawl one address
"""
import csv
import json
import os
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from decimal import Decimal
from functools import lru_cache

import boto3
from botocore.exceptions import ClientError

BUCKET = os.environ.get("BUCKET", "bybit-trace")
KEY_PARAM = os.environ.get("KEY_PARAM", "/bybit-trace/etherscan-api-key")
MIN_WEI = int(Decimal(os.environ.get("MIN_ETH", "1")) * 10**18)
MAX_FANOUT = int(os.environ.get("MAX_FANOUT", "50"))
MAX_HOP = int(os.environ.get("MAX_HOP", "6"))
CALL_INTERVAL = float(os.environ.get("CALL_INTERVAL", "1"))  # seconds between API calls

# First block of 2025-02-21 and last block of 2025-04-30 (UTC).
START_BLOCK = 21890994
END_BLOCK = 22385293
ZERO_ADDRESS = "0x" + "0" * 40  # tokens are burned to it and created from it; it is nobody's wallet
PAGE_SIZE = 1000  # Etherscan free tier maximum since 1 July 2026

# Staked-ETH tokens stolen from Bybit. All have 18 decimals, like ETH.
STOLEN_TOKENS = {
    "0xae7ab96520de3a18e5e111b5eaab095312d7fe84",  # stETH
    "0xd5f7838f5c461feff7fe49ea5ebaf7728bb0adfa",  # mETH
    "0xe6829d9a7ee3040e1276fa75293bde931859e8fa",  # cmETH
}

s3 = boto3.client("s3", region_name="us-east-1")
ssm = boto3.client("ssm", region_name="us-east-1")


class RateLimited(Exception):
    """Step Functions retries this one with a longer backoff."""


class EtherscanError(Exception):
    pass


# --- S3 helpers ---

def read_text(key):
    """Return the object's text, or None if it does not exist."""
    try:
        return s3.get_object(Bucket=BUCKET, Key=key)["Body"].read().decode()
    except ClientError as e:
        if e.response["Error"]["Code"] == "NoSuchKey":
            return None
        raise


def write_json(key, data):
    s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(data), ContentType="application/json")


# --- Etherscan ---

@lru_cache
def api_key():
    return ssm.get_parameter(Name=KEY_PARAM, WithDecryption=True)["Parameter"]["Value"]


def http_get(params):
    time.sleep(CALL_INTERVAL)
    query = urllib.parse.urlencode({"chainid": 1, **params, "apikey": api_key()})
    with urllib.request.urlopen(f"https://api.etherscan.io/v2/api?{query}", timeout=30) as r:
        return r.read().decode()


def fetch(key, params):
    """Return the 'result' of an API call. The raw response is stored in S3 the first
    time and read from there afterwards. Error responses are never stored."""
    text = read_text(key)
    stored = text is not None
    if not stored:
        text = http_get(params)
    body = json.loads(text)
    result = body.get("result")
    no_rows = body.get("message") == "No transactions found"
    if (body.get("status") == "0" and not no_rows) or "error" in body or result is None:
        if "rate limit" in str(result).lower():
            raise RateLimited(result)
        raise EtherscanError(f"{params['action']}: {body}")
    if not stored:
        s3.put_object(Bucket=BUCKET, Key=key, Body=text, ContentType="application/json")
    return result


def fetch_history(action, address):
    """All rows of one endpoint in the time window. A full page means there may be more,
    so continue from the last block on that page."""
    rows, start = [], START_BLOCK
    while start <= END_BLOCK:
        page = fetch(
            f"secured-api/etherscan/{action}/{address}/from-{start}.json",
            {"module": "account", "action": action, "address": address, "startblock": start,
             "endblock": END_BLOCK, "page": 1, "offset": PAGE_SIZE, "sort": "asc"},
        )
        if len(page) < PAGE_SIZE:
            return rows + page
        last = int(page[-1]["blockNumber"])
        if last == start:
            # ponytail: >1000 rows in one block loses the rest of that block; use page=2 if it ever happens
            print(f"WARNING {action} {address}: block {start} has more than {PAGE_SIZE} rows")
            rows += page
            start += 1
        else:
            # The last block may be cut off: leave it out here, the next page has all of it.
            rows += [r for r in page if int(r["blockNumber"]) < last]
            start = last
    return rows


def is_contract(address):
    code = fetch(f"secured-api/etherscan/getcode/{address}.json",
                 {"module": "proxy", "action": "eth_getCode", "address": address, "tag": "latest"})
    # 0xef0100.. is an EIP-7702 delegation: still a normal wallet, not a contract.
    return code != "0x" and not code.startswith("0xef0100")


# --- Crawl one address ---

def select_receivers(address, txs, internal, tokens):
    """Receivers of transfers >= MIN_ETH, largest total first, at most MAX_FANOUT."""
    total = defaultdict(int)
    eth = [t for t in txs + internal if t["isError"] == "0"]
    stolen = [t for t in tokens if t["contractAddress"].lower() in STOLEN_TOKENS]
    for t in eth + stolen:
        to = t["to"].lower()
        if t["from"].lower() == address and to not in ("", address, ZERO_ADDRESS) and int(t["value"]) >= MIN_WEI:
            total[to] += int(t["value"])
    return sorted(total, key=total.get, reverse=True)[:MAX_FANOUT]


def known_services():
    lines = read_text("seeds/known_services.csv").splitlines()
    return {row["address"].lower() for row in csv.DictReader(lines)}


def crawl(address, hop):
    address = address.lower()
    history = [fetch_history(a, address) for a in ("txlist", "txlistinternal", "tokentx")]
    services = known_services()
    sinks, candidates = [], []
    for to in select_receivers(address, *history):
        (sinks if to in services or is_contract(to) else candidates).append(to)
    write_json(f"pipeline/nodes/{address}.json",
               {"address": address, "hop": hop, "sinks": sinks, "candidates": candidates})
    return {"address": address, "sinks": len(sinks), "candidates": len(candidates)}


# --- Build the list of addresses for a hop ---

def frontier(hop):
    if hop == 0:
        seeds = read_text("seeds/fbi_psa_250226_eth_addresses.txt").split()
        items = [{"address": a, "hop": 0, "parent": None} for a in dict.fromkeys(s.lower() for s in seeds)]
    elif hop > MAX_HOP:
        items = []
    else:
        earlier = [json.loads(read_text(f"pipeline/frontier/hop-{n}.json")) for n in range(hop)]
        visited = {item["address"] for level in earlier for item in level}
        items = []
        for parent in earlier[-1]:
            node = read_text(f"pipeline/nodes/{parent['address']}.json")
            if node is None:  # this address failed; the Map tolerates a few failures
                print(f"WARNING no crawl result for {parent['address']}")
                continue
            for a in json.loads(node)["candidates"]:
                if a not in visited:
                    visited.add(a)
                    items.append({"address": a, "hop": hop, "parent": parent["address"]})
    key = f"pipeline/frontier/hop-{hop}.json"
    write_json(key, items)
    return {"hop": hop, "count": len(items), "key": key}


def lambda_handler(event, context):
    if event.get("mode") == "frontier":
        return frontier(event["hop"])
    return crawl(event["address"], event["hop"])
