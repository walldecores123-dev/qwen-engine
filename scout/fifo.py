"""Exact FIFO position accounting for the fallen-token study.

Every figure keeps its transaction references. Raw quantities are exact base
unit integers held as decimal strings; USD is exact rational internally and
rounded to integer micros (ROUND_HALF_UP) only at output. Sale proceeds are
matched against acquisition units first-in-first-out at an exact per-unit
cost. Units without proven acquisition cost never become zero-cost profit:
any unmatched or unknown-cost sale leaves realized profit null and the
components stay visible separately. Network, priority and tip fees are
attributed once; a priority fee already inside the transaction fee is not
charged again. Failed transactions contribute cost only. Transfers, gifts and
mint allocations require provenance and stay separate from trading.
"""
from collections import deque
from decimal import Decimal, ROUND_HALF_UP, localcontext
from fractions import Fraction

USD_MICROS = 1_000_000
_PRECISION = 60

BLOCKING_ISSUES = frozenset({
    "acquisition_cost_missing", "unknown_cost_sale", "acquisition_usd_missing",
    "sale_usd_missing", "fee_usd_conversion_missing", "failed_fee_usd_conversion_missing",
})


def to_micros(amount):
    """Exact Fraction/Decimal USD to rounded integer micros (ROUND_HALF_UP)."""
    if amount is None:
        return None
    with localcontext() as ctx:
        ctx.prec = _PRECISION
        if isinstance(amount, Fraction):
            value = Decimal(amount.numerator) / Decimal(amount.denominator)
        elif isinstance(amount, Decimal):
            value = amount
        elif isinstance(amount, int):
            value = Decimal(amount)
        else:
            value = Decimal(str(amount))
        scaled = value * Decimal(USD_MICROS)
        return int(scaled.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def usd_fraction(micros):
    return Fraction(int(micros), USD_MICROS) if micros is not None else None


def qty(value):
    text = str(value).strip()
    if not text or any(ch not in "0123456789" for ch in text.lstrip("-")):
        raise ValueError("raw quantity must be an exact integer string")
    number = int(text)
    if number < 0:
        raise ValueError("raw quantity must not be negative")
    return number


class PositionBook:
    """One wallet x mint position. Units enter a single FIFO pool."""

    def __init__(self, wallet, mint):
        self.wallet = wallet
        self.mint = mint
        self.units = deque()
        self.issues = set()
        self.first_buy = None
        self.last_sell = None
        self.buy_raw = 0
        self.sell_raw = 0
        self.buy_usd_micro = 0
        self.sell_usd_micro = 0
        self.sold_known_cost = Fraction(0)
        self.unknown_cost_sold_raw = 0
        self.unknown_cost_proceeds_micro = 0
        self.unmatched_sell_raw = 0
        self.fees_micro = 0
        self.failed_cost_micro = 0
        self.rent_refunds_micro = 0
        self.creator_alloc_raw = 0
        self.transferred_in_raw = 0
        self.transferred_out_raw = 0
        self.transferred_out_unknown_raw = 0
        self.cycle_active = False
        self.cycle_buy_cost = Fraction(0)
        self.cycle_sell_known = Fraction(0)
        self.cycle_fees_micro = 0
        self.cycle_unresolved = False
        self.cycles = []
        self.days = set()
        self.weeks = set()
        self.evidence_refs = []
        self.buy_count = 0
        self.addition_events = 0
        self.sell_times = []

    def _ref(self, evidence):
        if evidence:
            self.evidence_refs.append(str(evidence))

    def _touch(self, t):
        if t:
            self.days.add(int(t) // 86400)
            self.weeks.add(int(t) // (7 * 86400))

    def _open_cycle(self):
        if not self.cycle_active:
            self.cycle_active = True
            self.cycle_buy_cost = Fraction(0)
            self.cycle_sell_known = Fraction(0)
            self.cycle_fees_micro = 0
            self.cycle_unresolved = False

    def _maybe_close_cycle(self, t):
        if self.cycle_active and self.open_raw() == 0:
            if self.cycle_unresolved:
                pnl = None
            else:
                pnl = to_micros(self.cycle_sell_known - self.cycle_buy_cost
                                - usd_fraction(self.cycle_fees_micro))
            self.cycles.append({"pnl_micro": pnl, "t": t,
                                "unresolved": self.cycle_unresolved})
            self.cycle_active = False

    def _append_unit(self, amount, usd_micro, provenance, t, evidence):
        unit_cost = usd_fraction(usd_micro) / amount if usd_micro is not None else None
        self.units.append({"qty": amount, "unit_cost": unit_cost,
                           "provenance": provenance, "t": t, "evidence": evidence})

    def _consume(self, amount, usd_micro, t, evidence, movement):
        """FIFO consume at exact per-unit cost. Returns matched cost and splits."""
        remaining = amount
        matched_cost = Fraction(0)
        unknown_qty = 0
        while remaining > 0 and self.units:
            unit = self.units[0]
            take = min(unit["qty"], remaining)
            unit["qty"] -= take
            if unit["qty"] == 0:
                self.units.popleft()
            remaining -= take
            if unit["unit_cost"] is None:
                unknown_qty += take
            else:
                matched_cost += unit["unit_cost"] * take
        if movement == "transfer_out":
            if unknown_qty:
                self.issues.add("unknown_cost_transfer")
                self.transferred_out_unknown_raw += unknown_qty
            return matched_cost, unknown_qty, 0
        if remaining > 0:
            self.unmatched_sell_raw += remaining
            self.issues.add("acquisition_cost_missing")
        if usd_micro is not None:
            total = usd_fraction(usd_micro)
            if unknown_qty or remaining:
                unknown_part = total * Fraction(unknown_qty + remaining, amount)
                self.unknown_cost_proceeds_micro += to_micros(unknown_part)
            if amount - unknown_qty - remaining > 0:
                self.sold_known_cost += matched_cost
        return matched_cost, unknown_qty, remaining

    def add_buy(self, qty_raw, usd_micro, t, evidence=None, fee_micro=0,
                provenance="trade", leg_count=1):
        amount = qty(qty_raw)
        if amount <= 0:
            raise ValueError("buy quantity must be positive")
        if usd_micro is None:
            self.issues.add("acquisition_usd_missing")
        self._open_cycle()
        self._append_unit(amount, usd_micro, provenance, t, evidence)
        if provenance != "trade":
            self.issues.add("acquisition_provenance_" + provenance)
        if usd_micro is not None:
            self.cycle_buy_cost += usd_fraction(usd_micro)
        self.buy_raw += amount
        self.buy_usd_micro += usd_micro or 0
        self.buy_count += 1
        self.addition_events += 1
        if fee_micro is not None:
            self.fees_micro += fee_micro
            self.cycle_fees_micro += fee_micro
        else:
            self.issues.add("fee_usd_conversion_missing")
        if self.first_buy is None:
            self.first_buy = t
        self._ref(evidence)
        self._touch(t)
        return amount

    def add_transfer_in(self, qty_raw, t, evidence=None, provenance=None,
                        cost_micro=None):
        amount = qty(qty_raw)
        if amount <= 0:
            raise ValueError("transfer quantity must be positive")
        self._open_cycle()
        self.transferred_in_raw += amount
        self.addition_events += 1
        if not provenance:
            self.issues.add("transfer_in_provenance_missing")
            self._append_unit(amount, None, None, t, evidence)
        elif cost_micro is not None and provenance in ("self_transfer", "known_purchase"):
            self.cycle_buy_cost += usd_fraction(cost_micro)
            self._append_unit(amount, cost_micro, provenance, t, evidence)
        else:
            self.issues.add("transfer_in_cost_unknown:" + str(provenance))
            self._append_unit(amount, None, provenance, t, evidence)
        self._ref(evidence)
        self._touch(t)
        return amount

    def add_transfer_out(self, qty_raw, t, evidence=None):
        amount = qty(qty_raw)
        self._consume(amount, None, t, evidence, "transfer_out")
        self.transferred_out_raw += amount
        if self.cycle_active:
            self.cycle_unresolved = True
            self.issues.add("cycle_interrupted_by_transfer")
        self._ref(evidence)
        self._touch(t)
        self._maybe_close_cycle(t)
        return amount

    def add_mint_allocation(self, qty_raw, t, evidence=None):
        amount = qty(qty_raw)
        self._open_cycle()
        self.creator_alloc_raw += amount
        self.addition_events += 1
        self.issues.add("mint_allocation_separate_from_trading")
        self._append_unit(amount, None, "mint_allocation", t, evidence)
        self._ref(evidence)
        self._touch(t)
        return amount

    def add_sell(self, qty_raw, usd_micro, t, evidence=None, fee_micro=0,
                 leg_count=1):
        amount = qty(qty_raw)
        if amount <= 0:
            raise ValueError("sell quantity must be positive")
        if usd_micro is None:
            self.issues.add("sale_usd_missing")
        self.sell_raw += amount
        self.sell_usd_micro += usd_micro or 0
        if fee_micro is not None:
            self.fees_micro += fee_micro
            if self.cycle_active:
                self.cycle_fees_micro += fee_micro
        else:
            self.issues.add("fee_usd_conversion_missing")
        matched, unknown_qty, unmatched = self._consume(amount, usd_micro, t,
                                                        evidence, "sell")
        if unknown_qty:
            self.issues.add("unknown_cost_sale")
            self.unknown_cost_sold_raw += unknown_qty
            self.cycle_unresolved = True
        if unmatched:
            self.cycle_unresolved = True
        if usd_micro is not None and self.cycle_active:
            total = usd_fraction(usd_micro)
            known_part = total * Fraction(amount - unknown_qty - unmatched, amount)
            self.cycle_sell_known += known_part
        if self.last_sell is None or (t is not None and t > self.last_sell):
            self.last_sell = t
        if t is not None:
            self.sell_times.append(t)
        self._maybe_close_cycle(t)
        self._ref(evidence)
        self._touch(t)
        return amount

    def add_failed_cost(self, fee_micro, t, evidence=None):
        if fee_micro is None:
            self.issues.add("failed_fee_usd_conversion_missing")
        else:
            self.failed_cost_micro += fee_micro
        self._ref(evidence)
        self._touch(t)

    def add_fee(self, fee_micro, t, evidence=None, kind="network",
                included_in_transaction_fee=False):
        if included_in_transaction_fee:
            return
        if fee_micro is None:
            self.issues.add("fee_usd_conversion_missing")
        else:
            self.fees_micro += fee_micro
            if self.cycle_active:
                self.cycle_fees_micro += fee_micro
        self._ref(evidence)
        self._touch(t)

    def add_rent_refund(self, micros, t, evidence=None):
        self.rent_refunds_micro += micros or 0
        self._ref(evidence)
        self._touch(t)

    def open_raw(self):
        return sum(unit["qty"] for unit in self.units)

    def open_cost_micro(self):
        total = Fraction(0)
        for unit in self.units:
            if unit["unit_cost"] is None:
                return None
            total += unit["unit_cost"] * unit["qty"]
        return to_micros(total)

    def realized_micro(self):
        if self.issues & BLOCKING_ISSUES:
            return None
        if self.sell_raw == 0:
            return None
        net = (usd_fraction(self.sell_usd_micro) - self.sold_known_cost
               - usd_fraction(self.fees_micro + self.failed_cost_micro)
               + usd_fraction(self.rent_refunds_micro))
        return to_micros(net)

    def result(self, decimals=None, mark_price=None, mark_t=None,
               mark_source=None, coverage=None):
        realized = self.realized_micro()
        open_raw = self.open_raw()
        open_cost = self.open_cost_micro()
        marked = marked_price = marked_t = None
        if open_raw > 0:
            if mark_price is not None and mark_source and decimals is not None:
                with localcontext() as ctx:
                    ctx.prec = _PRECISION
                    value = (Decimal(open_raw) / Decimal(10 ** int(decimals))
                             * Decimal(str(mark_price)))
                marked = to_micros(value)
                marked_price = str(mark_price)
                marked_t = mark_t
            else:
                self.issues.add("open_position_unvalued")
        weekly_raw = {}
        for cycle in self.cycles:
            if not cycle["t"]:
                continue
            week = cycle["t"] // (7 * 86400)
            entry = weekly_raw.setdefault(week, {"known": 0, "unknown": False})
            if cycle["pnl_micro"] is None:
                entry["unknown"] = True
            else:
                entry["known"] += cycle["pnl_micro"]
        weekly = {w: (None if v["unknown"] else v["known"])
                  for w, v in weekly_raw.items()}
        return {
            "wallet": self.wallet, "mint": self.mint,
            "first_buy": self.first_buy, "last_sell": self.last_sell,
            "buy_raw": str(self.buy_raw), "sell_raw": str(self.sell_raw),
            "buy_usd_micro": self.buy_usd_micro, "sell_usd_micro": self.sell_usd_micro,
            "matched_cost_micro": to_micros(self.sold_known_cost),
            "fees_micro": self.fees_micro, "realized_micro": realized,
            "open_raw": str(open_raw), "open_cost_micro": open_cost,
            "marked_value_micro": marked, "marked_price": marked_price,
            "marked_t": marked_t, "coverage": coverage,
            "issues": sorted(self.issues),
            "cycles": len(self.cycles),
            "cycle_pnls_micro": [c["pnl_micro"] for c in self.cycles],
            "weekly_pnls_micro": weekly,
            "days": len(self.days), "active_weeks": len(self.weeks),
            "active_week_ids": sorted(self.weeks),
            "buy_count": self.buy_count, "net_additions": self.addition_events,
            "sell_times": sorted(self.sell_times),
            "closed": open_raw == 0 and self.sell_raw > 0,
            "unknown_cost_proceeds_micro": self.unknown_cost_proceeds_micro,
            "unknown_cost_sold_raw": str(self.unknown_cost_sold_raw),
            "unmatched_sell_raw": str(self.unmatched_sell_raw),
            "failed_cost_micro": self.failed_cost_micro,
            "rent_refunds_micro": self.rent_refunds_micro,
            "creator_alloc_raw": str(self.creator_alloc_raw),
            "transferred_in_raw": str(self.transferred_in_raw),
            "transferred_out_raw": str(self.transferred_out_raw),
            "evidence_refs": self.evidence_refs,
        }