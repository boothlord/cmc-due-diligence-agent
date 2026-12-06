# CMC Due-Diligence Agent

**An autonomous multi-step agent that chains CoinMarketCap Pro API endpoints, scores crypto assets with transparent hand-checkable math, and emits a verdict report you can verify line by line.**

Built for **Build with CMC** (DoraHacks) - track: **AI Agents and Automation**.

## What it does

Given a set of symbols (or the top N assets by market cap), the agent:

1. **Reads the market regime** from global metrics (total market cap, its
   day-over-day direction, BTC/ETH dominance) so every verdict has context.
2. **Scans the universe** via listings.
3. **Deep-dives each asset** with quotes plus ~90 days of daily OHLCV
   history. If OHLCV is plan-gated (HTTP 400/403 on the Basic tier), the
   agent degrades gracefully to a quote-window volatility estimate instead
   of failing.
4. **Scores** each asset on four documented factors and a weighted
   composite with verdict bands.
5. **Writes a report** - Markdown for humans, JSON for machines - where
   every score carries a one-line explanation built from the actual
   numbers, so anyone can re-derive the verdict from the raw CMC data.

## CoinMarketCap Pro API endpoints used

| Endpoint | Used for |
|---|---|
| `GET /v1/global-metrics/quotes/latest` | Market regime context (total cap, dominance, direction) |
| `GET /v1/cryptocurrency/listings/latest` | Universe scan / picking the top-N set |
| `GET /v1/cryptocurrency/quotes/latest` | Per-symbol deep dive (price, % changes, volume, supply, FDV) |
| `GET /v2/cryptocurrency/ohlcv/historical` | Daily OHLCV, ~90 days, for realized volatility (plan-gated on Basic; graceful fallback) |

Live responses are cached under `cache/` keyed by endpoint + parameters,
so re-runs cost zero extra API credits.

## How the scores are computed

Each factor is 0-100. Formulas also live in the docstrings of
`scoring.py`.

- **Momentum** - weighted mean of the quote's percent-change windows,
  `x = 0.15*p24h + 0.30*p7d + 0.30*p30d + 0.25*p90d`, squashed with
  `50 + 50*tanh(x/25)` so extreme moves saturate instead of dominating.
  A perfectly flat asset scores 50.
- **Liquidity** - turnover ratio `r = volume_24h / market_cap`, mapped on a
  log scale: `r = 0.1% -> 0`, `r = 50% -> 100`. The explanation adds a
  stability note from `volume_change_24h` (fading / steady / surging).
- **Dilution safety** - `100 * (0.6 * market_cap/FDV + 0.4 *
  circulating/(max_supply or total_supply))`. Higher = less dilution risk.
  A fully circulating supply scores 100.
- **Volatility** - stdev of daily close-to-close returns from OHLCV,
  mapped with `clamp(110 - 1200*sigma_daily)`: 1%/day -> 98, 3%/day -> 74,
  5%/day -> 50. Regime label: sigma < 2% **Calm**, < 4.5% **Normal**,
  otherwise **Turbulent**. Fallback when OHLCV is unavailable: dispersion
  (stdev) of the four percent-change windows, used as a rough daily-sigma
  proxy and labelled as a fallback in the report.

**Composite** = `0.30*Momentum + 0.25*Liquidity + 0.20*Dilution +
0.25*Volatility`.

**Verdict bands:** 75+ **Strong** | 60-74 **Constructive** | 45-59
**Watch** | 30-44 **Weak** | <30 **Avoid**.

## Setup

Python 3.10+, standard library only - no pip installs.

```bash
export CMC_API_KEY=your-cmc-pro-api-key
# or: cp .env.example .env  and put the key in .env
```

If no key is set, the client automatically uses the registered Muse
connector `custom.coinmarketcap` instead: each call shells out to the
connector helper, which authenticates with a surrogate credential that
the runtime swaps for the real key. The key never touches this repo.

## Usage

```bash
# Deep-dive specific assets (live API)
python3 agent.py --symbols BTC,ETH,SOL

# Score and rank the top 20 by market cap (live API)
python3 agent.py --top 20

# Full pipeline with zero network and zero key (canned sample data)
python3 agent.py --offline --symbols BTC,ETH,SOL
python3 agent.py --offline --top 6
```

Reports land in `reports/report-<timestamp>-<mode>.md` and `.json`.

## Sample output (offline run, sample data)

```
[1/5] Fetching global market metrics ...
      Market regime: risk-on - total market cap $3.64T, expanding +1.84% vs yesterday, BTC dominance 54.6%, ETH dominance 11.3%.
[2/5] Symbol mode: deep-diving BTC, ETH, SOL
[3/5] Fetching quotes (deep dive) ...
[4/5] Fetching OHLCV history and scoring ...
      BTC: composite 74.0 -> Constructive (Normal)
      ETH: composite 78.2 -> Strong (Normal)
      SOL: composite 67.0 -> Constructive (Normal)
[5/5] Writing reports ...
```

Excerpt from the generated report:

| # | Asset | Price | Composite | Verdict | Regime |
|---|-------|-------|-----------|---------|--------|
| 1 | ETH (Ethereum) | $3,412.00 | 78.2 | Strong | Normal |
| 2 | BTC (Bitcoin) | $97,420.00 | 74.0 | Constructive | Normal |
| 3 | SOL (Solana) | $214.50 | 67.0 | Constructive | Normal |

> **BTC - Dilution safety 94.2** - Market cap is 94% of FDV; 6% of supply
> still to circulate. **Volatility 82.1** (Normal, OHLCV history) -
> Daily-return stdev 2.33% over 89 days of OHLCV history.

## Live run (real API data, 6 Dec 2026)

The pipeline was run live against the CoinMarketCap Pro API on
**6 December 2026, 09:23 WIB** via the registered Muse connector
`custom.coinmarketcap` (no local key; see Setup). Full raw responses,
credit counts and run notes are in [`evidence/`](evidence/EVIDENCE.md).

Market context at run time: **risk-off** - total market cap $1.62T,
contracting -0.89% vs yesterday, BTC dominance 54.0%, ETH dominance
10.2%.

| # | Asset | Price | Composite | Verdict | Regime |
|---|-------|-------|-----------|---------|--------|
| 1 | ETH (Ethereum) | $1,359.46 | 43.8 | Weak | Turbulent |
| 2 | SOL (Solana) | $58.87 | 43.3 | Weak | Turbulent |
| 3 | BTC (Bitcoin) | $43,590.74 | 39.1 | Weak | Turbulent |

Factor detail (Momentum / Liquidity / Dilution safety / Volatility):
ETH 9.1 / 84.4 / 100.0 / 0.0 - SOL 11.4 / 85.4 / 92.8 / 0.0 -
BTC 7.0 / 71.2 / 95.8 / 0.0.

Honest note on the volatility factor: the OHLCV historical endpoint is
**not included in the Basic plan** (HTTP 403, CMC error 1006), so every
asset used the quote-window fallback, whose dispersion proxy saturated
the volatility score to 0.0 in this risk-off tape. Liquidity and dilution
scores came from live quote data as usual. A `--top 10` live run was also
completed (listings + quotes, 1 credit each); see `evidence/` and
`reports/report-20261206-022345-top10.md`. Total cost of the whole live
verification: **5 API credits**.

## Sample data

Everything in `samples/` is **canned, hand-made sample data** in the real
CMC response shape (global metrics, listings for 6 coins, quotes, and
90-day OHLCV series for BTC/ETH/SOL). It exists so the demo runs anywhere
with no key and no network. It is **not** live market data. Live results
from real API runs are in the "Live run" section above and in
`evidence/`.

## Layout

```
agent.py        CLI orchestrator: regime -> scan -> deep dive -> score -> report
cmc_client.py   CMC Pro API client (key handling, response cache, offline mode)
scoring.py      The four scoring factors + composite + verdict bands
samples/        Canned CMC-shaped responses for --offline mode
reports/        Generated verdict reports (Markdown + JSON)
evidence/       Raw live API responses + EVIDENCE.md from the verified live run
```
