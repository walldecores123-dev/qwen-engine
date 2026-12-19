# Solana wallet research agent • build and operations guide
15 December 2026 · walldecores123-dev/qwen-engine · wallet-scout-agent · [PR 1](https://github.com/walldecores123-dev/qwen-engine/pull/1)

**Goal** Find traders who repeatedly cash out profits across unrelated Solana memecoins. Keep steady earners, occasional large winners, large accounts and possible launch participants in different lists. Measure whether they continue to perform after discovery. No trading keys or signing.

## What exists today
I reviewed the remote scout source, its README, workflow and root README. The local F drive was inaccessible. This is a scoped audit, not a full disk inventory. The root README describes the earlier Qwen benchmark. Keep that separate from the three hosted analysts.

| Component | Current behaviour | Gap to release |
|---|---|---|
| [WalletScout.cjs](WalletScout.cjs) | Recent profiles, active trades, manual mints, up to 120 refreshed tokens per pass, pool price history and seller timestamps | No exhaustive launch feed or historical peak backfill |
| Discovery | 1,500 recent rows, 1,000 per seed, ten selected wallets, up to 2,000 rows each over 27 days | Latest rows favour active markets. Trade caps and delayed indexing can hide exits |
| Scoring | Simple SOL/USDC pairs, average cost, gross realized results, stress test | No reliable net profit until transfers, fees, routes and opening inventory reconcile |
| Models | Summary screening and independent calls on a top case | No automatic evidence requests yet. No proof of live access to all three |
| [Actions](../.github/workflows/wallet-scout.yml) | Every six hours at minute 17 UTC after merge, manual run, 30-day reports, evictable cache | Draft branch is inactive. No continuous listener, durable database or alerts |

## Configure without sharing credentials
On Windows with GitHub CLI signed in as the repository owner, open PowerShell from a checkout of this branch. Review the script first. Save replaces the named Actions secret. Skip leaves it alone. The dialogs are separate and masked. No key belongs in a command, chat, screenshot, file, log or model request body.

```powershell
Set-Location -LiteralPath 'F:\crypto wallet analsye\qwen-engine'
git fetch origin wallet-scout-agent
git worktree add --detach '..\scout-review' origin/wallet-scout-agent
Set-Location -LiteralPath '..\scout-review'
Get-Content .\scout\Set-ScoutSecrets.ps1
powershell.exe -NoProfile -STA -File .\scout\Set-ScoutSecrets.ps1
gh secret list --repo walldecores123-dev/qwen-engine
node .\scout\WalletScout.cjs --test
```

Use a fresh worktree path if it exists. For a different checkout, adjust the first path. Alternative [repository secret settings](https://github.com/walldecores123-dev/qwen-engine/settings/secrets/actions). GitHub secrets are for Actions only. Local --probe requires NVIDIA_API_KEY in that process. The dialog stores BITQUERY_TOKEN and NVIDIA_API_KEY for the current workflow. Skip optional HELIUS_API_KEY and BIRDEYE_API_KEY until adapters are enabled. Never supply seed phrases. This is a public repo. Keep wallet lists and reports private by moving research runs to a private repository or private store before collecting sensitive research.

## Access and budget register
Check entitlements at startup and after a plan change. Published limits are ceilings. Our limits are conservative engineering choices, never a promise of free availability. RPM means calls per minute. Counters include retries.

| Service and request | Provider rules and evidence | Local policy |
|---|---|---|
| [DEX Screener](https://docs.dexscreener.com/api/reference) GET https://api.dexscreener.com/token-profiles/latest/v1 and optional /token-boosts/latest/v1 | Public profiles and boosts 60 RPM per documented route. Promotions bias discovery | Profiles 6 RPM, two attempts/pass. Boosts disabled |
| Same host GET /tokens/v1/solana/{comma-separated mints} and /token-pairs/v1/solana/{mint} | 300 RPM, up to 30 addresses per batch on tokens route | Batch 30, pace 30 RPM, eight attempts/pass. Pool lookup planned |
| [Bitquery](https://www.bitquery.io/pricing) POST https://streaming.bitquery.io/graphql with Bearer token | [Trading.Trades](https://docs.bitquery.io/docs/blockchain/Solana/historical-aggregate-data/) has about 30 days where entitled. Seven-day trial advertised. No guaranteed permanent free history or uniform free RPM. Points and retention differ | 3 RPM, 24 attempts/pass shared by all queries. At four scheduled runs at most 96 attempts/day absent manual runs. Check points separately |
| [NVIDIA](https://build.nvidia.com/) POST https://integrate.api.nvidia.com/v1/chat/completions with Bearer key | Quota and model availability depend on account. Do not assume 40 RPM per model | 2 RPM shared, four attempts per process including retries. Probe separately |
| [Helius](https://www.helius.dev/pricing) POST https://mainnet.helius-rpc.com/?api-key=REDACTED | Free 1M monthly credits, 10 standard RPC calls/second. Standard calls normally one credit. Verify exceptions and plan gates | Planned 2/second, 20,000 credits/day, 800,000/month. Reserve before dispatch, redact URL |
| [Birdeye](https://docs.birdeye.so/docs/rate-limiting) POST https://public-api.birdeye.so/wallet/v2/pnl/details with X-API-KEY and x-chain solana | Standard 1/second and only three endpoints. Wallet group limits vary across docs. PnL entitlement unconfirmed | Off by default. If enabled, max 6 RPM, 20 checks/day, also enforce compute-unit balance |

Current limiter runs sequentially in one process. Attempt counts reset each scan. Spacing carries over. Shared quotas, overlapping runs and monthly balances require the persistent budget ledger below. When credits expire keep recording public prices. A new key cannot reconstruct missed history.

## Build sequence and release gates
Everything below is the implementation specification. Complete in order and record the input range, evidence and test results for each stage.

### 1. Durable collection
- [ ] Add scout/store.cjs and migrations/001.sql. Use SQLite on persistent disk for a single worker or managed PostgreSQL for Actions. Use encrypted backups, a restore drill and one writer lease. Never rely on Actions cache for the sole copy.
- [ ] Tables and unique keys: tokens(mint), pools(pool,mint), observations(pool,time,source), raw_events(signature,slot), trades(signature,outerIndex,innerIndex,wallet,mint,leg), transfers(signature,index,account), balances(wallet,mint,slot), jobs(source,scope,start,end,cursor), quotas(provider,period), reviews(wallet,cutoff,model,promptVersion), alerts(mint,window,rule). Include timestamps in UTC, source, retrieval time and raw hash. Store amounts as integer base units with decimals and decimal USD values.
- [ ] Commit page records and cursor in one transaction. Resume with overlap and deduplicate. Retry 429 using Retry-After, transient failures with jitter and a ceiling of three attempts. Pause on denied access. Track quota costs across runs, including probes. Reject incomplete pages on schema errors. Test a crash between fetch and commit, duplicate pages, a quota reset and two workers competing.

### 2. Find tokens from scratch
- [ ] Add scout/discovery.cjs. Combine new profiles, recent swaps, new pool events, past trader purchases and a random comparison group. For broad launch coverage index finalized pool creation and swaps for Pump.fun, PumpSwap, Raydium, Orca and Meteora using validated program IDs and versioned parsers. Track migrations by mint. Report gaps by venue and slot. Never describe a latest-profiles list as all Solana tokens.
- [ ] Record mint, creator evidence, pool, first trade, supply at slot, liquidity, volume, independent buyers, price and market cap. Distinguish circulating cap from fully diluted value. If supply is unknown report price only. Keep $1M, $5M and $10M crossing times and retain early exits. Include slow growers and failed launches.
- [ ] For historical discovery enumerate traded mints by bounded UTC windows using entitled [Bitquery history](https://docs.bitquery.io/docs/blockchain/Solana/historical-aggregate-data/) or saved data. Fetch hourly candles then minute detail around peaks and declines. Split saturated windows until fully paged. If a single second still exceeds capacity request an export or mark incomplete. Record earliest accessible date. No access means unknown past, never zero.
- [ ] Validate price against liquid pools and sustained trades. Suggested starting rule uses three consecutive five-minute closes, at least $5k pool liquidity near the peak and 20 independent buyers. Track a 70% fall from the validated peak separately from a 24h drop. Missing quotes or drained liquidity create a separate review queue. Preserve peaks across pool migrations only when units and pricing agree. Test one outlier trade, liquidity withdrawal and a migrated token.
- [ ] Example: $0.010 validated peak to $0.002 is an 80% drop. Query launch through peak, peak through first crash threshold and after it. Reconstruct prior sales before claiming an early exit. A seller after the crash may still be profitable. Retain losers to measure selection bias.

### 3. Reconstruct each wallet
- [ ] Add scout/history.cjs. Query both token directions and relevant pools. Request transaction identity, block order, wallet, mint and exact amounts. Follow traders through other tokens with a visited set and a bounded daily queue. Prioritize recurring winners across unrelated mints, steady small exits, early buyers, whales and loss control. Keep suspected creators, bots and coordinated groups separately.
- [ ] Verify finalists via [getSignaturesForAddress](https://solana.com/docs/rpc/http/getsignaturesforaddress) with finalized commitment and before cursor, then [getTransaction](https://solana.com/docs/rpc/http/gettransaction) with jsonParsed and maxSupportedTransactionVersion 0. Include historical token accounts and pool events where available. Mark missing or unsupported records. Wallet-only searches can miss token-account activity. Trace funding and creator links to specific signatures. Shared exchange funding alone proves no common ownership.
- [ ] Add scout/ledger.cjs. Collapse swap routes into economic trades using owner balance changes. Reconcile wrapped SOL, deposits, rent refunds, fees, tips, failed transaction fees, transfers, airdrops and opening inventory. Avoid subtracting fees twice. Carry cost on known self transfers. Unknown basis blocks ranking. Reconcile against closing balances. Use contemporaneous SOL/USD. Keep realized and executable remaining value separate.
- [ ] Example: buy 100 units for $200 plus $2 fee, sell 40 for $120 less $1. Basis sold $80.80, realized $38.20, remaining basis $121.20. Require this fixture plus oversell, duplicate route, transferred allocation, fee-only failure and dust tests.

### 4. Model-directed investigation
- [ ] Add scout/agent.cjs with a strict tool allowlist. Lightning (nvidia/nemotron-3.5-lightning-30b-a3b) screens summaries. Ultra (nvidia/nemotron-3-ultra-550b-a55b) investigates disputed evidence. Mistral (mistralai/mistral-large-4-1t-a52b) independently reviews the same evidence before seeing Ultra’s verdict. If one substitutes for another, mark reduced coverage.
- [ ] Require JSON with decision, evidence IDs, missing facts and requested tool. Allow only price_history, trader_history, verify_signature, funding_links and reconcile_position on scoped records. Validate addresses, date ranges and quota. No arbitrary URLs, shell commands or keys in prompts. Treat token metadata as untrusted. Allow two evidence rounds then defer. Cache by evidence hash. Reject invented IDs. Disagreement stays under review. Test timeouts, 429, malicious token text and unsupported claims.

### 5. Ranking, monitoring and operations
- [ ] Add scout/rank.cjs. Gate on reconciled history, at least 30 closed token positions over 60 covered days and positive net profit after removing the best token and charging remaining cost. Keep sparse big winners separate. Weight profit 20, consistency 20, drawdown control 15, unrelated-token breadth 15, entry 10, exit 10 and execution feasibility 10. Normalize against comparable wallets by percentile, reverse risk percentiles and show component values. Freeze thresholds before evaluation.
- [ ] Validate on the next unseen 30 days against random matched wallets, including failed tokens. Simulate 10s, 30s, 1m and 5m delays with liquidity, fees and slippage. Report retained profitability, median outcome and worst drawdown. Remove future information from every historical decision.
- [ ] Add private dashboard and alerts. Show freshness, coverage, failures, cost, wallet reasons and evidence links. Example alert requires three independently funded shortlisted wallets buying one mint within 15 minutes. Deduplicate and expire stale events. A six-hour poll cannot meet this target. Use a persistent event listener and restart checkpoints for timely alerts. No automatic orders.
- [ ] Before enabling production run manual CI with calculation tests, provider schema probes, a real trace from mint to seller and transaction evidence, three model responses and two successful resume cycles. Fail closed on missing credentials for required stages. Publish status separately for collection, reconciliation and AI. Verify no secrets in logs. Disable schedule and roll back to last known good commit on persistent errors. Preserve the database.
