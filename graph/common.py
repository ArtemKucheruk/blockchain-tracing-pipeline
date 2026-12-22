"""Shared by the loader, the export and the API: S3 and Neo4j access."""
import io
import json
import os

import boto3
import pandas as pd
from neo4j import GraphDatabase

BUCKET = os.environ.get("BUCKET", "bybit-trace")
s3 = boto3.client("s3", region_name="us-east-1")


def driver():
    return GraphDatabase.driver(os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
                                auth=("neo4j", os.environ["NEO4J_PASSWORD"]))


def list_keys(prefix):
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix)
    return sorted(o["Key"] for page in pages for o in page.get("Contents", []))


def read(key):
    return s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()


def read_table(name):
    return pd.read_parquet(io.BytesIO(read(f"clean/{name}/data.parquet")))


def latest_json(prefix):
    """The newest file under a prefix; names contain the date, so the last one is the newest."""
    return json.loads(read(list_keys(prefix)[-1]))


def traced_transfers(transfers, addresses):
    """Transfers sent by wallets we followed, without dust, lookalike receivers and self-transfers."""
    a = addresses.set_index("address")
    keep = (transfers["from_addr"].map(a["crawled"]) & ~transfers["is_dust"] & transfers["amount_usd"].notna()
            & ~transfers["to_addr"].map(a["is_lookalike"]) & (transfers["from_addr"] != transfers["to_addr"]))
    return transfers[keep.astype(bool)]
