import unittest
from decimal import Decimal

from falls import DEFAULT_CONFIG, RULES_VERSION, build_buckets, detect, rolling_median, weighted_median
from fifo import USD_MICROS as M

H = 3600
LIQ = 20_000 * M


def candles(prices, start=0, step=H, vol=1000):
    return {start + i * step: (str(p), str(p), str(p), str(p), vol)
            for i, p in enumerate(prices)}


class FallsTests(unittest.TestCase):
    def test_basic_confirmed_fall(self):
        data = {"p1": candles([10] * 5 + [1.5, 1.5])}
        r = detect(data, (0, 10 * H), liquidity={"p1": LIQ})
        self.assertTrue(r["detected"])
        self.assertEqual(r["status"], "confirmed")
        self.assertEqual(r["rules_version"], RULES_VERSION)
        self.assertEqual(r["fall_t"], 6 * H)
        self.assertEqual(r["drop_bps"], 8500)
        self.assertIsNone(r["recovery_t"])
        self.assertEqual(r["peak_median"], "10")

    def test_threshold_boundary_is_inclusive(self):
        data = {"p1": candles([10] * 4 + [2, 2])}
        r = detect(data, (0, 10 * H), liquidity={"p1": LIQ})
        self.assertEqual(r["status"], "confirmed")
        data2 = {"p1": candles([10] * 4 + [2, 3])}
        r2 = detect(data2, (0, 10 * H), liquidity={"p1": LIQ})
        self.assertEqual(r2["status"], "decline_unconfirmed")
        data3 = {"p1": candles([10] * 4 + ["2.0000000001", "2.0000000001"])}
        r3 = detect(data3, (0, 10 * H), liquidity={"p1": LIQ})
        self.assertEqual(r3["status"], "no_decline")

    def test_confirmation_outside_window(self):
        data = {"p1": candles([10] * 3 + [1, 1], start=7 * H)}
        data["p1"].update(candles([10] * 3, start=0))
        r = detect(data, (0, 6 * H), liquidity={"p1": LIQ})
        self.assertEqual(r["status"], "confirmation_outside_window")
        self.assertIn("confirmation_outside_window", r["flags"])

    def test_peak_before_window_left_censored(self):
        data = {"p1": candles([10] * 3 + [1, 1], start=5 * H)}
        data["p1"].update(candles([10] * 3, start=0))
        r = detect(data, (5 * H, 20 * H), liquidity={"p1": LIQ})
        self.assertIn("peak_before_window_left_censored", r["flags"])
        self.assertEqual(r["status"], "confirmed")

    def test_thin_market_review_group(self):
        data = {"p1": candles([10] * 4 + [1, 1])}
        r = detect(data, (0, 10 * H), liquidity={"p1": 5_000 * M})
        self.assertEqual(r["status"], "review_only")
        self.assertEqual(r["review_group"], "thin_market")
        self.assertTrue(r["detected"])
        self.assertIsNotNone(r["fall_t"])

    def test_missing_liquidity_review_group(self):
        data = {"p1": candles([10] * 4 + [1, 1])}
        r = detect(data, (0, 10 * H), liquidity={})
        self.assertEqual(r["status"], "review_only")
        self.assertEqual(r["review_group"], "missing_liquidity")

    def test_isolated_spike_flag(self):
        data = {"p1": {0: ("10",) * 4 + (1000,), 5 * H: ("100",) * 4 + (1000,),
                       10 * H: ("10",) * 4 + (1000,)}}
        r = detect(data, (0, 20 * H), liquidity={"p1": LIQ})
        self.assertIn("isolated_spike", r["flags"])
        self.assertIn("missing_observations", r["flags"])

    def test_removed_liquidity_flag(self):
        data = {"p1": candles([10] * 4 + [1, 1])}
        r = detect(data, (0, 10 * H), liquidity={"p1": 50 * M})
        self.assertIn("removed_liquidity", r["flags"])

    def test_multi_venue_flag(self):
        data = {"p1": candles([10] * 4 + [1, 1]), "p2": candles([10] * 6)}
        r = detect(data, (0, 10 * H), liquidity={"p1": LIQ, "p2": LIQ})
        self.assertIn("multi_venue_migration", r["flags"])

    def test_zero_volume_bucket_invalid(self):
        data = {"p1": candles([10] * 4, vol=0)}
        r = detect(data, (0, 10 * H), liquidity={"p1": LIQ})
        self.assertEqual(r["status"], "insufficient_buckets")
        self.assertEqual(r["valid_buckets"], 0)

    def test_recovery_recorded(self):
        data = {"p1": candles([10] * 4 + [1, 1, 6, 6])}
        r = detect(data, (0, 20 * H), liquidity={"p1": LIQ})
        self.assertEqual(r["recovery_t"], 6 * H)

    def test_single_spike_damped_by_rolling_median(self):
        data = {"p1": candles([10, 10, 100, 10, 10])}
        r = detect(data, (0, 10 * H), liquidity={"p1": LIQ})
        self.assertEqual(r["status"], "no_decline")

    def test_insufficient_buckets(self):
        data = {"p1": candles([10, 9])}
        r = detect(data, (0, 10 * H), liquidity={"p1": LIQ})
        self.assertEqual(r["status"], "insufficient_buckets")

    def test_no_decline(self):
        data = {"p1": candles([10] * 8)}
        r = detect(data, (0, 10 * H), liquidity={"p1": LIQ})
        self.assertEqual(r["status"], "no_decline")

    def test_fdv_from_supply(self):
        data = {"p1": candles([10] * 4 + [1, 1])}
        r = detect(data, (0, 10 * H), liquidity={"p1": LIQ},
                   supply_raw="1000000000", decimals=6)
        self.assertEqual(r["peak_cap_fdv_micro"], 10_000 * M)
        self.assertEqual(r["peak_cap_basis"], "fdv_from_current_total_supply")
        self.assertFalse(r["circulating_verified"])

    def test_no_candles(self):
        r = detect({}, (0, H))
        self.assertEqual(r["status"], "no_candles")
        self.assertFalse(r["detected"])

    def test_liquidity_floor_excludes_thin_pool_from_price(self):
        data = {"big": candles([10] * 6), "small": candles([1] * 6)}
        r = detect(data, (0, 10 * H),
                   liquidity={"big": LIQ, "small": 100 * M})
        self.assertEqual(r["peak_median"], "10")
        self.assertIn("some_pools_thin_or_unpriced", r["flags"])

    def test_weighted_median(self):
        self.assertEqual(weighted_median([(Decimal(10), Decimal(3)),
                                          (Decimal(20), Decimal(1))]), Decimal(10))
        self.assertEqual(weighted_median([(Decimal(20), Decimal(1)),
                                          (Decimal(10), Decimal(3))]), Decimal(10))
        self.assertIsNone(weighted_median([]))

    def test_rolling_median_edges_none(self):
        values = [Decimal(1), Decimal(3), Decimal(2)]
        self.assertEqual(rolling_median(values, 3), [None, Decimal(2), None])

    def test_build_buckets_marks_missing(self):
        data = {"p1": {0: ("10", "10", "10", "10", 5)}}
        buckets = build_buckets(data, H, {"p1": LIQ})
        self.assertTrue(buckets[0]["valid"])
        self.assertEqual(buckets[0]["liquidity_total"], Decimal(str(LIQ)))

    def test_config_overridable(self):
        data = {"p1": candles([10] * 4 + [3, 3])}
        cfg = dict(DEFAULT_CONFIG)
        cfg["confirm_fraction"] = Decimal("0.5")
        r = detect(data, (0, 10 * H), config=cfg, liquidity={"p1": LIQ})
        self.assertEqual(r["status"], "confirmed")
        self.assertEqual(r["bucket_s"], 3600)


if __name__ == "__main__":
    unittest.main()