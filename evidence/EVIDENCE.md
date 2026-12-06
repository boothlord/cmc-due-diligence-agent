# Live API Evidence — Build with CMC

All calls below were made live against the CoinMarketCap Pro API
(`https://pro-api.coinmarketcap.com`) on **Saturday, 6 December 2026,
09:22–09:24 WIB** (02:22–02:24 UTC) through the registered Muse connector
`custom.coinmarketcap`. The API key was carried by the connector's
credential surrogate and swapped in by the runtime; the key value never
appears in this repository.

## Calls and credit cost

Credit counts are the `credit_count` values in each response's `status`
object, copied verbatim from the saved JSON files.

| # | Endpoint | How called | File | credit_count |
|---|----------|-----------|------|--------------|
| 1 | `GET /v1/global-metrics/quotes/latest` | connector helper `cmc.py global` (credential verification) | (same payload shape as #2) | 1 |
| 2 | `GET /v1/global-metrics/quotes/latest` | agent run `--symbols BTC,ETH,SOL` | `global_metrics.json` | 1 |
| 3 | `GET /v1/cryptocurrency/quotes/latest?symbol=BTC,ETH,SOL` | agent run `--symbols BTC,ETH,SOL` | `quotes_BTC_ETH_SOL.json` | 1 |
| 4 | `GET /v1/cryptocurrency/listings/latest?start=1&limit=10` | agent run `--top 10` | `listings_top10.json` | 1 |
| 5 | `GET /v1/cryptocurrency/quotes/latest` (top-10 symbols) | agent run `--top 10` | `quotes_top10.json` | 1 |
| 6 | `GET /v2/cryptocurrency/ohlcv/historical` (per symbol) | agent runs + one direct helper probe | `ohlcv_historical_error.json` | 0 per attempt |

**Total credits consumed by the live verification: 5.**

## OHLCV historical on the Basic plan

The OHLCV historical endpoint is **not included in the current plan**.
Every attempt returned HTTP 403 with CMC error_code 1006,
"Your API Key subscription plan doesn't support this endpoint."
(`credit_count: 0`, see `ohlcv_historical_error.json`). The agent detected
this and fell back to quote-window volatility for every asset, exactly as
designed; no run failed because of it.

## Reports produced by the live runs

- `../reports/report-20261206-022324-symbols.md` / `.json` —
  `python3 agent.py --symbols BTC,ETH,SOL`, live mode.
  BTC composite 39.1 (Weak), ETH 43.8 (Weak), SOL 43.3 (Weak);
  market regime risk-off, total market cap $1.62T, BTC dominance 54.0%.
- `../reports/report-20261206-022345-top10.md` / `.json` —
  `python3 agent.py --top 10`, live mode.

## Cache behaviour

Every successful live response is cached under `../cache/` keyed by
endpoint + parameters. A repeat run of `--symbols BTC,ETH,SOL` after the
live runs created no new cache files and made zero new API calls.
