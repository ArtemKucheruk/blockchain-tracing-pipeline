"""Clean -> Neo4j -> export -> API, against a real Neo4j. See README.md for the container command.

The loader empties the database first, so this only runs when TEST_NEO4J_URI is set.
"""
import os

import pytest
from fastapi.testclient import TestClient

from cleaner import lambda_function as cleaner
from tests.conftest import BTC, EXCH, HOP1, ROUTER, S, STRANGER

pytestmark = pytest.mark.skipif("TEST_NEO4J_URI" not in os.environ, reason="needs a test Neo4j (TEST_NEO4J_URI)")


def test_load_export_and_api(lake, monkeypatch):
    monkeypatch.setenv("NEO4J_URI", os.environ.get("TEST_NEO4J_URI", ""))
    monkeypatch.setenv("NEO4J_PASSWORD", "testpassword")
    from api import main
    from graph import common, export, loader
    monkeypatch.setattr(common, "s3", lake.s3)
    cleaner.lambda_handler({}, None)

    with common.driver() as d, d.session() as session:
        loader.load(session)
        counts = loader.load(session)  # a second run must not double anything
        assert counts == {"addresses": 4, "transfers": 6, "btc_exits": 1, "btc_payments": 1}
        assert session.run("MATCH ()-[t:SENT]->() RETURN count(t) AS n").single()["n"] == 6
        paid = session.run("MATCH (:BtcAddress {address: $a})-[t:SENT_BTC]->(b) RETURN b.address AS a, t.amount AS n", a=BTC)
        assert paid.single().data() == {"a": "bc1next", "n": 1.5}
        exported = export.export(session)
        # A payment passed on within minutes, in a transaction that is rolled back.
        with session.begin_transaction() as tx:
            tx.run("""MATCH (a:Address {address: $a}), (b:Address {address: $b})
                      CREATE (a)-[:SENT {tx_hash: 'p', ts: datetime('2025-02-21T00:31:00Z'), asset: 'ETH',
                                         amount: 99.0, amount_usd: 198000.0}]->(b)""", a=HOP1, b=EXCH).consume()
            peel = tx.run(export.QUERIES["peel_chains"]).data()
            tx.rollback()
        assert [(p["address"], p["amount_in"], p["amount_out"], p["minutes"]) for p in peel] == [(HOP1, 100.0, 99.0, 30)]
        # Routes in the wrong time order: first a payment made before the money arrives, then a longer route that works.
        with session.begin_transaction() as tx:
            def pay(source, target, ts):
                tx.run("""MERGE (a:Address {address: $a}) MERGE (b:Address {address: $b})
                          CREATE (a)-[:SENT {ts: datetime($ts), amount_usd: 1.0}]->(b)""", a=source, b=target, ts=ts).consume()
            end = "0x" + "8" * 40
            pay(S, STRANGER, "2025-02-27T00:00:00Z")
            pay(STRANGER, end, "2025-02-26T00:00:00Z")
            assert common.find_route(tx, end) is None
            pay(HOP1, STRANGER, "2025-02-25T00:00:00Z")
            assert common.find_route(tx, end) == [S, HOP1, STRANGER, end]
            tx.rollback()
        assert exported["trails"] == 2 and exported["components"] == 1 and exported["pagerank"] == 4

    api = TestClient(main.app)
    get = lambda path: api.get(path).raise_for_status().json()
    assert {e["service"]: round(e["usd"]) for e in get("/api/exits")} == {"THORChain": 120000, "eXch": 60030}
    summary = get("/api/summary")
    assert summary["wallets_followed"] == 2 and round(summary["exit_usd"]) == 180030
    links = {(l["source"], l["target"]) for l in get("/api/sankey")["links"]}
    assert links == {("FBI wallets", "Hop 1"), ("Hop 1", "THORChain"), ("Hop 1", "eXch")}
    assert len(get("/api/outflow/daily")) == 2
    assert sum(r["transfers"] for r in get("/api/activity")) == 6
    assert len(get("/api/exits/daily")) == 2 and get("/api/quality")["rows_clean"] == 7
    trail = get("/api/trail")  # largest end point: S -> HOP1 -> THORChain router
    assert trail["address"] == ROUTER and trail["service"] == "THORChain"
    assert [(s["source"], s["target"], s["transfers"]) for s in trail["steps"]] == [(S, HOP1, 3), (HOP1, ROUTER, 1)]
    # The fourth payment to HOP1 came a day after HOP1 paid THORChain, so it is not part of this route.
    assert trail["steps"][0]["first"] == trail["steps"][0]["last"] == "2025-02-21"
    assert get(f"/api/trail?address={S}")["is_seed"]
    assert api.get("/api/trail?address=0x" + "9" * 40).status_code == 404
    assert api.get("/api/trail?address=x").status_code == 422
    assert get("/api/bitcoin") == [{"address": BTC, "eth": 60.0, "swaps": 1, "first": "2025-02-21",
                                    "next": [{"address": "bc1next", "btc": 1.5}]}]
    assert set(get("/api/patterns")) == {"consolidation", "peel_chains", "pagerank"}
    graph = get("/api/graph")
    assert graph["root"] == S and {n["address"] for n in graph["nodes"]} == {S, HOP1, ROUTER, EXCH}
    assert api.get("/api/graph?address=0x' OR 1=1").status_code == 422
    assert api.get("/api/graph?address=0x" + "9" * 40).status_code == 404
