"""Provider access registry and narrow-slice probes.

Every provider records method, dataset, actual response status, pagination,
rate/credit limits and the earliest accessible timestamp observed. Empty
results alone never prove historical access; probes combine a known-activity
slice with a recent control. Authentication or plan blocks are recorded once
per run. No credential value is ever stored or logged.
"""
import os
import time

from studyclient import Blocked, Deferred

USER_AGENTS = {"dex": "FallenTokenStudy/1.0"}

KNOWN_MINT = "GQD8RSBqZL1B56d471UZqLGzSpmy6XYESHYSacjpump"
KNOWN_POOL = "FzuE9M9gEqbTSq5wQHzJXuS9cHd7V2DoCcE3JhdcRkXL"
KNOWN_WALLET = "7AmdvMT7nHCALCNqj8Ek2toEAXaToCjqB7c6fDGiorX4"
# A signature observed in the preserved 2026-10-08 capture; used as the
# historical-depth control for the public RPC probe.
HISTORICAL_SIG = ("2dAMDVSDT3CLZC5A9SN8azRDjKuujWAAcvNdVHG6hS5hyyinb1StKqfS9"
                  "ktmZRhbTJ1Ve7aD75sE8y9sbphBWnyX")

NO_KEY_BLOCKS = [
    ("helius", "getTransactionsForAddress/getSignaturesForAddress",
     "HELIUS_API_KEY missing"),
    ("bitquery", "Trading.Trades historical", "BITQUERY_TOKEN missing"),
    ("sqd", "portal bulk history", "SQD_PORTAL_API_KEY missing; public endpoint recorded overloaded"),
    ("coingecko", "market_chart/range", "COINGECKO_DEMO_API_KEY missing"),
    ("nvidia", "chat/completions review", "NVIDIA_API_KEY missing; not required by this study"),
]


KEY_ENV = {"helius": "HELIUS_API_KEY", "bitquery": "BITQUERY_TOKEN",
           "sqd": "SQD_PORTAL_API_KEY", "coingecko": "COINGECKO_DEMO_API_KEY",
           "nvidia": "NVIDIA_API_KEY"}


def rpc_provider_name():
    return "helius" if os.getenv("HELIUS_API_KEY") else "solana-rpc-public"


def record(store, provider, method, dataset, url, status, http_code=None,
           earliest=None, pagination=None, rpm=None, credits=None, note=None):
    store.execute(
        "INSERT OR REPLACE INTO access(provider,method,dataset,url,status,http_code,"
        "earliest,pagination,rpm_limit,credit_limit,note,probed_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (provider, method, dataset, url, status, http_code, earliest, pagination,
         rpm, credits, note, int(time.time())))


def _probe(store, client, provider, method, dataset, url, rpm=None, credits=None,
           parse=None):
    try:
        data = client.get_json(provider, url)
        earliest, note, code = (parse(data) if parse else (None, None, 200))
        record(store, provider, method, dataset, url, "ok", code, earliest,
               None, rpm, credits, note)
        return data
    except Blocked as err:
        record(store, provider, method, dataset, url, "blocked", None, None,
               None, rpm, credits, str(err)[:200])
        return None
    except Deferred as err:
        record(store, provider, method, dataset, url, "deferred", None, None,
               None, rpm, credits, str(err)[:200])
        return None
    except ValueError as err:
        text = str(err)
        code = None
        if "HTTP " in text:
            try:
                code = int(text.rsplit("HTTP ", 1)[1][:3])
            except ValueError:
                code = None
        record(store, provider, method, dataset, url, "error", code, None, None,
               rpm, credits, text[:200])
        return None


def probe_ohlcv(data):
    rows = (data.get("data") or {}).get("attributes", {}).get("ohlcv_list") or []
    earliest = min((r[0] for r in rows), default=None)
    return earliest, "candles=%d" % len(rows), 200


def probe_pools_list(data):
    rows = data.get("data") or []
    return None, "pools=%d page_size=20" % len(rows), 200


def probe_search(data):
    rows = data.get("data") or []
    return None, "results=%d" % len(rows), 200


def probe_pool_detail(data):
    attrs = (data.get("data") or {}).get("attributes") or {}
    return attrs.get("pool_created_at"), "reserves=%s" % attrs.get("reserve_in_usd"), 200


def probe_top_traders(data):
    rows = data.get("data") or []
    return None, "traders=%d" % len(rows), 200


def probe_profiles(data):
    return None, "profiles=%d current_snapshot_only" % len(data), 200


def probe_tokens(data):
    return None, "pairs=%d current_snapshot_only" % len(data), 200


def probe_signatures(data):
    rows = data if isinstance(data, list) else (data or [])
    times = [r.get("blockTime") for r in rows if r.get("blockTime")]
    return (min(times) if times else None), "rows=%d cursor=before" % len(rows), 200


def probe_transaction(data):
    if data is None:
        return None, "null_result", 200
    return data.get("blockTime"), "slot=%s historical_depth_control" % data.get("slot"), 200


def probe_all(store, client):
    """Run the narrow-slice probe set. Returns the registry summary."""
    probes = [
        ("dexscreener", "GET", "token-profiles/latest",
         "https://api.dexscreener.com/token-profiles/latest/v1",
         "dex_profiles", 60, "public free", probe_profiles),
        ("dexscreener", "GET", "tokens/v1/solana batch<=30",
         "https://api.dexscreener.com/tokens/v1/solana/" + KNOWN_MINT,
         "dex_tokens", 300, "public free", probe_tokens),
        ("dexscreener", "GET", "token-pairs/v1/solana",
         "https://api.dexscreener.com/token-pairs/v1/solana/" + KNOWN_MINT,
         "dex_pairs", 300, "public free", probe_tokens),
        ("geckoterminal", "GET", "ohlcv/hour",
         "https://api.geckoterminal.com/api/v2/networks/solana/pools/"
         + KNOWN_POOL + "/ohlcv/hour?currency=usd&limit=5",
         "gt", None, "public free 30rpm documented; burst-limited in practice",
         probe_ohlcv),
        ("geckoterminal", "GET", "networks/solana/pools",
         "https://api.geckoterminal.com/api/v2/networks/solana/pools?page=1",
         "gt", None, "public free", probe_pools_list),
        ("geckoterminal", "GET", "search/pools",
         "https://api.geckoterminal.com/api/v2/search/pools?network=solana&query="
         + KNOWN_MINT,
         "gt", None, "public free", probe_search),
        ("geckoterminal", "GET", "pool detail",
         "https://api.geckoterminal.com/api/v2/networks/solana/pools/" + KNOWN_POOL,
         "gt", None, "public free", probe_pool_detail),
        ("geckoterminal", "GET", "pool top-traders",
         "https://api.geckoterminal.com/api/v2/networks/solana/pools/"
         + KNOWN_POOL + "/top-traders?timeframe=24h",
         "gt", None, "public free", probe_top_traders),
        ("solana-rpc-public", "getSignaturesForAddress", "signatures",
         "https://api.mainnet-beta.solana.com", "rpcpub", None,
         "public free; conservative pacing", None),
        ("solana-rpc-public", "getTransaction", "transaction_historical_control",
         "https://api.mainnet-beta.solana.com", "rpcpub", None,
         "public free", None),
    ]
    for provider, method, dataset, url, policy, rpm, credits, parse in probes:
        if policy == "rpcpub":
            _probe_rpc(store, client, method, url)
            continue
        _probe(store, client, policy, method, dataset, url, rpm, credits, parse)
    for provider, dataset, reason in NO_KEY_BLOCKS:
        if os.getenv(KEY_ENV.get(provider, "")):
            continue
        record(store, provider, "any", dataset, "", "blocked_no_key", None,
               None, None, None, None, reason)
    return store.rows("SELECT * FROM access ORDER BY provider,method")


def _probe_rpc(store, client, method, url):
    try:
        if method == "getSignaturesForAddress":
            result = client.rpc("getSignaturesForAddress",
                                [KNOWN_WALLET, {"limit": 2, "commitment": "finalized"}])
            earliest, note, _code = probe_signatures(result)
            record(store, rpc_provider_name(), method, "signatures", url, "ok", 200,
                   earliest, "cursor=before limit<=1000", None,
                   "keyed; archive history" if os.getenv("HELIUS_API_KEY")
                   else "public free; pacing conservative", note)
        else:
            result = client.rpc("getTransaction",
                                [HISTORICAL_SIG,
                                 {"encoding": "jsonParsed",
                                  "maxSupportedTransactionVersion": 0,
                                  "commitment": "finalized"}])
            earliest, note, code = probe_transaction(result)
            record(store, rpc_provider_name(), method,
                   "transaction_historical_control", url, "ok",
                   code, earliest, None, None,
                   "keyed" if os.getenv("HELIUS_API_KEY") else "public free", note)
    except (Blocked, Deferred) as err:
        record(store, "solana-rpc-public", method, "rpc", url,
               "blocked" if isinstance(err, Blocked) else "deferred", None,
               None, None, None, None, str(err)[:200])
    except ValueError as err:
        record(store, "solana-rpc-public", method, "rpc", url, "error", None,
               None, None, None, None, str(err)[:200])