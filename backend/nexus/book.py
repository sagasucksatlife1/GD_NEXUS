"""Book-level checks (Fix 5): judge a candidate by what it does to the portfolio, not only by itself.

- correlation gate: reject a candidate whose weekly research returns are > max_book_corr correlated with any
  strategy already in the book (it adds nothing).
- diversifier rule: a candidate that misses the standalone Sharpe bar (but clears diversifier_min_sharpe) is
  admitted if adding it to the inverse-volatility book raises the book's Sharpe by >= min_book_improvement.
Both use the same weekly research equity curves the site already shows.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


def _weekly_returns(equity: dict | None) -> pd.Series:
    if not equity or not equity.get("dates"):
        return pd.Series(dtype=float)
    s = pd.Series(equity["values"], index=pd.to_datetime(equity["dates"]), dtype=float)
    return s.pct_change().dropna()


def book_members(lineages: dict) -> dict[str, pd.Series]:
    out = {}
    for L in lineages.values():
        if L["status"] != "VALIDATED":
            continue
        v = next((v for v in L["versions"] if v["status"] == "PASSED"), L["versions"][-1])
        r = _weekly_returns(v.get("equity"))
        if len(r) > 26:
            out[L["id"]] = r
    return out


def max_correlation(candidate_equity: dict, members: dict[str, pd.Series]) -> tuple[float | None, str | None]:
    c = _weekly_returns(candidate_equity)
    best, who = None, None
    for lid, r in members.items():
        j = pd.concat([c, r], axis=1, join="inner").dropna()
        if len(j) < 52 or j.iloc[:, 0].std() == 0 or j.iloc[:, 1].std() == 0:
            continue
        rho = float(j.iloc[:, 0].corr(j.iloc[:, 1]))
        if best is None or rho > best:
            best, who = rho, lid
    return best, who


def _inv_vol_book_sharpe(frame: pd.DataFrame) -> float:
    vol = frame.std().replace(0, np.nan)
    w = (1 / vol) / (1 / vol).sum()
    pnl = frame.mul(w, axis=1).sum(axis=1)
    sd = pnl.std()
    return float(pnl.mean() / sd * math.sqrt(52)) if sd and sd > 0 else 0.0


def book_improvement(candidate_equity: dict, members: dict[str, pd.Series]) -> tuple[float, float] | None:
    """Return (book Sharpe without, with candidate) on the common weekly window, or None if not computable."""
    if not members:
        return None
    c = _weekly_returns(candidate_equity).rename("__cand__")
    frame = pd.concat(list(members.values()), axis=1, join="inner").dropna()
    frame.columns = list(members)
    both = pd.concat([frame, c], axis=1, join="inner").dropna()
    if len(both) < 104:
        return None
    return _inv_vol_book_sharpe(both.drop(columns="__cand__")), _inv_vol_book_sharpe(both)
