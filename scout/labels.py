"""Overlapping, independent trader labels for the fallen-token study.

Labels never replace accounting: a label is recorded only on evidence the
accounting engine already resolved, and unresolved positions keep null
values instead of being promoted. The existing 90-day worker qualification
stays separate; this module states the study's base and strict consistency
gates explicitly. Creator linkage is an onchain role, not identity. Insider
labels record specific links and never assert private ownership.
"""
import math
from statistics import median

EARLY_WINDOW_S = 600
STRICT_CLOSED_TOKENS = 10
STRICT_ACTIVE_WEEKS = 4
BASE_MIN_CYCLES = 5


def early_buyer(first_buy_t, first_trade_t, window_s=EARLY_WINDOW_S):
    if first_trade_t is None:
        return {"early_buyer": None, "note": "first_trade_unverified"}
    if first_buy_t is None:
        return {"early_buyer": False, "note": "no_buy_observed"}
    delta = first_buy_t - first_trade_t
    return {"early_buyer": 0 <= delta <= window_s, "note": None,
            "entry_offset_s": delta}


def first_percentile_labels(buyers, pct=0.01):
    """buyers: list of (wallet, first_buy_t). Returns wallet -> labels."""
    ranked = sorted((b for b in buyers if b[1] is not None), key=lambda b: (b[1], b[0]))
    n = len(ranked)
    cutoff = max(1, math.ceil(pct * n)) if n else 0
    out = {}
    for rank, (wallet, _) in enumerate(ranked):
        out[wallet] = {"unique_buyer_rank": rank + 1, "buyer_count": n,
                       "first_pct": rank < cutoff}
    return out


def entry_before_cap(position, supply_tokens=None, cap_usd=1_000_000):
    """Entry before a market-cap threshold, only when supply is proven.

    Expects an enriched position with entry_usd_micro, entry_token_raw and
    entry_decimals from the first evidenced buy. Without time-matched supply
    the answer stays unknown, never estimated.
    """
    if supply_tokens is None:
        return {"entry_before_cap": None, "note": "historical_supply_unproven"}
    usd = position.get("entry_usd_micro")
    raw = position.get("entry_token_raw")
    decimals = position.get("entry_decimals")
    if usd is None or raw is None or decimals is None:
        return {"entry_before_cap": None, "note": "entry_not_evidenced"}
    tokens = raw / (10 ** int(decimals))
    if not tokens:
        return {"entry_before_cap": None, "note": "entry_units_unknown"}
    per_token = (usd / 1_000_000) / tokens
    implied = per_token * supply_tokens
    return {"entry_before_cap": implied < cap_usd, "note": None,
            "implied_cap_usd": implied}


def exit_classification(position, fall_t=None, peak_t=None):
    sells = position.get("sell_times") or []
    out = {"exit_type": None, "sale_before_peak": False, "full_exit": False,
           "partial_exit": False, "sold_before_fall": False}
    if not sells:
        return out
    if peak_t is not None and any(t < peak_t for t in sells):
        out["sale_before_peak"] = True
    if fall_t is not None:
        before = [t for t in sells if t < fall_t]
        out["sold_before_fall"] = bool(before)
        if before and position.get("open_raw", "0") != "0":
            out["partial_exit"] = True
        if before and position.get("open_raw", "0") == "0" and position.get("last_sell", 0) < fall_t:
            out["full_exit"] = True
    if out["full_exit"]:
        out["exit_type"] = "full_exit_before_fall"
    elif out["partial_exit"]:
        out["exit_type"] = "partial_exit_before_fall"
    elif sells and fall_t is not None and all(t >= fall_t for t in sells):
        out["exit_type"] = "after_fall"
    return out


def early_profitable_exit(position, first_trade_t, fall_t=None, peak_t=None):
    buyer = early_buyer(position.get("first_buy"), first_trade_t)
    realized = position.get("realized_micro")
    exits = exit_classification(position, fall_t, peak_t)
    verified_positive = realized is not None and realized > 0
    sold_before_fall = exits["sold_before_fall"] or exits["sale_before_peak"]
    label = bool(buyer["early_buyer"]) and verified_positive and sold_before_fall
    return {"early_profitable_exit": label, "buyer": buyer, "exits": exits,
            "realized_verified_positive": verified_positive,
            "total_performance_through_end_micro": _total_performance(position)}


def _total_performance(position):
    realized = position.get("realized_micro")
    marked = position.get("marked_value_micro")
    open_cost = position.get("open_cost_micro")
    if realized is None:
        return None
    if marked is not None:
        return realized + marked - (open_cost or 0)
    return realized


def creator_roles(creator_evidence):
    """creator_evidence: {wallet: [mint, ...]} from verified launch roles."""
    roles = {}
    for wallet, mints in creator_evidence.items():
        unique = sorted(set(m for m in mints if m))
        roles[wallet] = {"role": "repeat_creator" if len(unique) >= 2 else "creator",
                         "mints": unique, "count": len(unique)}
    return roles


def insider_links(links):
    """links: list of specific evidence records. Never asserts ownership."""
    specific = [x for x in links if x.get("kind") in
                ("creator_allocation_to_wallet", "coordinated_exit_after_creator_allocation",
                 "direct_funding_from_creator", "same_signatures_creator_and_wallet")]
    return {"possible_insider": bool(specific), "links": specific,
            "assertion": "recorded links are evidence, never proof of private ownership",
            "insufficient_alone": ["common_funding", "early_entry"]}


def whale_labels(purchases, pct=0.01):
    """purchases: list of dicts {wallet, usd_micro, liquidity_band, t}.

    Top percentile of purchase size within each liquidity band; the sample
    size and capital used are recorded with the label.
    """
    bands = {}
    for p in purchases:
        bands.setdefault(p.get("liquidity_band") or "unknown", []).append(p)
    out = {}
    for band, items in bands.items():
        ranked = sorted(items, key=lambda x: x.get("usd_micro") or 0, reverse=True)
        n = len(ranked)
        cutoff = max(1, math.ceil(pct * n)) if n else 0
        capital = sum(x.get("usd_micro") or 0 for x in ranked[:cutoff])
        for i, p in enumerate(ranked):
            if i < cutoff:
                out.setdefault(p["wallet"], []).append(
                    {"band": band, "rank": i + 1, "band_size": n,
                     "capital_used_micro": capital})
    return out


def holder_labels(position):
    open_raw = int(position.get("open_raw", "0") or 0)
    buys = position.get("buy_count", 0)
    net_additions = position.get("net_additions", 0)
    return {"holder": open_raw > 0,
            "accumulator": net_additions >= 2 and open_raw > 0,
            "open_raw": str(open_raw)}


def _profitable_weeks(positions):
    known = {}
    unknown = set()
    for p in positions:
        for week, pnl in (p.get("weekly_pnls_micro") or {}).items():
            if pnl is None:
                unknown.add(week)
            else:
                known[week] = known.get(week, 0) + pnl
    return {"profitable_weeks": sum(1 for v in known.values() if v > 0),
            "weeks_with_unknown": len(unknown - set(known)),
            "weeks_total": len(set(known) | unknown)}


def consistent_trader(positions, coverage_days=0, missing_ranges=None,
                      accounting_unresolved=False):
    """positions: list of position result dicts across ALL mints (losses included).

    Base gate keeps the study's own statement; the 90-day worker's
    qualification is separate and is not merged here.
    """
    closed = [p for p in positions if p.get("closed")]
    distinct_closed = len({p["mint"] for p in closed})
    weeks = set()
    for p in positions:
        weeks.update(p.get("active_week_ids") or [])
    cycle_pnls = [m for p in positions for m in (p.get("cycle_pnls_micro") or [])
                  if m is not None]
    unresolved_cycles = sum(1 for p in positions
                            for m in (p.get("cycle_pnls_micro") or []) if m is None)
    nets = [p.get("realized_micro") for p in positions]
    net_unknown = any(n is None for n in nets) or accounting_unresolved
    net = None if net_unknown else sum(n for n in nets if n is not None)
    per_token = {}
    for p in positions:
        r = p.get("realized_micro")
        if r is not None:
            per_token[p["mint"]] = per_token.get(p["mint"], 0) + r
    best_token = max(per_token.values()) if per_token else None
    net_ex_best = None if net is None or best_token is None else net - best_token
    reasons = []
    if coverage_days < 90 or missing_ranges:
        reasons.append("history_shorter_than_90_days" if coverage_days < 90
                       else "history_missing_ranges")
    if net_unknown:
        reasons.append("accounting_unresolved")
    elif net <= 0:
        reasons.append("not_net_profitable")
    cycles = len(cycle_pnls)
    if cycles + unresolved_cycles < BASE_MIN_CYCLES:
        reasons.append("fewer_than_five_completed_cycles")
    base = not reasons
    strict_reasons = list(reasons)
    if distinct_closed < STRICT_CLOSED_TOKENS:
        strict_reasons.append("fewer_than_ten_distinct_closed_tokens")
    if len(weeks) < STRICT_ACTIVE_WEEKS:
        strict_reasons.append("fewer_than_four_active_weeks")
    if net_ex_best is None or net_ex_best <= 0:
        strict_reasons.append("not_profitable_after_removing_best_token")
    weekly = _profitable_weeks(positions)
    stats = {
        "median_cycle_profit_micro": int(median(cycle_pnls)) if cycle_pnls else None,
        "win_denominator": cycles + unresolved_cycles,
        "wins": sum(1 for m in cycle_pnls if m > 0),
        "profitable_weeks": weekly["profitable_weeks"],
        "weeks_with_unknown": weekly["weeks_with_unknown"],
        "weeks_total": weekly["weeks_total"],
        "worst_cycle_micro": min(cycle_pnls) if cycle_pnls else None,
        "open_exposure_micro": sum(p.get("open_cost_micro") or 0 for p in positions),
        "open_exposure_unknown": sum(1 for p in positions
                                     if p.get("open_raw", "0") != "0"
                                     and p.get("open_cost_micro") is None),
        "biggest_win_share": (best_token / net) if net and best_token and net > 0 else None,
        "closed_tokens": distinct_closed, "active_weeks": len(weeks),
    }
    return {"base_gate": base, "base_reasons": sorted(set(reasons)),
            "strict_gate": not strict_reasons, "strict_reasons": sorted(set(strict_reasons)),
            "net_micro": net, "net_ex_best_micro": net_ex_best, "stats": stats,
            "note": "the 90-day worker qualification is separate and not merged"}