"""A small fake crawl result in a fake S3, shared by the cleaner and graph/API tests."""
import json
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

from cleaner import lambda_function as cleaner

SEED = "0x51E9d833Ecae4E8D9D8Be17300AEE6D3398C135D"
S = SEED.lower()
HOP1, STRANGER = "0x" + "b" * 40, "0x" + "c" * 40
ROUTER, EXCH = "0xd37bbe5744d730a1d98d8dc97c42f0ca46ad7146", "0x" + "e" * 40
LOOKALIKE = "0x51e9" + "0" * 32 + "135d"
STETH, USDT = "0xae7ab96520de3a18e5e111b5eaab095312d7fe84", "0xdac17f958d2ee523a2206206994597c13d831ec7"
BTC = "bc1qxy2kgdygjrsqtzq2n0yrf2493p83kkfjhx0wlh"
T0, BLOCK = 1740096000, 21890994
ETH = 10**18


def row(tx, frm, to, value, block=BLOCK, ts=T0 + 60, **extra):
    return {"hash": tx, "from": frm, "to": to, "value": str(value), "blockNumber": str(block), "timeStamp": str(ts),
            "isError": "0", "contractAddress": "", "input": "0x", **extra}


def token(tx, frm, to, value, contract, decimals=18):
    r = row(tx, frm, to, value, contractAddress=contract, tokenDecimal=str(decimals))
    del r["isError"]
    return r


@pytest.fixture
def lake(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=cleaner.BUCKET)
        monkeypatch.setattr(cleaner, "s3", s3)

        def put(key, data):
            s3.put_object(Bucket=cleaner.BUCKET, Key=key, Body=data if isinstance(data, str) else json.dumps(data))

        def raw(action, address, rows, start=BLOCK):
            put(f"secured-api/etherscan/{action}/{address}/from-{start}.json", {"status": "1", "result": rows})

        memo = "0x44bc937b" + (b"\x00" * 31 + b"\x3a" + f"=:b:{BTC}:0/1/0".encode() + b"\x00" * 9).hex()
        a = row("0xa", S, HOP1, 100 * ETH)
        late = row("0xb", S, HOP1, 5 * ETH, block=BLOCK + 9, ts=T0 + 90000)
        bridge = row("0xc", HOP1, ROUTER, 60 * ETH, input=memo, functionName="depositWithExpiry(address vault)")
        to_exch = row("0xd", HOP1, EXCH, 30 * ETH, ts=T0 + 3700)

        put("seeds/fbi_psa_250226_eth_addresses.txt", SEED + "\n")
        put("seeds/known_services.csv", f"address,name,type\n{EXCH},eXch,exchange\n")
        put("pipeline/frontier/hop-0.json", [{"address": S, "hop": 0, "parent": None}])
        put("pipeline/frontier/hop-1.json", [{"address": HOP1, "hop": 1, "parent": S}])
        put("pipeline/frontier/hop-2.json", [])
        put(f"pipeline/nodes/{S}.json", {"address": S, "hop": 0, "sinks": [], "candidates": [HOP1]})
        put(f"pipeline/nodes/{HOP1}.json", {"address": HOP1, "hop": 1, "sinks": [ROUTER, EXCH], "candidates": []})
        for address, code in ((HOP1, "0xef0100" + "1" * 40), (ROUTER, "0x6080"), (EXCH, "0x")):
            put(f"secured-api/etherscan/getcode/{address}.json", {"result": code})
        # Seed: two pages that overlap on the last block; failed, empty and dust transactions.
        raw("txlist", S, [a, row("0xf", S, STRANGER, ETH, isError="1"), row("0x0", S, STETH, 0), late])
        raw("txlist", S, [late, row("0x1", S, LOOKALIKE, 10**12, block=BLOCK + 9)], start=BLOCK + 9)
        raw("txlist", HOP1, [a, late, bridge, to_exch])
        raw("txlist", STRANGER, [row("0x9", STRANGER, EXCH, ETH)])  # left over from another run: not used
        twice = token("0x2", S, HOP1, 7 * ETH, STETH)  # two identical transfers in one transaction
        raw("tokentx", S, [twice, twice, token("0x3", S, LOOKALIKE, 0, USDT, 6), token("0x4", STRANGER, S, 5, "0xbad"),
                           token("0x5", STRANGER, S, 10**60, "0xbad", 0)])
        raw("tokentx", HOP1, [twice, twice])
        # ETH: hour 2 is missing (filled), hours 4-9 are missing (too long). BTC complete.
        put(f"public-api/coinbase/ETH-USD/{T0}.json",
            [[T0 + 3600 * h, 0, 0, 0, 2000 + h, 1] for h in (30, 25, 10, 3, 1, 0)])
        put("public-api/coinbase/ETH-USD/1.json", [[T0, 0, 0, 0, 2000, 1]])
        put(f"public-api/coinbase/BTC-USD/{T0}.json", [[T0 + 3600 * h, 0, 0, 0, 90000, 1] for h in range(31)])
        out = [{"scriptpubkey_address": BTC, "value": 5}, {"scriptpubkey_address": "bc1next", "value": 150000000}, {"value": 0}]
        put(f"public-api/mempool/{BTC}.json", [
            {"txid": "t1", "vin": [{"prevout": {"scriptpubkey_address": BTC}}], "vout": out, "status": {"block_time": T0}},
            {"txid": "t2", "vin": [{"prevout": None}], "vout": out, "status": {}}])
        yield SimpleNamespace(s3=s3, put=put, bucket=cleaner.BUCKET)
