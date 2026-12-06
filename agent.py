#!/usr/bin/env python3
"""Multi-step due-diligence agent on the CoinMarketCap Pro API.

Pipeline (each step is printed as it runs):
    1. Market regime   - global metrics set the context for every verdict.
    2. Universe scan   - listings/latest (skipped in --symbols mode except
                         for the context line; used to pick the --top set).
    3. Deep dive       - per-symbol quotes + daily OHLCV (~90 days). OHLCV
                         may be plan-gated on Basic; the agent degrades to
                         quote-window volatility instead of failing.
    4. Scoring         - momentum / liquidity / dilution / volatility,
                         weighted composite + verdict band (see scoring.py).
    5. Report          - reports/report-<timestamp>.md and the same data
                         as .json. Every number in the report traces back to
                         a CMC response, so the verdict is checkable.

Usage:
    python3 agent.py --symbols BTC,ETH,SOL
    python3 agent.py --top 20
    python3 agent.py --offline --symbols BTC,ETH,SOL
    python3 agent.py --offline --top 6
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

from cmc_client import CMCClient, CMCError
from scoring import WEIGHTS, score_asset

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))


def market_regime(global_data: dict) -> str:
    """One-line regime statement from global metrics."""
    usd = global_data.get("quote", {}).get("USD", {})
    total_cap = usd.get("total_market_cap") or 0.0
    cap_chg = usd.get("total_market_cap_yesterday_percentage_change")
    btc_dom = global_data.get("btc_dominance")
    eth_dom = global_data.get("eth_dominance")
    parts = [f"total market cap ${total_cap / 1e12:.2f}T"]
    if cap_chg is not None:
        direction = "expanding" if cap_chg >= 0 else "contracting"
        parts.append(f"{direction} {cap_chg:+.2f}% vs yesterday")
    if btc_dom is not None:
        parts.append(f"BTC dominance {btc_dom:.1f}%")
    if eth_dom is not None:
        parts.append(f"ETH dominance {eth_dom:.1f}%")
    mood = "risk-on" if (cap_chg or 0) >= 0 else "risk-off"
    return f"Market regime: {mood} - " + ", ".join(parts) + "."


def render_markdown(report: dict) -> str:
    lines = []
    lines.append(f"# Due-Diligence Report - {report['generated_at']}")
    lines.append("")
    lines.append(f"**Mode:** {report['mode']}  ")
    lines.append(f"**Market context:** {report['market_regime']}")
    lines.append("")
    lines.append(
        "Composite = "
        + " + ".join(f"{k} {v:.0%}" for k, v in WEIGHTS.items())
        + ". Bands: 75+ Strong, 60-74 Constructive, 45-59 Watch, "
          "30-44 Weak, <30 Avoid."
    )
    lines.append("")
    lines.append("## Ranking")
    lines.append("")
    lines.append("| # | Asset | Price | Composite | Verdict | Regime |")
    lines.append("|---|-------|-------|-----------|---------|--------|")
    for i, r in enumerate(report["results"], 1):
        price = r["price_usd"]
        price_s = f"${price:,.2f}" if price is not None else "n/a"
        lines.append(
            f"| {i} | {r['symbol']} ({r['name']}) | {price_s} | "
            f"{r['scores']['composite']:.1f} | {r['verdict']} | "
            f"{r['volatility_regime']} |"
        )
    lines.append("")
    lines.append("## Detail")
    for r in report["results"]:
        s = r["scores"]
        e = r["explanations"]
        lines.append("")
        lines.append(
            f"### {r['symbol']} - {r['name']} "
            f"(CMC rank {r['cmc_rank']}) - {r['verdict']} "
            f"({s['composite']:.1f}/100)"
        )
        src = "OHLCV history" if r["ohlcv_used"] else "quote-window fallback"
        lines.append("")
        lines.append(f"- **Momentum {s['momentum']:.1f}** - {e['momentum']}")
        lines.append(f"- **Liquidity {s['liquidity']:.1f}** - {e['liquidity']}")
        lines.append(
            f"- **Dilution safety {s['dilution_safety']:.1f}** - "
            f"{e['dilution_safety']}"
        )
        lines.append(
            f"- **Volatility {s['volatility']:.1f}** "
            f"({r['volatility_regime']}, {src}) - {e['volatility']}"
        )
    lines.append("")
    lines.append("---")
    lines.append(
        "Data: CoinMarketCap Pro API (global-metrics, listings, quotes, "
        "OHLCV historical). Scores computed locally by scoring.py; see "
        "README.md for formulas."
    )
    lines.append("")
    return "\n".join(lines)


def run(args) -> int:
    client = CMCClient(offline=args.offline)

    # Step 1 - market regime context.
    print("[1/5] Fetching global market metrics ...")
    global_data = client.global_metrics()
    regime_line = market_regime(global_data)
    print(f"      {regime_line}")

    # Step 2 - decide the universe.
    if args.symbols:
        symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        print(f"[2/5] Symbol mode: deep-diving {', '.join(symbols)}")
    else:
        print(f"[2/5] Scanning listings for the top {args.top} by market cap ...")
        listing = client.listings(limit=max(args.top, 1))
        symbols = [a["symbol"] for a in listing[: args.top]]
        print(f"      Universe: {', '.join(symbols)}")

    # Step 3 - deep dive: quotes for all symbols in one call.
    print("[3/5] Fetching quotes (deep dive) ...")
    quotes = client.quotes(symbols)
    missing = [s for s in symbols if s not in quotes]
    if missing:
        print(f"      WARNING: no quote data for: {', '.join(missing)}")
    symbols = [s for s in symbols if s in quotes]
    if not symbols:
        print("ERROR: no symbols could be resolved.", file=sys.stderr)
        return 1

    # Steps 3b + 4 - OHLCV per symbol, then scoring.
    print("[4/5] Fetching OHLCV history and scoring ...")
    results = []
    for sym in symbols:
        ohlcv = client.ohlcv_daily(sym, count=90)
        if ohlcv is None:
            print(f"      {sym}: OHLCV unavailable (plan-gated?) - fallback on")
        result = score_asset(quotes[sym], ohlcv)
        results.append(result)
        print(
            f"      {sym}: composite {result['scores']['composite']:.1f} "
            f"-> {result['verdict']} ({result['volatility_regime']})"
        )
    results.sort(key=lambda r: r["scores"]["composite"], reverse=True)

    # Step 5 - reports.
    print("[5/5] Writing reports ...")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    stamp += "-symbols" if args.symbols else f"-top{args.top}"
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": "offline (sample data)" if args.offline else "live (CMC Pro API)",
        "market_regime": regime_line,
        "weights": WEIGHTS,
        "results": results,
    }
    reports_dir = os.path.join(REPO_ROOT, "reports")
    os.makedirs(reports_dir, exist_ok=True)
    md_path = os.path.join(reports_dir, f"report-{stamp}.md")
    json_path = os.path.join(reports_dir, f"report-{stamp}.json")
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(render_markdown(report))
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    print(f"      Markdown: {md_path}")
    print(f"      JSON:     {json_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Multi-step due-diligence agent on the CoinMarketCap Pro API."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--symbols", help="Comma-separated symbols to deep-dive, e.g. BTC,ETH,SOL"
    )
    group.add_argument(
        "--top", type=int, help="Score the top N assets by market cap and rank them"
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Use canned responses from samples/ (no network, no API key)",
    )
    args = parser.parse_args()
    if args.top is not None and not (1 <= args.top <= 100):
        parser.error("--top must be between 1 and 100")
    try:
        return run(args)
    except CMCError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
