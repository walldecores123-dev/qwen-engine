import unittest
from decimal import Decimal
from fractions import Fraction

from fifo import PositionBook, to_micros, qty, USD_MICROS

M = USD_MICROS


class FifoTests(unittest.TestCase):
    def test_mission_fixture(self):
        book = PositionBook("w", "m")
        book.add_buy("100000", 400 * M, 1000, evidence="sig-buy")
        book.add_sell("75000", 900 * M, 2000, evidence="sig-sell", fee_micro=6 * M)
        result = book.result()
        self.assertEqual(result["realized_micro"], 594 * M)
        self.assertEqual(result["open_raw"], "25000")
        self.assertEqual(result["open_cost_micro"], 100 * M)
        self.assertEqual(result["matched_cost_micro"], 300 * M)
        self.assertEqual(result["evidence_refs"], ["sig-buy", "sig-sell"])

    def test_full_cycle_exact(self):
        book = PositionBook("w", "m")
        book.add_buy("10", 100 * M, 1)
        book.add_sell("10", 150 * M, 2)
        self.assertEqual(book.result()["realized_micro"], 50 * M)
        self.assertEqual(book.result()["cycles"], 1)
        self.assertTrue(book.result()["closed"])

    def test_partial_sale_then_rest(self):
        book = PositionBook("w", "m")
        book.add_buy("10", 100 * M, 1)
        book.add_sell("4", 80 * M, 2)
        book.add_sell("6", 90 * M, 3)
        result = book.result()
        self.assertEqual(result["realized_micro"], 70 * M)
        self.assertEqual(result["open_raw"], "0")
        self.assertEqual(result["cycles"], 1)

    def test_fractional_basis_rounding_disclosed(self):
        book = PositionBook("w", "m")
        book.add_buy("3", 1 * M, 1)
        book.add_sell("1", 10 * M, 2)
        result = book.result()
        self.assertEqual(result["matched_cost_micro"], 333333)
        self.assertEqual(result["realized_micro"], 10 * M - 333333)
        book2 = PositionBook("w", "m")
        book2.add_buy("3", 1 * M, 1)
        book2.add_sell("2", 10 * M, 2)
        self.assertEqual(book2.result()["open_cost_micro"], 333333)

    def test_sell_only_wallet_is_null_not_loss(self):
        book = PositionBook("w", "m")
        book.add_sell("100", 500 * M, 1, evidence="sig")
        result = book.result()
        self.assertIsNone(result["realized_micro"])
        self.assertIn("acquisition_cost_missing", result["issues"])
        self.assertEqual(result["unmatched_sell_raw"], "100")

    def test_transfer_in_unknown_basis_never_zero_cost_profit(self):
        book = PositionBook("w", "m")
        book.add_transfer_in("100", 1, evidence="tx", provenance=None)
        book.add_sell("100", 500 * M, 2)
        result = book.result()
        self.assertIsNone(result["realized_micro"])
        self.assertIn("unknown_cost_sale", result["issues"])
        self.assertIn("transfer_in_provenance_missing", result["issues"])
        self.assertEqual(result["unknown_cost_proceeds_micro"], 500 * M)

    def test_self_transfer_carries_known_basis(self):
        book = PositionBook("w", "m")
        book.add_buy("10", 100 * M, 1, evidence="buy")
        book.add_transfer_out("10", 2, evidence="out")
        book.add_transfer_in("10", 3, evidence="in", provenance="self_transfer",
                             cost_micro=100 * M)
        book.add_sell("10", 150 * M, 4)
        self.assertEqual(book.result()["realized_micro"], 50 * M)

    def test_gift_is_not_profit(self):
        book = PositionBook("w", "m")
        book.add_transfer_in("50", 1, provenance="gift")
        book.add_sell("50", 1000 * M, 2)
        result = book.result()
        self.assertIsNone(result["realized_micro"])
        self.assertIn("transfer_in_cost_unknown:gift", result["issues"])

    def test_mint_allocation_separate(self):
        book = PositionBook("w", "m")
        book.add_mint_allocation("1000000", 1, evidence="create")
        book.add_sell("1000000", 5000 * M, 2)
        result = book.result()
        self.assertIsNone(result["realized_micro"])
        self.assertEqual(result["creator_alloc_raw"], "1000000")
        self.assertIn("mint_allocation_separate_from_trading", result["issues"])

    def test_same_signature_two_distinct_swaps_kept(self):
        book = PositionBook("w", "m")
        book.add_buy("10", 100 * M, 1, evidence="sig:a")
        book.add_buy("20", 200 * M, 1, evidence="sig:b", leg_count=1)
        book.add_sell("10", 150 * M, 2, evidence="sig:c")
        result = book.result()
        self.assertEqual(result["buy_raw"], "30")
        self.assertEqual(result["realized_micro"], 50 * M)

    def test_oversell_blocks_realized(self):
        book = PositionBook("w", "m")
        book.add_buy("10", 100 * M, 1)
        book.add_sell("15", 200 * M, 2)
        result = book.result()
        self.assertIsNone(result["realized_micro"])
        self.assertEqual(result["unmatched_sell_raw"], "5")

    def test_fees_not_double_charged(self):
        book = PositionBook("w", "m")
        book.add_buy("10", 100 * M, 1, fee_micro=5 * M)
        book.add_fee(5 * M, 1, kind="priority", included_in_transaction_fee=True)
        book.add_fee(2 * M, 1, kind="tip")
        book.add_sell("10", 120 * M, 2, fee_micro=3 * M)
        result = book.result()
        self.assertEqual(result["fees_micro"], 10 * M)
        self.assertEqual(result["realized_micro"], 10 * M)

    def test_failed_transaction_cost_only(self):
        book = PositionBook("w", "m")
        book.add_buy("10", 100 * M, 1)
        book.add_failed_cost(1 * M, 2, evidence="failed-sig")
        book.add_sell("10", 110 * M, 3)
        result = book.result()
        self.assertEqual(result["failed_cost_micro"], 1 * M)
        self.assertEqual(result["realized_micro"], 9 * M)

    def test_rent_refund_offsets_costs(self):
        book = PositionBook("w", "m")
        book.add_buy("10", 100 * M, 1)
        book.add_rent_refund(2 * M, 2, evidence="close")
        book.add_sell("10", 100 * M, 3)
        self.assertEqual(book.result()["realized_micro"], 2 * M)

    def test_open_position_unvalued_without_price(self):
        book = PositionBook("w", "m")
        book.add_buy("10", 100 * M, 1)
        result = book.result()
        self.assertIsNone(result["marked_value_micro"])
        self.assertIn("open_position_unvalued", result["issues"])

    def test_marked_value_needs_price_and_source(self):
        book = PositionBook("w", "m")
        book.add_buy("1000000", 100 * M, 1)
        result = book.result(decimals=6, mark_price="0.0001", mark_t=5,
                             mark_source="gt_ohlcv")
        self.assertEqual(result["marked_value_micro"], 100)
        book2 = PositionBook("w", "m")
        book2.add_buy("1000000", 100 * M, 1)
        self.assertIsNone(book2.result(decimals=6, mark_price="0.0001")["marked_value_micro"])

    def test_missing_usd_blocks(self):
        book = PositionBook("w", "m")
        book.add_buy("10", None, 1)
        book.add_sell("10", 150 * M, 2)
        self.assertIsNone(book.result()["realized_micro"])

    def test_cycle_pnl_none_when_unresolved_inside(self):
        book = PositionBook("w", "m")
        book.add_buy("10", 100 * M, 1)
        book.add_transfer_in("5", 2, provenance=None)
        book.add_sell("15", 200 * M, 3)
        result = book.result()
        self.assertEqual(result["cycles"], 1)
        self.assertIsNone(result["cycle_pnls_micro"][0])

    def test_quantity_validation(self):
        with self.assertRaises(ValueError):
            qty("1.5")
        with self.assertRaises(ValueError):
            qty("-3")
        with self.assertRaises(ValueError):
            qty("abc")
        self.assertEqual(qty("007"), 7)

    def test_to_micros_rounding(self):
        self.assertEqual(to_micros(Fraction(1, 3)), 333333)
        self.assertEqual(to_micros(Fraction(2, 3)), 666667)
        self.assertEqual(to_micros(Fraction(-2, 3)), -666667)
        self.assertEqual(to_micros(None), None)

    def test_two_cycle_wins_and_losses(self):
        book = PositionBook("w", "m")
        book.add_buy("10", 100 * M, 1)
        book.add_sell("10", 150 * M, 2)
        book.add_buy("10", 100 * M, 3)
        book.add_sell("10", 80 * M, 4)
        result = book.result()
        self.assertEqual(result["cycles"], 2)
        self.assertEqual(result["cycle_pnls_micro"], [50 * M, -20 * M])
        self.assertEqual(result["realized_micro"], 30 * M)


if __name__ == "__main__":
    unittest.main()