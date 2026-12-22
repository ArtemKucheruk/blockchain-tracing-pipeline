"""Clean -> Neo4j -> export -> API, against a real Neo4j. See README.md for the container command.

The loader empties the database first, so this only runs when TEST_NEO4J_URI is set.
"""
import os

import pytest
from fastapi.testclient import TestClient

from cleaner import lambda_function as cleaner
from tests.conftest import BTC, EXCH, HOP1, ROUTER, S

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
    graph = get("/api/graph")
    assert graph["root"] == S and {n["address"] for n in graph["nodes"]} == {S, HOP1, ROUTER, EXCH}
    assert api.get("/api/graph?address=0x' OR 1=1").status_code == 422
    assert api.get("/api/graph?address=0x" + "9" * 40).status_code == 404
