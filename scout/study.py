"""Resumable fallen-token research pipeline orchestrator.

Stages: init, access, discover, prices, falls, traders, account, labels,
report, run. Every stage persists progress in the study database and can be
re-entered; work resumes from the earliest uncovered interval. Stage output
is compact: totals, exceptions and at most five sample rows. Raw wallet data
stays in the database and gzip exports under the gitignored data directory;
RUN_STATE.md and reports carry aggregates only.

Usage: python scout/study.py <stage> [--db PATH] [--local-data PATH]
"""
import json
import os
import sys
import time
from collections import defaultdict

import access
import coverageq
import discovery
import falls as falls_mod
import prices
import studyclient
import traders
import window
from fifo import PositionBook
from labels import (creator_roles, early_buyer, early_profitable_exit,
                    holder_labels, whale_labels, consistent_trader,
                    first_percentile_labels)
from studystore import StudyStore, USD_MICROS

DEFAULT_DB = os.path.join("data", "study", "study.db")
DEFAULT_LOCAL = ".."
STAGES = ["init", "access", "discover", "prices", "falls", "traders",
          "account", "labels", "report", "run"]


def parse_args(argv):
    stage = argv[0] if argv else "status"
    opts = {"db": DEFAULT_DB, "local": DEFAULT_LOCAL, "mints": None}
    i = 1
    while i < len(argv):
        if argv[i] == "--db" and i + 1 < len(argv):
            opts["db"] = argv[i + 1]
            i += 2
        elif argv[i] == "--local-data" and i + 1 < len(argv):
            opts["local"] = argv[i + 1]
            i += 2
        elif argv[i] == "--mints" and i + 1 < len(argv):
            opts["mints"] = [m.strip() for m in argv[i + 1].split(",") if m.strip()]
            i += 2
        else:
            raise ValueError("unknown argument " + argv[i])
    if stage not in STAGES + ["status"]:
        raise ValueError("unknown stage " + stage)
    return stage, opts


def local_paths(local):
    data = os.path.join(local, "data")
    return {
        "decoded": os.path.join(
            data, "derived",
            "pump-2026-10-08T19-00-00-000Z-2026-10-08T20-00-00-000Z.decoded.ndjson"),
        "manifest": os.path.join(
            data, "pump-2026-10-08T19-00-00-000Z-2026-10-08T20-00-00-000Z.manifest.json"),
        "positions": os.path.join(
            data, "derived", "hour-analysis-corrected-v2", "positions.ndjson"),
        "surged": os.path.join(data, "watchlist", "surged-tokens.json"),
    }


def stage_init(store, client, opts):
    if store.meta_get("window_start") and store.meta_get("window_end"):
        return {"resumed": True, "start": int(store.meta_get("window_start")),
                "end": int(store.meta_get("window_end"))}
    start, end = window.freeze()
    store.meta_set("window_start", start)
    store.meta_set("window_end", end)
    store.meta_set("window_start_iso", window.to_iso(start))
    store.meta_set("window_end_iso", window.to_iso(end))
    store.event("init", "window frozen [start,end) " + window.to_iso(start) +
                " .. " + window.to_iso(end))
    return {"resumed": False, "start": start, "end": end}


def stage_access(store, client, opts):
    rows = access.probe_all(store, client)
    ok = sum(1 for r in rows if r["status"] == "ok")
    blocked = sum(1 for r in rows if r["status"].startswith("blocked"))
    return {"probes": len(rows), "ok": ok, "blocked": blocked,
            "sample": rows[:5]}


def capture_window(store, paths):
    manifest = paths["manifest"]
    if not os.path.exists(manifest):
        return None
    data = json.load(open(manifest, encoding="utf-8"))
    request = data.get("request", {})
    def parse(ts):
        from datetime import datetime
        return int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())
    return parse(request["fromUtc"]), parse(request["toUtc"])


def stage_discover(store, client, opts):
    start = int(store.meta_get("window_start"))
    end = int(store.meta_get("window_end"))
    paths = local_paths(opts["local"])
    result = {}
    span = capture_window(store, paths)
    done = store.one("SELECT state,rows FROM coverage "
                     "WHERE source='local_pump_capture'")
    if span and os.path.exists(paths["decoded"]) and not (
            done and done["state"] == "complete" and done["rows"]):
        result["capture"] = discovery.import_local_capture(
            store, paths["decoded"], span[0], span[1])
    else:
        result["capture"] = {"status": "resumed" if done else "skipped",
                             "rows": done["rows"] if done else 0}
    surged_done = store.one(
        "SELECT COUNT(*) n FROM tokens WHERE launch_source='local_watchlist'")["n"]
    if os.path.exists(paths["surged"]) and not surged_done:
        result["surged"] = discovery.import_surged_leads(store, paths["surged"])
    else:
        result["surged"] = {"status": "resumed" if surged_done else "skipped",
                            "mints": surged_done}
    result["live"] = discovery.live_discovery(store, client, window=(start, end))
    result["classification"] = discovery.classify(store)
    total = store.one("SELECT COUNT(*) n FROM tokens WHERE excluded=0")["n"]
    result["active_mints"] = total
    return result


def selected_mints(store, limit=None, explicit=None):
    if explicit:
        return list(explicit)[:limit] if limit else list(explicit)
    rows = store.rows(
        "SELECT mint FROM tokens WHERE excluded=0 ORDER BY "
        "CASE WHEN launch_source LIKE '%capture%' THEN 0 ELSE 1 END, first_trade")
    mints = [r["mint"] for r in rows]
    return mints[:limit] if limit else mints


def stage_prices(store, client, opts, mint_limit=40):
    start = int(store.meta_get("window_start"))
    end = int(store.meta_get("window_end"))
    result = {"mints": 0, "pools": 0, "candles_stored": 0, "errors": []}
    rates = prices.fetch_sol_rates(store, client, start, end)
    result["sol_rate_points"] = rates
    gt_run_budget = client.policies["gt"][1]
    for mint in selected_mints(store, mint_limit, opts.get("mints")):
        if client.used.get("gt", 0) >= gt_run_budget:
            result["errors"].append("gt per-run budget reached; resume next run")
            break
        pools = prices.map_pools(store, client, mint)
        result["mints"] += 1
        result["pools"] += len(pools)
        for pool in pools:
            prices.pool_liquidity(store, client, pool)
            fetched = prices.fetch_candles(store, client, pool, start, end,
                                           max_pages=4)
            result["candles_stored"] += fetched["stored"]
    return result


def stage_falls(store, client, opts, mint_limit=60):
    start = int(store.meta_get("window_start"))
    end = int(store.meta_get("window_end"))
    confirmed = 0
    review = 0
    scanned = 0
    for mint in selected_mints(store, mint_limit, opts.get("mints")):
        pools = store.rows("SELECT pool,liquidity_usd_micro FROM pools WHERE mint=?",
                           (mint,))
        if not pools:
            continue
        scanned += 1
        candles = {}
        liquidity = {}
        for pool in pools:
            rows = store.rows("SELECT t,o,h,l,c,volume_usd_micro FROM candles "
                              "WHERE pool=?", (pool["pool"],))
            if rows:
                candles[pool["pool"]] = {r["t"]: (None, None, None, r["c"],
                                                  r["volume_usd_micro"])
                                         for r in rows}
            if pool["liquidity_usd_micro"] is not None:
                liquidity[pool["pool"]] = pool["liquidity_usd_micro"]
        token = store.one("SELECT supply_raw,decimals FROM tokens WHERE mint=?",
                          (mint,))
        assessment = falls_mod.detect(
            candles, (start, end), liquidity=liquidity,
            supply_raw=(token or {}).get("supply_raw"),
            decimals=(token or {}).get("decimals"))
        traders_count = store.one(
            "SELECT COUNT(DISTINCT wallet) n FROM swaps WHERE mint=?",
            (mint,))["n"]
        store.execute(
            "UPDATE tokens SET peak_t=?,peak_price=?,peak_cap_micro=?,"
            "peak_cap_basis=?,fall_t=?,first_crossing_t=?,trough_t=?,"
            "trough_price=?,drop_bps=?,recovery_t=?,recovery_note=?,"
            "liquidity_usd_micro=?,traders=?,coverage=?,rules_version=?,flags=?,"
            "updated=? WHERE mint=?",
            (assessment["peak_t"], assessment["peak_price"],
             assessment["peak_cap_fdv_micro"], assessment["peak_cap_basis"],
             assessment["fall_t"], assessment["first_crossing_t"],
             assessment["trough_t"], assessment["trough_price"],
             assessment["drop_bps"], assessment["recovery_t"],
             json.dumps({"flags": assessment["flags"],
                         "status": assessment["status"],
                         "review_group": assessment["review_group"],
                         "coverage": [assessment["coverage_start"],
                                      assessment["coverage_end"],
                                      assessment["valid_buckets"]]}),
             max(liquidity.values()) if liquidity else None, traders_count,
             "gt_ohlcv_hour", falls_mod.RULES_VERSION,
             json.dumps(assessment["flags"]), int(time.time()), mint))
        if assessment["status"] == "confirmed":
            confirmed += 1
        elif assessment["status"] == "review_only":
            review += 1
    ranked = ranked_falls(store)
    export_falls(store, ranked)
    return {"scanned": scanned, "confirmed": confirmed, "review": review,
            "top5": ranked[:5]}


def fall_status(row):
    """Assessment status of a fallen token.

    stage_falls stores it as JSON in recovery_note; tokens.coverage holds a
    plain source label ("gt_ohlcv_hour") and must never be parsed as JSON.
    """
    try:
        return (json.loads(row.get("recovery_note") or "{}") or {}).get("status")
    except (ValueError, AttributeError):
        return None


def ranked_falls(store):
    rows = store.rows(
        "SELECT mint,first_trade,peak_t,peak_price,peak_cap_micro,peak_cap_basis,"
        "fall_t,drop_bps,trough_price,recovery_t,liquidity_usd_micro,traders,"
        "coverage,recovery_note,rules_version,flags FROM tokens "
        "WHERE excluded=0 AND fall_t IS NOT NULL")
    def key(row):
        status = fall_status(row)
        verified = row["peak_cap_micro"] if status == "confirmed" else None
        return (-(verified or 0), -(row["peak_cap_micro"] or 0),
                -(row["traders"] or 0), -(row["drop_bps"] or 0))
    return sorted(rows, key=key)


def export_falls(store, ranked, out_dir=None):
    out_dir = out_dir or os.path.join(os.path.dirname(store.path), "export")
    os.makedirs(out_dir, exist_ok=True)
    def dump(name, rows):
        path = os.path.join(out_dir, name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, indent=1, default=str)
        os.replace(tmp, path)
        return path
    confirmed = [r for r in ranked
                 if fall_status(r) == "confirmed"]
    unverified = [r for r in ranked
                  if not r["peak_cap_micro"] or fall_status(r) != "confirmed"]
    dump("falls-top100.json", confirmed[:100])
    dump("falls-full.json", ranked)
    dump("falls-unverified.json", unverified)
    return {"top100": min(100, len(confirmed)), "full": len(ranked),
            "unverified": len(unverified)}


def stage_traders(store, client, opts):
    start = int(store.meta_get("window_start"))
    paths = local_paths(opts["local"])
    fallen = store.rows(
        "SELECT mint FROM tokens WHERE excluded=0 AND fall_t IS NOT NULL "
        "ORDER BY drop_bps DESC LIMIT 20")
    mints = [r["mint"] for r in fallen]
    if opts.get("mints"):
        mints = list(dict.fromkeys(opts["mints"] + mints))[:20]
    result = {"mints": len(mints)}
    if mints and os.path.exists(paths["positions"]):
        result["local"] = traders.import_local_positions(
            store, client, paths["positions"], mints, (start,
            int(store.meta_get("window_end"))))
    keyed = bool(os.getenv("HELIUS_API_KEY"))
    rpc_budget = int(os.getenv("STUDY_TRADER_RPC") or ("2500" if keyed else "120"))
    # Decoding wallet history into swaps needs one getTransaction per
    # signature; only worth it on a keyed archive endpoint.
    decode_cap = int(os.getenv("STUDY_WALLET_DECODE") or ("100" if keyed else "0"))
    venue_result = {"served": 0, "decoded": 0}
    for mint in mints[:5]:
        remaining = rpc_budget - venue_result["served"]
        if remaining <= 5:
            break
        out = traders.scan_venues(store, client, mint, remaining,
                                  decode_per_page=8)
        venue_result["served"] += out["served"]
        venue_result["decoded"] += out["decoded"]
    result["venues"] = venue_result
    result["rotation"] = traders.serve_wallet_rotation(
        store, client, max(0, rpc_budget - venue_result["served"]),
        decode_cap=decode_cap)
    pairs = store.one("SELECT COUNT(DISTINCT wallet) n FROM trader_pairs")["n"]
    result["distinct_traders"] = pairs
    return result


def refresh_swap_usd(store):
    updated = 0
    for row in store.rows("SELECT event_id,quote_mint,quote_amount_raw,t "
                          "FROM swaps WHERE usd_micro IS NULL"):
        usd, note = traders.swap_usd(
            {"t": row["t"], "quote_mint": row["quote_mint"],
             "quote_amount_raw": row["quote_amount_raw"]}, store)
        if usd is not None:
            store.execute("UPDATE swaps SET usd_micro=?,fee_note=? WHERE "
                          "event_id=?", (usd, note or "", row["event_id"]))
            updated += 1
    return updated


def build_books(store):
    """Replay every recorded swap through the FIFO engine, oldest first.

    The swaps table is the source of truth; positions are always derivable
    from it, which is how labels and the consistency gate get the full
    per-position detail (sell times, cycles, weeks) the table does not hold.
    """
    books = {}
    for row in store.rows("SELECT wallet,mint,side,qty_raw,usd_micro,fee_micro,t,"
                          "signature,source FROM swaps ORDER BY t,signature"):
        key = (row["wallet"], row["mint"])
        book = books.get(key)
        if book is None:
            book = books[key] = PositionBook(row["wallet"], row["mint"])
        if row["usd_micro"] is None:
            book.issues.add("swap_usd_unknown")
        if row["side"] == "buy":
            book.add_buy(row["qty_raw"], row["usd_micro"], row["t"],
                         evidence=row["signature"], fee_micro=row["fee_micro"])
        else:
            book.add_sell(row["qty_raw"], row["usd_micro"], row["t"],
                          evidence=row["signature"], fee_micro=row["fee_micro"])
    return books


def book_results(store, coverage="study_swaps"):
    """{(wallet, mint): full position result dict} rebuilt from swaps."""
    return {key: book.result(coverage=coverage)
            for key, book in build_books(store).items()}


def stage_account(store, client, opts):
    refresh_swap_usd(store)
    books = build_books(store)
    written = 0
    for (wallet, mint), book in books.items():
        result = book.result(coverage="study_swaps")
        store.execute(
            "INSERT OR REPLACE INTO positions(wallet,mint,first_buy,last_sell,"
            "buy_raw,sell_raw,buy_usd_micro,sell_usd_micro,matched_cost_micro,"
            "fees_micro,realized_micro,open_raw,open_cost_micro,marked_value_micro,"
            "marked_price,marked_t,roles,coverage,disposition,evidence_refs) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (wallet, mint, result["first_buy"], result["last_sell"],
             result["buy_raw"], result["sell_raw"], result["buy_usd_micro"],
             result["sell_usd_micro"], result["matched_cost_micro"],
             result["fees_micro"], result["realized_micro"], result["open_raw"],
             result["open_cost_micro"], result["marked_value_micro"],
             result["marked_price"], result["marked_t"], json.dumps([]),
             result["coverage"], result["disposition"] if "disposition" in result
             else "accounted", json.dumps(result["evidence_refs"][:50])))
        written += 1
    return {"positions": written, "wallets": len({k[0] for k in books})}


def wallet_positions(store):
    out = defaultdict(list)
    for row in store.rows("SELECT * FROM positions"):
        out[row["wallet"]].append(row)
    return out


SNIPER_SLOTS = 2


def add_roles(store, wallet, roles, replace_prefix=None):
    """Merge roles into a wallet row; stages must not overwrite each other."""
    row = store.one("SELECT roles FROM wallets WHERE wallet=?", (wallet,))
    try:
        current = json.loads(row["roles"]) if row and row["roles"] else []
    except ValueError:
        current = []
    if replace_prefix:
        current = [r for r in current if not r.startswith(replace_prefix)]
    merged = current + [r for r in roles if r not in current]
    store.execute(
        "INSERT INTO wallets(wallet,roles,updated) VALUES(?,?,?) "
        "ON CONFLICT(wallet) DO UPDATE SET roles=excluded.roles,updated=excluded.updated",
        (wallet, json.dumps(merged), int(time.time())))


def stage_labels(store, client, opts):
    """Label every wallet-token position on fallen tokens.

    Positions are rebuilt from swaps so sell times and cycles exist; stored
    position rows do not carry them. A wallet gets `exit_skill` for a fallen
    token only when it sold before the fall confirmation at a verified
    profit and is neither the token's creator nor a launch-slot sniper,
    because those exits cannot be followed.
    """
    fallen = store.rows(
        "SELECT mint,first_trade,first_trade_slot,peak_t,fall_t FROM tokens "
        "WHERE excluded=0 AND fall_t IS NOT NULL")
    creators = creator_scan(store, fallen)
    creator_map = creators["map"]
    results = book_results(store)
    by_mint = defaultdict(list)
    for (_, mint), result in results.items():
        by_mint[mint].append(result)
    early_exits = early_buyers = snipers = 0
    skill = defaultdict(int)
    for token in fallen:
        mint = token["mint"]
        creator_wallets = {w for w, c in creator_map.items() if mint in c["mints"]}
        first_slot = {r["wallet"]: r["s"] for r in store.rows(
            "SELECT wallet,MIN(slot) s FROM swaps WHERE mint=? AND side='buy' "
            "AND slot IS NOT NULL GROUP BY wallet", (mint,))}
        positions = by_mint.get(mint, [])
        buyers = [(p["wallet"], p["first_buy"]) for p in positions
                  if p["first_buy"] is not None]
        ranks = first_percentile_labels(buyers)
        for position in positions:
            wallet = position["wallet"]
            buyer = early_buyer(position["first_buy"], token["first_trade"])
            exit_info = early_profitable_exit(
                position, token["first_trade"], token["fall_t"], token["peak_t"])
            holder = holder_labels(position)
            roles = []
            if buyer["early_buyer"]:
                roles.append("early_buyer")
                early_buyers += 1
            if ranks.get(wallet, {}).get("first_pct"):
                roles.append("first_1pct_buyer")
            if exit_info["early_profitable_exit"]:
                roles.append("early_profitable_exit")
                early_exits += 1
            roles.extend([r for r in ("holder", "accumulator") if holder[r]])
            roles.append("exit:" + str(exit_info["exits"]["exit_type"]))
            is_creator = wallet in creator_wallets
            slot = first_slot.get(wallet)
            is_sniper = (token["first_trade_slot"] is not None and slot is not None
                         and slot - token["first_trade_slot"] <= SNIPER_SLOTS)
            if is_creator:
                roles.append("creator")
            if is_sniper:
                roles.append("sniper")
                snipers += 1
            realized = position.get("realized_micro")
            exited = (exit_info["exits"]["sold_before_fall"]
                      and realized is not None and realized > 0)
            if exited:
                roles.append("profitable_exit_before_fall")
                if not is_creator and not is_sniper:
                    roles.append("exit_skill")
                    skill[wallet] += 1
            store.execute(
                "UPDATE positions SET roles=? WHERE wallet=? AND mint=?",
                (json.dumps(roles), wallet, mint))
    for wallet, role in creator_map.items():
        add_roles(store, wallet, [role["role"]])
    for wallet, count in skill.items():
        add_roles(store, wallet, ["fallen_exit_skill:%d" % count],
                  replace_prefix="fallen_exit_skill:")
    whale_rows = store.rows(
        "SELECT s.wallet,s.usd_micro,s.t,p.liquidity_usd_micro FROM swaps s "
        "LEFT JOIN pools p ON p.mint=s.mint WHERE s.side='buy' AND s.usd_micro IS NOT NULL")
    def band(value):
        if value is None:
            return "unknown"
        if value < 10_000 * USD_MICROS:
            return "lt10k"
        if value < 100_000 * USD_MICROS:
            return "10k-100k"
        if value < 1_000_000 * USD_MICROS:
            return "100k-1m"
        return "gt1m"
    purchases = [{"wallet": r["wallet"], "usd_micro": r["usd_micro"],
                  "liquidity_band": band(r["liquidity_usd_micro"])}
                 for r in whale_rows]
    whales = whale_labels(purchases)
    for wallet, marks in whales.items():
        add_roles(store, wallet, ["whale"] + [m["band"] for m in marks])
    return {"fallen_mints": len(fallen), "early_buyers": early_buyers,
            "early_profitable_exits": early_exits, "snipers": snipers,
            "exit_skill_wallets": len(skill), "creators": len(creator_map),
            "whales": len(whales)}


def creator_scan(store, fallen):
    """Verified launch roles from fetched transaction evidence only."""
    mapping = defaultdict(list)
    evidence = store.rows("SELECT id,payload FROM evidence WHERE kind='transaction'")
    mints = {t["mint"] for t in fallen}
    for row in evidence:
        try:
            tx = json.loads(row["payload"])
        except ValueError:
            continue
        instructions = tx.get("transaction", {}).get("message", {}).get("instructions") or []
        for group in (tx.get("meta") or {}).get("innerInstructions", []) or []:
            instructions.extend(group.get("instructions") or [])
        for instruction in instructions:
            parsed = instruction.get("parsed")
            if not isinstance(parsed, dict):
                continue
            if parsed.get("type") not in ("initializeMint", "initializeMint2"):
                continue
            info = parsed.get("info", {})
            authority = info.get("mintAuthority")
            mint = info.get("mint")
            if authority and mint in mints:
                mapping[authority].append(mint)
    return {"map": {w: creator_roles({w: m})[w] for w, m in mapping.items()},
            "evidence_scanned": len(evidence)}


def wallet_coverage_days(store, wallet, now):
    """Days of history, only when the wallet's full history was enumerated
    and every transaction decoded; otherwise 0 (never estimated)."""
    if not traders.wallet_history_complete(store, wallet):
        return 0
    first = store.one("SELECT MIN(t) first_t FROM swaps WHERE wallet=?", (wallet,))
    if not first or first["first_t"] is None:
        return 0
    return max(0, int((now - first["first_t"]) / 86400))


def stage_report(store, client, opts):
    start = int(store.meta_get("window_start"))
    end = int(store.meta_get("window_end"))
    export_dir = os.path.join(os.path.dirname(store.path), "export")
    os.makedirs(export_dir, exist_ok=True)
    exports = {}
    for table in ("tokens", "swaps", "positions", "wallets", "pools",
                  "identities", "coverage", "trader_pairs", "unresolved"):
        try:
            exports[table] = store.export_table(
                table, os.path.join(export_dir, table + ".jsonl.gz"))
        except ValueError:
            exports[table] = "no field order"
    ranked = ranked_falls(store)
    fall_exports = export_falls(store, ranked)
    quota = store.rows("SELECT * FROM quota")
    distinct_traders = store.one(
        "SELECT COUNT(DISTINCT wallet) n FROM trader_pairs")["n"]
    confirmed = sum(1 for r in ranked
                    if fall_status(r) == "confirmed")
    one_million = sum(1 for r in ranked if (r["peak_cap_micro"] or 0) >= 1_000_000 * USD_MICROS)
    positions = store.rows("SELECT * FROM positions")
    strict = 0
    complete_wallets = 0
    skill_wallets = []
    wallet_rows = defaultdict(list)
    for (wallet, _), result in book_results(store).items():
        wallet_rows[wallet].append(result)
    now = min(int(time.time()), end)
    for wallet, rows in wallet_rows.items():
        days = wallet_coverage_days(store, wallet, now)
        complete_wallets += 1 if days else 0
        gate = consistent_trader(rows, coverage_days=days)
        if gate["strict_gate"]:
            strict += 1
        existing_roles = store.one("SELECT roles FROM wallets WHERE wallet=?",
                                   (wallet,))
        for role in json.loads((existing_roles or {}).get("roles") or "[]"):
            if role.startswith("fallen_exit_skill:"):
                skill_wallets.append({
                    "wallet": wallet, "fallen_exit_skill": int(role.split(":")[1]),
                    "net_micro": gate["net_micro"], "gate": gate["base_gate"],
                    "strict": gate["strict_gate"],
                    "history_days": days or None,
                    "reasons": gate["strict_reasons"]})
        existing = store.one("SELECT roles FROM wallets WHERE wallet=?", (wallet,))
        roles = store.meta_get("labels:" + wallet) or (
            existing["roles"] if existing and existing["roles"] else "[]")
        store.execute(
            "INSERT OR REPLACE INTO wallets(wallet,days,cycles,wins,losses,"
            "net_micro,net_ex_best_micro,median_profit_micro,win_denominator,"
            "profitable_weeks,worst_loss_micro,open_exposure_micro,"
            "biggest_win_share,closed_tokens,active_weeks,roles,gate,reason,"
            "updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (wallet, None, gate["stats"]["win_denominator"],
             gate["stats"]["wins"],
             gate["stats"]["win_denominator"] - gate["stats"]["wins"],
             gate["net_micro"], gate["net_ex_best_micro"],
             gate["stats"]["median_cycle_profit_micro"],
             gate["stats"]["win_denominator"], gate["stats"]["profitable_weeks"],
             gate["stats"]["worst_cycle_micro"], gate["stats"]["open_exposure_micro"],
             gate["stats"]["biggest_win_share"], gate["stats"]["closed_tokens"],
             gate["stats"]["active_weeks"], roles,
             "base" if gate["base_gate"] else "rejected",
             json.dumps(gate["base_reasons"]), int(time.time())))
    missing = store.rows("SELECT * FROM missing_intervals")
    coverage = coverageq.coverage_summary(store)
    report = {
        "schema_version": 1, "generated": int(time.time()),
        "window": {"start_iso": window.to_iso(start), "end_iso": window.to_iso(end),
                   "note": "[start,end) frozen at init"},
        "mints_tracked": store.one("SELECT COUNT(*) n FROM tokens")["n"],
        "mints_active": store.one(
            "SELECT COUNT(*) n FROM tokens WHERE excluded=0")["n"],
        "mints_with_falls": len(ranked), "falls_confirmed": confirmed,
        "falls_review_only": sum(1 for r in ranked
                                 if fall_status(r) == "review_only"),
        "peak_cap_ge_1m_unverified": one_million,
        "distinct_traders": distinct_traders,
        "positions": len(positions),
        "positions_realized_known": sum(1 for p in positions
                                        if p["realized_micro"] is not None),
        "positions_realized_unknown": sum(1 for p in positions
                                          if p["realized_micro"] is None),
        "strict_consistent_qualifiers": strict,
        "wallets_with_complete_history": complete_wallets,
        "exit_skill_wallets": len(skill_wallets),
        "exit_skill_sample": sorted(
            skill_wallets, key=lambda w: -w["fallen_exit_skill"])[:5],
        "complete_histories_note": "a wallet is promoted only after its full "
                                   "history was enumerated and decoded and spans "
                                   "90 days; others stay unpromoted with reasons",
        "coverage": coverage, "missing_intervals": len(missing),
        "quota": quota, "exports": exports, "fall_exports": fall_exports,
        "venues": store.rows("SELECT DISTINCT dex,source FROM pools"),
        "blocked_providers": store.rows(
            "SELECT provider,note FROM access WHERE status LIKE 'blocked%'"),
    }
    skill_path = os.path.join(export_dir, "exit-skill-wallets.json")
    with open(skill_path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(sorted(skill_wallets, key=lambda w: -w["fallen_exit_skill"]),
                  handle, indent=1, default=str)
    os.replace(skill_path + ".tmp", skill_path)
    path = os.path.join(export_dir, "report.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=1, default=str)
    os.replace(tmp, path)
    store.checkpoint()
    write_run_state(store, report)
    return {"report": path, "confirmed": confirmed, "traders": distinct_traders,
            "strict": strict}


def write_run_state(store, report=None):
    start = store.meta_get("window_start_iso")
    end = store.meta_get("window_end_iso")
    lines = [
        "# RUN_STATE — fallen-token study",
        "",
        "Resumable state for `python scout/study.py <stage>`. Raw wallet data "
        "lives only in the gitignored study database and gzip exports.",
        "",
        "## Window (frozen)",
        "- start: %s" % start,
        "- end: %s  (interval [start,end), UTC)" % end,
        "",
        "## Stage status",
    ]
    for stage in ("init", "access", "discover", "prices", "falls", "traders",
                  "account", "labels", "report"):
        done = store.meta_get("stage:" + stage)
        failed = store.meta_get("stage_error:" + stage)
        if failed:
            lines.append("- %s: ERROR %s" % (stage, failed[:120]))
        else:
            lines.append("- %s: %s" % (stage, "complete " + done if done else "pending"))
    lines += ["", "## Coverage"]
    for row in coverageq.coverage_summary(store):
        lines.append("- %s/%s: intervals=%s seconds=%s" % (
            row["source"], row["state"], row["intervals"], row["seconds"]))
    missing = store.rows("SELECT source,start,end,reason FROM missing_intervals "
                         "ORDER BY start LIMIT 20")
    if missing:
        lines.append("")
        lines.append("## Missing intervals (exported, never silently dropped)")
        for row in missing:
            lines.append("- %s [%s .. %s) %s" % (row["source"], row["start"],
                                                 row["end"], row["reason"] or ""))
    lines += ["", "## Blocked providers (recorded once)"]
    for row in store.rows("SELECT DISTINCT provider,note FROM access "
                          "WHERE status LIKE 'blocked%'"):
        lines.append("- %s: %s" % (row["provider"], (row["note"] or "")[:120]))
    if report:
        lines += ["", "## Latest totals",
                  "- mints tracked: %s (active %s)" % (report["mints_tracked"],
                                                       report["mints_active"]),
                  "- falls confirmed: %s; review-only: %s" % (
                      report["falls_confirmed"], report["falls_review_only"]),
                  "- distinct traders: %s" % report["distinct_traders"],
                  "- positions realized known/unknown: %s/%s" % (
                      report["positions_realized_known"],
                      report["positions_realized_unknown"]),
                  "- strict consistent qualifiers: %s" % report["strict_consistent_qualifiers"],
                  ]
    lines += ["", "## Next command",
              "python scout/study.py run   (or any single stage; state resumes "
              "from the earliest uncovered interval)", ""]
    tmp = "RUN_STATE.md.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
    os.replace(tmp, "RUN_STATE.md")


def stage_status(store, client, opts):
    return {
        "window": [store.meta_get("window_start_iso"), store.meta_get("window_end_iso")],
        "stages": {s: store.meta_get("stage:" + s) for s in STAGES if s != "run"},
        "tokens": store.one("SELECT COUNT(*) n FROM tokens")["n"],
        "swaps": store.one("SELECT COUNT(*) n FROM swaps")["n"],
        "positions": store.one("SELECT COUNT(*) n FROM positions")["n"],
        "trader_pairs": store.one("SELECT COUNT(*) n FROM trader_pairs")["n"],
        "quota": store.rows("SELECT * FROM quota"),
    }


STAGE_FUNCS = {"init": stage_init, "access": stage_access,
               "discover": stage_discover, "prices": stage_prices,
               "falls": stage_falls, "traders": stage_traders,
               "account": stage_account, "labels": stage_labels,
               "report": stage_report}


def compact(value):
    text = json.dumps(value, default=str, separators=(",", ":"))
    return text[:900]


def run_stage(store, client, name, opts):
    func = STAGE_FUNCS[name]
    try:
        result = func(store, client, opts)
    except studyclient.Deferred as err:
        store.event("deferred", name + ": " + str(err))
        result = {"deferred": str(err)}
    except Exception as err:
        store.event("stage_error", name + ": " + str(err)[:300])
        result = {"error": str(err)[:300]}
    if isinstance(result, dict) and "error" in result:
        # Never report a crashed stage as complete: RUN_STATE shows the error
        # and the stage stays eligible for re-run.
        store.meta_set("stage_error:" + name, result["error"])
    else:
        store.meta_set("stage:" + name, window.to_iso(int(time.time())))
        store.meta_set("stage_error:" + name, "")
    store.event("stage", name + " " + compact(result))
    write_run_state(store)
    print("STAGE", name, compact(result), flush=True)
    return result


def main(argv):
    stage, opts = parse_args(argv)
    store = StudyStore(opts["db"])
    if stage == "status":
        print(json.dumps(stage_status(store, None, opts), indent=1, default=str))
        return 0
    client = studyclient.StudyClient(store, seconds=float(
        os.getenv("STUDY_RUN_SECONDS", "1500")))
    if stage == "run":
        for name in STAGES[:-1]:
            if name == "init" and store.meta_get("window_start"):
                run_stage(store, client, name, opts)
                continue
            run_stage(store, client, name, opts)
            if client.used and all(v >= client.policies[k][1]
                                   for k, v in client.used.items()):
                store.event("run", "budgets reached; resume with next stage")
                break
        run_stage(store, client, "report", opts)
    else:
        run_stage(store, client, stage, opts)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))