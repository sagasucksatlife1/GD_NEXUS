"""qlib — the tested helper library strategy code may import (`from qlib import *`).

Every function is CAUSAL: row t only uses rows <= t. Every function returns objects aligned to the
input index, so strategies built from these cannot hit shape/index errors.
The agents write signal logic; these helpers do the plumbing.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

__all__ = ["returns", "log_returns", "ts_zscore", "cs_rank", "cs_zscore", "neutralize", "ema",
           "rolling_vol", "rolling_beta", "rolling_corr_mean", "momentum", "drawdown_from_high",
           "rebalance_mask", "hold_on_rebalance", "to_weights", "long_short", "long_only_top",
           "vol_target", "clip_gross", "clean"]


def returns(prices: pd.DataFrame) -> pd.DataFrame:
    """Simple daily returns, first row 0."""
    return prices.pct_change(fill_method=None).fillna(0.0)


def log_returns(prices: pd.DataFrame) -> pd.DataFrame:
    return np.log(prices).diff().fillna(0.0)


def ts_zscore(x, window: int = 63, min_periods: int | None = None):
    """Trailing z-score of each column (time-series)."""
    mp = min_periods or max(5, window // 2)
    m = x.rolling(window, min_periods=mp).mean()
    s = x.rolling(window, min_periods=mp).std()
    return ((x - m) / s.replace(0, np.nan))


def cs_rank(x: pd.DataFrame) -> pd.DataFrame:
    """Cross-sectional percentile rank in [-0.5, 0.5] each day (NaN stays NaN)."""
    return x.rank(axis=1, pct=True) - 0.5


def cs_zscore(x: pd.DataFrame) -> pd.DataFrame:
    """Cross-sectional z-score each day."""
    return x.sub(x.mean(axis=1), axis=0).div(x.std(axis=1).replace(0, np.nan), axis=0)


def neutralize(signal: pd.DataFrame, by: pd.DataFrame | None = None) -> pd.DataFrame:
    """Remove the cross-sectional mean (dollar-neutral). If `by` given, also residualise against it
    cross-sectionally each day (e.g. remove beta or another feature)."""
    s = signal.sub(signal.mean(axis=1), axis=0)
    if by is None:
        return s
    b = by.sub(by.mean(axis=1), axis=0)
    num = (s * b).sum(axis=1, min_count=1)
    den = (b * b).sum(axis=1, min_count=1).replace(0, np.nan)
    return s.sub(b.mul(num / den, axis=0), fill_value=0.0)


def ema(x, span: int):
    return x.ewm(span=span, adjust=False, min_periods=max(2, span // 2)).mean()


def rolling_vol(prices: pd.DataFrame, window: int = 63, annualise: bool = True) -> pd.DataFrame:
    v = returns(prices).rolling(window, min_periods=max(10, window // 2)).std()
    return v * np.sqrt(252) if annualise else v


def rolling_beta(prices: pd.DataFrame, market: pd.Series | None = None, window: int = 126) -> pd.DataFrame:
    """Trailing beta of each column to `market` returns (default: equal-weight average)."""
    r = returns(prices)
    m = r.mean(axis=1) if market is None else market.pct_change(fill_method=None).fillna(0.0)
    mp = max(20, window // 2)
    cov = r.rolling(window, min_periods=mp).cov(m)
    var = m.rolling(window, min_periods=mp).var()
    return cov.div(var.replace(0, np.nan), axis=0)


def rolling_corr_mean(prices: pd.DataFrame, window: int = 63) -> pd.Series:
    """Average pairwise correlation of daily returns over a trailing window (a stress gauge)."""
    r = returns(prices)
    out = pd.Series(np.nan, index=prices.index)
    vals = r.to_numpy()
    k = vals.shape[1]
    for t in range(window, len(r) + 1):
        c = np.corrcoef(vals[t - window:t].T)
        if np.isfinite(c).all():
            out.iloc[t - 1] = (c.sum() - k) / (k * (k - 1))
    return out.ffill()


def momentum(prices: pd.DataFrame, lookback: int = 252, skip: int = 21) -> pd.DataFrame:
    """Return from t-lookback to t-skip (classic 12-1 momentum by default)."""
    return prices.shift(skip) / prices.shift(lookback) - 1.0


def drawdown_from_high(prices: pd.DataFrame, window: int = 252) -> pd.DataFrame:
    return prices / prices.rolling(window, min_periods=20).max() - 1.0


def rebalance_mask(index: pd.DatetimeIndex, freq: str = "M") -> pd.Series:
    """True on the first trading day of each period. freq: 'W' weekly, 'M' monthly, 'Q' quarterly."""
    s = index.to_series()
    key = {"W": s.dt.isocalendar().week.astype(int) + 100 * s.dt.year,
           "M": s.dt.month + 100 * s.dt.year,
           "Q": s.dt.quarter + 10 * s.dt.year}[freq]
    return key.diff().fillna(1) != 0


def hold_on_rebalance(weights: pd.DataFrame, freq: str = "M") -> pd.DataFrame:
    """Only change positions on rebalance days; hold them in between (cuts turnover)."""
    m = rebalance_mask(weights.index, freq)
    return weights.where(m, np.nan).ffill().fillna(0.0)


def to_weights(signal: pd.DataFrame, gross: float = 1.0, long_only: bool = False) -> pd.DataFrame:
    """Turn any score into weights with sum(|w|) = gross each day. long_only keeps positive scores only."""
    s = signal.replace([np.inf, -np.inf], np.nan)
    if long_only:
        s = s.clip(lower=0)
    tot = s.abs().sum(axis=1).replace(0, np.nan)
    return s.div(tot, axis=0).mul(gross).fillna(0.0)


def long_short(score: pd.DataFrame, quantile: float = 0.2, gross: float = 1.0) -> pd.DataFrame:
    """Equal-weight long the top `quantile`, short the bottom, dollar-neutral, sum|w| = gross."""
    r = score.rank(axis=1, pct=True)
    n = score.notna().sum(axis=1)
    longs = (r > 1 - quantile).astype(float)
    shorts = (r <= quantile).astype(float)
    nl = longs.sum(axis=1).replace(0, np.nan)
    ns = shorts.sum(axis=1).replace(0, np.nan)
    w = longs.div(nl, axis=0) * (gross / 2) - shorts.div(ns, axis=0) * (gross / 2)
    return w.where(n >= 4, 0.0).fillna(0.0)


def long_only_top(score: pd.DataFrame, k: int = 3, gross: float = 1.0) -> pd.DataFrame:
    """Equal-weight long the top k names by score."""
    r = score.rank(axis=1, ascending=False)
    pick = (r <= k).astype(float)
    return pick.div(pick.sum(axis=1).replace(0, np.nan), axis=0).mul(gross).fillna(0.0)


def vol_target(weights: pd.DataFrame, prices: pd.DataFrame, target: float = 0.10,
               window: int = 63, max_gross: float = 2.0) -> pd.DataFrame:
    """Scale the whole book so its trailing realised vol is ~target (annualised). Causal."""
    r = returns(prices)
    pnl = (weights.shift(1).fillna(0.0) * r).sum(axis=1)
    vol = pnl.rolling(window, min_periods=max(20, window // 2)).std() * np.sqrt(252)
    lev = (target / vol.replace(0, np.nan)).clip(upper=5.0).fillna(1.0)
    return clip_gross(weights.mul(lev, axis=0), max_gross)


def clip_gross(weights: pd.DataFrame, max_gross: float = 2.0) -> pd.DataFrame:
    g = weights.abs().sum(axis=1)
    scale = (max_gross / g.replace(0, np.nan)).clip(upper=1.0).fillna(1.0)
    return weights.mul(scale, axis=0)


def clean(weights, prices: pd.DataFrame) -> pd.DataFrame:
    """Final step for any strategy: align to prices, NaN/inf -> 0."""
    w = pd.DataFrame(weights).reindex(index=prices.index, columns=prices.columns)
    return w.replace([np.inf, -np.inf], np.nan).fillna(0.0).astype(float)
