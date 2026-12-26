"""Read-only API for the website. Tables are read from S3 once; the pipeline restarts the API after each run."""
import os
import re
from functools import lru_cache

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from graph import common

ADDRESS = Query(None, pattern="^0x[0-9a-fA-F]{40}$")

app = FastAPI(title="Bybit trace API")
app.add_middleware(CORSMiddleware, allow_origins=[os.environ.get("WEB_ORIGIN", "http://localhost:8080")],
                   allow_methods=["GET"])


@lru_cache
def neo4j():
    return common.driver()


@lru_cache
def tables():
    """Traced transfers with a readable group for sender and receiver, plus the address table."""
    addresses = common.read_table("addresses")
    a = addresses.set_index("address")

    def group(row):
        if row["service"]:
            return row["service"]
        if row["is_contract"]:
            return "Other contracts"
        if row["crawled"]:
            return "FBI wallets" if row["hop"] == 0 else f"Hop {int(row['hop'])}"
        return "Not followed"

    groups = a.apply(group, axis=1)
    t = common.traced_transfers(common.read_table("transfers"), addresses).copy()
    t["source"], t["target"] = t["from_addr"].map(groups), t["to_addr"].map(groups)
    t["is_exit"] = t["to_addr"].map(a["service"].notna() | a["is_contract"])
    return t, addresses


def seed_outflow():
    t, _ = tables()
    return t[(t["source"] == "FBI wallets") & (t["target"] != "FBI wallets")]


@app.get("/api/summary")
def summary():
    t, addresses = tables()
    out = seed_outflow()
    exits = common.read_table("bridge_exits")
    return {"seed_outflow_usd": out["amount_usd"].sum(), "exit_usd": t.loc[t["is_exit"], "amount_usd"].sum(),
            "wallets_followed": int(addresses["crawled"].sum()), "transfers": len(t),
            "max_hop": int(addresses.loc[addresses["crawled"], "hop"].max()),
            "btc_addresses": int(exits.loc[exits["dest_chain"] == "BTC", "dest_address"].nunique())}


@app.get("/api/outflow/daily")
def outflow_daily():
    daily = seed_outflow().groupby("date")["amount_usd"].sum()
    return [{"date": d, "usd": v, "cumulative_usd": c} for d, v, c in zip(daily.index, daily, daily.cumsum())]


@app.get("/api/exits")
def exits():
    return common.latest_json("graph-export/exits/")


@app.get("/api/exits/daily")
def exits_daily():
    t, _ = tables()
    daily = t[t["is_exit"]].groupby(["date", "target"], as_index=False)["amount_usd"].sum()
    return [{"date": r.date, "service": r.target, "usd": r.amount_usd} for r in daily.itertuples()]


@app.get("/api/sankey")
def sankey():
    t, _ = tables()

    def level(name):  # wallets by hop first, end points last
        return 0 if name == "FBI wallets" else int(name[4:]) if re.fullmatch(r"Hop \d+", name) else 99

    flows = t.groupby(["source", "target"], as_index=False)["amount_usd"].sum()
    # A Sankey diagram cannot show money going back to an earlier hop.
    links = [{"source": r.source, "target": r.target, "value": r.amount_usd}
             for r in flows.itertuples() if level(r.source) < level(r.target)]
    names = {n for link in links for n in (link["source"], link["target"])}
    return {"nodes": [{"name": n} for n in sorted(names, key=lambda n: (level(n), n))], "links": links}


@app.get("/api/activity")
def activity():
    t, _ = tables()
    hours = t.groupby([t["ts_utc"].dt.weekday, t["ts_utc"].dt.hour]).size()
    return [{"weekday": int(d), "hour": int(h), "transfers": int(n)} for (d, h), n in hours.items()]


@app.get("/api/quality")
def quality():
    return common.latest_json("clean/_quality/")


@app.get("/api/patterns")
def patterns():
    return {name: common.latest_json(f"graph-export/{name}/") for name in ("consolidation", "peel_chains", "pagerank")}


def largest_end_point(t, addresses):
    """The end point that received the most. One with a known name goes first: an unnamed contract is often a swap."""
    received = t[t["is_exit"]].groupby("to_addr")["amount_usd"].sum()
    named = received[received.index.isin(addresses.loc[addresses["service"].notna(), "address"])]
    best = received if named.empty else named
    return None if best.empty else best.idxmax()


@app.get("/api/trail")
def trail(address: str | None = ADDRESS):
    """Shortest route from any FBI wallet to one address. Without an address: the largest named end point."""
    if address is None:
        address = largest_end_point(*tables())
        if address is None:
            raise HTTPException(404, "no end points found")
    address = address.lower()
    with neo4j().session() as session:
        target = session.run("""
            MATCH (a:Address {address: $address}) OPTIONAL MATCH (a)-[:OPERATED_BY]->(s:Service)
            RETURN a.is_seed AS is_seed, s.name AS service""", address=address).single()
        if target is None:
            raise HTTPException(404, "address is not in the graph")
        if target["is_seed"]:
            return {"address": address, "service": None, "is_seed": True, "steps": []}
        path = session.run("""
            MATCH (seed:Address {is_seed: true}), (a:Address {address: $address})
            MATCH p = shortestPath((seed)-[:SENT*..8]->(a))
            RETURN [n IN nodes(p) | n.address] AS trail ORDER BY length(p) LIMIT 1""", address=address).single()
        if path is None:
            raise HTTPException(404, "no route from an FBI wallet to this address")
        pairs = [{"n": n, "source": s, "target": t} for n, (s, t) in enumerate(zip(path["trail"], path["trail"][1:]))]
        steps = session.run("""
            UNWIND $pairs AS pair
            MATCH (:Address {address: pair.source})-[t:SENT]->(:Address {address: pair.target})
            RETURN pair.n AS n, pair.source AS source, pair.target AS target, count(t) AS transfers,
                   sum(t.amount_usd) AS usd, toString(date(min(t.ts))) AS first, toString(date(max(t.ts))) AS last
            ORDER BY n""", pairs=pairs).data()
    return {"address": address, "service": target["service"], "is_seed": False, "steps": steps}


@app.get("/api/bitcoin")
def bitcoin():
    """Bitcoin addresses that received the most through THORChain, and their largest payments afterwards."""
    with neo4j().session() as session:
        return session.run("""
            MATCH (:Address)-[t:BRIDGED_TO]->(b:BtcAddress)
            WITH b, sum(t.amount_eth) AS eth, count(t) AS swaps, toString(date(min(t.ts))) AS first
            ORDER BY eth DESC LIMIT 15
            CALL (b) {
                MATCH (b)-[p:SENT_BTC]->(n:BtcAddress)
                WITH n, sum(p.amount) AS btc ORDER BY btc DESC LIMIT 5
                RETURN collect({address: n.address, btc: btc}) AS next
            }
            RETURN b.address AS address, eth, swaps, first, next ORDER BY eth DESC""").data()


@app.get("/api/graph")
def graph(address: str | None = ADDRESS, depth: int = Query(2, ge=1, le=4)):
    """Largest outgoing flows around one wallet. Without an address: the FBI wallet that sent the most."""
    if address is None:
        top = seed_outflow().groupby("from_addr")["amount_usd"].sum()
        if top.empty:
            raise HTTPException(404, "no outflow from FBI wallets")
        address = top.idxmax()
    address = address.lower()
    links, seen, frontier = [], {address}, [address]
    with neo4j().session() as session:
        for _ in range(depth):
            rows = session.run("""
                MATCH (a:Address)-[t:SENT]->(b:Address) WHERE a.address IN $frontier
                RETURN a.address AS source, b.address AS target, sum(t.amount_usd) AS usd
                ORDER BY usd DESC LIMIT 60""", frontier=frontier).data()
            links += rows
            frontier = list({r["target"] for r in rows} - seen)
            seen.update(frontier)
        nodes = session.run("""
            MATCH (a:Address) WHERE a.address IN $all
            OPTIONAL MATCH (a)-[:OPERATED_BY]->(s:Service)
            RETURN a.address AS address, a.hop AS hop, a.is_seed AS is_seed, a.is_contract AS is_contract,
                   s.name AS service""", all=list(seen)).data()
    if not nodes:
        raise HTTPException(404, "address is not in the graph")
    return {"root": address, "nodes": nodes, "links": links}
