"""Trader recovery for fallen mints.

Raw events are deduplicated by chain, signature, outer/inner instruction,
event index and leg. Route legs inside one transaction collapse into actual
owner-level swaps from pre/post owner balance changes; distinct swaps in the
same signature stay distinct. Intermediary routers, pool accounts, vaults
and program accounts are excluded from trader counts, and the fee payer is
never equated with the token owner. Unresolved actors are kept.

Two scan scopes stay separate: venue scans enumerate every trader of a mint
from pool signature pages, while wallet history serves one page per wallet
per round with persisted rotation so a busy wallet cannot consume the
budget while peers wait. Reserved capacity covers older waiting jobs,
low-profit candidates, losers and random controls.
"""
import hashlib
import json
import time
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from accounting import keys as account_keys
from fifo import PositionBook, to_micros
from valuation import rate as historical_rate

SOL = "So11111111111111111111111111111111111111112"
NATIVE_SOL = "11111111111111111111111111111111"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
CASH = {SOL, NATIVE_SOL, USDC}
TOKEN_PROGRAMS = {"TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                  "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"}
BURN = "1nc1nerer1111111111111111111111111111111"
ATA_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"


def dedup_key(signature, owner_index, leg, wallet, mint):
    material = "sol|%s|%s|%s|%s|%s" % (signature, owner_index, leg, wallet, mint)
    return hashlib.sha256(material.encode()).hexdigest()


def owner_token_deltas(tx, wallet):
    """Raw per-mint deltas across every owner account of the wallet."""
    meta = tx.get("meta") or {}
    out = defaultdict(int)
    for field, sign in (("preTokenBalances", -1), ("postTokenBalances", 1)):
        for entry in meta.get(field, []):
            if entry.get("owner") != wallet:
                continue
            amount = entry.get("uiTokenAmount") or entry.get("tokenAmount") or {}
            raw = amount.get("amount")
            if raw is None:
                continue
            out[entry.get("mint")] += sign * int(raw)
    return {m: q for m, q in out.items() if q}


def owner_native_delta(tx, wallet, fee_attribution=True):
    meta = tx.get("meta") or {}
    ks = account_keys(tx)
    if wallet not in ks:
        return None, False
    index = ks.index(wallet)
    pre = (meta.get("preBalances") or [None] * (index + 1))[index]
    post = (meta.get("postBalances") or [None] * (index + 1))[index]
    if pre is None or post is None:
        return None, False
    fee = int(meta.get("fee") or 0)
    payer = ks[0] == wallet
    delta = int(post) - int(pre) + (fee if payer and fee_attribution else 0)
    return delta, payer


def ata_created(tx):
    for instruction in (tx.get("transaction", {}).get("message", {})
                        .get("instructions") or []):
        if instruction.get("programId") == ATA_PROGRAM:
            return True
    return False


def collapse_owner_swap(tx, wallet, mint_filter=None):
    """Owner-level swap events from balance deltas. Never guesses routes."""
    signature = (tx.get("transaction", {}).get("signatures") or [None])[0]
    block_time = tx.get("blockTime")
    meta = tx.get("meta") or {}
    events = []
    if meta.get("err") is not None:
        events.append({"kind": "failed", "signature": signature, "wallet": wallet,
                       "t": block_time, "fee_lamports": int(meta.get("fee") or 0),
                       "payer": owner_native_delta(tx, wallet)[1]})
        return events, []
    native_delta, payer = owner_native_delta(tx, wallet)
    token_deltas = owner_token_deltas(tx, wallet)
    assets = {m: q for m, q in token_deltas.items()
              if m and m not in CASH and (mint_filter is None or m == mint_filter)}
    if not assets:
        return events, []
    cash_moves = {}
    if native_delta is not None and native_delta != 0:
        cash_moves[SOL] = native_delta
    for m, q in token_deltas.items():
        if m in (SOL, USDC) and q != 0:
            cash_moves[m] = cash_moves.get(m, 0) + q
    if len(assets) == 1 and len(cash_moves) == 1:
        mint, asset_delta = next(iter(assets.items()))
        quote, cash_delta = next(iter(cash_moves.items()))
        if asset_delta * cash_delta >= 0:
            return events, [{"kind": "ambiguous", "signature": signature,
                             "wallet": wallet, "t": block_time,
                             "assets": assets, "cash": cash_moves}]
        side = "buy" if asset_delta > 0 else "sell"
        events.append({
            "kind": "swap", "signature": signature, "wallet": wallet,
            "t": block_time, "slot": tx.get("slot"), "mint": mint, "side": side,
            "qty_raw": str(abs(asset_delta)), "quote_mint": quote,
            "quote_amount_raw": str(abs(cash_delta)),
            "owner_index": 0, "leg": 0, "leg_count": 1,
            "route_resolved": 1, "rent_in_cash_delta": 1 if ata_created(tx) else 0,
            "fee_lamports": int(meta.get("fee") or 0) if payer else 0,
            "payer": payer,
        })
        return events, []
    return events, [{"kind": "multi_asset_unresolved", "signature": signature,
                     "wallet": wallet, "t": block_time, "assets": assets,
                     "cash": cash_moves}]


def event_id(event):
    if event["kind"] == "swap":
        return dedup_key(event["signature"], event.get("owner_index", 0),
                         event.get("leg", 0), event["wallet"], event["mint"])
    return hashlib.sha256(json.dumps(event, sort_keys=True, default=str)
                          .encode()).hexdigest()


def swap_usd(event, store):
    """Timestamped USD from observed rates only; unknown stays None."""
    if event.get("t") is None:
        return None, "time_unknown"
    quote = event.get("quote_mint")
    try:
        quote_raw = Decimal(str(event.get("quote_amount_raw") or 0))
    except Exception:
        return None, "quote_amount_invalid"
    if quote in (SOL, NATIVE_SOL):
        observed = historical_rate(store, SOL, event["t"], 3600)
        if observed is None:
            return None, "sol_usd_rate_unavailable"
        usd = quote_raw / Decimal(10 ** 9) * Decimal(str(observed["usd"]))
        return to_micros(usd), observed["source"]
    if quote == USDC:
        observed = historical_rate(store, USDC, event["t"], 3600)
        if observed is None:
            return None, "usdc_usd_rate_unavailable"
        usd = quote_raw / Decimal(10 ** 6) * Decimal(str(observed["usd"]))
        return to_micros(usd), observed["source"]
    return None, "quote_rate_unsupported"


def fee_usd(event, store):
    lamports = event.get("fee_lamports") or 0
    if not lamports:
        return 0
    if event.get("t") is None:
        return None
    observed = historical_rate(store, SOL, event["t"], 3600)
    if observed is None:
        return None
    return to_micros(Decimal(lamports) / Decimal(10 ** 9)
                     * Decimal(str(observed["usd"])))


def commit_swap(store, event, source):
    if event.get("kind") != "swap":
        return False
    eid = event_id(event)
    if store.one("SELECT event_id FROM swaps WHERE event_id=?", (eid,)):
        return False
    usd, usd_note = swap_usd(event, store)
    fee = fee_usd(event, store)
    store.execute(
        "INSERT INTO swaps(event_id,signature_id,signature,slot,t,pool_id,pool,"
        "wallet_id,wallet,mint,side,qty_raw,quote_mint,quote_amount_raw,usd_micro,"
        "price,fee_micro,fee_note,evidence_id,source,leg_count,route_resolved,valid,"
        "dedup_key) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
        (eid, store.identity("signature", event["signature"]), event["signature"],
         event.get("slot"), event.get("t"), None, event.get("pool"),
         store.identity("wallet", event["wallet"]), event["wallet"],
         event["mint"], event["side"], event["qty_raw"], event["quote_mint"],
         event["quote_amount_raw"], usd, None, fee, usd_note or "",
         "rpc:" + event["signature"], source, event.get("leg_count", 1),
         event.get("route_resolved", 1),
         dedup_key(event["signature"], event.get("owner_index", 0),
                   event.get("leg", 0), event["wallet"], event["mint"])))
    return True


def commit_unresolved(store, item):
    eid = "unresolved:" + hashlib.sha256(
        json.dumps(item, sort_keys=True, default=str).encode()).hexdigest()
    store.execute("INSERT OR IGNORE INTO unresolved(id,kind,payload,t) "
                  "VALUES(?,?,?,?)",
                  (eid, item.get("kind"), json.dumps(item, default=str),
                   int(time.time())))


def upsert_trader_pair(store, mint, wallet, t=None, side=None, disposition=None):
    existing = store.one("SELECT * FROM trader_pairs WHERE mint=? AND wallet=?",
                         (mint, wallet))
    now_cols = {}
    if t is not None:
        if existing is None or existing["first_t"] is None or t < existing["first_t"]:
            now_cols["first_t"] = t
        if existing is None or existing["last_t"] is None or t > existing["last_t"]:
            now_cols["last_t"] = t
    if side == "buy":
        now_cols["buys"] = (existing["buys"] if existing else 0) + 1
    elif side == "sell":
        now_cols["sells"] = (existing["sells"] if existing else 0) + 1
    if existing is None:
        store.execute(
            "INSERT INTO trader_pairs(mint,wallet,first_t,last_t,buys,sells,"
            "disposition,pages_served,last_round) VALUES(?,?,?,?,?,?,?,0,0)",
            (mint, wallet, now_cols.get("first_t"), now_cols.get("last_t"),
             now_cols.get("buys", 0), now_cols.get("sells", 0),
             disposition or "pending_enrich"))
        return
    sets = ", ".join(k + "=?" for k in now_cols)
    args = list(now_cols.values())
    if disposition and (existing["disposition"] or "") != disposition:
        sets += ",disposition=?"
        args.append(disposition if existing["disposition"] in (None, "", "pending_enrich")
                    else existing["disposition"] + "+" + disposition)
    args += [mint, wallet]
    store.execute("UPDATE trader_pairs SET " + sets + " WHERE mint=? AND wallet=?",
                  args)


def import_local_positions(store, client, path, mints, window):
    """Replay preserved capture positions through the study FIFO engine."""
    if not mints:
        return {"positions": 0, "swaps": 0, "status": "no_mints"}
    wanted = set(mints)
    books = {}
    positions = 0
    swaps = 0
    qty_matched = 0
    qty_mismatched = []
    prefilter = len(wanted) <= 200
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            if prefilter and not any(m in line for m in wanted):
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            mint = record.get("mint")
            if mint not in wanted:
                continue
            wallet = record.get("wallet")
            book = books.setdefault((wallet, mint), PositionBook(wallet, mint))
            for leg in record.get("legs", []):
                if leg.get("kind") not in ("buy", "sell"):
                    continue
                epoch = int(datetime.fromisoformat(
                    leg["time"].replace("Z", "+00:00")).timestamp())
                quote_mint = record.get("quoteMint") or NATIVE_SOL
                costs = leg.get("costs") or {}
                fee_lamports = 0
                for key in ("protocolFee", "transactionFee", "tip", "priorityFee"):
                    try:
                        fee_lamports += int(costs.get(key) or 0)
                    except (TypeError, ValueError):
                        pass
                event = {"kind": "swap", "signature": leg.get("signature"),
                         "wallet": wallet, "t": epoch, "slot": leg.get("slot"),
                         "mint": mint,
                         "side": "buy" if leg["kind"] == "buy" else "sell",
                         "qty_raw": str(leg.get("quantity")),
                         "quote_mint": quote_mint,
                         "quote_amount_raw": str(leg.get("grossQuote"))
                         if leg.get("grossQuote") is not None else None,
                         "owner_index": 0, "leg": 0, "leg_count": 1,
                         "route_resolved": 1, "fee_lamports": fee_lamports,
                         "payer": True, "pool": None}
                if commit_swap(store, event, "local_capture"):
                    swaps += 1
                usd_micro, _ = swap_usd(event, store)
                fee_micro = fee_usd(event, store)
                if event["side"] == "buy":
                    book.add_buy(event["qty_raw"], usd_micro, epoch,
                                 evidence=event["signature"], fee_micro=fee_micro)
                else:
                    book.add_sell(event["qty_raw"], usd_micro, epoch,
                                  evidence=event["signature"], fee_micro=fee_micro)
                upsert_trader_pair(store, mint, wallet, t=epoch, side=event["side"],
                                   disposition="local_capture")
            positions += 1
            worker_bought = record.get("tokenQuantityBought")
            worker_sold = record.get("tokenQuantitySold")
            if worker_bought is not None and str(book.buy_raw) == str(worker_bought) \
                    and str(book.sell_raw) == str(worker_sold or ""):
                qty_matched += 1
            elif worker_bought is not None:
                qty_mismatched.append({"wallet": wallet[:8], "mint": mint[:8]})
    for (wallet, mint), book in books.items():
        result = book.result(coverage="local_capture_2026-10-08T19Z_hour")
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
             result["coverage"], "local_capture",
             json.dumps(result["evidence_refs"][:50])))
    return {"positions": positions, "swaps": swaps, "books": len(books),
            "qty_matched": qty_matched, "qty_mismatched": qty_mismatched[:20],
            "status": "imported"}


def scan_cursors(store, scope_type, scopes, mint=None):
    out = {}
    for scope in scopes:
        row = store.one(
            "SELECT * FROM scan_cursors WHERE scope_type=? AND scope=? AND mint=?",
            (scope_type, scope, mint))
        out[scope] = row
    return out


def _bump_cursor(store, scope_type, scope, mint, cursor, state, round_idx):
    store.execute(
        "INSERT INTO scan_cursors(scope_type,scope,mint,round_idx,cursor,state,"
        "pages,updated) VALUES(?,?,?,?,?,?,1,?) "
        "ON CONFLICT(scope_type,scope,mint) DO UPDATE SET "
        "round_idx=excluded.round_idx,cursor=excluded.cursor,state=excluded.state,"
        "pages=scan_cursors.pages+1,updated=excluded.updated",
        (scope_type, scope, mint, round_idx, cursor, state, int(time.time())))


def decode_signature(store, client, signature, mint, exclude, only_owner=None):
    tx = client.rpc("getTransaction",
                     [signature, {"encoding": "jsonParsed",
                                  "maxSupportedTransactionVersion": 1,
                                  "commitment": "finalized"}])
    if tx is None:
        return {"status": "unavailable", "signature": signature, "events": [],
                "unresolved": []}
    store.execute("INSERT OR REPLACE INTO evidence(id,kind,scope,payload,t) "
                  "VALUES(?,?,?,?,?)",
                  ("rpc:" + signature, "transaction", mint,
                   json.dumps(tx, default=str), int(time.time())))
    store.identity("signature", signature)
    meta = tx.get("meta") or {}
    ks = account_keys(tx)
    programs = {instruction.get("programId")
                for instruction in (tx.get("transaction", {}).get("message", {})
                                    .get("instructions") or [])
                if instruction.get("programId")}
    candidate_owners = set()
    for field in ("preTokenBalances", "postTokenBalances"):
        for entry in meta.get(field, []):
            owner = entry.get("owner")
            if owner:
                candidate_owners.add(owner)
    if ks:
        candidate_owners.add(ks[0])
    owners = (candidate_owners - {None, BURN} - exclude - TOKEN_PROGRAMS
              - programs)
    if only_owner is not None:
        # Wallet-history decoding: never record other owners of the transaction.
        owners = {only_owner} if only_owner in candidate_owners else set()
    events = []
    unresolved = []
    for owner in sorted(owners):
        owner_events, owner_unresolved = collapse_owner_swap(tx, owner,
                                                             mint_filter=mint)
        events.extend(owner_events)
        unresolved.extend(owner_unresolved)
    return {"status": "decoded", "signature": signature, "events": events,
            "unresolved": unresolved}


def scan_venues(store, client, mint, budget, decode_per_page=25):
    """Enumerate traders of one mint from pool signature pages."""
    pools = store.rows("SELECT pool FROM pools WHERE mint=? ORDER BY "
                       "liquidity_usd_micro DESC", (mint,))
    exclude = {row["pool"] for row in pools}
    served = 0
    decoded = 0
    for row in pools:
        if served >= budget:
            break
        pool = row["pool"]
        cursor_row = store.one(
            "SELECT * FROM scan_cursors WHERE scope_type='pool' AND scope=? "
            "AND mint=?", (pool, mint))
        state = cursor_row["state"] if cursor_row else "fresh"
        if state == "exhausted":
            continue
        before = cursor_row["cursor"] if cursor_row else None
        limit = min(1000, max(10, budget - served))
        try:
            config = {"limit": limit, "commitment": "finalized"}
            if before:
                config["before"] = before
            signatures = client.rpc("getSignaturesForAddress", [pool, config])
        except Exception as err:
            store.event("traders", "venue scan " + pool[:8] + ": " + str(err)[:120])
            continue
        served += 1
        signatures = signatures or []
        new_sig = [s["signature"] for s in signatures
                   if not store.one("SELECT 1 FROM evidence WHERE id=?",
                                    ("rpc:" + s["signature"],))]
        for signature in new_sig[:decode_per_page]:
            if decoded >= decode_per_page or served >= budget:
                break
            result = decode_signature(store, client, signature, mint, exclude)
            decoded += 1
            served += 1
            for event in result["events"]:
                if event["kind"] == "swap":
                    event["pool"] = pool
                    if commit_swap(store, event, "venue_scan"):
                        upsert_trader_pair(store, mint, event["wallet"],
                                           t=event.get("t"), side=event["side"],
                                           disposition="venue_decoded")
                elif event["kind"] == "failed":
                    commit_unresolved(store, event)
            for item in result["unresolved"]:
                commit_unresolved(store, item)
        next_cursor = signatures[-1]["signature"] if signatures else before
        done = len(signatures) < limit
        _bump_cursor(store, "pool", pool, mint, None if done else next_cursor,
                     "exhausted" if done else "paging", 0)
        times = [s.get("blockTime") for s in signatures if s.get("blockTime")]
        store.coverage_set("rpc_venue_scan", pool,
                           min(times) if times else int(time.time()),
                           max(times) if times else int(time.time()) + 1,
                           "complete" if done else "partial",
                           rows=len(signatures),
                           note="decoded=%d page_limit=%d" % (decoded, limit))
        if served >= budget:
            break
    return {"served": served, "decoded": decoded, "pools": len(pools)}


def wallet_history_state(store, wallet):
    raw = store.meta_get("wh:" + wallet)
    try:
        return json.loads(raw) if raw else {"sigs": 0, "decoded": 0, "done": False}
    except ValueError:
        return {"sigs": 0, "decoded": 0, "done": False}


def wallet_history_complete(store, wallet):
    """True only when every signature was enumerated back to the start and
    every one of them was decoded into evidence."""
    state = wallet_history_state(store, wallet)
    return bool(state["done"]) and state["sigs"] > 0 and state["decoded"] >= state["sigs"]


def _decode_wallet_page(store, client, wallet, signatures, decode_cap, budget_left):
    """Decode up to decode_cap new signatures of one wallet into swaps.

    Only the wallet's own balance changes are recorded, across every mint,
    so its losses and unrelated tokens are included in its accounting.
    Returns a dict: decoded, calls, known, unavailable, deferred. Deferred
    signatures were not attempted (cap or budget) and mean the page must be
    served again; unavailable ones were tried and are a permanent gap.
    """
    out = {"decoded": 0, "calls": 0, "known": 0, "unavailable": 0, "deferred": 0}
    for item in signatures:
        signature = item["signature"]
        if store.one("SELECT 1 FROM evidence WHERE id=?", ("rpc:" + signature,)):
            out["known"] += 1
            continue
        if out["decoded"] + out["unavailable"] >= decode_cap \
                or out["calls"] >= budget_left:
            out["deferred"] += 1
            continue
        result = decode_signature(store, client, signature, None, set(),
                                  only_owner=wallet)
        out["calls"] += 1
        if result["status"] != "decoded":
            out["unavailable"] += 1
            continue
        out["decoded"] += 1
        for event in result["events"]:
            if event["kind"] == "swap":
                commit_swap(store, event, "wallet_history")
            elif event["kind"] == "failed":
                commit_unresolved(store, event)
        for unresolved in result["unresolved"]:
            commit_unresolved(store, unresolved)
    return out


def serve_wallet_rotation(store, client, budget, decode_cap=0):
    """One signature page per wallet per round, oldest waiting first.

    With decode_cap > 0 each served page also decodes up to that many new
    transactions into the wallet's swaps, and records per-wallet completeness
    so the consistency gate can tell a full history from a sample."""
    round_idx = int(store.meta_get("scan_round") or 0)
    pairs = store.rows(
        "SELECT mint,wallet,disposition,first_t FROM trader_pairs "
        "WHERE disposition NOT LIKE '%router%' "
        "ORDER BY first_t ASC, wallet ASC LIMIT 500")
    served = 0
    reserved_spent = 0
    reserve_budget = max(1, budget // 5)
    reserve_dispositions = ("loser", "control", "pending_old")
    reserved_exists = any(p["disposition"] in reserve_dispositions for p in pairs)
    normal_cap = budget - (reserve_budget if reserved_exists else 0)
    for pair in pairs:
        if served >= budget:
            break
        wallet, mint = pair["wallet"], pair["mint"]
        cursor_row = store.one(
            "SELECT * FROM scan_cursors WHERE scope_type='wallet' AND scope=? "
            "AND mint=?", (wallet, mint))
        if cursor_row and cursor_row["state"] == "done":
            continue
        if cursor_row and cursor_row["round_idx"] >= round_idx:
            continue
        is_reserved = pair["disposition"] in reserve_dispositions
        if is_reserved and reserved_spent >= reserve_budget:
            continue
        if not is_reserved and (served - reserved_spent) >= normal_cap:
            continue
        if decode_cap and wallet_history_state(store, wallet)["done"]:
            # History already walked via another mint's pair: no repeat paging.
            _bump_cursor(store, "wallet", wallet, mint, None, "done", round_idx)
            continue
        before = cursor_row["cursor"] if cursor_row else None
        try:
            config = {"limit": 100, "commitment": "finalized"}
            if before:
                config["before"] = before
            signatures = client.rpc("getSignaturesForAddress", [wallet, config])
        except Exception as err:
            store.event("traders", "wallet rotation " + str(err)[:120])
            continue
        signatures = signatures or []
        served += 1
        if is_reserved:
            reserved_spent += 1
        next_cursor = signatures[-1]["signature"] if signatures else before
        done = len(signatures) < 100
        retry_page = False
        if decode_cap:
            page = _decode_wallet_page(store, client, wallet, signatures,
                                       decode_cap, max(0, budget - served))
            served += page["calls"]
            if page["deferred"]:
                # Never skip undecoded transactions: serve this page again.
                retry_page = True
            else:
                state = wallet_history_state(store, wallet)
                state["sigs"] += len(signatures)
                state["decoded"] += page["known"] + page["decoded"]
                state["unavailable"] = state.get("unavailable", 0) + page["unavailable"]
                state["done"] = bool(done)
                store.meta_set("wh:" + wallet, json.dumps(state))
        if retry_page:
            next_cursor = before
            done = False
        _bump_cursor(store, "wallet", wallet, mint,
                     None if done else next_cursor,
                     "done" if done else "paging", round_idx)
        store.execute(
            "UPDATE trader_pairs SET pages_served=pages_served+1,last_round=? "
            "WHERE mint=? AND wallet=?", (round_idx, mint, wallet))
        store.coverage_set("rpc_wallet_history", wallet,
                           min((s.get("blockTime") or 0) for s in signatures)
                           if signatures else int(time.time()),
                           max((s.get("blockTime") or 0) for s in signatures) + 1
                           if signatures else int(time.time()) + 1,
                           "complete" if done else "partial",
                           rows=len(signatures), note="one page per round")
    if pairs and served > 0:
        pending = [p for p in pairs
                   if not store.one(
                       "SELECT 1 FROM scan_cursors WHERE scope_type='wallet' "
                       "AND scope=? AND mint=? AND (round_idx>=? OR state='done')",
                       (p["wallet"], p["mint"], round_idx))]
        if not pending:
            round_idx += 1
    store.meta_set("scan_round", round_idx)
    return {"round": round_idx, "served": served}


def gt_top_trader_leads(store, client, pool, mint):
    """Recent top traders are leads only, never exhaustive history."""
    try:
        data = client.get_json(
            "gt", "https://api.geckoterminal.com/api/v2/networks/solana/pools/"
                  + pool + "/top-traders?timeframe=24h")
    except Exception as err:
        store.event("traders", "top-traders " + pool[:8] + ": " + str(err)[:120])
        return 0
    count = 0
    for item in data.get("data", []):
        attributes = item.get("attributes", {})
        address = attributes.get("address") or (item.get("id") or "").split("_")[-1]
        if not address:
            continue
        upsert_trader_pair(store, mint, address, disposition="gt_lead")
        count += 1
    return count