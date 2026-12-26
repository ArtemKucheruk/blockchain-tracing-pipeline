import pandas as pd

from api.main import largest_end_point


def test_largest_end_point_prefers_a_known_service():
    t = pd.DataFrame({"to_addr": ["swap", "bridge", "exchange", "wallet"], "amount_usd": [900.0, 50.0, 70.0, 999.0],
                      "is_exit": [True, True, True, False]})
    addresses = pd.DataFrame({"address": ["swap", "bridge", "exchange", "wallet"],
                              "service": [None, "THORChain", "eXch", None]})
    assert largest_end_point(t, addresses) == "exchange"
    assert largest_end_point(t, addresses.assign(service=None)) == "swap"  # no known service: largest contract
    assert largest_end_point(t[~t["is_exit"]], addresses) is None
