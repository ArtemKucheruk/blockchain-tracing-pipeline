import json

import boto3
import pytest
from moto import mock_aws

from public_fetch import lambda_function as p


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=p.BUCKET)
        monkeypatch.setattr(p, "s3", s3)
        yield s3


def test_prices_cover_window_once(aws, monkeypatch):
    urls = []
    monkeypatch.setattr(p, "http_get", lambda url: urls.append(url) or b"[]")
    assert p.lambda_handler({"mode": "prices"}, None) == {"downloaded": 12}  # 1656 hours / 300, two products
    assert "start=2025-02-21T00:00:00Z&end=2025-03-05T11:00:00Z" in urls[0]
    assert "start=2025-03-05T12:00:00Z" in urls[1]
    assert "end=2025-04-30T23:00:00Z" in urls[5]
    assert p.lambda_handler({"mode": "prices"}, None) == {"downloaded": 0}


def test_btc_keeps_raw_response(aws, monkeypatch):
    aws.put_object(Bucket=p.BUCKET, Key="pipeline/btc_addresses.json", Body=json.dumps(["bc1qx"]))
    monkeypatch.setattr(p, "http_get", lambda url: b'[ {"txid": "1"} ]')
    assert p.lambda_handler({"mode": "btc"}, None) == {"downloaded": 1}
    body = aws.get_object(Bucket=p.BUCKET, Key="public-api/mempool/bc1qx.json")["Body"].read()
    assert body == b'[ {"txid": "1"} ]'


def test_non_json_is_not_stored(aws, monkeypatch):
    monkeypatch.setattr(p, "http_get", lambda url: b"<html>busy</html>")
    with pytest.raises(ValueError):
        p.lambda_handler({"mode": "prices"}, None)
    assert "Contents" not in aws.list_objects_v2(Bucket=p.BUCKET)
