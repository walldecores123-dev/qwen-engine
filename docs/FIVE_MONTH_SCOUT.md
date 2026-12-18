# Five-month Solana crash research instructions

Use these instructions with scout/agent.py on wallet-scout-agent. Treat all findings as research. Never trade, sign transactions or ask for wallet keys.

## Search objective

For each run subtract five calendar months from the UTC observation time, clamping to the final valid day of the month. Record start, end and data gaps. Include older tokens that crashed inside this window. Seek all profitable traders, including small winners. Keep losing and unresolved trades for comparison. Separate a recovered crash from a token still near its low.

## Current worker

1. Restore the encrypted checkpoint. Use Bitquery Trading.Trades for historical swaps. Sample ten-minute windows across the five months, resume unfinished jobs, and split pages reaching 500 records. Saturated one-second intervals remain blocked. Track both non-cash mints, keeping unsupported pairs out of profit calculations. Never claim exhaustive Solana coverage.
2. Refresh DEX Screener quotes before selecting targets. Retain 70% drops and $1M market cap candidates for broad discovery. Neither qualifies as a 99% collapse on its own. Missing prices, empty pools and stale quotes are unknowns.
3. For each mint and UTC hour take one observed USD unit price per trader and calculate the median across at least three traders. Use the lower median of two successive available hours as a peak proxy. A later qualifying hour at or below 1% of that proxy is a historical crash candidate. The hours may have gaps. Retain peak time, low time, latest observation and drawdown. Review pool migration, wash trading, unusual supply changes and liquidity before interpreting the result.
4. Persist eligible mints and rotate bounded jobs, searching backwards from the crash hour when possible. Avoid duplicate trades by transaction, index, trader and mint. Keep recovery history and unresolved jobs.
5. In report.json inspect fiveMonthCrashes.positiveWallets. Include every observed positive gross sample, even below $1. Keep incomplete cost basis, unsupported swaps and ambiguous ordering visibly unresolved. Large sample means at least $1,000 gross on one closed mint without ledger issues. Repeat sample means three such profitable closed mints of any positive amount across three UTC sale dates. Both are screening labels. Measure exits before the low using the last observed sale. Do not infer intent.
6. The active investigation queue currently admits up to five wallets with positive overall sampled gross results. Prioritize repeat and large crash candidates when slots open. Do not remove token-level winners from the report if overall results are negative.

## Helius access and evidence

The owner obtains the provider key from https://dashboard.helius.dev and stores it as the GitHub Actions repository secret HELIUS_API_KEY. The workflow injects it at runtime. Never print the key, request URL, secret value or signed credentials. A mint is a public token identifier discovered from swaps. It is never the API key.

Use Client.rpc to call mainnet via HTTPS POST JSON-RPC. Request getTransactionsForAddress for wallet owners, full details, tokenAccounts all, fixed blockTime bounds, finalized commitment and saved paginationToken. Persist each page before advancing. Check provider access before assuming coverage. When unsupported, preserve bulk cursors and use getTokenAccountsByOwner for both token programs, getSignaturesForAddress and getTransaction where available. Current accounts alone can miss closed accounts. Missing key or exhausted budget means deferred verification. Never replace missing evidence with zero.

Keep existing rate and credit budgets. Current workflow requests up to 500 full records per page, reserves 50 credits for that page and limits RPC use to 600 credits per run. Check https://www.helius.dev/pricing and https://www.helius.dev/docs/rpc/gettransactionsforaddress when updating settings.

## Evidence required beyond current automation

The current owner verification window is 90 days. For a five-month verified finding, backfill the identical five-month wallet interval and earlier acquisition lots where necessary. Keep the finding unresolved until reconciled. Deduct fees, tips and losses, match transfers and opening inventory, distinguish creators, related wallets and bots, and separate unsold holdings. Never treat transfers or newly minted inventory as free profit.

For consistency, require positive net results in at least three separate monthly periods and positive aggregate net profit after removing the largest win. Report all losing months, sample size, win rate, drawdown and unpriced inventory. Compare entry time, hold duration, position size, exits before collapse and repeated wallet overlap against losing traders and matched non-crashing tokens. Mark absent controls or incomplete histories explicitly. AI may summarize evidence and flag anomalies. It must not invent transactions, calculate final balances or override evidence gates.

Return the searched interval, observed coverage, blocked jobs, token mints, trader counts, positive samples, large and repeat candidates, verified net profits, unresolved reasons and patterns with denominators. Keep wallet-level results in the encrypted report. Zero observed matches never proves zero real matches.
