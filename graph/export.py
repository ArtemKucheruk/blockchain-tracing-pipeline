"""Write graph results from Neo4j to graph-export/{date}/ in S3. Run: python -m graph.export"""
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
    "trails": """
        MATCH (seed:Address {is_seed: true}), (r:Address)-[:OPERATED_BY]->(s:Service)
        MATCH p = shortestPath((seed)-[:SENT*..8]->(r))
        RETURN s.name AS service, seed.address AS seed, length(p) AS hops, [n IN nodes(p) | n.address] AS trail
        ORDER BY hops LIMIT 200""",
}


def export(session):
    session.run("CALL gds.graph.drop('money', false) YIELD graphName RETURN graphName").consume()
    session.run(PROJECT).consume()
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    counts = {}
    for name, query in QUERIES.items():
        rows = session.run(query).data()
        common.s3.put_object(Bucket=common.BUCKET, Key=f"graph-export/{name}/{day}.json", Body=json.dumps(rows))
        counts[name] = len(rows)
    session.run("CALL gds.graph.drop('money') YIELD graphName RETURN graphName").consume()
    return counts


if __name__ == "__main__":
    with common.driver() as d, d.session() as s:
        print(export(s))
