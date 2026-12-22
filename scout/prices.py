"""Price evidence: pool mapping, GeckoTerminal candles and reference rates.

GeckoTerminal's free tier supplies hourly and daily candles only; hourly is
the finest available and becomes the study bucket width. Candles exist only
where trading happened, so missing intervals stay unknown. Pool liquidity
weights come from current reserves and are disclosed as a proxy. Reference
SOL/USD and USDC/USD rates are taken from deep observed pools; a quote
conversion without an observed rate stays null instead of assuming a peg.
"""
import time
from decimal import Decimal, InvalidOperation

from fifo import USD_MICROS

GT = "https://api.geckoterminal.com/api/v2"
DS = "https://api.dexscreener.com"
BUCKET_S = 3600


def _usd_micro(value):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not d.is_finite() or d < 0:
        return None
    return int((d * USD_MICROS).to_integral_value())


def map_pools(store, client, mint):
    """Resolve venue pools for one mint from DEX Screener and GT search."""
    pools = []
    try:
        pairs = client.get_json("dex_pairs", DS + "/token-pairs/v1/solana/" + mint)
        for pair in pairs if isinstance(pairs, list) else []:
            base = (pair.get("baseToken") or {}).get("address")
            quote = (pair.get("quoteToken") or {}).get("address")
            role = "base" if base == mint else ("quote" if quote == mint else None)
            if not role:
                continue
            address = pair.get("pairAddress")
            if not address:
                continue
            pools.append({"pool": address, "mint": mint,
                          "dex": pair.get("dexId"), "program": None,
                          "created_at": pair.get("pairCreatedAt"),
                          "liquidity_usd_micro": _usd_micro(
                              (pair.get("liquidity") or {}).get("usd")),
                          "source": "dex_pairs"})
    except Exception as err:
        store.event("price", "ds pairs " + mint[:8] + ": " + str(err)[:120])
    try:
        data = client.get_json("gt", GT + "/search/pools?network=solana&query=" + mint)
        for item in data.get("data", []):
            attributes = item.get("attributes", {})
            address = attributes.get("address")
            if not address:
                continue
            pools.append({"pool": address, "mint": mint,
                          "dex": attributes.get("dex_id") or attributes.get("name"),
                          "program": None,
                          "created_at": attributes.get("pool_created_at"),
                          "liquidity_usd_micro": _usd_micro(
                              attributes.get("reserve_in_usd")),
                          "source": "gt_search"})
    except Exception as err:
        store.event("price", "gt search " + mint[:8] + ": " + str(err)[:120])
    now = int(time.time())
    seen = set()
    for pool in pools:
        if pool["pool"] in seen:
            continue
        seen.add(pool["pool"])
        existing = store.one("SELECT source,liquidity_usd_micro FROM pools "
                             "WHERE pool=?", (pool["pool"],))
        if existing is None:
            store.execute(
                "INSERT INTO pools(pool,pool_id,mint,dex,program,created_at,"
                "liquidity_usd_micro,volume_usd_micro,status,source,updated) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (pool["pool"], store.identity("pool", pool["pool"]), pool["mint"],
                 pool["dex"], pool["program"], pool["created_at"],
                 pool["liquidity_usd_micro"], None, "mapped", pool["source"], now))
            continue
        sources = (existing["source"] or "").split("+")
        if pool["source"] not in sources:
            store.execute("UPDATE pools SET source=source||'+'||?,updated=? "
                          "WHERE pool=?", (pool["source"], now, pool["pool"]))
        if existing["liquidity_usd_micro"] is None and pool["liquidity_usd_micro"] is not None:
            store.execute("UPDATE pools SET liquidity_usd_micro=?,updated=? "
                          "WHERE pool=?", (pool["liquidity_usd_micro"], now,
                                           pool["pool"]))
    store.identity("mint", mint)
    return sorted(seen)


def fetch_candles(store, client, pool, start, end, max_pages=12):
    """Page hourly candles backwards until exhausted or budget ends."""
    rows = store.rows("SELECT COUNT(*) n, MIN(t) first_t, MAX(t) last_t "
                      "FROM candles WHERE pool=?", (pool,))
    before = None
    stored = 0
    pages = 0
    exhausted = False
    while pages < max_pages:
        url = (GT + "/networks/solana/pools/" + pool + "/ohlcv/hour"
               "?currency=usd&limit=1000")
        if before:
            # GeckoTerminal pages backwards with before_timestamp; the oldest
            # candle's time minus one avoids repeating it. A plain "before="
            # is ignored and returns the same newest page every time.
            url += "&before_timestamp=" + str(before - 1)
        try:
            data = client.get_json("gt", url)
        except Exception as err:
            store.event("price", "ohlcv " + pool[:8] + ": " + str(err)[:120])
            break
        candles = (data.get("data") or {}).get("attributes", {}).get("ohlcv_list") or []
        pages += 1
        new = 0
        oldest = None
        for candle in candles:
            if not isinstance(candle, list) or len(candle) < 6:
                continue
            t = int(candle[0])
            if oldest is None or t < oldest:
                oldest = t
            if t > end or t < start - 40 * 86400:
                continue
            volume_usd = candle[5]
            store.execute(
                "INSERT OR REPLACE INTO candles(pool,t,bucket_s,o,h,l,c,volume,"
                "volume_usd_micro,source) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (pool, t, BUCKET_S, str(candle[1]), str(candle[2]), str(candle[3]),
                 str(candle[4]), str(volume_usd), _usd_micro(volume_usd),
                 "gt_ohlcv_hour"))
            new += 1
        stored += new
        if oldest is not None and (before is None or oldest < before):
            before = oldest
        elif candles:
            break  # no older candle returned: stop instead of repeating a page
        if len(candles) < 1000:
            exhausted = True
            break
    span = store.rows("SELECT MIN(t) first_t, MAX(t) last_t, COUNT(*) n "
                      "FROM candles WHERE pool=?", (pool,))
    note = "candles=%d span=%s..%s pages=%d" % (
        span[0]["n"], span[0]["first_t"], span[0]["last_t"], pages)
    store.coverage_set("gt_ohlcv", pool, int(start), int(end),
                       "complete" if exhausted else "partial",
                       rows=span[0]["n"], note=note)
    return {"stored": stored, "pages": pages, "exhausted": exhausted,
            "first_t": span[0]["first_t"], "last_t": span[0]["last_t"]}


def pool_liquidity(store, client, pool):
    try:
        data = client.get_json("gt", GT + "/networks/solana/pools/" + pool)
    except Exception as err:
        store.event("price", "pool detail " + pool[:8] + ": " + str(err)[:120])
        return None
    attributes = (data.get("data") or {}).get("attributes") or {}
    liquidity = _usd_micro(attributes.get("reserve_in_usd"))
    volume = _usd_micro((attributes.get("volume_usd") or {}).get("h24"))
    store.execute(
        "UPDATE pools SET liquidity_usd_micro=COALESCE(?,liquidity_usd_micro),"
        "volume_usd_micro=COALESCE(?,volume_usd_micro),status='detailed',"
        "updated=? WHERE pool=?",
        (liquidity, volume, int(time.time()), pool))
    return liquidity


def _deepest_pool(store, client, query):
    try:
        data = client.get_json("gt", GT + "/search/pools?network=solana&query=" + query)
    except Exception:
        return None
    best = None
    for item in data.get("data", []):
        attributes = item.get("attributes", {})
        reserves = attributes.get("reserve_in_usd")
        try:
            reserves_value = Decimal(str(reserves))
        except (InvalidOperation, TypeError, ValueError):
            continue
        if best is None or reserves_value > best[0]:
            best = (reserves_value, attributes.get("address"), attributes.get("name"))
    return best


SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def fetch_reference_rates(store, client, start, end, mint_address, query):
    """Record timestamped quote-to-USD rates from the deepest observed pool."""
    from valuation import record
    best = _deepest_pool(store, client, query)
    if not best or not best[1]:
        store.event("price", "reference pool not found for " + mint_address[:8])
        return 0
    _, pool, name = best
    fetch_candles(store, client, pool, start, end, max_pages=6)
    count = 0
    for row in store.rows("SELECT t,c FROM candles WHERE pool=? AND t>=? AND t<=?",
                          (pool, int(start), int(end))):
        try:
            price = Decimal(str(row["c"]))
        except (InvalidOperation, TypeError, ValueError):
            continue
        if price <= 0:
            continue
        record(store, mint_address, row["t"], str(price),
               "gt_ohlcv:" + (name or pool))
        count += 1
    store.event("price", "reference rates " + mint_address[:8] + " pool="
                + pool[:8] + " points=" + str(count))
    return count


def fetch_sol_rates(store, client, start, end):
    return fetch_reference_rates(store, client, start, end, SOL_MINT,
                                 "SOL USDC raydium")


def fetch_usdc_rates(store, client, start, end):
    return fetch_reference_rates(store, client, start, end, USDC_MINT,
                                 "USDC USD")