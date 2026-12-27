import pandas as pd

from api.main import largest_end_point
from graph.common import possible_payments


def test_largest_end_point_prefers_a_known_service():
    t = pd.DataFrame({"to_addr": ["swap", "bridge", "exchange", "wallet"], "amount_usd": [900.0, 50.0, 70.0, 999.0],
                      "is_exit": [True, True, True, False]})
    addresses = pd.DataFrame({"address": ["swap", "bridge", "exchange", "wallet"],
                              "service": [None, "THORChain", "eXch", None]})
    assert largest_end_point(t, addresses) == "exchange"
    assert largest_end_point(t, addresses.assign(service=None)) == "swap"  # no known service: largest contract
    assert largest_end_point(t[~t["is_exit"]], addresses) is None


def test_possible_payments_keeps_only_a_possible_time_order():
    # Times are numbers here. Money arrives at 5 and 9, and leaves at 3, 6 and 8: 3 is too early, 9 is too late.
    assert possible_payments([[(9, 1.0), (5, 2.0)], [(6, 3.0), (3, 4.0), (8, 5.0)]]) == [[(5, 2.0)], [(6, 3.0), (8, 5.0)]]
