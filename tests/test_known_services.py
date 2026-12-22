import csv
import re

SEEDS = set(open("data/fbi_psa_250226_eth_addresses.txt").read().lower().split())


def test_known_services():
    rows = list(csv.DictReader(open("data/known_services.csv")))
    addresses = [r["address"] for r in rows]
    assert "0xf1da173228fcf015f43f3ea15abbb51f0d8f1123" in addresses  # eXch
    assert len(set(addresses)) == len(addresses)
    assert all(re.fullmatch("0x[0-9a-f]{40}", a) for a in addresses)
    assert all(r["name"] and r["type"] and r["source"].startswith("https://") for r in rows)
    # A thief's wallet in this list would silently stop the trace.
    assert not SEEDS & set(addresses)
    assert not [r["label"] for r in rows if re.search("exploit|hack", r["label"], re.I)]
