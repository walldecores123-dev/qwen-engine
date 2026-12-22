import unittest

from labels import (consistent_trader, creator_roles, early_buyer,
                    early_profitable_exit, entry_before_cap, exit_classification,
                    first_percentile_labels, holder_labels, insider_links,
                    whale_labels)


def pos(**kw):
    base = {"wallet": "w", "mint": "m", "first_buy": None, "last_sell": None,
            "buy_raw": "0", "sell_raw": "0", "buy_usd_micro": 0,
            "sell_usd_micro": 0, "matched_cost_micro": 0, "fees_micro": 0,
            "realized_micro": None, "open_raw": "0", "open_cost_micro": 0,
            "marked_value_micro": None, "marked_price": None, "marked_t": None,
            "coverage": None, "issues": [], "cycles": 0, "cycle_pnls_micro": [],
            "weekly_pnls_micro": {}, "days": 0, "active_weeks": 0,
            "active_week_ids": [], "buy_count": 0, "net_additions": 0,
            "sell_times": [], "closed": False}
    base.update(kw)
    return base


class LabelTests(unittest.TestCase):
    def test_early_buyer_window(self):
        self.assertTrue(early_buyer(1000, 950)["early_buyer"])
        self.assertFalse(early_buyer(1600, 950)["early_buyer"])
        self.assertTrue(early_buyer(1550, 950)["early_buyer"])
        result = early_buyer(1000, None)
        self.assertIsNone(result["early_buyer"])
        self.assertEqual(result["note"], "first_trade_unverified")

    def test_first_percentile(self):
        buyers = [(f"w{i}", i * 10) for i in range(100)]
        labels = first_percentile_labels(buyers)
        flagged = [w for w, v in labels.items() if v["first_pct"]]
        self.assertEqual(len(flagged), 1)
        self.assertEqual(labels["w0"]["unique_buyer_rank"], 1)
        self.assertEqual(labels["w0"]["buyer_count"], 100)

    def test_entry_before_cap_unknown_without_supply(self):
        result = entry_before_cap(pos(), supply_tokens=None)
        self.assertIsNone(result["entry_before_cap"])
        self.assertEqual(result["note"], "historical_supply_unproven")

    def test_entry_before_cap_with_evidence(self):
        position = pos(entry_usd_micro=1_000_000, entry_token_raw=1_000_000,
                       entry_decimals=6)
        self.assertTrue(entry_before_cap(position, supply_tokens=500_000)["entry_before_cap"])
        self.assertFalse(entry_before_cap(position, supply_tokens=50_000_000)["entry_before_cap"])

    def test_exit_classification_full(self):
        position = pos(open_raw="0", last_sell=500, sell_times=[400, 500])
        exits = exit_classification(position, fall_t=600, peak_t=450)
        self.assertEqual(exits["exit_type"], "full_exit_before_fall")
        self.assertTrue(exits["sale_before_peak"])
        self.assertTrue(exits["full_exit"])

    def test_exit_classification_partial(self):
        position = pos(open_raw="100", last_sell=500, sell_times=[500])
        exits = exit_classification(position, fall_t=600)
        self.assertEqual(exits["exit_type"], "partial_exit_before_fall")
        self.assertTrue(exits["sold_before_fall"])

    def test_exit_classification_after_fall(self):
        position = pos(open_raw="0", last_sell=900, sell_times=[800, 900])
        exits = exit_classification(position, fall_t=600)
        self.assertEqual(exits["exit_type"], "after_fall")
        self.assertFalse(exits["sold_before_fall"])

    def test_early_profitable_exit(self):
        position = pos(first_buy=960, realized_micro=500, open_raw="0",
                       last_sell=550, sell_times=[500, 550])
        result = early_profitable_exit(position, first_trade_t=900, fall_t=600)
        self.assertTrue(result["early_profitable_exit"])
        self.assertEqual(result["exits"]["exit_type"], "full_exit_before_fall")

    def test_early_exit_needs_verified_profit(self):
        position = pos(first_buy=960, realized_micro=None, open_raw="100",
                       last_sell=550, sell_times=[500])
        result = early_profitable_exit(position, first_trade_t=900, fall_t=600)
        self.assertFalse(result["early_profitable_exit"])

    def test_early_exit_needs_early_entry(self):
        position = pos(first_buy=5000, realized_micro=500, open_raw="0",
                       last_sell=550, sell_times=[550])
        result = early_profitable_exit(position, first_trade_t=900, fall_t=600)
        self.assertFalse(result["early_profitable_exit"])

    def test_creator_roles(self):
        roles = creator_roles({"a": ["m1"], "b": ["m1", "m2", "m1"]})
        self.assertEqual(roles["a"]["role"], "creator")
        self.assertEqual(roles["b"]["role"], "repeat_creator")
        self.assertEqual(roles["b"]["count"], 2)

    def test_insider_requires_specific_links(self):
        weak = insider_links([{"kind": "early_entry"}, {"kind": "common_funding"}])
        self.assertFalse(weak["possible_insider"])
        strong = insider_links([{"kind": "creator_allocation_to_wallet", "sig": "x"}])
        self.assertTrue(strong["possible_insider"])
        self.assertIn("never", strong["assertion"])

    def test_whale_top_percent_by_band(self):
        purchases = [{"wallet": f"w{i}", "usd_micro": (i + 1) * 1000,
                      "liquidity_band": "10k-100k"} for i in range(200)]
        labels = whale_labels(purchases)
        self.assertIn("w199", labels)
        self.assertNotIn("w0", labels)
        self.assertEqual(labels["w199"][0]["band_size"], 200)
        self.assertEqual(labels["w199"][0]["capital_used_micro"], 200_000 + 199_000)

    def test_holder_labels(self):
        self.assertTrue(holder_labels(pos(open_raw="5", net_additions=2))["holder"])
        self.assertTrue(holder_labels(pos(open_raw="5", net_additions=2))["accumulator"])
        self.assertFalse(holder_labels(pos(open_raw="0", net_additions=1))["accumulator"])

    def base_positions(self, count=10, weeks=4, cycle=100):
        positions = []
        for i in range(count):
            positions.append(pos(
                mint=f"m{i}", closed=True, realized_micro=cycle * 1_000_000,
                cycles=1, cycle_pnls_micro=[cycle * 1_000_000],
                weekly_pnls_micro={i: cycle * 1_000_000},
                active_week_ids=[i % weeks], open_raw="0"))
        return positions

    def test_consistent_base_gate_pass(self):
        result = consistent_trader(self.base_positions(), coverage_days=90)
        self.assertTrue(result["base_gate"])
        self.assertEqual(result["net_micro"], 10 * 100 * 1_000_000)

    def test_consistent_base_gate_cycles(self):
        result = consistent_trader(self.base_positions(count=3), coverage_days=90)
        self.assertFalse(result["base_gate"])
        self.assertIn("fewer_than_five_completed_cycles", result["base_reasons"])

    def test_consistent_strict_gate(self):
        result = consistent_trader(self.base_positions(count=10, weeks=4),
                                   coverage_days=90)
        self.assertTrue(result["base_gate"])
        self.assertTrue(result["strict_gate"], result["strict_reasons"])

    def test_consistent_strict_needs_best_token_removed_profit(self):
        positions = [pos(mint="big", closed=True, realized_micro=1000 * 1_000_000,
                         cycles=1, cycle_pnls_micro=[1000 * 1_000_000],
                         weekly_pnls_micro={0: 1000 * 1_000_000},
                         active_week_ids=[0], open_raw="0")]
        for i in range(9):
            positions.append(pos(mint="l%d" % i, closed=True,
                                 realized_micro=-100 * 1_000_000, cycles=1,
                                 cycle_pnls_micro=[-100 * 1_000_000],
                                 weekly_pnls_micro={i % 4: -100 * 1_000_000},
                                 active_week_ids=[i % 4], open_raw="0"))
        result = consistent_trader(positions, coverage_days=90)
        self.assertTrue(result["base_gate"])
        self.assertFalse(result["strict_gate"])
        self.assertIn("not_profitable_after_removing_best_token",
                      result["strict_reasons"])

    def test_consistent_unresolved_blocks(self):
        positions = self.base_positions()
        positions.append(pos(mint="u", realized_micro=None, cycles=1,
                             cycle_pnls_micro=[None], weekly_pnls_micro={0: None},
                             active_week_ids=[0]))
        result = consistent_trader(positions, coverage_days=90,
                                   accounting_unresolved=True)
        self.assertFalse(result["base_gate"])
        self.assertIn("accounting_unresolved", result["base_reasons"])
        self.assertIsNone(result["net_micro"])

    def test_consistent_short_history_blocks(self):
        result = consistent_trader(self.base_positions(), coverage_days=30)
        self.assertFalse(result["base_gate"])
        self.assertIn("history_shorter_than_90_days", result["base_reasons"])

    def test_consistent_stats_and_separation_note(self):
        result = consistent_trader(self.base_positions(), coverage_days=90)
        stats = result["stats"]
        self.assertEqual(stats["win_denominator"], 10)
        self.assertEqual(stats["wins"], 10)
        self.assertEqual(stats["median_cycle_profit_micro"], 100 * 1_000_000)
        self.assertEqual(stats["worst_cycle_micro"], 100 * 1_000_000)
        self.assertAlmostEqual(stats["biggest_win_share"], 0.1)
        self.assertIn("separate", result["note"])

    def test_losses_outside_fallen_coins_included(self):
        positions = self.base_positions(count=10, weeks=4)
        positions.append(pos(mint="loser", closed=True, realized_micro=-50 * 1_000_000,
                             cycles=1, cycle_pnls_micro=[-50 * 1_000_000],
                             weekly_pnls_micro={0: -50 * 1_000_000},
                             active_week_ids=[0], open_raw="0"))
        result = consistent_trader(positions, coverage_days=90)
        self.assertEqual(result["net_micro"], (10 * 100 - 50) * 1_000_000)
        self.assertEqual(result["stats"]["win_denominator"], 11)
        self.assertEqual(result["stats"]["wins"], 10)


if __name__ == "__main__":
    unittest.main()