"""Public-fetch Lambda: APIs without a key.

  {"mode": "prices"} -> hourly ETH-USD and BTC-USD candles from Coinbase
  {"mode": "btc"}    -> transactions of the Bitcoin addresses the cleaner found, from mempool.space

Raw responses are stored unchanged; anything already stored is skipped.
"""
import json
import os
import time
import urllib.request
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

BUCKET = os.environ.get("BUCKET", "bybit-trace")
CALL_INTERVAL = float(os.environ.get("CALL_INTERVAL", "1"))
WINDOW_START = 1740096000  # 2025-02-21 00:00 UTC
WINDOW_END = 1746057600    # 2025-05-01 00:00 UTC
CANDLES = 300              # Coinbase maximum per request

s3 = boto3.client("s3", region_name="us-east-1")


def http_get(url):
    time.sleep(CALL_INTERVAL)
    request = urllib.request.Request(url, headers={"User-Agent": "python-client"})
    with urllib.request.urlopen(request, timeout=30) as r:
        return r.read()


def store(key, url):
    """Download url to key unless it is already there. Returns 1 if downloaded."""
    try:
        s3.head_object(Bucket=BUCKET, Key=key)
        return 0
    except ClientError as e:
        if e.response["Error"]["Code"] != "404":
            raise
    body = http_get(url)
    json.loads(body)  # never store something that is not JSON
    s3.put_object(Bucket=BUCKET, Key=key, Body=body, ContentType="application/json")
    return 1


def fetch_prices():
    def iso(ts):
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    new = 0
    for product in ("ETH-USD", "BTC-USD"):
        for start in range(WINDOW_START, WINDOW_END, CANDLES * 3600):
            # Both ends are inclusive, so stop one hour before the next window.
            end = min(start + (CANDLES - 1) * 3600, WINDOW_END - 3600)
            new += store(
                f"public-api/coinbase/{product}/{start}.json",
                f"https://api.exchange.coinbase.com/products/{product}/candles"
                f"?granularity=3600&start={iso(start)}&end={iso(end)}",
            )
    return {"downloaded": new}


def fetch_btc():
    body = s3.get_object(Bucket=BUCKET, Key="pipeline/btc_addresses.json")["Body"].read()
    # ponytail: newest 50 transactions per address, page with /txs/chain/{txid} if that is too few
    new = sum(store(f"public-api/mempool/{a}.json", f"https://mempool.space/api/address/{a}/txs")
              for a in json.loads(body))
    return {"downloaded": new}


def lambda_handler(event, context):
    return {"prices": fetch_prices, "btc": fetch_btc}[event["mode"]]()
