"""Mint union for the study: launchpad records, old checkpoints and live leads.

Sources are combined and resolved by mint, never ticker. Local captures are
preserved evidence; live feeds are current snapshots and cannot prove old
peaks. Every mint keeps classification evidence, an excluded flag and a
broad unclassified list. Stablecoins, wrapped assets, LP receipts and
unrelated majors are separated; left-censored launches are marked.
"""
import datetime
import json
import os
import re
import time

MINT_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"

EXCLUDED_ADDRESSES = {
    SOL: "wrapped_or_major:SOL",
    USDC: "stablecoin:USDC",
    USDT: "stablecoin:USDT",
}
EXCLUDED_SYMBOLS = {
    "USDS", "DAI", "PYUSD", "FDUSD", "GHO", "USDE", "TUSD", "LUSD", "USDD",
    "WSOL", "MSOL", "JITOSOL", "BSOL", "INF", "JUPSOL", "BNSOL",
    "WBTC", "WETH", "CBTC", "TBTC", "LST", "EPKM",
    "JUP", "RAY", "ORCA", "MNDE", "SAMO", "SNY", "PATH", "RENDER", "W",
    "STETH", "WSTETH", "WEETH", "RETH", "COIN",
}
LP_SYMBOL_RE = re.compile(r"(-LP$|/LP$|^LP-|LP )", re.I)
PUMP_SUFFIX = "pump"


def mint_valid(address):
    return bool(MINT_RE.match(address or ""))


def _upsert_token(store, mint, first_trade=None, first_trade_slot=None,
                  left_censored=None, launch_source=None, symbol=None,
                  pool_created=None, seen_at=None):
    if not mint_valid(mint) or mint in EXCLUDED_ADDRESSES:
        return False
    row = store.one("SELECT mint FROM tokens WHERE mint=?", (mint,))
    now = int(time.time())
    if row is None:
        store.execute(
            "INSERT INTO tokens(mint,mint_id,first_trade,first_trade_slot,"
            "left_censored,launch_source,classification,classification_evidence,"
            "excluded,updated) VALUES(?,?,?,?,?,?,?,?,0,?)",
            (mint, store.identity("mint", mint), first_trade, first_trade_slot,
             left_censored, launch_source, "unclassified",
             json.dumps({"symbol": symbol, "pool_created": pool_created,
                         "first_seen": seen_at}), now))
        return True
    if first_trade is not None:
        # Column order matters: the slot CASE must read the old first_trade.
        store.execute(
            "UPDATE tokens SET first_trade_slot=CASE WHEN first_trade IS NULL OR "
            "? < first_trade THEN ? ELSE first_trade_slot END, first_trade=CASE "
            "WHEN first_trade IS NULL THEN ? ELSE MIN(first_trade,?) END, "
            "updated=? WHERE mint=?",
            (first_trade, first_trade_slot, first_trade, first_trade, now, mint))
    if launch_source:
        store.execute(
            "UPDATE tokens SET launch_source=CASE WHEN launch_source IS NULL OR "
            "launch_source='' THEN ? ELSE launch_source||'+'||? END, updated=? "
            "WHERE mint=? AND (launch_source IS NULL OR launch_source='' OR "
            "instr(launch_source,?)=0)",
            (launch_source, launch_source, now, mint, launch_source))
    if symbol or pool_created or seen_at:
        existing = store.one("SELECT classification_evidence FROM tokens WHERE mint=?",
                             (mint,))
        evidence = json.loads(existing["classification_evidence"] or "{}")
        changed = False
        if seen_at and not evidence.get("first_seen"):
            evidence["first_seen"] = seen_at
            changed = True
        if symbol and not evidence.get("symbol"):
            evidence["symbol"] = symbol
            changed = True
        if pool_created and not evidence.get("pool_created"):
            evidence["pool_created"] = pool_created
            changed = True
        if changed:
            store.execute("UPDATE tokens SET classification_evidence=?,updated=? "
                          "WHERE mint=?", (json.dumps(evidence), now, mint))
    return False


def import_local_capture(store, decoded_path, capture_start, capture_end,
                         batch_log_every=100000):
    """Stream the decoded pump capture; aggregate one row per traded mint."""
    if not os.path.exists(decoded_path):
        store.event("discovery", "local capture missing: " + os.path.basename(decoded_path))
        return {"mints": 0, "events": 0, "status": "missing"}
    per_mint = {}
    events = 0
    boundary_tolerance = 5
    with open(decoded_path, "r", encoding="utf-8") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            mint = record.get("mint")
            ts = record.get("ts")
            if not mint_valid(mint) or not ts:
                continue
            epoch = int(datetime.datetime.fromisoformat(
                ts.replace("Z", "+00:00")).timestamp())
            entry = per_mint.get(mint)
            if entry is None:
                per_mint[mint] = {"first": epoch, "last": epoch,
                                  "slot_first": record.get("slot"),
                                  "events": 1, "users": {record.get("user")} - {None}}
            else:
                entry["events"] += 1
                if epoch < entry["first"]:
                    entry["first"] = epoch
                    entry["slot_first"] = record.get("slot")
                if epoch > entry["last"]:
                    entry["last"] = epoch
                if record.get("user"):
                    entry["users"].add(record["user"])
            events += 1
            if events % batch_log_every == 0:
                store.event("discovery", "captured events=" + str(events))
    added = 0
    for mint, entry in per_mint.items():
        left = entry["first"] <= capture_start + boundary_tolerance
        if _upsert_token(store, mint, first_trade=entry["first"],
                         first_trade_slot=entry["slot_first"],
                         left_censored=1 if left else 0,
                         launch_source="local_pump_capture"):
            added += 1
        store.execute(
            "UPDATE tokens SET traders=? WHERE mint=?",
            (len(entry["users"]), mint))
    store.coverage_set("local_pump_capture", "pump.fun", capture_start,
                       capture_end, "complete", rows=events,
                       note="decoded event census; amounts in positions capture")
    return {"mints": len(per_mint), "added": added, "events": events,
            "status": "imported"}


def import_surged_leads(store, surged_path):
    if not os.path.exists(surged_path):
        return {"mints": 0, "status": "missing"}
    data = json.load(open(surged_path, encoding="utf-8"))
    added = 0
    for token in data.get("surged", []):
        mint = token.get("mint")
        if _upsert_token(store, mint, launch_source="local_watchlist",
                         symbol=token.get("symbol")):
            added += 1
        store.execute(
            "UPDATE tokens SET classification_evidence=json_patch("
            "COALESCE(classification_evidence,'{}'),?) WHERE mint=?",
            (json.dumps({"surge_peak_gain": token.get("peakGain"),
                         "surge_trades": token.get("tradeCount"),
                         "surge_buyers": token.get("distinctBuyers")}), mint))
    return {"mints": len(data.get("surged", [])), "added": added,
            "status": "imported"}


GT_API = "https://api.geckoterminal.com/api/v2/networks/solana/"
# (launch_source tag, endpoint, page budget key). All three are free,
# keyless current-snapshot feeds. Run daily, they accumulate a token history
# of the study's own, which no free endpoint provides retroactively.
GT_FEEDS = (
    ("gt_pool_list", "pools?page=%d", "gt_pages"),
    ("gt_new_pools", "new_pools?page=%d", "feed_pages"),
    ("gt_trending", "trending_pools?page=%d", "feed_pages"),
)


def _pool_base_mint(row):
    """Base token mint of a GeckoTerminal pool row.

    The pool attributes never carry the token address; it lives in the
    relationships block as "solana_<mint>". Older flat shapes still work.
    """
    attributes = row.get("attributes") or {}
    for key in ("base_token_address", "baseTokenAddress"):
        value = attributes.get(key)
        if value:
            return value
    base = ((row.get("relationships") or {}).get("base_token") or {}).get("data") or {}
    token_id = base.get("id") or ""
    if token_id.startswith("solana_"):
        token_id = token_id[len("solana_"):]
    return token_id or None


def _epoch(created):
    if not created:
        return None
    try:
        return int(datetime.datetime.fromisoformat(
            created.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def live_discovery(store, client, gt_pages=3, window=None, feed_pages=2):
    """Current-snapshot feeds only; these cannot prove old peaks."""
    result = {"gt_pools": 0, "gt_mints": 0, "gt_new": 0, "dex_profiles": 0,
              "dex_mints": 0, "errors": []}
    pages = {"gt_pages": gt_pages, "feed_pages": feed_pages}
    now = int(time.time())
    for source, path, page_key in GT_FEEDS:
        for page in range(1, pages[page_key] + 1):
            try:
                data = client.get_json("gt", GT_API + path % page)
            except Exception as err:
                result["errors"].append("%s page %d: %s" % (source, page,
                                                            str(err)[:120]))
                break
            rows = data.get("data", [])
            result["gt_pools"] += len(rows)
            for row in rows:
                attributes = row.get("attributes", {})
                mint = _pool_base_mint(row)
                if not mint:
                    continue
                result["gt_mints"] += 1
                created = attributes.get("pool_created_at")
                created_epoch = _epoch(created)
                left = (window is not None and created_epoch is not None
                        and created_epoch <= window[0])
                if _upsert_token(store, mint,
                                 left_censored=1 if left else 0,
                                 launch_source=source,
                                 symbol=attributes.get("name", "").split(" / ")[0],
                                 pool_created=created, seen_at=now):
                    result["gt_new"] += 1
                if left:
                    store.execute("UPDATE tokens SET left_censored=1 WHERE mint=?",
                                  (mint,))
            if len(rows) < 20:
                break
    try:
        profiles = client.get_json(
            "dex_profiles", "https://api.dexscreener.com/token-profiles/latest/v1")
        for profile in profiles:
            if profile.get("chainId") != "solana":
                continue
            result["dex_profiles"] += 1
            mint = profile.get("tokenAddress")
            if mint_valid(mint) and mint not in EXCLUDED_ADDRESSES:
                result["dex_mints"] += 1
                _upsert_token(store, mint, left_censored=1,
                              launch_source="dex_profiles_current", seen_at=now)
    except Exception as err:
        result["errors"].append("dex profiles: " + str(err)[:120])
    store.coverage_set("gt_pool_list", "all", window[0] if window else 0,
                       window[1] if window else int(time.time()), "partial",
                       rows=result["gt_pools"],
                       note="current snapshot (pools, new_pools, trending); each "
                            "run adds to the study's own history, no retroactive feed")
    store.coverage_set("dex_profiles", "all", window[0] if window else 0,
                       window[1] if window else int(time.time()), "partial",
                       rows=result["dex_profiles"],
                       note="latest profiles only; historical enumeration unavailable")
    return result


def classify(store):
    """Apply address/symbol rules; keep a broad unclassified list."""
    counts = {"excluded": 0, "memecoin_evidence": 0, "unclassified": 0}
    for row in store.rows("SELECT mint,classification,classification_evidence,"
                          "launch_source FROM tokens WHERE excluded=0"):
        mint = row["mint"]
        evidence = json.loads(row["classification_evidence"] or "{}")
        symbol = (evidence.get("symbol") or "").strip()
        if mint in EXCLUDED_ADDRESSES:
            store.execute("UPDATE tokens SET excluded=1,classification=? "
                          "WHERE mint=?", (EXCLUDED_ADDRESSES[mint], mint))
            counts["excluded"] += 1
            continue
        if LP_SYMBOL_RE.search(symbol or ""):
            store.execute("UPDATE tokens SET excluded=1,"
                          "classification='lp_receipt' WHERE mint=?", (mint,))
            counts["excluded"] += 1
            continue
        if symbol and symbol.upper() in EXCLUDED_SYMBOLS:
            store.execute("UPDATE tokens SET excluded=1,"
                          "classification='stablecoin_or_wrapped_or_major' "
                          "WHERE mint=?", (mint,))
            counts["excluded"] += 1
            continue
        evidence_list = []
        if mint.endswith(PUMP_SUFFIX):
            evidence_list.append("pump_fun_mint_suffix")
        if row["launch_source"] and "capture" in row["launch_source"]:
            evidence_list.append("observed_in_launchpad_capture")
        if evidence_list:
            evidence["memecoin_evidence"] = evidence_list
            store.execute("UPDATE tokens SET classification='memecoin_evidence',"
                          "classification_evidence=? WHERE mint=?",
                          (json.dumps(evidence), mint))
            counts["memecoin_evidence"] += 1
        else:
            counts["unclassified"] += 1
    store.event("discovery", "classification " + json.dumps(counts))
    return counts