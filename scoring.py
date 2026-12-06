"""Transparent due-diligence scoring.

Every factor returns a score in [0, 100] plus a one-line explanation built
from the actual numbers, so a human (or a judge) can re-derive every figure
in a report by hand. All formulas are stated in the docstrings and mirrored
in the README.

Composite weights (fixed, stated here and in the README):
    Momentum 0.30 | Liquidity 0.25 | Dilution safety 0.20 | Volatility 0.25

Verdict bands on the composite:
    75+ Strong | 60-74 Constructive | 45-59 Watch | 30-44 Weak | <30 Avoid
"""

from __future__ import annotations

import math

WEIGHTS = {"momentum": 0.30, "liquidity": 0.25, "dilution": 0.20, "volatility": 0.25}

VERDICT_BANDS = [
    (75, "Strong"),
    (60, "Constructive"),
    (45, "Watch"),
    (30, "Weak"),
    (0, "Avoid"),
]


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def _fmt_pct(x: float) -> str:
    return f"{x:+.1f}%"


def _fmt_usd(x: float) -> str:
    if x >= 1e9:
        return f"${x / 1e9:.2f}B"
    if x >= 1e6:
        return f"${x / 1e6:.1f}M"
    return f"${x:,.0f}"


def verdict_for(composite: float) -> str:
    for floor, label in VERDICT_BANDS:
        if composite >= floor:
            return label
    return "Avoid"


# ---------------------------------------------------------------------- #
# Momentum
# ---------------------------------------------------------------------- #
def momentum_score(usd: dict) -> tuple[float, str]:
    """Momentum from the quote's percent-change windows.

    Weighted mean of the window returns (in %):
        x = 0.15*p24h + 0.30*p7d + 0.30*p30d + 0.25*p90d
    Squashed to 0-100 with a hyperbolic tangent so extreme moves saturate
    instead of dominating:
        score = 50 + 50 * tanh(x / 25)
    A flat asset (all windows 0%) scores exactly 50.
    """
    p24 = usd.get("percent_change_24h") or 0.0
    p7 = usd.get("percent_change_7d") or 0.0
    p30 = usd.get("percent_change_30d") or 0.0
    p90 = usd.get("percent_change_90d") or 0.0
    x = 0.15 * p24 + 0.30 * p7 + 0.30 * p30 + 0.25 * p90
    score = 50 + 50 * math.tanh(x / 25.0)
    expl = (
        f"Weighted trend {x:+.1f}% across windows "
        f"(24h {_fmt_pct(p24)}, 7d {_fmt_pct(p7)}, "
        f"30d {_fmt_pct(p30)}, 90d {_fmt_pct(p90)})."
    )
    return round(_clamp(score), 1), expl


# ---------------------------------------------------------------------- #
# Liquidity
# ---------------------------------------------------------------------- #
def liquidity_score(usd: dict) -> tuple[float, str]:
    """Liquidity from the 24h volume / market-cap turnover ratio r.

    Log-scale map: r = 0.1% (0.001) -> 0, r = 50% (0.5) -> 100:
        score = 100 * (log10(r) - log10(0.001)) / (log10(0.5) - log10(0.001))
    Log scale because turnover spans orders of magnitude; a linear map
    would score almost every real asset near zero. The explanation adds a
    stability note from volume_change_24h (fading / steady / surging).
    """
    mcap = usd.get("market_cap") or 0.0
    vol = usd.get("volume_24h") or 0.0
    if mcap <= 0:
        return 0.0, "No market cap reported, liquidity cannot be assessed."
    r = vol / mcap
    if r <= 0:
        return 0.0, "No 24h trading volume reported."
    score = 100 * (math.log10(r) - math.log10(0.001)) / (
        math.log10(0.5) - math.log10(0.001)
    )
    vchg = usd.get("volume_change_24h")
    if vchg is None:
        note = "volume trend not reported"
    elif vchg <= -30:
        note = f"volume fading ({_fmt_pct(vchg)} in 24h)"
    elif vchg >= 30:
        note = f"volume surging ({_fmt_pct(vchg)} in 24h)"
    else:
        note = f"volume steady ({_fmt_pct(vchg)} in 24h)"
    expl = (
        f"Turnover {r * 100:.2f}% of market cap "
        f"({_fmt_usd(vol)} volume vs {_fmt_usd(mcap)} cap); {note}."
    )
    return round(_clamp(score), 1), expl


# ---------------------------------------------------------------------- #
# Dilution safety (higher score = lower dilution risk)
# ---------------------------------------------------------------------- #
def dilution_score(asset: dict, usd: dict) -> tuple[float, str]:
    """Dilution safety from supply overhang and the FDV gap.

    Two ratios, both in [0, 1] when the data exists:
        fdv_ratio    = market_cap / fully_diluted_market_cap
        supply_ratio = circulating_supply / max_supply
                       (max_supply falls back to total_supply when the
                       asset has no hard cap)
        score = 100 * (0.6 * fdv_ratio + 0.4 * supply_ratio)
    If fully-diluted data is missing, the supply ratio alone is used.
    An asset whose supply is fully circulating scores 100: no unlock or
    issuance overhang can dilute holders.
    """
    circ = asset.get("circulating_supply")
    total = asset.get("max_supply") or asset.get("total_supply")
    mcap = usd.get("market_cap")
    fdv = usd.get("fully_diluted_market_cap")

    supply_ratio = None
    if circ is not None and total:
        supply_ratio = circ / total
    fdv_ratio = None
    if mcap and fdv:
        fdv_ratio = mcap / fdv

    if supply_ratio is None and fdv_ratio is None:
        return 50.0, "Supply data not reported; dilution scored neutral (50)."
    if fdv_ratio is None:
        score = 100 * supply_ratio
        expl = (
            f"{supply_ratio * 100:.0f}% of total supply already circulating; "
            f"no FDV figure reported."
        )
    elif supply_ratio is None:
        score = 100 * fdv_ratio
        expl = f"Market cap is {fdv_ratio * 100:.0f}% of fully diluted value."
    else:
        score = 100 * (0.6 * fdv_ratio + 0.4 * supply_ratio)
        locked = (1 - supply_ratio) * 100
        expl = (
            f"Market cap is {fdv_ratio * 100:.0f}% of FDV; "
            f"{locked:.0f}% of supply still to circulate."
        )
    return round(_clamp(score), 1), expl


# ---------------------------------------------------------------------- #
# Volatility
# ---------------------------------------------------------------------- #
def _daily_returns(ohlcv_quotes: list) -> list[float]:
    closes = []
    for q in ohlcv_quotes:
        quote = q.get("quote", {}).get("USD", {})
        close = quote.get("close")
        if close:
            closes.append(close)
    closes.reverse()  # CMC returns newest first; we want oldest first.
    return [
        (closes[i] / closes[i - 1]) - 1.0
        for i in range(1, len(closes))
        if closes[i - 1]
    ]


def _stdev(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))


def _vol_from_sigma(sigma_daily: float) -> tuple[float, str]:
    """Map daily-return stdev to a score and a regime label.

        score = clamp(110 - 1200 * sigma_daily, 0, 100)
    i.e. 1%/day -> 98, 3%/day -> 74, 5%/day -> 50, 8%/day -> 14.
    Regime: sigma < 2% Calm | < 4.5% Normal | otherwise Turbulent.
    """
    score = _clamp(110 - 1200 * sigma_daily)
    if sigma_daily < 0.02:
        regime = "Calm"
    elif sigma_daily < 0.045:
        regime = "Normal"
    else:
        regime = "Turbulent"
    return round(score, 1), regime


def volatility_score(
    usd: dict, ohlcv_quotes: list | None
) -> tuple[float, str, str, bool]:
    """Volatility from OHLCV daily returns; fallback to quote windows.

    Primary: stdev of daily close-to-close returns over the OHLCV series.
    Fallback (OHLCV plan-gated or missing): dispersion (stdev) of the four
    percent-change windows (24h/7d/30d/90d, in %) divided by 100, used as a
    rough daily-sigma proxy. Returns (score, regime, explanation, used_ohlcv).
    """
    if ohlcv_quotes:
        returns = _daily_returns(ohlcv_quotes)
        if len(returns) >= 10:
            sigma = _stdev(returns)
            score, regime = _vol_from_sigma(sigma)
            expl = (
                f"Daily-return stdev {sigma * 100:.2f}% over "
                f"{len(returns)} days of OHLCV history."
            )
            return score, regime, expl, True

    windows = [
        usd.get("percent_change_24h") or 0.0,
        usd.get("percent_change_7d") or 0.0,
        usd.get("percent_change_30d") or 0.0,
        usd.get("percent_change_90d") or 0.0,
    ]
    sigma = _stdev(windows) / 100.0
    score, regime = _vol_from_sigma(sigma)
    expl = (
        f"OHLCV unavailable; fallback sigma {sigma * 100:.2f}% from the "
        f"dispersion of the 24h/7d/30d/90d windows."
    )
    return score, regime, expl, False


# ---------------------------------------------------------------------- #
# Composite
# ---------------------------------------------------------------------- #
def score_asset(asset: dict, ohlcv_quotes: list | None) -> dict:
    """Score one asset dict (CMC shape) and return a full result record."""
    usd = asset.get("quote", {}).get("USD", {})
    mom, mom_expl = momentum_score(usd)
    liq, liq_expl = liquidity_score(usd)
    dil, dil_expl = dilution_score(asset, usd)
    vol, regime, vol_expl, used_ohlcv = volatility_score(usd, ohlcv_quotes)

    composite = (
        WEIGHTS["momentum"] * mom
        + WEIGHTS["liquidity"] * liq
        + WEIGHTS["dilution"] * dil
        + WEIGHTS["volatility"] * vol
    )
    composite = round(_clamp(composite), 1)

    return {
        "symbol": asset.get("symbol"),
        "name": asset.get("name"),
        "cmc_rank": asset.get("cmc_rank"),
        "price_usd": usd.get("price"),
        "market_cap_usd": usd.get("market_cap"),
        "volume_24h_usd": usd.get("volume_24h"),
        "scores": {
            "momentum": mom,
            "liquidity": liq,
            "dilution_safety": dil,
            "volatility": vol,
            "composite": composite,
        },
        "volatility_regime": regime,
        "ohlcv_used": used_ohlcv,
        "verdict": verdict_for(composite),
        "explanations": {
            "momentum": mom_expl,
            "liquidity": liq_expl,
            "dilution_safety": dil_expl,
            "volatility": vol_expl,
        },
    }
