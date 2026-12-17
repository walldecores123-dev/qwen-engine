# Wallet Scout: bulk history and evidence-driven AI implementation specification

Status: IMPLEMENTATION DESIGN, not an implemented or benchmarked optimization.
Date: 2026-12-17. Repository: walldecores123-dev/qwen-engine.
Target branch: wallet-scout-agent. Inspected commit: 4e1cc95ebc7774e3f64b1a38e2bbb544a8e98b65.
Scope: edit the existing Python scout in place; preserve SQLite, encrypted checkpoints, report compatibility and the existing dashboard. Do not replace the application with another framework.

## 1. Objective and non-negotiable outputs

Find promising Solana wallets, finish their history quickly, reconstruct transactions and inventory, calculate reproducible profitability, and let AI investigate behavior and unresolved evidence. Report separately:
- discovery samples;
- fully fetched history within an explicit observation scope;
- reconciled accounting;
- profitable, unprofitable, insufficient history, and unresolved wallets;
- repeat-profit, large-win, holder and creator evidence.

Default evaluation window is 90 days. A wallet's complete lifetime history is an optional acquisition mode, not an assumption. Historical acquisitions before the window may be required to establish opening cost. An empty old page does not prove a wallet existed for 90 days. No AI answer can manufacture historical prices, missing acquisitions, linked-wallet ownership, or complete coverage.

Deliver incremental useful results: a reconciled token position can be reported while other positions remain unresolved, but never relabel partial PnL as whole-wallet PnL. A fully investigated loss-making wallet is a successful research outcome.

## 2. Current code audit: exact intervention points

| Location | Observed behavior | Required change |
|---|---|---|
| agent.py Client.policy | rpc=(120 RPM,60 requests/run,3000/day); local ceilings, not measured provider exhaustion | Separate provider quotas, credits, time and byte limits; configurable authenticated bulk adapter |
| Client.rpc | Helius standard RPC only | Retain as fallback; add provider-specific bulk history adapters |
| verify_history | Gets 25 signatures, fetches missing transactions individually, processes one page per selected wallet per invocation | Bulk full-transaction pages, persistent cursors, multiple fair rounds until budget ends |
| run | Discovery before history; pump up to 30% run; history up to 15%; reserves 150 seconds before whole deadline | History-first budget scheduling; accounting/checkpoint reserve; AI only after durable evidence progress |
| plan | Recomputes top five positive samples and deletes other investigations; called twice per run | Persist selected investigations until terminal state; maintain candidate queue separately |
| plan | Token list is sliced to five BEFORE eligibility filter | Filter eligible tokens first, then rank and limit |
| coverage | Counts completed Bitquery time windows | Distinguish indexer coverage, raw-history coverage, decoder coverage, price coverage and accounting completeness |
| wallets | Repeated scans of every wallet and trade; mint evidence scanned once per wallet; repeated calls from plan/run | Incremental dirty-wallet summaries; load holder evidence once; deep accounting for active/changed wallets only |
| ledger | Average-cost sample ledger, floats at output, closed counts are closed token positions | Keep discovery estimate separate; canonical accounting tracks actual round trips |
| reconcile | Matches Bitquery rows to archived balances; flags unindexed swaps/transfers, rent, multi-leg trades | Decode canonical transaction events; Bitquery is enrichment/cross-check, not mandatory accounting source |
| reconcile | Sorts by slot then signature; same-slot events block | Preserve authoritative transaction index; fetch block ordering only when necessary |
| reconcile | Token balances are summed by owner within the transaction | Distinguish touched-account balances from whole-wallet inventory; reconstruct account-level balances |
| reconcile | Fee conversion from nearby observed SOL trades only | Timestamped valuation service with explicit quality/staleness, null for unknown prices |
| reconcile | profitableDays collects days of completed cycles regardless of profitability | Track realized net results by day; count only days whose net result is positive |
| ai_review | Summary, first 40 positions, last 20 trades; JSON note and one evidence hash | Structured evidence bundles, complete summary coverage, targeted raw retrieval and bounded tool requests |
| investigate | One wallet, sequential roles, repeated model timeouts; no execution of evidence requests | Queue AI tasks per evidence version; bounded targeted research loop and tested capability registry |
| report_write | Any unqualified discovered wallet makes global research partial | Separate active-batch completion from qualification count and discovery backlog |
| workflow | 600-second pass every six hours; shared concurrency; restore searches runs without branch/schema lineage | Resume compatible checkpoints; explicit schema/branch/run manifest; do not describe six-hour scans as continuous |
| README | Describes older wallet-scout.yml, watch.json, 27-day logic and older artifact retention | Update to current worker, actual files, 90-day criteria and current storage behavior |

Inspected: scout/agent.py, scout/research.py, scout/test_agent.py, scout/test_research.py, scout/test_dashboard.cjs, scout/publish_status.py, scout/README.md, .github/workflows/scout-resumable.yml. Legacy WalletScout.cjs is outside this implementation path; inventory all workflows before disabling any older runner. Dashboard behavior was inspected through its contract test; implementation must inspect Dashboard.html before modifying it.

Latest completed run examined in this conversation: 50090227461, 905 tokens, 4716 wallets, 5 selected, 0 qualified, 2 model reviews, 14 reported errors. Selected coverage 0–1 days; rpc per-scan budget reached. This is a baseline observation, not a permanent status.

## 3. Compact target architecture

Keep agent.py as entry point and orchestration. Add only three focused modules:
- history.py: adapter protocol, bulk pagination, persisted scan lifecycle, fallback.
- accounting.py: canonical events, decoder registry, inventory, valuation and metrics.
- analysis.py: evidence packaging, model capabilities, validated research requests.
Keep research.py qualification/token assessments; move accounting implementation behind compatible wrappers. Do not create duplicate Store or HTTP clients.

Data flow:
discovery -> queued candidate -> fixed history scan -> raw archive -> canonical events -> ledger/metrics -> AI investigation -> report.
AI evidence requests return to the history/enrichment task queue. They cannot change balances, PnL or qualification.

## 4. Providers and capability negotiation

Primary: existing Helius credentials, getTransactionsForAddress.
Alternative: QuickNode authenticated RPC, same method name but its own adapter.
Optional: Alchemy bulk method; Solscan Pro enhanced account transactions.
Fallback: existing standard RPC signature pagination and per-signature transactions.

Official references checked during design:
- https://www.helius.dev/docs/rpc/gettransactionsforaddress
- https://www.helius.dev/pricing
- https://www.quicknode.com/docs/solana/getTransactionsForAddress
- https://www.quicknode.com/guides/solana-development/accounts-and-data/get-transaction-data-with-gettransactionsforaddress
- https://www.alchemy.com/docs/chains/solana/solana-api-endpoints/get-transactions-for-address
- https://pro-api.solscan.io/pro-api-docs/v2.0/reference/v2-account-transactions-enhanced

Current docs describe up to 1000 full transactions per Helius/QuickNode page and 100 per Alchemy page; verify account access and effective response limits with a tiny live probe. Helius current pricing lists 10 credits per 100 returned full transactions, rounded up, minimum 10; do not use old blog pricing. These are documented capabilities, not tested credentials or measured performance.

Solscan URL:
GET https://pro-api.solscan.io/v2.0/account/transactions/enhanced
Use address, cursor, from_time and to_time per current docs; adapt response pagination rather than guessing JSON fields. Verify token-account coverage and failed-transaction inclusion independently.

Example Helius request builder (contract sketch; validate against a captured live response):
```python
def history_request(wallet, start, end, cursor=None, page_size=100):
    options = {
        "transactionDetails": "full",
        "sortOrder": "asc",
        "limit": page_size,
        "encoding": "jsonParsed",
        "maxSupportedTransactionVersion": 1,
        "filters": {
            "tokenAccounts": "all",
            "blockTime": {"gte": start, "lt": end},
        },
    }
    if cursor is not None:
        options["paginationToken"] = cursor
    return {"jsonrpc": "2.0", "id": 1,
            "method": "getTransactionsForAddress",
            "params": [wallet, options]}
```
Confirm supported comparison operators, encoding, commitment and transaction-version fields per adapter. If an API only supports inclusive bounds, request inclusive bounds and enforce [start,end) locally. Include failed transactions because they can charge fees. Never silently drop unsupported transaction versions.

Capabilities stored per provider/account: full payload support, token-account scope, archival range, page limit, ordering fields, pagination semantics, status filtering, credit model, access status, checked_at. Unsupported method/access errors trigger an explicit fallback; a transport or schema error never means empty history.

Do not pass a cursor from one provider to another. Start a new scan over the same fixed scope and deduplicate transactions. Failed-provider progress remains available; coverage is only combined when scopes and semantics have been verified.

## 5. Persistence and transaction safety

Use additive schema migrations, backed up before mutation. New schema version in meta and checkpoint manifest. Existing trades/evidence remain readable. Never count legacy partial evidence as a completed bulk scan.

Illustrative SQL (implement migrations idempotently):
```sql
CREATE TABLE IF NOT EXISTS history_scans(
 id TEXT PRIMARY KEY, wallet TEXT NOT NULL, provider TEXT NOT NULL,
 scope_start INTEGER NOT NULL, scope_end INTEGER NOT NULL,
 account_scope TEXT NOT NULL, cursor TEXT, state TEXT NOT NULL,
 pages INTEGER NOT NULL DEFAULT 0, tx_count INTEGER NOT NULL DEFAULT 0,
 next_attempt INTEGER NOT NULL DEFAULT 0, last_error TEXT,
 updated INTEGER NOT NULL, UNIQUE(wallet,provider,scope_start,scope_end,account_scope)
);
CREATE TABLE IF NOT EXISTS raw_transactions(
 signature TEXT PRIMARY KEY, slot INTEGER NOT NULL, tx_index INTEGER,
 block_time INTEGER, payload TEXT NOT NULL, payload_hash TEXT NOT NULL,
 first_provider TEXT NOT NULL, fetched_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS wallet_transactions(
 wallet TEXT NOT NULL, signature TEXT NOT NULL, scan_id TEXT NOT NULL,
 PRIMARY KEY(wallet,signature,scan_id)
);
CREATE TABLE IF NOT EXISTS history_pages(
 scan_id TEXT NOT NULL, cursor_key TEXT NOT NULL, next_cursor TEXT,
 response_hash TEXT NOT NULL, tx_count INTEGER NOT NULL,
 PRIMARY KEY(scan_id,cursor_key)
);
CREATE TABLE IF NOT EXISTS canonical_events(
 id TEXT PRIMARY KEY, wallet TEXT NOT NULL, signature TEXT NOT NULL,
 event_index INTEGER NOT NULL, decoder_version TEXT NOT NULL,
 kind TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ce_wallet ON canonical_events(wallet,signature);
CREATE TABLE IF NOT EXISTS wallet_summaries(
 wallet TEXT PRIMARY KEY, evidence_version TEXT NOT NULL,
 accounting_version TEXT NOT NULL, payload TEXT NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS analysis_tasks(
 id TEXT PRIMARY KEY, wallet TEXT NOT NULL, evidence_version TEXT NOT NULL,
 role TEXT NOT NULL, state TEXT NOT NULL, payload TEXT,
 next_attempt INTEGER NOT NULL DEFAULT 0
);
```
Extend investigations with state, priority, scope_start/end, completion_reason, next_attempt and last_progress. States: queued, fetching, decoding, pricing, reconciling, reviewing, completed, blocked. A temporary block retains durable progress; scheduler may lend capacity to another wallet without deleting it.

Raw payloads from different providers can differ in representation. Compare economic fields before treating a different hash as a conflict; retain conflicting evidence with provenance rather than overwrite silently.

Atomic page algorithm:
```python
def ingest_page(store, scan, adapter, budget):
    budget.require_capacity(adapter.estimated_page_cost(scan))
    page = adapter.fetch_page(scan)       # network outside DB transaction
    adapter.validate_page(page, scan)     # schema/scope/order/version/cursor
    if page.next_cursor == scan.cursor and not page.terminal:
        raise PaginationStalled(scan.id)
    with store.db:
        # Use store.db.execute here: Store.execute commits immediately.
        persist_raw_and_wallet_links(store.db, scan, page)
        persist_page_receipt(store.db, scan, page)
        advance_scan_cursor(store.db, scan, page)
        mark_wallet_dirty(store.db, scan.wallet)
```
A crash before commit repeats the same page safely. A crash after commit resumes at the next cursor. Missing metadata, unknown block times, malformed records and provider truncation remain explicit gaps. An empty page with a next cursor is not terminal; cap empty-page chains and repeated cursor chains.

Completion means provider pagination exhausted for a fixed, finalized scope, all expected pages durable, no unresolved fetch failures, and account-scope limitations disclosed. It does not mean accounting or organic-growth verification succeeded.

## 6. Scheduling, selection and speed

Freeze each scan's end at a finalized cutoff and use UTC numeric timestamps. Maintain a separate delta scan after backfill completes. Never extend an unfinished scan's bounds on each run. Closed/current/previous token-account ownership must be covered by the adapter or separately investigated and disclosed.

Pin active wallets until completion or an explicit recorded terminal failure. Rank waiting candidates using documented evidence strength: repeated observed round trips, token diversity, sample profit, concentration, recent activity and estimated investigation cost. Add queues for holders/creators; they need not have positive realized sample profit. Selection scores are discovery heuristics, not proof.

Start with two active backfills, page size 100, then adapt toward 1000 if authorized and measured response size/latency permit. Single-writer SQLite coordinator; network workers may use at most two in-flight independent requests initially. Never share the current SQLite connection across worker threads or bypass global quotas. One cursor chain remains sequential.

For a 600-second run, proposed initial allocation:
- discovery: up to 45 seconds;
- history: up to 360 seconds;
- accounting/enrichment: up to 90 seconds;
- AI: up to 75 seconds;
- final report/checkpoint: reserved 30 seconds.
Treat these as tunable ceilings, not promises. Reassign unused time to history. Use a monotonic deadline; reject a request if its timeout cannot fit before the checkpoint reserve. Prioritize wallet history over optional holder snapshots.

Account separately for requests, provider credits, RPM/RPS, response bytes, wall time and model tokens. Reserve worst-case page credits before dispatch, reconcile to actual cost afterward. Respect Retry-After; record next_attempt instead of sleeping away the run. Distinguish local_scan_budget, local_daily_budget, provider_429, provider_credit_exhaustion, access_denied and deadline.

Proposed env contract (defaults are cautious starting values, not provider entitlements):
```text
SCOUT_HISTORY_PROVIDER=helius
SCOUT_HISTORY_PAGE_SIZE=100
SCOUT_HISTORY_CONCURRENCY=2
SCOUT_ACTIVE_WALLETS=2
SCOUT_HISTORY_SECONDS=360
SCOUT_CHECKPOINT_RESERVE_SECONDS=30
SCOUT_HISTORY_MODE=window
SCOUT_HISTORY_DAYS=90
SCOUT_AI_SECONDS=75
SCOUT_AI_MAX_TOOL_ROUNDS=2
SCOUT_AI_MAX_REQUESTS_PER_TASK=3
SCOUT_HISTORY_SHADOW=1
```
Add explicit per-provider credits/run and credits/day variables with conservative defaults derived from verified account access. Continue HELIUS_API_KEY; optional QUICKNODE_RPC_URL, ALCHEMY_API_KEY, SOLSCAN_API_KEY remain Actions secrets. URLs may contain credentials: redact them from all exception/log output.

Optimize storage before raising concurrency: one commit/page, parse each payload once, cache summaries by evidence version, load mint snapshots once, avoid rescanning all wallet history on every plan/report call. Cache finalized raw transactions indefinitely according to storage policy. Never refetch unchanged transactions just to rerun an AI review.

## 7. Canonical accounting: remove the Bitquery dependency

Retain Bitquery for discovery and valuations when useful. Build the canonical ledger directly from finalized transaction metadata and supported instruction decoders.

Canonical event contract:
```json
{
  "event_id": "signature:wallet:event_index:decoder_version",
  "signature": "...",
  "slot": 0,
  "transaction_index": null,
  "timestamp": 0,
  "wallet": "...",
  "kind": "swap|transfer|fee|rent|wrap|unwrap|mint|burn|unknown",
  "assets": [
    {"mint": "...", "raw_delta": "-123", "decimals": 6}
  ],
  "fee_lamports": "5000",
  "counterparty": null,
  "program_ids": [],
  "price_evidence_ids": [],
  "raw_evidence_ids": ["..."],
  "issues": []
}
```
Store raw amounts as integer strings and monetary arithmetic as Decimal. Floats are permitted only at the presentation boundary. Resolve loaded addresses for transaction encodings that need them. Preserve slot plus transaction index plus instruction order; never pretend lexical signature order is execution order.

Decoder requirements:
1. Resolve account ownership for pre/post token balances, including accounts created or closed in the transaction.
2. Track account-level balances. Untouched accounts are not zero; summing only accounts touched by this transaction is not a wallet portfolio snapshot.
3. Net internal token-account transfers and SOL wrapping/unwrapping without inventing buys or sells.
4. Decode fees, failed-transaction fees, supported tips, rent deposits and refunds separately. Rent is not automatically trading loss.
5. Use program/route evidence to group multi-hop swaps into wallet-level input/output. Balance deltas alone do not prove a swap: a transfer can look similar.
6. Unknown programs, Token-2022 fees/extensions, rebasing or unsupported operations remain unresolved; never force a guessed classification.
7. Deduplicate by transaction/instruction identity. Bitquery rows and decoded swaps must not both enter inventory as distinct trades.

Inventory: weighted average cost initially, to match existing behavior; record accounting method/version. Persist quantity, basis and unknown-basis quantity independently per asset. Backfill earlier acquisitions when opening inventory is nonzero. Transfers from an unproven related wallet do not inherit an invented cost. Preserve cost through verified internal transfers; disclose external outflows separately.

Valuation: use timestamped executed quote amounts and reliable historical SOL/USD or stablecoin prices, recording source, timestamp and tolerance. Do not assume every stablecoin is always $1. Missing/stale prices produce null USD metrics; native-denominated results can still be reported separately. Never substitute today's token price into old realized PnL.

Report gross trading PnL, trading fees/tips, total observed wallet fees, net realized PnL, unrealized PnL, external cash flows, unresolved basis and valuation coverage separately. Define fee-allocation policy so fees are counted once. Report portfolio drawdown only when sufficiently frequent valued snapshots exist. Return ROI only with an explicit capital denominator; deposits are not revenue.

Qualification keeps 90-day scope, completed pagination, valid balances, supported accounting, adequate valuation and at least five actual completed cycles with positive net PnL. Add stronger repeat-profit classification using profitable days, token diversity and concentration after defining versioned thresholds. Do not silently equate the existing five-cycle gate with proven consistency.

## 8. Use the AI models fully, with evidence and bounded actions

Goal: maximize useful analytical coverage per token and second, not fill every context window. Model availability in /models does not verify context capacity, latency, accuracy or account allowance.

Build an explicit tested model registry: ID, allowed roles, context_tokens, max_input_tokens, max_output_tokens, tokenizer/counter, tool/JSON support, timeout, latency/error measurements, last probe. Use current working general reasoning models as candidates, then promote by fixture results. Do not claim a particular model's context size until documented and tested. Replacing a timed-out model is not proof of better reasoning.

Three roles, reusing the existing intent:
- screener: reads all position/day aggregates and identifies repeatability, concentration and anomalies;
- investigator: reads relevant raw transaction groups and requests missing evidence;
- auditor: checks deterministic ledger invariants and challenges selected conclusions.
Independent audit requires an independently generated assessment; do not merely ask a third model to agree with the first. Role failure is recorded; successful roles remain usable.

Evidence packaging:
- Immutable manifest: wallet, scope, evidence_version, fetched/decoded/priced counts, unresolved gaps, accounting method and source hashes.
- Complete compact per-token and per-day tables; no arbitrary first-40/last-20 truncation.
- Stratified raw examples: biggest gains AND losses, fees, transfers, unknown routes, early acquisitions and recent activity.
- Chunk remaining transactions by token/lifecycle and time; every chunk includes opening/closing state and cross-chunk references.
- A coverage manifest lists every included/excluded chunk. Summaries always link to originals.

Token budgeting:
```python
usable = min(model.max_input_tokens,
             model.context_tokens - output_reserve - tool_reserve)
if token_count(bundle, model) > usable:
    bundle = build_hierarchical_bundle(bundle, usable)
```
Use the provider tokenizer when available; otherwise a conservative byte bound with headroom and shrink/retry on context errors. Do not silently truncate. Keep facts/metrics structured; text explains evidence and uncertainty.

Structured model response:
```json
{
  "wallet": "...",
  "evidence_version": "...",
  "role": "investigator",
  "findings": [
    {"claim": "...", "evidence_ids": ["..."],
     "confidence": "low|medium|high", "limitations": ["..."]}
  ],
  "requests": [
    {"kind": "transaction_detail", "signature": "...", "reason": "..."}
  ],
  "unknowns": ["..."],
  "recommended_next_action": "..."
}
```
Validate types, sizes, exact wallet/version and every evidence ID. Reject invented IDs and numerical profit claims inconsistent with the ledger. Keep model confidence separate from verified coverage.

Allowlisted research requests: transaction_detail(signature), historical_price(mint,time), account_owner(account,slot), related_activity(address,start,end), decode_instruction(signature,index). Only the host executes requests with verified arguments, read-only endpoints, quotas and scope. At most two rounds and three requests/task initially; stop when evidence repeats, budget ends or requests cannot improve the conclusion. No arbitrary URLs, shell commands, SQL, key access, transfers or model-written accounting facts. Token names/memos and all fetched text are untrusted inputs.

Cache review by wallet + evidence hash + model + role + prompt/schema version. Skip unchanged bundles. Use provider-aware circuit breakers; one bounded timeout/fallback cycle per task rather than consuming the whole scan trying every catalog model. Parallel role execution only when token/RPM capacity and deadline allow. Optional AI analysis must never prevent committing history.

## 9. Report, dashboard and operations

Add schemaVersion 3 while reading version 2 during transition. Preserve existing public keys until dashboard tests are updated together. Never populate netRealizedUSD with a gross sample.

Private wallet fields: lifecycle state; scan provider/scope; raw count; page progress; earliest/latest observed; pagination completion; account scope; decoder/valuation coverage; blocked reasons; reconciled position counts; sample vs canonical profit; AI evidence version and review status. Do not invent a completion percentage when total pages are unknown.

Public aggregates: discovered, queued, active, history-complete, accounting-complete, profitable, unprofitable, unresolved; requests/credits; progress since prior run. Expand publish_status.py's strict allowlist deliberately. Existing workflow prints addresses in CANDIDATE/SAMPLE lines: remove those public log lines if preserving the stated private-report policy; keep detailed addresses in encrypted report.

Separate executionStatus, historyStatus, accountingStatus and reviewStatus. A completed negative-profit assessment is complete; an uninvestigated discovery wallet must not keep the active batch permanently incomplete.

Checkpoint manifest: schema version, branch/lineage, source commit, DB checksum, run ID, scan scopes, encryption key version (no secret). Restore newest compatible valid checkpoint, verify checksum/integrity, and refuse silent resets. Never mix experimental branch snapshots into main automatically. Keep one writer per state lineage. Periodic durable external backup is required if history must outlive Actions artifact retention.

Scheduled Actions run only from the default branch and are not guaranteed continuous or exact. Keep manual validation on the feature branch; activate schedule only after the implementation passes review and integration. Update README's old workflow and artifact instructions.

## 10. Ordered implementation tasks for the coding agent

1. Inspect current HEAD and all workflow entry points; rebase this plan against any later changes. Record baseline fixtures and provider usage.
2. Add migration and checkpoint compatibility checks; pin investigations; fix eligible-token filtering order.
3. Add adapter protocol and Helius capability probe; implement atomic bulk pages and restart tests. Keep feature flag and standard RPC fallback.
4. Add canonical event decoding for supported common swap/transfer/fee/rent/wrap routes; preserve unresolved events.
5. Implement account inventory, acquisition backfill and valuation; compare supported fixture results against independently calculated expected totals.
6. Replace repeated full-table accounting with dirty-wallet summaries and fair history rounds; add provider credit controls.
7. Upgrade AI bundles, role queue, schemas, cache and bounded evidence requests.
8. Update report/dashboard/publication contract and docs.
9. Run shadow comparison on fixed selected wallets; promote only when acceptance criteria below pass. Push implementation and validation results separately from this design document.

Minimal adapter interface (design skeleton, not a runnable module):
```python
from dataclasses import dataclass
from typing import Protocol

@dataclass(frozen=True)
class HistoryPage:
    records: tuple[dict, ...]
    next_cursor: str | None
    terminal: bool
    account_scope: str
    provider: str
    estimated_credits: int

class HistoryAdapter(Protocol):
    def probe(self) -> dict: ...
    def fetch_page(self, scan) -> HistoryPage: ...
    def validate_page(self, page, scan) -> None: ...
    def estimated_page_cost(self, scan) -> int: ...
```
Provider wrappers must normalize their own response shapes into this interface; there is no universal raw response parser.

## 11. Tests and measurable acceptance gates

Retain:
python -m unittest discover -s scout -p 'test_*.py' -v
node scout/test_dashboard.cjs

Add targeted tests:
- Two-page fetch, restart between pages, replayed page, repeated cursor, malformed response, empty page with cursor, provider truncation.
- Crash before/after atomic commit: no lost rows or falsely advanced cursor.
- Provider switch with incompatible cursors: overlap deduplicated, complete scope re-established.
- 401/403/access errors, 429 Retry-After, unsupported method, credit budget and timeouts never become successful empty history.
- Active wallet stays selected when candidate rankings change; blocked wallet retains progress; terminal loss wallet releases slot.
- Finalized scope stays fixed across runs and midnight; new delta scan starts without a gap.
- Closed token accounts, incoming ATA transfers, untouched accounts, loaded addresses, missing owners.
- Multi-hop swap, internal transfers, wrapped SOL, rent refunds, failed fees, tips, decimals, unknown opening inventory, token-to-token swaps and unsupported Token-2022 operations.
- Actual transaction order within a slot; ambiguous order remains unresolved.
- Replay/restart yields identical Decimal ledger and no double fees or duplicate events.
- Missing/stale valuation keeps USD unknown; negative cycles do not count as profitable days.
- AI oversized input splits without omitted chunks; fabricated evidence and mismatched ledger claims rejected; timeout does not block checkpoint.
- Dashboard version-2 compatibility, version-3 nulls, no fake percentage, public/private log contract.
- Checkpoint corruption, branch/schema mismatch, older schema migration and rollback.

Benchmark fixed archived fixtures and a small live cohort: requests per 1000 unique transactions, credits, bytes, p50/p95 page latency, unique tx/sec, history completion time, decoding coverage, accounting completion, AI valid-response rate and token use. Compare like-for-like account scope and transaction set. A theoretical 10000 transactions / 1000 page size = 10 pages is not a speed claim.

Release requirements:
- All regression tests pass.
- At least one live multi-page history resumes across two runs and exhausts pagination for its stated scope.
- Bulk and independent reference retrieval agree on a sampled signature set; disagreements are investigated.
- Canonical fixture PnL matches expected exact amounts; an intentionally incomplete wallet remains unqualified.
- No active-wallet deletion from reprioritization.
- No secret leakage; restored checkpoint verified.
- Measured provider cost stays within configured allowance.
- Report explicitly states unresolved limits. Zero profitable wallets can be a valid outcome; never weaken accounting gates to produce a success.

## 12. Handoff instruction

Implement this as small changes to the existing worker, preserving public interfaces until tests are updated. Start with persistence, pinning and bulk history, then canonical accounting, then AI. Fetch current provider documentation and probe credentials before enabling a new adapter. Never silently purchase a plan or raise user spending. Keep deterministic financial calculations authoritative, expose all missing evidence, and produce a final before/after benchmark with actual completed-history and reconciled-wallet counts.

This commit contains the coding specification only. Runtime optimization, provider probes and new regression tests are future implementation tasks; they have not been executed by writing this file.
