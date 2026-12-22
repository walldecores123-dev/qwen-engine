"""Durable storage for the fallen-token study. SQLite plus gzip JSONL exports.

Units and encoding (schema manifest is also stored in meta):
  time            UTC epoch seconds (integer); ISO strings only in evidence payloads
  raw quantities  decimal strings of exact base-unit integers, never floats
  USD amounts     integer micros (1 USD = 1_000_000); null when unknown
  unit prices     decimal strings (micros are too coarse for memecoin prices);
                  price_usd_micro is filled only when the value fits exactly
  unknown         SQL NULL, never zero; zero means an evidenced zero
Addresses, pools and signatures are dictionary-coded through identities and
the coding is reversible. Bulk data stays on disk; logs and reports carry
aggregates only.
"""
import gzip
import hashlib
import json
import os
import sqlite3
import time

SCHEMA_VERSION = 1
USD_MICROS = 1_000_000

FIELD_ORDER = {
    "tokens": ["mint", "mint_id", "first_trade", "first_trade_slot", "left_censored",
               "launch_source", "classification", "classification_evidence", "excluded",
               "supply_raw", "decimals", "supply_source", "peak_t", "peak_price",
               "peak_cap_micro", "peak_cap_basis", "fall_t", "first_crossing_t",
               "trough_t", "trough_price", "drop_bps", "recovery_t", "recovery_note",
               "liquidity_usd_micro", "traders", "coverage", "rules_version", "flags",
               "updated"],
    "swaps": ["event_id", "signature_id", "signature", "slot", "t", "pool_id", "pool",
              "wallet_id", "wallet", "mint", "side", "qty_raw", "quote_mint",
              "quote_amount_raw", "usd_micro", "price", "fee_micro", "fee_note",
              "evidence_id", "source", "leg_count", "route_resolved", "valid",
              "dedup_key"],
    "positions": ["wallet", "mint", "first_buy", "last_sell", "buy_raw", "sell_raw",
                  "buy_usd_micro", "sell_usd_micro", "matched_cost_micro",
                  "fees_micro", "realized_micro", "open_raw", "open_cost_micro",
                  "marked_value_micro", "marked_price", "marked_t", "roles",
                  "coverage", "disposition", "evidence_refs"],
    "wallets": ["wallet", "days", "cycles", "wins", "losses", "net_micro",
                "net_ex_best_micro", "median_profit_micro", "win_denominator",
                "profitable_weeks", "worst_loss_micro", "open_exposure_micro",
                "biggest_win_share", "closed_tokens", "active_weeks", "roles",
                "gate", "reason", "updated"],
    "pools": ["pool", "pool_id", "mint", "dex", "program", "created_at",
              "liquidity_usd_micro", "volume_usd_micro", "status", "source",
              "updated"],
    "identities": ["kind", "value", "id"],
    "coverage": ["source", "program", "interval_start", "interval_end", "slot_from",
                 "slot_to", "state", "rows", "note", "updated"],
    "unresolved": ["id", "kind", "payload", "t"],
    "trader_pairs": ["mint", "wallet", "first_t", "last_t", "buys", "sells",
                     "disposition", "pages_served", "last_round"],
    "scan_cursors": ["scope_type", "scope", "mint", "round_idx", "cursor",
                     "state", "pages", "updated"],
    "access": ["provider", "method", "dataset", "url", "status", "http_code",
               "earliest", "pagination", "rpm_limit", "credit_limit", "note",
               "probed_at"],
    "missing_intervals": ["source", "start", "end", "reason"],
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS identities(kind TEXT NOT NULL, value TEXT NOT NULL,
  id INTEGER, UNIQUE(kind, value));
CREATE TABLE IF NOT EXISTS access(provider TEXT NOT NULL, method TEXT NOT NULL,
  dataset TEXT NOT NULL, url TEXT, status TEXT, http_code INTEGER, earliest TEXT,
  pagination TEXT, rpm_limit REAL, credit_limit TEXT, note TEXT, probed_at INTEGER,
  PRIMARY KEY(provider, method, dataset));
CREATE TABLE IF NOT EXISTS quota(provider TEXT NOT NULL, day TEXT NOT NULL,
  count INTEGER NOT NULL, next REAL NOT NULL, PRIMARY KEY(provider, day));
CREATE TABLE IF NOT EXISTS coverage(source TEXT NOT NULL, program TEXT NOT NULL,
  interval_start INTEGER NOT NULL, interval_end INTEGER NOT NULL,
  slot_from INTEGER, slot_to INTEGER, state TEXT NOT NULL, rows INTEGER,
  note TEXT, updated INTEGER,
  PRIMARY KEY(source, program, interval_start, interval_end));
CREATE TABLE IF NOT EXISTS missing_intervals(source TEXT NOT NULL,
  start INTEGER NOT NULL, end INTEGER NOT NULL, reason TEXT,
  PRIMARY KEY(source, start, end));
CREATE TABLE IF NOT EXISTS tokens(
  mint TEXT PRIMARY KEY, mint_id INTEGER, first_trade INTEGER,
  first_trade_slot INTEGER, left_censored INTEGER, launch_source TEXT,
  classification TEXT, classification_evidence TEXT, excluded INTEGER DEFAULT 0,
  supply_raw TEXT, decimals INTEGER, supply_source TEXT, peak_t INTEGER,
  peak_price TEXT, peak_cap_micro INTEGER, peak_cap_basis TEXT, fall_t INTEGER,
  first_crossing_t INTEGER, trough_t INTEGER, trough_price TEXT, drop_bps INTEGER,
  recovery_t INTEGER, recovery_note TEXT, liquidity_usd_micro INTEGER,
  traders INTEGER, coverage TEXT, rules_version TEXT, flags TEXT, updated INTEGER);
CREATE TABLE IF NOT EXISTS pools(
  pool TEXT PRIMARY KEY, pool_id INTEGER, mint TEXT, dex TEXT, program TEXT,
  created_at TEXT, liquidity_usd_micro INTEGER, volume_usd_micro INTEGER,
  status TEXT, source TEXT, updated INTEGER);
CREATE TABLE IF NOT EXISTS candles(
  pool TEXT NOT NULL, t INTEGER NOT NULL, bucket_s INTEGER NOT NULL,
  o TEXT, h TEXT, l TEXT, c TEXT, volume TEXT, volume_usd_micro INTEGER,
  source TEXT, PRIMARY KEY(pool, t, bucket_s));
CREATE TABLE IF NOT EXISTS swaps(
  event_id TEXT PRIMARY KEY, signature_id INTEGER, signature TEXT, slot INTEGER,
  t INTEGER, pool_id INTEGER, pool TEXT, wallet_id INTEGER, wallet TEXT,
  mint TEXT, side TEXT, qty_raw TEXT, quote_mint TEXT, quote_amount_raw TEXT,
  usd_micro INTEGER, price TEXT, fee_micro INTEGER, fee_note TEXT,
  evidence_id TEXT, source TEXT, leg_count INTEGER, route_resolved INTEGER,
  valid INTEGER, dedup_key TEXT UNIQUE);
CREATE INDEX IF NOT EXISTS swaps_mint ON swaps(mint, t);
CREATE INDEX IF NOT EXISTS swaps_wallet ON swaps(wallet, t);
CREATE TABLE IF NOT EXISTS positions(
  wallet TEXT NOT NULL, mint TEXT NOT NULL, first_buy INTEGER, last_sell INTEGER,
  buy_raw TEXT, sell_raw TEXT, buy_usd_micro INTEGER, sell_usd_micro INTEGER,
  matched_cost_micro INTEGER, fees_micro INTEGER, realized_micro INTEGER,
  open_raw TEXT, open_cost_micro INTEGER, marked_value_micro INTEGER,
  marked_price TEXT, marked_t INTEGER, roles TEXT, coverage TEXT,
  disposition TEXT, evidence_refs TEXT, PRIMARY KEY(wallet, mint));
CREATE TABLE IF NOT EXISTS wallets(
  wallet TEXT PRIMARY KEY, days REAL, cycles INTEGER, wins INTEGER, losses INTEGER,
  net_micro INTEGER, net_ex_best_micro INTEGER, median_profit_micro INTEGER,
  win_denominator INTEGER, profitable_weeks INTEGER, worst_loss_micro INTEGER,
  open_exposure_micro INTEGER, biggest_win_share REAL, closed_tokens INTEGER,
  active_weeks INTEGER, roles TEXT, gate TEXT, reason TEXT, updated INTEGER);
CREATE TABLE IF NOT EXISTS trader_pairs(
  mint TEXT NOT NULL, wallet TEXT NOT NULL, first_t INTEGER, last_t INTEGER,
  buys INTEGER DEFAULT 0, sells INTEGER DEFAULT 0, buy_usd_micro INTEGER,
  sell_usd_micro INTEGER, disposition TEXT, pages_served INTEGER DEFAULT 0,
  last_round INTEGER DEFAULT 0, PRIMARY KEY(mint, wallet));
CREATE TABLE IF NOT EXISTS wallet_rotation(
  wallet TEXT NOT NULL, mint TEXT NOT NULL, round_idx INTEGER NOT NULL DEFAULT 0,
  cursor TEXT, status TEXT, updated INTEGER,
  PRIMARY KEY(wallet, mint));
CREATE TABLE IF NOT EXISTS scan_cursors(
  scope_type TEXT NOT NULL, scope TEXT NOT NULL, mint TEXT,
  round_idx INTEGER NOT NULL DEFAULT 0, cursor TEXT, state TEXT,
  pages INTEGER NOT NULL DEFAULT 0, updated INTEGER,
  PRIMARY KEY(scope_type, scope, mint));
CREATE TABLE IF NOT EXISTS evidence(
  id TEXT PRIMARY KEY, kind TEXT, scope TEXT, payload TEXT, t INTEGER);
CREATE TABLE IF NOT EXISTS unresolved(
  id TEXT PRIMARY KEY, kind TEXT, payload TEXT, t INTEGER);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, t INTEGER, stage TEXT, message TEXT);
"""


class StudyStore:
    def __init__(self, path):
        self.path = path
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            "PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON;")
        self.db.executescript(SCHEMA)
        self.db.commit()
        self._manifest()

    def _manifest(self):
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "units": {"time": "utc_epoch_seconds", "raw": "decimal_string_base_units",
                      "usd": "integer_micros_1e6", "price": "decimal_string_usd_per_token",
                      "unknown": "null"},
            "field_order": FIELD_ORDER,
            "rounding": "exact rational internally; outputs rounded to integer micros, ROUND_HALF_UP",
        }
        existing = self.rows("SELECT v FROM meta WHERE k='schema_manifest'")
        if not existing:
            self.execute("INSERT INTO meta VALUES('schema_manifest',?)",
                         (json.dumps(manifest, sort_keys=True),))
        elif json.loads(existing[0]["v"])["schema_version"] > SCHEMA_VERSION:
            raise ValueError("study database requires newer code")

    def execute(self, q, args=()):
        cursor = self.db.execute(q, args)
        self.db.commit()
        return cursor

    def rows(self, q, args=()):
        return [dict(r) for r in self.db.execute(q, args)]

    def one(self, q, args=()):
        rows = self.rows(q, args)
        return rows[0] if rows else None

    def event(self, stage, message):
        self.execute("INSERT INTO events(t,stage,message) VALUES(?,?,?)",
                     (int(time.time()), stage, str(message)[:900]))

    def meta_set(self, k, v):
        self.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v)))

    def meta_get(self, k):
        row = self.one("SELECT v FROM meta WHERE k=?", (k,))
        return row["v"] if row else None

    def identity(self, kind, value):
        if not value:
            return None
        row = self.one("SELECT id FROM identities WHERE kind=? AND value=?", (kind, value))
        if row:
            return row["id"]
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO identities(kind,value) VALUES(?,?)",
                            (kind, value))
            row = self.db.execute(
                "SELECT id FROM identities WHERE kind=? AND value=?", (kind, value)).fetchone()
        return row[0]

    def coverage_set(self, source, program, start, end, state, rows=None,
                     slot_from=None, slot_to=None, note=None):
        self.execute(
            "INSERT INTO coverage(source,program,interval_start,interval_end,"
            "slot_from,slot_to,state,rows,note,updated) VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(source,program,interval_start,interval_end) DO UPDATE SET "
            "state=excluded.state, rows=COALESCE(excluded.rows,rows), "
            "slot_from=COALESCE(excluded.slot_from,slot_from), "
            "slot_to=COALESCE(excluded.slot_to,slot_to), "
            "note=COALESCE(excluded.note,note), updated=excluded.updated",
            (source, program, int(start), int(end), slot_from, slot_to, state,
             rows, note, int(time.time())))

    def missing_set(self, source, start, end, reason):
        self.execute(
            "INSERT OR REPLACE INTO missing_intervals(source,start,end,reason) "
            "VALUES(?,?,?,?)", (source, int(start), int(end), reason))

    def missing_clear(self, source):
        self.execute("DELETE FROM missing_intervals WHERE source=?", (source,))

    def checkpoint(self, out_path=None):
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.db.commit()
        out_path = out_path or os.path.join(os.path.dirname(self.path), "checkpoint.json")
        data = {"schema_version": SCHEMA_VERSION, "sha256": checksum(self.path),
                "commit": os.getenv("GITHUB_SHA"), "run_id": os.getenv("GITHUB_RUN_ID"),
                "written": int(time.time()),
                "window": [self.meta_get("window_start"), self.meta_get("window_end")]}
        tmp = out_path + ".tmp"
        with open(tmp, "w") as handle:
            json.dump(data, handle)
        os.replace(tmp, out_path)
        return data

    def export_table(self, table, out_path, limit=None):
        fields = FIELD_ORDER.get(table)
        if fields is None:
            raise ValueError("no field order for table " + table)
        query = "SELECT " + ",".join(fields) + " FROM " + table
        args = ()
        if limit:
            query += " LIMIT ?"
            args = (limit,)
        tmp = out_path + ".tmp"
        count = 0
        with gzip.open(tmp, "wt", encoding="utf-8") as handle:
            handle.write(json.dumps({"header": True, "table": table,
                                     "schema_version": SCHEMA_VERSION,
                                     "fields": fields}) + "\n")
            for row in self.db.execute(query, args):
                handle.write(json.dumps(dict(row), default=str) + "\n")
                count += 1
        os.replace(tmp, out_path)
        return count


def checksum(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()