"""Versioned fallen-token detection rules.

Prices are combined per bucket across comparable pools with a
liquidity-weighted median of USD closes; a bucket is valid only with
positive trading volume. The peak is the highest rolling median of
`rolling_window` consecutive valid buckets. A fall is confirmed when two
consecutive later valid buckets close at or below `confirm_fraction` of
that peak and the confirmation lands inside the study window. Missing
prices stay unknown; thin and liquidity-less markets go to separate review
groups instead of being confirmed or discarded.

Bucket width follows the finest candle source available (GeckoTerminal
free tier supplies hourly); the rule is configurable and versioned so a
finer archive source can rerun the same logic at 300 seconds.
"""
from decimal import Decimal

from fifo import USD_MICROS

RULES_VERSION = "falls-v1"

DEFAULT_CONFIG = {
    "bucket_s": 3600,
    "rolling_window": 3,
    "confirm_fraction": Decimal("0.2"),
    "recovery_fraction": Decimal("0.5"),
    "liquidity_floor_usd_micro": 10_000 * USD_MICROS,
    "removed_liquidity_usd_micro": 100 * USD_MICROS,
    "gap_factor": 4,
}


def weighted_median(prices):
    """prices: list of (Decimal price, Decimal weight). Weight > 0 required."""
    items = sorted(((p, w) for p, w in prices if w > 0), key=lambda x: x[0])
    if not items:
        return None
    total = sum((w for _, w in items), Decimal(0))
    if total <= 0:
        return None
    running = Decimal(0)
    half = total / 2
    for price, weight in items:
        running += weight
        if running >= half:
            return price
    return items[-1][0]


def rolling_median(values, window):
    out = [None] * len(values)
    for i in range(len(values)):
        lo = max(0, i - window // 2)
        hi = min(len(values), i + window // 2 + 1)
        if hi - lo < window:
            continue
        chunk = sorted(values[lo:hi])
        mid = len(chunk) // 2
        out[i] = chunk[mid] if len(chunk) % 2 else (chunk[mid - 1] + chunk[mid]) / 2
    return out


def build_buckets(candles_by_pool, bucket_s, weights):
    """candles_by_pool: {pool: {t: (open, high, low, close, volume_usd)}}.

    Returns {bucket_t: {'price': Decimal|None, 'valid': bool, 'volume': Decimal,
    'pools': {...}, 'liquidity_total': Decimal|None}}.
    """
    times = sorted({t for pool in candles_by_pool for t in candles_by_pool[pool]})
    buckets = {}
    for t in times:
        entries = []
        liquidity_total = Decimal(0)
        liquidity_known = False
        volume = Decimal(0)
        for pool, candles in candles_by_pool.items():
            candle = candles.get(t)
            if candle is None:
                continue
            o, h, l, c, v = candle
            close = Decimal(str(c)) if c is not None else None
            vol = Decimal(str(v)) if v is not None else Decimal(0)
            volume += vol
            weight = weights.get(pool)
            if weight is not None:
                liquidity_total += Decimal(str(weight))
                liquidity_known = True
            if close is not None and close > 0 and vol > 0:
                entries.append((close, Decimal(str(weight)) if weight is not None
                                else Decimal("0.000001")))
        price = weighted_median(entries) if entries else None
        buckets[t] = {
            "price": price,
            "valid": price is not None and volume > 0,
            "volume": volume,
            "pools": {p: candles_by_pool[p][t] for p in candles_by_pool if t in candles_by_pool[p]},
            "liquidity_total": liquidity_total if liquidity_known else None,
        }
    return buckets


def detect(candles_by_pool, window, config=None, liquidity=None,
           supply_raw=None, decimals=None):
    """Return the fall assessment for one mint. Unknown stays None."""
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(config or {})
    liquidity = liquidity or {}
    window = (int(window[0]), int(window[1]))
    result = {
        "rules_version": RULES_VERSION, "bucket_s": cfg["bucket_s"],
        "window": list(window), "detected": False, "status": "unknown",
        "review_group": None, "flags": [], "pools": sorted(candles_by_pool),
        "peak_t": None, "peak_price": None, "peak_median": None,
        "first_crossing_t": None, "fall_t": None, "trough_t": None,
        "trough_price": None, "drop_bps": None, "recovery_t": None,
        "coverage_start": None, "coverage_end": None, "valid_buckets": 0,
        "peak_cap_fdv_micro": None, "peak_cap_basis": None,
        "circulating_verified": False, "fdv_usd_micro": None,
    }
    if not candles_by_pool:
        result["status"] = "no_candles"
        return result
    floor = cfg["liquidity_floor_usd_micro"]
    liquid = {p: candles_by_pool[p] for p in candles_by_pool
              if liquidity.get(p) is not None
              and Decimal(str(liquidity[p])) >= floor}
    review_pools = sorted(p for p in candles_by_pool if p not in liquid)
    candles_for_price = liquid if liquid else candles_by_pool
    weights = {p: liquidity.get(p) for p in candles_for_price}
    buckets = build_buckets(candles_for_price, cfg["bucket_s"], weights)
    series = [(t, b) for t, b in sorted(buckets.items()) if b["valid"] and b["price"] is not None]
    result["coverage_start"] = series[0][0] if series else None
    result["coverage_end"] = series[-1][0] if series else None
    result["valid_buckets"] = len(series)
    removed = cfg["removed_liquidity_usd_micro"]
    if any(liquidity.get(p) is not None and Decimal(str(liquidity[p])) <= removed
           for p in candles_by_pool):
        result["flags"].append("removed_liquidity")
    if len(candles_by_pool) > 1:
        result["flags"].append("multi_venue_migration")
    if review_pools and liquid:
        result["flags"].append("some_pools_thin_or_unpriced")
    if len(series) < cfg["rolling_window"]:
        result["status"] = "insufficient_buckets"
        return result
    times = [t for t, _ in series]
    prices = [b["price"] for _, b in series]
    max_gap = cfg["gap_factor"] * cfg["bucket_s"]
    gaps = [(a, b) for a, b in zip(times, times[1:]) if b - a > max_gap]
    if gaps:
        result["flags"].append("missing_observations")
        result["gap_count"] = len(gaps)
    medians = rolling_median(prices, cfg["rolling_window"])
    peak_index = max((i for i, m in enumerate(medians) if m is not None),
                     key=lambda i: medians[i], default=None)
    if peak_index is None:
        result["status"] = "insufficient_buckets"
        return result
    peak_median = medians[peak_index]
    peak_t = times[peak_index]
    result["peak_t"] = peak_t
    result["peak_price"] = str(prices[peak_index])
    result["peak_median"] = str(peak_median)
    if peak_t < window[0]:
        result["flags"].append("peak_before_window_left_censored")
    neighborhood = sum(1 for t in times if peak_t - 2 * cfg["bucket_s"] <= t
                       <= peak_t + 2 * cfg["bucket_s"])
    if neighborhood < cfg["rolling_window"]:
        result["flags"].append("isolated_spike")
    threshold = peak_median * cfg["confirm_fraction"]
    crossing_index = None
    for i in range(peak_index + 1, len(series)):
        if prices[i] <= threshold:
            crossing_index = i
            break
    if crossing_index is None:
        result["status"] = "no_decline"
        return result
    result["first_crossing_t"] = times[crossing_index]
    confirmed_index = None
    for i in range(crossing_index, len(series) - 1):
        if prices[i] <= threshold and prices[i + 1] <= threshold:
            confirmed_index = i + 1
            break
    if confirmed_index is None:
        result["status"] = "decline_unconfirmed"
        return result
    fall_t = times[confirmed_index]
    result["fall_t"] = fall_t
    trough_index = min(range(peak_index + 1, len(series)), key=lambda i: prices[i])
    trough_price = prices[trough_index]
    result["trough_t"] = times[trough_index]
    result["trough_price"] = str(trough_price)
    result["drop_bps"] = int((Decimal(1) - trough_price / peak_median) * 10000)
    for i in range(confirmed_index + 1, len(series)):
        if prices[i] >= peak_median * cfg["recovery_fraction"]:
            result["recovery_t"] = times[i]
            break
    if not (window[0] <= fall_t < window[1]):
        result["flags"].append("confirmation_outside_window")
        result["status"] = "confirmation_outside_window"
        return result
    if review_pools and not liquid:
        result["review_group"] = ("missing_liquidity"
                                  if all(liquidity.get(p) is None for p in review_pools)
                                  else "thin_market")
        result["status"] = "review_only"
        result["detected"] = True
        return result
    if supply_raw is not None and decimals is not None and peak_median > 0:
        supply = Decimal(str(supply_raw)) / (Decimal(10) ** int(decimals))
        result["peak_cap_fdv_micro"] = int(peak_median * supply * USD_MICROS)
        result["peak_cap_basis"] = "fdv_from_current_total_supply"
        result["fdv_usd_micro"] = result["peak_cap_fdv_micro"]
    result["detected"] = True
    result["status"] = "confirmed"
    return result