"""Write graph results from Neo4j to graph-export/{result}/{date}.json in S3. Run: python -m graph.export"""
import json
from datetime import datetime, timezone

from graph import common

PROJECT = "CALL gds.graph.project('money', 'Address', 'SENT') YIELD graphName RETURN graphName"

QUERIES = {
    "exits": """
        MATCH (:Address)-[t:SENT]->(b:Address)
        OPTIONAL MATCH (b)-[:OPERATED_BY]->(s:Service)
        WITH t, s, b WHERE s IS NOT NULL OR b.is_contract
        RETURN coalesce(s.name, 'Other contracts') AS service, coalesce(s.type, 'contract') AS type,
               count(t) AS transfers, sum(t.amount_usd) AS usd
        ORDER BY usd DESC""",
    "components": """
        CALL gds.wcc.stream('money') YIELD nodeId, componentId
        WITH componentId, gds.util.asNode(nodeId) AS a
        RETURN componentId AS component, count(*) AS wallets, sum(CASE WHEN a.is_seed THEN 1 ELSE 0 END) AS fbi_wallets
        ORDER BY wallets DESC LIMIT 50""",
    "pagerank": """
        CALL gds.pageRank.stream('money') YIELD nodeId, score
        WITH gds.util.asNode(nodeId) AS a, score
        RETURN a.address AS address, a.hop AS hop, a.is_contract AS is_contract, score
        ORDER BY score DESC LIMIT 50""",
    "consolidation": """
        MATCH (a:Address)-[t:SENT]->(c:Address) WHERE NOT c.is_contract
        WITH c, count(DISTINCT a) AS senders, sum(t.amount_usd) AS usd WHERE senders >= 5
        RETURN c.address AS address, c.hop AS hop, senders, usd ORDER BY senders DESC LIMIT 50""",
    # Peel chain step: a wallet passes on almost the same amount within a day.
    "peel_chains": """
        MATCH (a:Address)-[r1:SENT]->(b:Address)-[r2:SENT]->(c:Address)
        WHERE a <> c AND NOT b.is_contract AND r1.asset = r2.asset AND r1.amount_usd >= 10000
          AND r2.ts > r1.ts AND r2.ts <= r1.ts + duration('P1D')
          AND r2.amount <= r1.amount AND r2.amount >= 0.98 * r1.amount
        RETURN a.address AS sender, b.address AS address, c.address AS receiver, r1.asset AS asset,
               r1.amount AS amount_in, r2.amount AS amount_out, r1.amount_usd AS usd,
               duration.inSeconds(r1.ts, r2.ts).seconds / 60 AS minutes
        ORDER BY usd DESC LIMIT 50""",
}


def trails(session):
    """One route to every address of a known service that the money can have reached."""
    services = session.run("MATCH (a:Address)-[:OPERATED_BY]->(s:Service) RETURN s.name AS service, a.address AS address"
                           " ORDER BY service, address").data()
    routes = [(s["service"], common.find_route(session, s["address"])) for s in services]
    return [{"service": name, "seed": r[0], "hops": len(r) - 1, "trail": r} for name, r in routes if r]


def export(session):
    session.run("CALL gds.graph.drop('money', false) YIELD graphName RETURN graphName").consume()
    session.run(PROJECT).consume()
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    counts = {}
    results = {name: session.run(query).data() for name, query in QUERIES.items()} | {"trails": trails(session)}
    for name, rows in results.items():
        common.s3.put_object(Bucket=common.BUCKET, Key=f"graph-export/{name}/{day}.json", Body=json.dumps(rows))
        counts[name] = len(rows)
    session.run("CALL gds.graph.drop('money') YIELD graphName RETURN graphName").consume()
    return counts


if __name__ == "__main__":
    with common.driver() as d, d.session() as s:
        print(export(s))
