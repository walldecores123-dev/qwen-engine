"""Paced HTTP client for the free study providers.

Quota counters persist in the study database so restarts and separate runs
share the same daily budgets. Retry-After is honoured, transient failures
retry with jitter, and authentication or plan blocks are recorded once per
provider per run instead of on every request. No credentials are logged.
"""
import json
import os
import random
import time
import urllib.error
import urllib.request
from collections import defaultdict


class Deferred(Exception):
    pass


class Blocked(Exception):
    pass


DEFAULT_POLICIES = {
    # provider: (rpm, per-run budget, daily budget)
    "dex_profiles": (6.0, 10, 60),
    "dex_tokens": (30.0, 40, 400),
    "dex_pairs": (30.0, 60, 600),
    "gt": (18.0, 150, 2500),
    "rpcpub": (24.0, int(os.getenv("STUDY_RPC_BUDGET", "500")),
               int(os.getenv("STUDY_RPC_DAILY", "4000"))),
    # Helius free plan: 10 req/s and 1M credits a month; standard history
    # calls cost 1 credit. 300 rpm and 25k/day stay well inside both.
    "helius": (300.0, int(os.getenv("STUDY_HELIUS_RUN", "3000")),
               int(os.getenv("STUDY_HELIUS_DAILY", "25000"))),
}

PUBLIC_RPC_URL = "https://api.mainnet-beta.solana.com"
HELIUS_RPC_URL = "https://mainnet.helius-rpc.com/?api-key="

BLOCKED_PROVIDERS = {
    "helius": "HELIUS_API_KEY missing; getTransactionsForAddress/getSignaturesForAddress unavailable",
    "bitquery": "BITQUERY_TOKEN missing; historical Trading.Trades unavailable",
    "sqd": "SQD_PORTAL_API_KEY missing; public endpoint recorded overloaded in Nov 2026 manifest",
    "coingecko": "COINGECKO_DEMO_API_KEY missing; SOL/USDC range charts unavailable",
    "nvidia": "NVIDIA_API_KEY missing; model review unavailable (not required by this study)",
}


class StudyClient:
    def __init__(self, store, seconds=1800, policies=None):
        self.store = store
        self.deadline = time.time() + seconds
        self.used = defaultdict(int)
        self.blocked_seen = set()
        self.policies = dict(DEFAULT_POLICIES)
        for name, env_rpm, env_run, env_day in (
                ("gt", "STUDY_GT_RPM", "STUDY_GT_RUN", "STUDY_GT_DAILY"),
                ("rpcpub", "STUDY_RPC_RPM", "STUDY_RPC_BUDGET", "STUDY_RPC_DAILY"),
                ("helius", "STUDY_HELIUS_RPM", "STUDY_HELIUS_RUN", "STUDY_HELIUS_DAILY"),
                ("dex_tokens", "STUDY_DEX_RPM", "STUDY_DEX_RUN", "STUDY_DEX_DAILY")):
            rpm = float(os.getenv(env_rpm) or self.policies[name][0])
            run = int(os.getenv(env_run) or self.policies[name][1])
            day = int(os.getenv(env_day) or self.policies[name][2])
            self.policies[name] = (rpm, run, day)

    def _day(self):
        return time.strftime("%Y-%m-%d", time.gmtime())

    def admit(self, provider, cost=1):
        rpm, run_budget, day_budget = self.policies[provider]
        if self.used[provider] + cost > run_budget:
            raise Deferred(provider + " per-run budget reached")
        day = self._day()
        row = self.store.one("SELECT count,next FROM quota WHERE provider=? AND day=?",
                             (provider, day))
        count, nxt = (row["count"], row["next"]) if row else (0, 0.0)
        if count + cost > day_budget:
            raise Deferred(provider + " daily budget reached")
        wait = max(0.0, nxt - time.time())
        if time.time() + wait + 5 > self.deadline:
            raise Deferred("run time budget reached")
        self.store.execute(
            "INSERT OR REPLACE INTO quota VALUES(?,?,?,?)",
            (provider, day, count + cost, max(time.time(), nxt) + 60.0 / rpm))
        self.used[provider] += cost
        if wait:
            time.sleep(wait)

    def _record_block(self, provider, detail):
        if provider in self.blocked_seen:
            return
        self.blocked_seen.add(provider)
        self.store.execute(
            "INSERT OR REPLACE INTO access(provider,method,dataset,url,status,"
            "http_code,note,probed_at) VALUES(?,?,?,?,?,?,?,?)",
            (provider, "*", "*", "", "blocked", None, detail[:300], int(time.time())))
        self.store.event("access_block", provider + ": " + detail[:200])

    def request(self, provider, url, body=None, headers=None, timeout=40, cost=1,
                attempts=3):
        for attempt in range(attempts):
            self.admit(provider, cost)
            try:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(body).encode() if body is not None else None,
                    headers={"User-Agent": "FallenTokenStudy/1.0",
                             "Accept": "application/json", **(headers or {})})
                with urllib.request.urlopen(
                        req, timeout=min(timeout, max(1, self.deadline - time.time()))) as resp:
                    return json.load(resp)
            except urllib.error.HTTPError as err:
                code = err.code
                retry_after = err.headers.get("Retry-After", "") if err.headers else ""
                self.store.event("http", provider + " HTTP " + str(code))
                if code in (401, 403):
                    self._record_block(provider, "HTTP " + str(code) + " access denied")
                    raise Blocked(provider + " HTTP " + str(code)) from None
                if code == 404:
                    raise ValueError(provider + " HTTP 404 endpoint unavailable") from None
                if code not in (429, 500, 502, 503, 504) or attempt == attempts - 1:
                    raise ValueError(provider + " HTTP " + str(code)) from None
                try:
                    wait = float(retry_after)
                except (TypeError, ValueError):
                    wait = 30 if code == 429 else 2 ** attempt
                wait = max(1.0, wait) + random.random()
                self.store.execute(
                    "UPDATE quota SET next=MAX(next,?) WHERE provider=? AND day=?",
                    (time.time() + wait, provider, self._day()))
                if time.time() + wait + 5 > self.deadline:
                    raise Deferred(provider + " retry beyond deadline") from None
                time.sleep(wait)
            except (TimeoutError, urllib.error.URLError, OSError):
                if attempt == attempts - 1:
                    raise ValueError(provider + " network failure") from None
                time.sleep(2 ** attempt + random.random())
        raise ValueError(provider + " request failed")

    def get_json(self, provider, url, **kwargs):
        return self.request(provider, url, **kwargs)

    def helius_active(self):
        """True when a Helius key is set and has not been rejected this run."""
        return bool(os.getenv("HELIUS_API_KEY")) and "helius" not in self.blocked_seen

    def _rpc_call(self, provider, url, method, params, cost):
        result = self.request(provider, url,
                              {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                              {"Content-Type": "application/json"}, cost=cost)
        if not isinstance(result, dict):
            raise ValueError(provider + " malformed response for " + method)
        if result.get("error"):
            error = result["error"]
            raise ValueError(provider + " " + method + " error " + str(error.get("code")) +
                             ": " + str(error.get("message", ""))[:140])
        return result.get("result")

    def rpc(self, method, params, cost=1):
        """JSON-RPC via Helius when keyed (full archive history), else public.

        The key lives only in the request URL: errors and events name the
        provider and status, never the URL. A rejected key is recorded once
        and later calls use the public endpoint.
        """
        if self.helius_active():
            try:
                return self._rpc_call("helius",
                                      HELIUS_RPC_URL + os.getenv("HELIUS_API_KEY", ""),
                                      method, params, cost)
            except Blocked:
                pass
        return self._rpc_call("rpcpub", PUBLIC_RPC_URL, method, params, cost)
