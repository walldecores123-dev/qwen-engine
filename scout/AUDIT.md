# Codebase audit and implementation status
15 December 2026. Reviewed the tracked repository inventory through GitHub Actions because local execution is unavailable.

## Reviewed files
Root README and .gitignore; qwen-benchmark.yml; legacy WalletScout.cjs; BUILD-GUIDE.md; Dashboard.html; scout README; Set-ScoutSecrets.ps1; wallet-scout.yml; scout-check.yml; scaffold audit workflow. The Qwen workflow is a separate manual benchmark, not the hosted research worker.

## Defects addressed
| Risk | Change | Verification |
|---|---|---|
| Latest row limits omit previous exits | Fixed historical windows recursively split at saturation, with explicit blocked seconds | Split and saturation tests |
| Duplicate swaps inflate wins | Signature, trade index, owner and mint identity; SQLite uniqueness | Duplicate test |
| Interruption loses download progress | Atomic rows plus job completion, encrypted SQLite checkpoints | Restart and rollback tests |
| Floating point accounting drift | Decimal arithmetic until display conversion | Decimal and partial-sale tests |
| Lucky gain produces strong label | Show best-token subtraction and remaining cost; qualification blocked on unresolved evidence | Big-win and open-loss tests |
| Cache eviction silently erases past observations | Download previous encrypted SQLite artifact before running | Live restore run required |
| Quota resets between runs | SQLite per-day counters and pacing, including retries | Persistence test added below |
| Model failure stops analysis | Per-model errors, cooldown, validated JSON and safe evidence requests | Live response remains provider-dependent |
| Model invents evidence | Only supplied evidence IDs accepted; tools restricted to positions, coverage and finalized verification | Unknown IDs reject |
| Logs expose private research | Encrypted DB, report and execution log; public counts only | Workflow inspection |
| Dashboard shows old figures as current | Remove default metric snapshot; import latest report and show history queue | Script syntax check |

## New worker
Run python scout/agent.py. Python 3.12 standard library only. This avoids package supply and installation issues. SQLite stores jobs, normalized trades, observations, reviews, public-chain evidence and quota use. The report preserves the dashboard import structure.

The branch workflow scout-resumable.yml tests and executes this worker. It has no schedule. The previous wallet-scout.yml still targets the old JavaScript worker and is not the production deployment target. Do not enable both. Deployment into main requires the explicit approval previously requested after automatic review blocked activation.

## Implemented capabilities
- Profile and recent swap discovery, observed-price decline detection, $1M candidates and wallet-to-token expansion.
- Separate queues for market, token and wallet history. A 500-row page is split into overlapping time windows and deduplicated by transaction identity. Overfull one-second windows remain blocked rather than pretending complete.
- Prior 27 days requested within current provider access, with job coverage persisted so future runs can build beyond the provider rolling window.
- Gross realized, remaining cost, largest win, conservative stress, closed-token count, held positions and trade sizes.
- Helius finalized signature and transaction archive with restartable wallet and current token-account cursors when HELIUS_API_KEY exists.
- Three model roles with positions, coverage and verification tools, finite evidence rounds, explicit failures and cooldown.
- Reports, raw evidence, job states and provider usage retained in the encrypted snapshot.
- Dashboard reads imported report, shows unresolved data and polls public job stages.

## Remaining constraints
These are real gaps, not completed features.
1. Missing Helius credential prevents transaction verification in current runs. User has said they will add it.
2. Full economic reconciliation needs opening holdings, historical token-account coverage including closed accounts, transfer basis, network fees and tips, rent and wrapped SOL handling. No wallet is marked qualified before that work is complete.
3. A free rolling history feed cannot supply the document's 60 days on day one. Archive entitlement or accumulated observations is required.
4. No globally exhaustive token feed or launch-program indexing exists yet. Profiles and swap windows have explicit coverage limits.
5. Same-owner groups, creator provenance, all-time peaks and independent buyer counts are not established.
6. Continuous listeners, private alerts, historical out-of-sample evaluation and copy-delay execution modelling remain unimplemented.
7. Artifacts expire after 90 days. This improves recovery but does not replace a permanent private database or external backups.
8. Independent reviewer availability is not guaranteed. Errors and absent reviews must remain visible.
9. Quotas are request counters, not exact Bitquery credit accounting. Provider point costs vary and account entitlements still govern access.

## Safe deployment acceptance
Run unit tests, live schema checks, one successful collection and one restored collection. Inspect queue progression and duplicates. Confirm missing credentials and unavailable models cannot become success claims. Keep the schedule disabled until deployment approval is given. The branch remains a development build with substantial improvements, not the complete original specification.
