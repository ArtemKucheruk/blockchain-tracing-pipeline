"""Rebuild the Neo4j graph from clean/ and the raw Bitcoin transactions. Run: python -m graph.loader"""
import json
import time

from neo4j.exceptions import ServiceUnavailable

from graph.common import driver, list_keys, read, read_table, traced_transfers

BATCH = 5000


def run_batched(session, query, rows):
    for i in range(0, len(rows), BATCH):
        session.run(query, rows=rows[i:i + BATCH]).consume()


def btc_payments(address, txs):
    """Payments that leave a Bitcoin address, one hop. Change back to itself is skipped."""
    for tx in txs:
        if not any((i.get("prevout") or {}).get("scriptpubkey_address") == address for i in tx["vin"]):
            continue
        for n, out in enumerate(tx["vout"]):
            to = out.get("scriptpubkey_address")
            if to and to != address:
                yield {"from": address, "to": to, "tx_hash": tx["txid"], "output": n, "amount_btc": out["value"] / 1e8,
                       "ts": (tx["status"].get("block_time") or 0) * 1000}


def records(df, time_column):
    df = df.copy()
    df["ts"] = [int(t.timestamp() * 1000) for t in df.pop(time_column)]
    return df.to_dict("records")


def load(session):
    transfers, addresses, exits = read_table("transfers"), read_table("addresses"), read_table("bridge_exits")
    transfers = traced_transfers(transfers, addresses)
    used = set(transfers["from_addr"]) | set(transfers["to_addr"]) | set(exits["from_addr"])
    addresses = addresses[addresses["address"].isin(used) | addresses["is_seed"]]
    nodes = [{k: None if v != v or v is None else v for k, v in {**r, "hop": None}.items()} | {
        "hop": None if r["hop"] is None or r["hop"] != r["hop"] else int(r["hop"])}
        for r in addresses.astype({"hop": "float"}).to_dict("records")]

    # The graph is only a copy of clean/, so it is rebuilt from scratch every time.
    session.run("MATCH (n) CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 5000 ROWS").consume()
    for label, prop in (("Address", "address"), ("BtcAddress", "address"), ("Service", "name")):
        session.run(f"CREATE CONSTRAINT IF NOT EXISTS FOR (n:{label}) REQUIRE n.{prop} IS UNIQUE").consume()

    run_batched(session, """
        UNWIND $rows AS r
        MERGE (a:Address {address: r.address})
        SET a.is_seed = r.is_seed, a.hop = r.hop, a.crawled = r.crawled, a.is_contract = r.is_contract""", nodes)
    run_batched(session, """
        UNWIND $rows AS r
        MATCH (a:Address {address: r.address})
        MERGE (s:Service {name: r.service}) SET s.type = r.service_type
        MERGE (a)-[:OPERATED_BY]->(s)""", [n for n in nodes if n["service"]])
    columns = ["tx_hash", "ts_utc", "from_addr", "to_addr", "asset", "amount", "amount_usd"]
    run_batched(session, """
        UNWIND $rows AS r
        MATCH (a:Address {address: r.from_addr}), (b:Address {address: r.to_addr})
        CREATE (a)-[:SENT {tx_hash: r.tx_hash, ts: datetime({epochMillis: r.ts}), asset: r.asset,
                           amount: r.amount, amount_usd: r.amount_usd}]->(b)""", records(transfers[columns], "ts_utc"))
    btc_exits = exits[exits["dest_chain"] == "BTC"]
    run_batched(session, """
        UNWIND $rows AS r
        MATCH (a:Address {address: r.from_addr})
        MERGE (b:BtcAddress {address: r.dest_address})
        CREATE (a)-[:BRIDGED_TO {tx_hash: r.tx_hash, ts: datetime({epochMillis: r.ts}),
                                 amount_eth: r.amount_eth, via: 'THORChain'}]->(b)""", records(btc_exits, "ts_utc"))

    payments = [p for key in list_keys("public-api/mempool/")
                for p in btc_payments(key.split("/")[-1][:-len(".json")], json.loads(read(key)))]
    run_batched(session, """
        UNWIND $rows AS r
        MATCH (a:BtcAddress {address: r.from})
        MERGE (b:BtcAddress {address: r.to})
        CREATE (a)-[:SENT_BTC {tx_hash: r.tx_hash, ts: datetime({epochMillis: r.ts}), amount: r.amount_btc}]->(b)
        """, payments)
    return {"addresses": len(nodes), "transfers": len(transfers), "btc_exits": len(btc_exits),
            "btc_payments": len(payments)}


if __name__ == "__main__":
    with driver() as d:
        for attempt in range(60):  # Neo4j needs a minute or more after the instance starts
            try:
                d.verify_connectivity()
                break
            except ServiceUnavailable:
                time.sleep(5)
        with d.session() as session:
            print(load(session))
