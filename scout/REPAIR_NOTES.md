# Scout repair and evidence contract

The worker now uses canonical missing history intervals, bounded persistent investigations, a 90-day target, separated collection/RPC/AI time budgets, shared finalized transaction evidence, conservative balance/fee reconciliation, dynamic qualification, model fallback and report schema version 2.

The dashboard reads aggregate telemetry from scout-status and imports the matching encrypted private report. It never requests API secrets. Wallet counts are no longer capped at 200. It displays actual model attempts, evidence gaps and candidate classifications.

Qualification is limited to the stated owner/observed-token-account window. Unknown opening costs, transfers, unsupported routes, same-slot ordering, fee conversion or native rent differences block qualification. Current risk assessments are sample evidence, not certification of organic growth or proof of common ownership. Creator evidence identifies an initial mint authority, not a natural person. Large trade candidates are not claims about wealth.

The Python workflow replaces legacy scheduled collection. Schedule becomes active only on the repository default branch. No 24/7 claim is made for six-hour batch runs.

Public status contains aggregates and model/provider health categories only. Full transactions, wallet records, events and errors remain in the encrypted scout-state artifact. Retain a dedicated SCOUT_STORAGE_KEY; changing a fallback NVIDIA encryption key without migrating old artifacts prevents recovery.

Validation: original storage/accounting tests plus missing-range, bounded planning, qualification, evidence-response, fallback and dashboard-contract tests. Live provider errors and qualification gaps must be reviewed separately from a green execution status.
