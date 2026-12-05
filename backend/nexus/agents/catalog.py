"""Catalogue for M12 (literature_replicator): widely cited, published trading models.

M12 does not invent ideas. Each cycle it takes the next untested entry, implements it as faithfully as the
data allows, and puts it through exactly the same gates as every other agent. The local model has no
internet access, so "looking at popular models" means this curated list of the most cited anomalies and
allocation rules (Quantpedia / SSRN / Journal of Finance classics).

Add your own: drop a JSON list with the same keys into backend/data/catalog_extra.json
(keys: id, name, citation, rule, universe in {"CSI","M6","M8"}, uses_macro: bool).
"""
from __future__ import annotations

import json

from ..config import CONFIG

CATALOG = [
    # ---------------- cross-asset ETFs (CSI universe: SPY, sectors, TLT, GLD, EFA, EEM, IYR)
    dict(id="vol-managed", name="Volatility-managed portfolio", citation="Moreira & Muir (2017), Journal of Finance",
         universe="CSI", uses_macro=False,
         rule="Hold SPY with weight = c / (trailing 21-day realised variance), c chosen so the average weight is "
              "about 1 using only past data (expanding mean of 1/variance); cap the weight at 1.5."),
    dict(id="risk-parity", name="Risk parity", citation="Asness, Frazzini & Pedersen (2012), Financial Analysts Journal",
         universe="CSI", uses_macro=False,
         rule="Long SPY, EFA, EEM, TLT, GLD, IYR with weights proportional to 1 / trailing 63-day volatility, "
              "scaled to 10% annualised book volatility (qlib.vol_target), rebalanced monthly."),
    dict(id="min-variance", name="Minimum-variance portfolio", citation="Clarke, de Silva & Thorley (2006), Journal of Portfolio Management",
         universe="CSI", uses_macro=False,
         rule="Each month, estimate the covariance of daily returns over the trailing 252 days (shrink 50% toward "
              "the diagonal) and hold the long-only minimum-variance weights (clip negatives, renormalise)."),
    dict(id="turn-of-month", name="Turn-of-the-month effect", citation="Lakonishok & Smidt (1988); McConnell & Xu (2008), Financial Analysts Journal",
         universe="CSI", uses_macro=False,
         rule="Long SPY from the last trading day of each month through the third trading day of the next month, "
              "cash otherwise. Calendar positions are known in advance, so this is causal."),
    dict(id="sell-in-may", name="Halloween indicator / Sell in May", citation="Bouman & Jacobsen (2002), American Economic Review",
         universe="CSI", uses_macro=False,
         rule="Long SPY November through April, long TLT May through October."),
    dict(id="paa", name="Protective asset allocation (breadth crash protection)", citation="Keller & Keuning (2016), SSRN 2759734",
         universe="CSI", uses_macro=False,
         rule="Each month, momentum = price / 12-month SMA - 1 for the risky ETFs. Bond fraction = share of risky "
              "assets with non-positive momentum (scaled so 50%+ bad breadth => 100% TLT). Remaining capital "
              "equal-weight in the top 3 risky assets by momentum."),
    dict(id="vaa", name="Vigilant asset allocation", citation="Keller (2017), SSRN 3002624",
         universe="CSI", uses_macro=False,
         rule="13612W momentum score (12*r1m + 4*r3m + 2*r6m + r12m). If every offensive asset (SPY, EFA, EEM, IYR) "
              "has positive score, hold the best one; otherwise hold the best of TLT/GLD. Monthly."),
    dict(id="curve-recession", name="Yield-curve inversion risk switch", citation="Estrella & Mishkin (1998), Review of Economics and Statistics",
         universe="CSI", uses_macro=True,
         rule="Use macro CURVE_10Y2Y. While the 10y-2y spread has been negative at any point in the last 12 months, "
              "hold 50% TLT / 50% GLD; otherwise hold SPY. Weekly."),
    dict(id="credit-spread-timing", name="Credit spread momentum (excess bond premium)", citation="Gilchrist & Zakrajsek (2012), American Economic Review",
         universe="CSI", uses_macro=True,
         rule="Use macro HY_SPREAD. If the high-yield spread is above its trailing 63-day average (credit "
              "deteriorating), hold TLT; else hold SPY. Weekly, with a 10bp no-trade band."),
    dict(id="vix-regime", name="VIX-level risk timing", citation="Whaley (2000), Journal of Portfolio Management; Moreira & Muir (2017)",
         universe="CSI", uses_macro=True,
         rule="Use macro VIX. Equity weight in SPY = clip(20 / VIX, 0.25, 1.25), rest in TLT if VIX is above its "
              "trailing 1-year median else cash. Daily, smoothed with a 5-day EMA."),
    dict(id="bond-carry", name="Term-structure carry in Treasuries", citation="Koijen, Moskowitz, Pedersen & Vrugt (2018), Journal of Financial Economics",
         universe="CSI", uses_macro=True,
         rule="Use macro UST10Y and UST3M. Long TLT with weight clip((UST10Y - UST3M) / 2, 0, 1) (steeper curve = "
              "more carry); remainder in SPY at 50% weight. Monthly."),
    dict(id="gold-real-rates", name="Gold and real interest rates", citation="Erb & Harvey (2013), Financial Analysts Journal",
         universe="CSI", uses_macro=True,
         rule="Real rate proxy = UST10Y - BREAKEVEN_10Y. Hold GLD when the real rate has fallen over the trailing 63 "
              "days, otherwise hold TLT at 50% weight. Weekly."),
    # ---------------- 40 US large caps (M8 universe)
    dict(id="st-reversal", name="Short-term reversal", citation="Jegadeesh (1990), Journal of Finance; Lehmann (1990), QJE",
         universe="M8", uses_macro=False,
         rule="Each week, rank stocks by their prior 5-day return; long the bottom quintile, short the top quintile, "
              "dollar-neutral, gross 1 (qlib.long_short on -return), hold for the week."),
    dict(id="bab", name="Betting against beta", citation="Frazzini & Pedersen (2014), Journal of Financial Economics",
         universe="M8", uses_macro=False,
         rule="Trailing 252-day beta to the equal-weight market (qlib.rolling_beta). Long low-beta, short high-beta "
              "terciles, each leg scaled by 1/its average beta so the book is beta-neutral; monthly rebalance, gross <= 2."),
    dict(id="low-vol", name="Low-volatility anomaly", citation="Ang, Hodrick, Xing & Zhang (2006), Journal of Finance; Baker, Bradley & Wurgler (2011)",
         universe="M8", uses_macro=False,
         rule="Each month, long the 10 lowest trailing-252-day-volatility stocks equally weighted (long only)."),
    dict(id="max-lottery", name="MAX / lottery effect", citation="Bali, Cakici & Whitelaw (2011), Journal of Financial Economics",
         universe="M8", uses_macro=False,
         rule="MAX = highest daily return over the previous 21 days. Monthly: long the lowest-MAX quintile, short the "
              "highest-MAX quintile, dollar-neutral."),
    dict(id="residual-momentum", name="Residual momentum", citation="Blitz, Huij & Martens (2011), Journal of Empirical Finance",
         universe="M8", uses_macro=False,
         rule="Regress each stock's daily returns on the equal-weight market over the trailing 252 days (skip the last "
              "21). Score = mean residual / std residual. Monthly long top quintile, short bottom quintile."),
    dict(id="52w-high", name="52-week-high momentum", citation="George & Hwang (2004), Journal of Finance",
         universe="M8", uses_macro=False,
         rule="Score = close / trailing 252-day max. Monthly: long top 30%, short bottom 30%, dollar-neutral."),
    dict(id="seasonality", name="Same-calendar-month seasonality", citation="Heston & Sadka (2008), Journal of Financial Economics",
         universe="M8", uses_macro=False,
         rule="At the start of each month, score each stock by its average return in the same calendar month over the "
              "previous 5 years (only completed months). Long top quintile, short bottom quintile."),
    dict(id="dynamic-momentum", name="Momentum with crash protection", citation="Daniel & Moskowitz (2016), Journal of Financial Economics; Barroso & Santa-Clara (2015)",
         universe="M8", uses_macro=False,
         rule="12-1 cross-sectional momentum, long top / short bottom quintile, then scale the whole book to 12% target "
              "volatility using its own trailing 126-day realised volatility (qlib.vol_target)."),
    dict(id="distance-pairs", name="Pairs trading, distance method", citation="Gatev, Goetzmann & Rouwenhorst (2006), Review of Financial Studies",
         universe="M8", uses_macro=False,
         rule="Every 6 months, normalise prices over the trailing 252 days and pick the 5 pairs with the smallest sum of "
              "squared distance. Open when the normalised spread exceeds 2 trailing std, close when it crosses zero. "
              "Each open pair is +-0.1 weight."),
    dict(id="frog-in-pan", name="Frog-in-the-pan momentum", citation="Da, Gurun & Warachka (2014), Review of Financial Studies",
         universe="M8", uses_macro=False,
         rule="Information discreteness ID = sign(12-1 return) * (%negative days - %positive days). Among stocks in the "
              "top momentum tercile, go long those with the most continuous (lowest ID) paths; short the mirror "
              "group in the bottom tercile. Monthly."),
    # ---------------- sector / industry ETFs (M6 universe)
    dict(id="industry-reversal", name="Industry short-term reversal", citation="Moskowitz & Grinblatt (1999), Journal of Finance (1-month industry reversal)",
         universe="M6", uses_macro=False,
         rule="Weekly: rank the ETFs by prior 1-month return; long the bottom 4, short the top 4, dollar-neutral."),
    dict(id="industry-momentum", name="Industry momentum", citation="Moskowitz & Grinblatt (1999), Journal of Finance",
         universe="M6", uses_macro=False,
         rule="Monthly: rank the ETFs by 6-month return skipping the last month; long the top 4, short the bottom 4."),
]


def load_catalog() -> list[dict]:
    out = list(CATALOG)
    extra = CONFIG.data_dir / "catalog_extra.json"
    if extra.exists():
        try:
            out += [e for e in json.loads(extra.read_text()) if {"id", "name", "rule", "universe"} <= set(e)]
        except (ValueError, TypeError):
            pass
    return out
