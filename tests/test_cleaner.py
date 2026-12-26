import io
import json

import pandas as pd
import pytest

from cleaner import lambda_function as c
from tests.conftest import BLOCK, BTC, EXCH, HOP1, LOOKALIKE, ROUTER, SEED, S


def test_checksums():
    assert c.keccak256(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    assert c.checksum_ok(SEED)
    assert not c.checksum_ok(SEED.replace("E9d", "e9d"))
    seeds = open("data/fbi_psa_250226_eth_addresses.txt").read().split()
    assert len(seeds) == 51 and all(map(c.checksum_ok, seeds))


@pytest.mark.parametrize("memo, expected", [
    (f"=:BTC.BTC:{BTC}:0/1/0", ("BTC", BTC)),
    (f"SWAP:BTC.BTC:{BTC}", ("BTC", BTC)),
    (f"=:b:{BTC}/0x78ec8c684d296677ca645610367d4f4c0da1f966:19", ("BTC", BTC)),
    ("=:d:D5ZhHEPq2hwFCfGFZdCFU6tJQpBcuPetgM/0x78ec:1/1/1:symbiosis:20", ("DOGE", "D5ZhHEPq2hwFCfGFZdCFU6tJQpBcuPetgM")),
    ("TRADE+:thor1ly5jnfp50u6pjtreu33svaj5sukrfdh9q6gvuq", None),
    ("OUT:83A49A146CA5870D044BCFEC125852EB817169032C2EC5D5FF438066E12EC315", None),
    ("=:b:notabitcoinaddressatall000", None),
])
def test_memo(memo, expected):
    decoded = c.decode_memo("0x44bc937b" + (b"\x00\x2a" + memo.encode() + b"\x00").hex())
    assert (decoded and decoded[:2]) == expected


def test_clean(lake):
    before = {o["Key"]: o["ETag"] for o in lake.s3.list_objects_v2(Bucket=lake.bucket)["Contents"]}
    stats = c.lambda_handler({}, None)
    table = lambda n: pd.read_parquet(io.BytesIO(c.read(f"clean/{n}/data.parquet")))

    t = table("transfers").set_index("tx_hash")
    assert sorted(t.index) == ["0x1", "0x2", "0x2", "0xa", "0xb", "0xc", "0xd"]
    assert t.loc["0xa", "amount_raw"] == str(100 * 10**18)
    assert t.loc["0xa", "amount_usd"] == 100 * 2000
    assert t.loc["0xd", "amount_usd"] == 30 * 2001
    assert t.loc["0xb", "date"] == "2025-02-22"
    assert t.loc["0x1", "is_dust"] and not t.loc["0xa", "is_dust"]

    # 14 rows removed or kept must add up to everything that was read.
    removed = ("C1_no_value_moved", "C4_duplicates", "C5_failed", "C6_scam_token", "C6_zero_value_spam", "C7_absurd_amount")
    assert stats["rows_raw"] == stats["rows_clean"] + sum(stats[k] for k in removed)
    assert {k: stats[k] for k in removed} == dict(zip(removed, (1, 5, 1, 1, 1, 1)))
    assert set(c.COUNTS) <= set(stats) and stats["C10_no_price"] == 0
    assert stats["C12_filled_hours"] == 1 and stats["C12_duplicate_candles"] == 1

    a = table("addresses").set_index("address")
    assert a.loc[S, "is_seed"] and a.loc[HOP1, "hop"] == 1 and a.loc[EXCH, "hop"] == 2
    assert a.loc[ROUTER, ["is_contract", "service"]].tolist() == [True, "THORChain"]
    assert not a.loc[HOP1, "is_contract"] and a.loc[EXCH, "service"] == "eXch"
    assert a.loc[LOOKALIKE, "is_lookalike"] and not a.loc[S, "is_lookalike"]

    assert table("bridge_exits")[["dest_chain", "dest_address", "amount_eth"]].values.tolist() == [["BTC", BTC, 60.0]]
    assert json.loads(c.read("pipeline/btc_addresses.json")) == [BTC]
    after = {o["Key"]: o["ETag"] for o in lake.s3.list_objects_v2(Bucket=lake.bucket)["Contents"]}
    assert before.items() <= after.items()  # raw files are untouched


def test_merge_pages_keeps_every_row_once():
    rows = [{"blockNumber": str(BLOCK + b), "n": n} for n, b in enumerate([0, 1, 1, 2])]
    merged, overlap = c.merge_pages([(BLOCK + 1, rows[1:]), (BLOCK, rows[:2])])
    assert merged == rows and overlap == 1
