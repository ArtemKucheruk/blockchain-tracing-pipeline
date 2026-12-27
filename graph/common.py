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


def find_route(session, address, max_steps=8):
    """Route with the fewest steps from an FBI wallet to an address, in a possible time order: list of addresses or None.

    Neo4j's shortestPath ignores time. This searches back from the address, one step at a time, and keeps for
    every wallet the latest payment that still came before the money moved on.
    """
    latest, levels, rows = {}, [], [{"address": address, "ts": None}]
    for _ in range(max_steps):
        found = session.run("""
            UNWIND $rows AS r
            MATCH (a:Address)-[t:SENT]->(:Address {address: r.address})
            WHERE a.address <> $address AND (r.ts IS NULL OR t.ts <= r.ts)
            WITH a, t.ts AS ts, r.address AS next ORDER BY ts DESC, next
            WITH a, collect({ts: ts, next: next})[0] AS last
            RETURN a.address AS address, a.is_seed AS is_seed, last.ts AS ts, last.next AS next
            ORDER BY ts DESC, address""", rows=rows, address=address).data()
        rows = [r for r in found if r["address"] not in latest or r["ts"] > latest[r["address"]]]
        if not rows:
            return None
        levels.append({r["address"]: r["next"] for r in rows})
        seed = next((r["address"] for r in rows if r["is_seed"]), None)
        if seed:
            route = [seed]
            for level in reversed(levels):
                route.append(level[route[-1]])
            return route
        latest.update({r["address"]: r["ts"] for r in rows})
    return None


def possible_payments(steps):
    """Per step of a route a list of (time, usd). Keeps only payments that fit in a possible time order."""
    earliest, steps = None, [sorted(s) for s in steps]
    for i, step in enumerate(steps):  # not before the money can have arrived
        steps[i] = [p for p in step if earliest is None or p[0] >= earliest]
        earliest = steps[i][0][0]
    for i in range(len(steps) - 2, -1, -1):  # not after the last payment of the next step
        steps[i] = [p for p in steps[i] if p[0] <= steps[i + 1][-1][0]]
    return steps
