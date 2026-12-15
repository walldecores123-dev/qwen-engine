# Solana wallet scout

This branch adds a scheduled research collector to the existing Qwen benchmark repository.

## Setup

In GitHub repository Settings > Secrets and variables > Actions, add:
- `BITQUERY_TOKEN` with access to the Solana Trading.Trades API.
- `NVIDIA_API_KEY` for the selected hosted models.

Run the Wallet scout workflow manually from Actions after merging this branch. Scheduled workflows run on the default branch. It runs every six hours. The first run starts a watchlist. Later runs compare prices to prior observations and review tokens that decline 70% from an observed high or 70% over 24 hours. Reports are downloadable Actions artifacts. The watchlist uses the Actions cache and can be evicted. It is not durable long-term storage.

The collector calls DEX Screener for token profiles and pair snapshots, Bitquery for sample trades, and NVIDIA for narrative review. A missing Bitquery key allows price monitoring only. Missing NVIDIA key skips model review.

## Research limitations

This is a sampled scout, not a complete historical ledger or certified profit ranking. Bitquery queries have row limits and require the appropriate account access. Gross average-cost estimates omit network fees, tips, cross-wallet transfers, pre-existing inventory, price impact, and unsupported routes. A 24-hour price fall may be relative to a different pool. Creator linkage and wallet ownership need additional on-chain verification. The AI outputs are advisory.

Before using results for decisions, complete pagination and reconciliation of the full wallet history, durable storage, Helius verification, independent PnL checks, and live endpoint validation. Do not interpret `repeat candidate` as verified profitability.
