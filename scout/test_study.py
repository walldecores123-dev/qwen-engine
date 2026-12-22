import datetime
import os
import tempfile
import json
import time
import unittest
from unittest import mock

import coverageq
import discovery
import prices
import study
import traders
import window
from fifo import USD_MICROS
from studystore import StudyStore
from studyclient import Blocked, Deferred, StudyClient
from valuation import record as record_price

MINT_A = "GQD8RSBqZL1B56d471UZqLGzSpmy6XYESHYSacjpump"
MINT_B = "6wprF6SwCmYvMtCQrJtZyYyYyYyYyYyYyYyYyYyYypump"
MINT_C = "4k3Dyjzvzp8eMZWUXbBCjEvwSkkk59S5iCNLY3QrkX6R"
WALLET = "7AmdvMT7nHCALCNqj8Ek2toEAXaToCjqB7c6fDGiorX4"
SOL = "So11111111111111111111111111111111111111112"


def tok(mint, amount, owner, index, decimals=6):
    return {"mint": mint, "owner": owner, "accountIndex": index,
            "uiTokenAmount": {"amount": str(amount), "decimals": decimals}}


def make_tx(sig, keys, pre_sol, post_sol, pre_tok, post_tok, fee=10000, err=None,
            t=1000, slot=454642310):
    return {
        "slot": slot, "blockTime": t,
        "transaction": {"signatures": [sig],
                        "message": {"accountKeys": list(keys), "instructions": []}},
        "meta": {"err": err, "fee": fee, "preBalances": list(pre_sol),
                 "postBalances": list(post_sol), "preTokenBalances": list(pre_tok),
                 "postTokenBalances": list(post_tok)},
    }


class WindowTests(unittest.TestCase):
    def test_freeze_three_calendar_months(self):
        now = datetime.datetime(2026, 12, 18, 7, 30, tzinfo=datetime.timezone.utc)
        start, end = window.freeze(now)
        self.assertEqual(window.to_iso(start), "2026-09-18T07:30:00Z")
        self.assertEqual(window.to_iso(end), "2026-12-18T07:30:00Z")

    def test_month_end_clamp(self):
        now = datetime.datetime(2026, 5, 31, 12, 0, tzinfo=datetime.timezone.utc)
        start, _ = window.freeze(now)
        self.assertEqual(window.to_iso(start), "2026-02-28T12:00:00Z")

    def test_window_persisted_across_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.db")
            store = StudyStore(path)
            first = study.stage_init(store, None, {})
            store.db.close()
            store = StudyStore(path)
            second = study.stage_init(store, None, {})
            self.assertEqual(first["start"], second["start"])
            self.assertEqual(first["end"], second["end"])
            self.assertTrue(second["resumed"])
            store.db.close()


class CoverageQueueTests(unittest.TestCase):
    def test_daily_intervals_consecutive(self):
        start = 1790000000
        end = start + 10 * 86400 + 3600
        intervals = coverageq.daily_intervals(start, end)
        self.assertEqual(intervals[0][0], start)
        self.assertEqual(intervals[-1][1], end)
        for (a1, b1), (a2, _) in zip(intervals, intervals[1:]):
            self.assertEqual(b1, a2)

    def test_gaps_and_dedupe(self):
        self.assertEqual(coverageq.gaps(0, 100, [(0, 20), (10, 40), (60, 80)]),
                         [(40, 60), (80, 100)])
        self.assertEqual(coverageq.gaps(0, 10, [(0, 10)]), [])

    def test_split(self):
        self.assertEqual(coverageq.split_interval(0, 10), ((0, 5), (5, 10)))

    def test_earliest_uncovered(self):
        store = StudyStore(":memory:")
        store.coverage_set("src", "prog", 0, 86400, "complete")
        store.coverage_set("src", "prog", 86400, 172800, "partial")
        # Partial coverage does not count as covered; the earliest uncovered
        # start is 86400 and the gap runs to the end of the range.
        self.assertEqual(
            coverageq.earliest_uncovered(store, "src", "prog", 0, 3 * 86400),
            (86400, 259200))
        store.coverage_set("src", "prog", 86400, 172800, "complete")
        self.assertEqual(
            coverageq.earliest_uncovered(store, "src", "prog", 0, 3 * 86400),
            (172800, 259200))


class CollapseTests(unittest.TestCase):
    def test_buy_collapse(self):
        tx = make_tx("sig1", [WALLET, "pool"], [5_000_000_000, 0],
                     [4_997_990_000, 0], [],
                     [tok(MINT_A, 1000, WALLET, 1)])
        events, unresolved = traders.collapse_owner_swap(tx, WALLET, MINT_A)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["side"], "buy")
        self.assertEqual(events[0]["qty_raw"], "1000")
        self.assertEqual(events[0]["quote_amount_raw"], "2000000")
        self.assertEqual(unresolved, [])

    def test_sell_collapse(self):
        # Gross received 0.5 SOL; the 10000-lamport fee is deducted from it.
        tx = make_tx("sig2", [WALLET, "pool"],
                     [1_000_000_000, 0], [1_499_990_000, 0],
                     [tok(MINT_A, 1000, WALLET, 1)], [])
        events, _ = traders.collapse_owner_swap(tx, WALLET, MINT_A)
        self.assertEqual(events[0]["side"], "sell")
        self.assertEqual(events[0]["quote_amount_raw"], "500000000")

    def test_route_legs_collapse_to_one_owner_swap(self):
        tx = make_tx("sig3", [WALLET, "pool"], [5_000_000_000, 0],
                     [4_995_980_000, 0], [],
                     [tok(MINT_A, 600, WALLET, 1), tok(MINT_A, 400, WALLET, 2)])
        events, unresolved = traders.collapse_owner_swap(tx, WALLET, MINT_A)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["qty_raw"], "1000")
        self.assertEqual(events[0]["route_resolved"], 1)

    def test_distinct_swaps_same_signature_kept_as_evidence(self):
        tx = make_tx("sig4", [WALLET, "pool"], [9_000_000_000, 0],
                     [8_995_000_000, 0], [],
                     [tok(MINT_A, 1000, WALLET, 1), tok(MINT_B, 2000, WALLET, 2)])
        events, unresolved = traders.collapse_owner_swap(tx, WALLET)
        self.assertEqual(events, [])
        self.assertEqual(len(unresolved), 1)
        self.assertEqual(unresolved[0]["kind"], "multi_asset_unresolved")

    def test_failed_transaction_cost_only(self):
        tx = make_tx("sig5", [WALLET, "pool"], [5_000_000_000, 0],
                     [4_999_990_000, 0], [], [], err={"InstructionError": [0, {}]},
                     fee=10000)
        events, _ = traders.collapse_owner_swap(tx, WALLET, MINT_A)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "failed")
        self.assertEqual(events[0]["fee_lamports"], 10000)

    def test_pool_account_excluded_from_traders(self):
        pool = "4sJTpNb8yQthAaq3ixM3fxohG71kytBB6BF1nrwLR2Mi"
        tx = make_tx("sig6", [WALLET, pool],
                     [5_000_000_000, 1_000_000], [4_997_990_000, 3_000_000],
                     [tok(MINT_A, 1001000, pool, 2)],
                     [tok(MINT_A, 1000000, pool, 2),
                      tok(MINT_A, 1000, WALLET, 1)])
        store = StudyStore(":memory:")

        class C:
            def rpc(self, method, params):
                return tx

        result = traders.decode_signature(store, C(), "sig6", MINT_A, {pool})
        wallets = {event["wallet"] for event in result["events"]}
        self.assertEqual(wallets, {WALLET})

    def test_dedup_key_components(self):
        base = traders.dedup_key("sig", 0, 0, WALLET, MINT_A)
        self.assertNotEqual(base, traders.dedup_key("sig", 1, 0, WALLET, MINT_A))
        self.assertNotEqual(base, traders.dedup_key("sig", 0, 1, WALLET, MINT_A))
        self.assertNotEqual(base, traders.dedup_key("sig", 0, 0, "other", MINT_A))
        self.assertEqual(base, traders.dedup_key("sig", 0, 0, WALLET, MINT_A))


class DedupAndRestartTests(unittest.TestCase):
    def setUp(self):
        self.store = StudyStore(":memory:")
        record_price(self.store, SOL, 1000, "0.01", "fixture")

    def event(self, sig="sigA", t=1000, side="buy", qty="1000", lamports="2000000"):
        return {"kind": "swap", "signature": sig, "wallet": WALLET, "t": t,
                "slot": 454642310, "mint": MINT_A, "side": side, "qty_raw": qty,
                "quote_mint": SOL, "quote_amount_raw": lamports,
                "owner_index": 0, "leg": 0, "leg_count": 1, "route_resolved": 1,
                "fee_lamports": 10000, "payer": True, "pool": "poolA"}

    def test_duplicate_page_commits_once(self):
        self.assertTrue(traders.commit_swap(self.store, self.event(), "venue"))
        self.assertFalse(traders.commit_swap(self.store, self.event(), "venue"))
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM swaps")["n"], 1)

    def test_same_signature_distinct_legs_kept(self):
        first_key = traders.dedup_key("sigB", 0, 0, WALLET, MINT_A)
        second_key = traders.dedup_key("sigB", 0, 1, WALLET, MINT_A)
        self.assertNotEqual(first_key, second_key)

    def test_restart_preserves_state(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.db")
            store = StudyStore(path)
            record_price(store, SOL, 1000, "0.01", "fixture")
            traders.commit_swap(store, self.event(), "venue")
            store.coverage_set("src", "prog", 0, 86400, "complete")
            store.db.close()
            store = StudyStore(path)
            self.assertEqual(store.one("SELECT COUNT(*) n FROM swaps")["n"], 1)
            self.assertEqual(store.one("SELECT COUNT(*) n FROM positions")["n"], 0)
            store.db.close()

    def test_missing_basis_sell_only_null(self):
        traders.commit_swap(self.store, self.event(side="sell", qty="500",
                                                   lamports="9000000"), "venue")
        study.stage_account(self.store, None, {})
        row = self.store.one("SELECT * FROM positions WHERE mint=?", (MINT_A,))
        self.assertIsNone(row["realized_micro"])
        self.assertEqual(row["open_raw"], "0")

    def test_cross_pool_migration_single_position(self):
        # Mission fixture in lamports at an observed 0.01 USD/SOL rate:
        # buy 100000 units for $400, sell 75000 for $900 across two pools.
        record_price(self.store, SOL, 1000, "0.01", "fixture")
        buy = self.event(sig="sigC", t=1000, side="buy", qty="100000",
                         lamports="40000000000000")
        buy["pool"] = "poolA"
        sell = self.event(sig="sigD", t=2000, side="sell", qty="75000",
                          lamports="90000000000000")
        sell["pool"] = "poolB"
        traders.commit_swap(self.store, buy, "venue")
        traders.commit_swap(self.store, sell, "venue")
        study.stage_account(self.store, None, {})
        row = self.store.one("SELECT * FROM positions WHERE mint=?", (MINT_A,))
        self.assertIsNotNone(row)
        self.assertEqual(row["buy_raw"], "100000")
        self.assertEqual(row["sell_raw"], "75000")
        self.assertEqual(row["realized_micro"], 600 * USD_MICROS)
        self.assertEqual(row["open_raw"], "25000")


class RotationFairnessTests(unittest.TestCase):
    class FakeClient:
        def __init__(self, sizes):
            self.sizes = sizes
            self.calls = []

        def rpc(self, method, params):
            self.calls.append((method, params[0]))
            size = self.sizes.get(params[0], 100)
            import zlib
            tag = zlib.crc32(params[0].encode()) % 99991
            return [{"signature": "s%d_%d" % (tag, i),
                     "blockTime": 1790000000 + i} for i in range(size)]

    def test_five_wallets_one_page_each(self):
        store = StudyStore(":memory:")
        wallets = ["w%d" % i for i in range(5)]
        for i, wallet in enumerate(wallets):
            store.execute(
                "INSERT INTO trader_pairs(mint,wallet,first_t,disposition) "
                "VALUES(?,?,?,'pending_enrich')",
                (MINT_A, wallet, 1790000000 + i))
        sizes = {w: 10 for w in wallets}
        sizes["w2"] = 1000
        client = self.FakeClient(sizes)
        result = traders.serve_wallet_rotation(store, client, budget=5)
        self.assertEqual(result["served"], 5)
        rows = store.rows("SELECT wallet,pages_served,last_round FROM trader_pairs "
                          "ORDER BY wallet")
        for row in rows:
            self.assertEqual(row["pages_served"], 1)
        cursors = store.rows("SELECT scope,pages FROM scan_cursors "
                             "WHERE scope_type='wallet'")
        self.assertEqual(len(cursors), 5)
        for cursor in cursors:
            self.assertEqual(cursor["pages"], 1)

    def test_busy_wallet_never_consumes_round(self):
        store = StudyStore(":memory:")
        wallets = ["b%d" % i for i in range(5)]
        for i, wallet in enumerate(wallets):
            store.execute(
                "INSERT INTO trader_pairs(mint,wallet,first_t,disposition) "
                "VALUES(?,?,?,'pending_enrich')",
                (MINT_A, wallet, 1790000000 + i * 100))
        sizes = {w: 5 for w in wallets}
        sizes[wallets[0]] = 1000
        client = self.FakeClient(sizes)
        traders.serve_wallet_rotation(store, client, budget=5)
        served = store.rows("SELECT wallet,pages_served FROM trader_pairs")
        self.assertEqual(sum(r["pages_served"] for r in served), 5)
        for row in served:
            self.assertLessEqual(row["pages_served"], 1)


class QuotaTests(unittest.TestCase):
    def test_run_budget_per_client(self):
        store = StudyStore(":memory:")
        client = StudyClient(store)
        client.policies["gt"] = (999999, 2, 100)
        client.admit("gt")
        client.admit("gt")
        with self.assertRaises(Deferred):
            client.admit("gt")

    def test_daily_budget_persisted(self):
        store = StudyStore(":memory:")
        client = StudyClient(store)
        client.policies["gt"] = (999999, 100, 1)
        client.admit("gt")
        other = StudyClient(store)
        other.policies["gt"] = (999999, 100, 1)
        with self.assertRaises(Deferred):
            other.admit("gt")


class DiscoveryClassificationTests(unittest.TestCase):
    def test_classification_rules(self):
        store = StudyStore(":memory:")
        discovery._upsert_token(store, discovery.USDC)
        self.assertEqual(store.one("SELECT COUNT(*) n FROM tokens")["n"], 0)
        discovery._upsert_token(store, MINT_A, symbol="GAMBL")
        plain = "5tYM9Mj4" + "coin" * 7
        lp = "9oxWMhM4" + "Pack" + "receipt" * 3
        other = "3XyZ" + "abcdefgh" * 3 + "jkmn"
        self.assertTrue(discovery.mint_valid(plain))
        self.assertTrue(discovery.mint_valid(lp))
        self.assertTrue(discovery.mint_valid(other))
        discovery._upsert_token(store, plain, symbol="USDS")
        discovery._upsert_token(store, lp, symbol="PACK-LP")
        discovery._upsert_token(store, other, symbol="TESTCOIN")
        counts = discovery.classify(store)
        self.assertEqual(counts["excluded"], 2)
        self.assertEqual(counts["memecoin_evidence"], 1)
        self.assertEqual(counts["unclassified"], 1)
        row = store.one("SELECT classification FROM tokens WHERE mint=?", (MINT_A,))
        self.assertEqual(row["classification"], "memecoin_evidence")

    def test_invalid_mints_rejected(self):
        store = StudyStore(":memory:")
        self.assertFalse(discovery._upsert_token(store, "not-a-mint"))
        self.assertFalse(discovery._upsert_token(store, None))
        self.assertEqual(store.one("SELECT COUNT(*) n FROM tokens")["n"], 0)

    def test_first_trade_keeps_earliest(self):
        store = StudyStore(":memory:")
        discovery._upsert_token(store, MINT_A, first_trade=500,
                                first_trade_slot=10)
        discovery._upsert_token(store, MINT_A, first_trade=300,
                                first_trade_slot=5)
        row = store.one("SELECT first_trade,first_trade_slot FROM tokens "
                        "WHERE mint=?", (MINT_A,))
        self.assertEqual(row["first_trade"], 300)
        self.assertEqual(row["first_trade_slot"], 5)


class GtFeedDiscoveryTests(unittest.TestCase):
    """GeckoTerminal pool rows keep the base token in relationships."""

    @staticmethod
    def row(pool, mint, name="FOO / SOL", created="2026-12-01T00:00:00Z"):
        return {"id": "solana_" + pool,
                "attributes": {"name": name, "address": pool,
                               "pool_created_at": created},
                "relationships": {"base_token": {"data": {
                    "id": "solana_" + mint, "type": "token"}}}}

    def test_base_mint_from_relationships(self):
        self.assertEqual(discovery._pool_base_mint(self.row("P1", MINT_A)), MINT_A)
        self.assertIsNone(discovery._pool_base_mint({"attributes": {}}))
        self.assertEqual(discovery._pool_base_mint(
            {"attributes": {"base_token_address": MINT_C}}), MINT_C)

    def test_three_free_feeds_add_tokens_with_first_seen(self):
        class Client:
            def __init__(self):
                self.urls = []

            def get_json(self, provider, url):
                self.urls.append(url)
                if "new_pools" in url:
                    return {"data": [GtFeedDiscoveryTests.row("P2", MINT_C)]}
                if "trending_pools" in url:
                    return {"data": [GtFeedDiscoveryTests.row("P1", MINT_A)]}
                if "geckoterminal" in url:
                    return {"data": [GtFeedDiscoveryTests.row("P1", MINT_A)]}
                return []

        store = StudyStore(":memory:")
        client = Client()
        result = discovery.live_discovery(store, client, window=(1790000000, 1798000000))
        self.assertEqual(result["gt_mints"], 3)
        self.assertEqual(result["gt_new"], 2)
        sources = {r["mint"]: r["launch_source"] for r in
                   store.rows("SELECT mint,launch_source FROM tokens")}
        self.assertIn("gt_pool_list", sources[MINT_A])
        self.assertIn("gt_trending", sources[MINT_A])
        self.assertEqual(sources[MINT_C], "gt_new_pools")
        evidence = json.loads(store.one(
            "SELECT classification_evidence e FROM tokens WHERE mint=?",
            (MINT_A,))["e"])
        self.assertTrue(evidence["first_seen"])
        self.assertEqual(evidence["symbol"], "FOO")
        self.assertTrue(any("new_pools" in u for u in client.urls))


class HeliusRoutingTests(unittest.TestCase):
    def make(self, blocked=False):
        store = StudyStore(":memory:")
        client = StudyClient(store)
        calls = []

        def fake(provider, url, body=None, headers=None, timeout=40, cost=1,
                 attempts=3):
            calls.append((provider, url))
            if blocked and provider == "helius":
                client._record_block("helius", "HTTP 401 access denied")
                raise Blocked("helius HTTP 401")
            return {"result": [{"signature": "s"}]}

        client.request = fake
        return store, client, calls

    def test_keyed_calls_use_helius(self):
        _, client, calls = self.make()
        with mock.patch.dict(os.environ, {"HELIUS_API_KEY": "abc123"}):
            client.rpc("getSignaturesForAddress", [WALLET, {"limit": 1}])
        self.assertEqual(calls[0][0], "helius")
        self.assertIn("api-key=abc123", calls[0][1])

    def test_no_key_uses_public(self):
        _, client, calls = self.make()
        env = {k: v for k, v in os.environ.items() if k != "HELIUS_API_KEY"}
        with mock.patch.dict(os.environ, env, clear=True):
            client.rpc("getSlot", [])
        self.assertEqual(calls[0][0], "rpcpub")

    def test_rejected_key_falls_back_once_and_is_not_logged(self):
        store, client, calls = self.make(blocked=True)
        with mock.patch.dict(os.environ, {"HELIUS_API_KEY": "topsecret"}):
            client.rpc("getSlot", [])
            client.rpc("getSlot", [])
        self.assertEqual([c[0] for c in calls], ["helius", "rpcpub", "rpcpub"])
        dump = json.dumps(store.rows("SELECT * FROM events") +
                          store.rows("SELECT * FROM access"), default=str)
        self.assertNotIn("topsecret", dump)

    def test_helius_has_its_own_budget(self):
        store = StudyStore(":memory:")
        client = StudyClient(store)
        self.assertIn("helius", client.policies)
        client.policies["helius"] = (999999, 1, 100)
        client.admit("helius")
        with self.assertRaises(Deferred):
            client.admit("helius")


class WalletHistoryDecodeTests(unittest.TestCase):
    class HistClient:
        def __init__(self, sigs, txs):
            self.sigs, self.txs, self.calls = sigs, txs, []

        def rpc(self, method, params):
            self.calls.append(method)
            if method == "getSignaturesForAddress":
                return [{"signature": sg, "blockTime": t} for sg, t in self.sigs]
            return self.txs.get(params[0])

    def setUp(self):
        self.store = StudyStore(":memory:")
        record_price(self.store, SOL, 1000, "100", "fixture")
        self.store.execute(
            "INSERT INTO trader_pairs(mint,wallet,first_t,disposition) "
            "VALUES(?,?,?,'pending_enrich')", (MINT_A, WALLET, 1000))
        buy = make_tx("hb", [WALLET, "pool"], [5_000_000_000, 0],
                      [3_000_000_000, 0], [], [tok(MINT_A, 1000, WALLET, 1)],
                      fee=0, t=1000)
        sell = make_tx("hs", [WALLET, "pool"], [3_000_000_000, 0],
                       [6_000_000_000, 0], [tok(MINT_A, 1000, WALLET, 1)], [],
                       fee=0, t=1500)
        other = make_tx("hx", [WALLET, "pool"], [6_000_000_000, 0],
                        [5_000_000_000, 0], [], [tok(MINT_B, 7, WALLET, 2)],
                        fee=0, t=1700)
        self.txs = {"hb": buy, "hs": sell, "hx": other}
        self.sigs = [("hx", 1700), ("hs", 1500), ("hb", 1000)]

    def test_full_page_decoded_all_mints_and_marked_complete(self):
        client = self.HistClient(self.sigs, self.txs)
        out = traders.serve_wallet_rotation(self.store, client, budget=20,
                                            decode_cap=100)
        self.assertEqual(out["served"], 4)
        mints = {r["mint"] for r in self.store.rows("SELECT mint FROM swaps")}
        self.assertEqual(mints, {MINT_A, MINT_B})
        self.assertTrue(traders.wallet_history_complete(self.store, WALLET))

    def test_capped_page_is_retried_not_skipped(self):
        client = self.HistClient(self.sigs, self.txs)
        traders.serve_wallet_rotation(self.store, client, budget=20, decode_cap=1)
        self.assertFalse(traders.wallet_history_complete(self.store, WALLET))
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM swaps")["n"], 1)
        # Next round serves the same page again and finishes it.
        self.store.meta_set("scan_round", 1)
        traders.serve_wallet_rotation(self.store, client, budget=20, decode_cap=1)
        self.store.meta_set("scan_round", 2)
        traders.serve_wallet_rotation(self.store, client, budget=20, decode_cap=1)
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM swaps")["n"], 3)
        self.assertTrue(traders.wallet_history_complete(self.store, WALLET))

    def test_unavailable_transaction_keeps_history_incomplete(self):
        txs = dict(self.txs)
        txs["hs"] = None
        client = self.HistClient(self.sigs, txs)
        traders.serve_wallet_rotation(self.store, client, budget=20, decode_cap=100)
        self.assertFalse(traders.wallet_history_complete(self.store, WALLET))

    def test_decode_off_by_default_keeps_signature_only_behaviour(self):
        client = self.HistClient(self.sigs, self.txs)
        out = traders.serve_wallet_rotation(self.store, client, budget=20)
        self.assertEqual(out["served"], 1)
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM swaps")["n"], 0)


class ExitSkillAndGateTests(unittest.TestCase):
    T0 = 1790000000

    def setUp(self):
        self.store = StudyStore(":memory:")

    def swap(self, wallet, mint, sig, t, side, qty, sol, slot=None):
        record_price(self.store, SOL, t, "100", "fixture")
        event = {"kind": "swap", "signature": sig, "wallet": wallet, "t": t,
                 "slot": slot, "mint": mint, "side": side, "qty_raw": str(qty),
                 "quote_mint": SOL, "quote_amount_raw": str(int(sol * 10 ** 9)),
                 "owner_index": 0, "leg": 0, "leg_count": 1, "route_resolved": 1,
                 "fee_lamports": 0, "payer": True, "pool": "p"}
        traders.commit_swap(self.store, event, "test")

    def test_exit_skill_requires_profit_before_fall_and_excludes_snipers(self):
        discovery._upsert_token(self.store, MINT_A, first_trade=self.T0,
                                first_trade_slot=100, launch_source="test")
        self.store.execute("UPDATE tokens SET peak_t=?,fall_t=? WHERE mint=?",
                           (self.T0 + 2000, self.T0 + 5000, MINT_A))
        # Skilled: buys after launch, sells at a profit before the fall.
        self.swap("skilled", MINT_A, "a1", self.T0 + 100, "buy", 1000, 1, slot=150)
        self.swap("skilled", MINT_A, "a2", self.T0 + 1500, "sell", 1000, 3, slot=400)
        # Sniper: launch-slot buyer with the same profit; not followable.
        self.swap("sniper", MINT_A, "b1", self.T0 + 1, "buy", 1000, 1, slot=101)
        self.swap("sniper", MINT_A, "b2", self.T0 + 1500, "sell", 1000, 3, slot=400)
        # Holder: never sold before the fall.
        self.swap("holder", MINT_A, "c1", self.T0 + 100, "buy", 1000, 1, slot=150)
        study.stage_account(self.store, None, {})
        out = study.stage_labels(self.store, None, {})
        roles = {r["wallet"]: json.loads(r["roles"]) for r in
                 self.store.rows("SELECT wallet,roles FROM positions")}
        self.assertIn("exit_skill", roles["skilled"])
        self.assertIn("profitable_exit_before_fall", roles["sniper"])
        self.assertIn("sniper", roles["sniper"])
        self.assertNotIn("exit_skill", roles["sniper"])
        self.assertNotIn("exit_skill", roles["holder"])
        self.assertEqual(out["exit_skill_wallets"], 1)
        wallet_roles = json.loads(self.store.one(
            "SELECT roles FROM wallets WHERE wallet='skilled'")["roles"])
        self.assertIn("fallen_exit_skill:1", wallet_roles)

    def test_labels_merge_roles_instead_of_overwriting(self):
        study.add_roles(self.store, "w", ["creator"])
        study.add_roles(self.store, "w", ["whale", "lt10k"])
        study.add_roles(self.store, "w", ["fallen_exit_skill:1"],
                        replace_prefix="fallen_exit_skill:")
        study.add_roles(self.store, "w", ["fallen_exit_skill:2"],
                        replace_prefix="fallen_exit_skill:")
        roles = json.loads(self.store.one(
            "SELECT roles FROM wallets WHERE wallet='w'")["roles"])
        self.assertEqual(roles, ["creator", "whale", "lt10k", "fallen_exit_skill:2"])

    def fill_wallet(self, wallet, tokens, spacing_days):
        for i in range(tokens):
            mint = "M%02d" % i + "x" * 30
            t = self.T0 + i * spacing_days * 86400
            self.swap(wallet, mint, "%s-b%d" % (wallet, i), t, "buy", 1000, 1)
            self.swap(wallet, mint, "%s-s%d" % (wallet, i), t + 3600, "sell", 1000, 2)

    def run_report(self, end):
        self.store.meta_set("window_start", self.T0)
        self.store.meta_set("window_end", end)
        self.store.meta_set("window_start_iso", window.to_iso(self.T0))
        self.store.meta_set("window_end_iso", window.to_iso(end))
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            os.chdir(d)
            try:
                store = StudyStore(os.path.join(d, "data", "s.db"))
                self.store.db.backup(store.db)
                with mock.patch("study.time.time", return_value=end):
                    out = study.stage_report(store, None, {})
                report = json.load(open(os.path.join(d, "data", "export",
                                                     "report.json")))
                gates = {r["wallet"]: r for r in store.rows(
                    "SELECT wallet,gate,closed_tokens,reason FROM wallets")}
                return out, report, gates
            finally:
                os.chdir(cwd)

    def test_gate_promotes_complete_wallet_and_rejects_incomplete_one(self):
        end = self.T0 + 130 * 86400
        self.fill_wallet("steady", 12, 9)     # spans ~99 days, 12 closed tokens
        self.fill_wallet("partial", 12, 9)    # same trades, history not complete
        self.store.meta_set("wh:steady", json.dumps(
            {"sigs": 24, "decoded": 24, "done": True}))
        self.store.meta_set("wh:partial", json.dumps(
            {"sigs": 24, "decoded": 10, "done": False}))
        study.stage_account(self.store, None, {})
        out, report, gates = self.run_report(end)
        self.assertEqual(gates["steady"]["closed_tokens"], 12)
        self.assertEqual(gates["steady"]["gate"], "base")
        self.assertEqual(gates["partial"]["gate"], "rejected")
        self.assertIn("history_shorter_than_90_days", gates["partial"]["reason"])
        self.assertEqual(out["strict"], 1)
        self.assertEqual(report["wallets_with_complete_history"], 1)


class CandlePagingTests(unittest.TestCase):
    def test_pages_back_with_before_timestamp_and_reaches_old_history(self):
        newest = 1797000000 - 1797000000 % 3600
        hours = [newest - i * 3600 for i in range(2500)]   # ~104 days, newest first
        urls = []

        class Client:
            def get_json(self, provider, url):
                urls.append(url)
                before = None
                if "before_timestamp=" in url:
                    before = int(url.split("before_timestamp=")[1].split("&")[0])
                page = [t for t in hours if before is None or t <= before][:1000]
                return {"data": {"attributes": {"ohlcv_list": [
                    [t, 1, 1, 1, 1, 10] for t in page]}}}

        store = StudyStore(":memory:")
        out = prices.fetch_candles(store, Client(), "POOLX",
                                   hours[-1], newest, max_pages=6)
        self.assertEqual(out["pages"], 3)
        self.assertTrue(out["exhausted"])
        self.assertEqual(out["first_t"], hours[-1])
        self.assertEqual(store.one("SELECT COUNT(*) n FROM candles")["n"], 2500)
        self.assertNotIn("before_timestamp", urls[0])
        self.assertTrue(all("&before=" not in u for u in urls))
        self.assertIn("before_timestamp=%d" % (hours[999] - 1), urls[1])


if __name__ == "__main__":
    unittest.main()