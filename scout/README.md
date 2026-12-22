# Solana wallet scout

[Runs and downloads](https://github.com/walldecores123-dev/qwen-engine/actions/workflows/wallet-scout.yml) · [Full architecture and outstanding work](BUILD-GUIDE.md)

The Actions job runs at 00:17, 06:17, 12:17 and 18:17 UTC on main. Run manually from Actions if needed. Pushes changing wallet-scout.yml on main or the scout branch also start a scan. This is periodic research, not a continuously connected listener.

Set BITQUERY_TOKEN and NVIDIA_API_KEY as Actions secrets. Prefer setting SCOUT_STORAGE_KEY to a long random passphrase before the first main run. When absent the workflow uses the NVIDIA secret as the GPG passphrase. Keep the original passphrase privately for decryption. A changed passphrase cannot unlock existing snapshots. Before rotating, download and decrypt the last snapshot, migrate the cache, or explicitly clear watch3 caches to restart history. Never commit unencrypted reports. The public repository only needs aggregate counts.

Download the run artifact and extract locally. With GnuPG installed run:

```powershell
gpg --output report.json --decrypt report.gpg
gpg --output watch.json --decrypt watch.gpg
```

Enter the corresponding passphrase in the GPG prompt. Reports contain trader addresses, sample calculations, model reviews and errors. Watch snapshots hold recent pool observations and selected sellers. Cache eviction resets automatic history. Artifacts expire after 30 days. The first branch cache is separate from main.

The live authentication check returned trades and answers from both Nemotron models. The selected Mistral endpoint returned HTTP 410. Missing reviews are recorded. Never infer independent agreement from the other models. A green workflow indicates job execution. Inspect counts and warnings for partial data.

## Research limitations

This is a sampled scout, not a complete historical ledger or certified profit ranking. Bitquery queries have row limits and require the appropriate account access. Gross average-cost estimates omit network fees, tips, cross-wallet transfers, pre-existing inventory, price impact, and unsupported routes. A 24-hour price fall may be relative to a different pool. Creator linkage and wallet ownership need additional on-chain verification. The AI outputs are advisory.

Before using results for decisions, complete pagination and reconciliation of the full wallet history, durable storage, Helius verification, independent PnL checks, and live endpoint validation. Do not interpret `repeat candidate` as verified profitability.

## Reviewer and request pacing update
MiniMax M3.1 Flash replaces the unavailable Mistral endpoint as independent reviewer. Its provider model card describes agent workflows and long-context reasoning. There is no crypto-forensics accuracy benchmark here. Validate claims against transaction evidence.

DEX profiles run at up to 54 RPM and token snapshots at 270 RPM, both 90% of published endpoint ceilings. Actual demand is lower. Set repository variables BITQUERY_PLAN_RPM and NVIDIA_PLAN_RPM to verified account ceilings. The collector uses 90% of those values. Until configured, pacing remains 3 and 2 RPM respectively. Retry-After is honoured. Per-pass request budgets remain 24 for Bitquery and 6 for NVIDIA. An increased RPM does not increase monthly points or guarantee faster model responses.

The scout finds sellers and checks up to 2000 rows over 27 days. Its ten-position, five-sale-day label is preliminary. The build guide's 30 closed positions, 60 days, fee and transfer reconciliation, independent-token assessment and future observation criteria are not implemented. Do not present the label as final qualification.

## Fallen-token study: free-source setup

`python scout/study.py run` (or one stage at a time) builds the fallen-token study from free sources.

- **Token universe.** `discover` reads GeckoTerminal pools, new pools and trending pools plus DexScreener profiles. These are current snapshots with no free historical feed, so each run adds to the study's own token history. Run it daily; the first-seen time is kept in each token's classification evidence.
- **Helius (free key).** Set `HELIUS_API_KEY` in the environment before running. RPC calls then go to Helius with their own budgets (`STUDY_HELIUS_RPM`, `STUDY_HELIUS_RUN`, `STUDY_HELIUS_DAILY`; defaults 300 per minute, 3000 per run, 25000 per day) and fall back to the public endpoint if the key is rejected. The key is only placed in the request URL and is never logged or stored.
- **Wallet history.** With a key, `traders` also decodes each trader's own transactions (`STUDY_WALLET_DECODE`, default 100 per page; `STUDY_TRADER_RPC`, default 2500 calls per run). Pages that are only partly decoded are served again, never skipped. A wallet counts as having a complete history only when every signature back to the start was enumerated and decoded.
- **Labels.** `exit_skill` means the wallet sold before the fall confirmation at a verified profit and is not the token's creator or a launch-slot (2 slots) buyer. `fallen_exit_skill:N` on a wallet counts those tokens. The full list is exported to `data/study/export/exit-skill-wallets.json`.
- **Gate.** The consistency gate uses full positions rebuilt from swaps and the measured history length. It rejects any wallet whose history is incomplete or shorter than 90 days, and names the reasons.
- **Crashed stages.** A stage that raises is now shown as `ERROR` in `RUN_STATE.md` and stays eligible for re-run instead of being marked complete.
