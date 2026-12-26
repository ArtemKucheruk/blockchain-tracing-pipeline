import json

import boto3
import pytest
from moto import mock_aws

from crawler import lambda_function as c

ETH = 10**18
A, B, C, D, ROUTER = ("0x" + ch * 40 for ch in "abcde")


def tx(frm, to, eth, block=c.START_BLOCK, **extra):
    return {"from": frm, "to": to, "value": str(int(eth * ETH)), "blockNumber": str(block), "isError": "0", **extra}


@pytest.fixture
def aws(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=c.BUCKET)
        s3.put_object(Bucket=c.BUCKET, Key="seeds/known_services.csv", Body="address,name,type\n")
        s3.put_object(Bucket=c.BUCKET, Key="seeds/fbi_psa_250226_eth_addresses.txt", Body=A.upper().replace("X", "x"))
        monkeypatch.setattr(c, "s3", s3)
        yield s3


@pytest.fixture
def etherscan(monkeypatch):
    """Fake Etherscan: fill api.rows[(action, address)] and api.code[address]."""
    class Api:
        rows, code, calls = {}, {}, 0

    api = Api()
    api.rows, api.code = {}, {}

    def http_get(p):
        api.calls += 1
        if p["action"] == "eth_getCode":
            return json.dumps({"jsonrpc": "2.0", "id": 1, "result": api.code.get(p["address"], "0x")})
        rows = [r for r in api.rows.get((p["action"], p["address"]), []) if int(r["blockNumber"]) >= p["startblock"]]
        if not rows:
            return json.dumps({"status": "0", "message": "No transactions found", "result": []})
        return json.dumps({"status": "1", "message": "OK", "result": rows[: p["offset"]]})

    monkeypatch.setattr(c, "http_get", http_get)
    return api


def test_two_hops_and_rerun_without_api_calls(aws, etherscan):
    etherscan.code = {ROUTER: "0x6080", C: "0xef0100" + "1" * 40}
    etherscan.rows = {
        ("txlist", A): [tx(A, B, 5), tx(A, ROUTER, 9), tx(A, D, 0.5), tx(A, D, 7, isError="1"), tx(D, A, 8)],
        ("tokentx", A): [tx(A, C, 3, contractAddress=next(iter(c.STOLEN_TOKENS))), tx(A, D, 99, contractAddress="0xscam"),
                         tx(A, c.ZERO_ADDRESS, 50, contractAddress=next(iter(c.STOLEN_TOKENS)))],
        ("txlist", B): [tx(B, A, 4), tx(B, D, 2)],
    }

    def run():
        assert c.lambda_handler({"mode": "frontier", "hop": 0}, None)["count"] == 1
        c.lambda_handler({"address": A, "hop": 0, "parent": None}, None)
        node = json.loads(c.read_text(f"pipeline/nodes/{A}.json"))
        assert node["sinks"] == [ROUTER]
        assert node["candidates"] == [B, C]  # no dust, failed, incoming, scam-token or burn receivers
        assert c.lambda_handler({"mode": "frontier", "hop": 1}, None)["count"] == 2
        c.lambda_handler({"address": B, "hop": 1, "parent": A}, None)
        c.lambda_handler({"mode": "frontier", "hop": 2}, None)
        assert json.loads(c.read_text("pipeline/frontier/hop-2.json")) == [{"address": D, "hop": 2, "parent": B}]

    run()
    calls = etherscan.calls
    run()
    assert etherscan.calls == calls


def test_full_page_continues_without_loss_or_duplicates(aws, etherscan, monkeypatch):
    monkeypatch.setattr(c, "PAGE_SIZE", 3)
    s = c.START_BLOCK
    rows = [tx(A, B, 1, block=s + b, hash=str(i)) for i, b in enumerate([0, 1, 1, 1, 2, 5, 5])]
    etherscan.rows = {("txlist", A): rows}
    # Block s+1 holds exactly PAGE_SIZE rows, the hardest case.
    assert [r["hash"] for r in c.fetch_history("txlist", A)] == [r["hash"] for r in rows]


def test_errors_are_raised_and_not_stored(aws, monkeypatch):
    def reply(result):
        monkeypatch.setattr(c, "http_get", lambda p: json.dumps({"status": "0", "message": "NOTOK", "result": result}))

    reply("Max rate limit reached")
    with pytest.raises(c.RateLimited):
        c.crawl(A, 0)
    reply("Invalid API Key")
    with pytest.raises(c.EtherscanError):
        c.crawl(A, 0)
    assert "Contents" not in aws.list_objects_v2(Bucket=c.BUCKET, Prefix="secured-api/")


def test_no_frontier_beyond_max_hop(aws):
    assert c.frontier(c.MAX_HOP + 1)["count"] == 0
