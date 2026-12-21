"""Technical indicators. All series functions are causal: value at t uses data <= t only."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

TRADING_DAYS = 252


# ---------------------------------------------------------------- moving averages / bands
def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def wilder(s: pd.Series, n: int) -> pd.Series:
    """Wilder's smoothing (RMA), as used by ATR/RSI/ADX."""
    return s.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev_close).abs(),
                    (df["low"] - prev_close).abs()], axis=1).max(axis=1)
    tr.iloc[0] = df["high"].iloc[0] - df["low"].iloc[0]
    return tr


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return wilder(true_range(df), n)


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = wilder(delta.clip(lower=0), n)
    loss = wilder((-delta).clip(lower=0), n)
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    out = out.where(loss != 0, 100.0)  # no losses in window -> RSI 100
    return out.where(gain.notna())


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> tuple[pd.Series, pd.Series, pd.Series]:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    return mid, mid + k * sd, mid - k * sd


def donchian(df: pd.DataFrame, n: int) -> tuple[pd.Series, pd.Series]:
    return df["high"].rolling(n, min_periods=n).max(), df["low"].rolling(n, min_periods=n).min()


def zscore(close: pd.Series, n: int = 20) -> pd.Series:
    m = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    return (close - m) / sd.replace(0, np.nan)


# ---------------------------------------------------------------- volume
def obv(df: pd.DataFrame) -> pd.Series:
    direction = np.sign(df["close"].diff().fillna(0.0))
    return (direction * df["volume"]).cumsum()


def chaikin_money_flow(df: pd.DataFrame, n: int = 20) -> pd.Series:
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    mfm = ((df["close"] - df["low"]) - (df["high"] - df["close"])) / rng
    mfv = mfm.fillna(0.0) * df["volume"]
    return mfv.rolling(n, min_periods=n).sum() / df["volume"].rolling(n, min_periods=n).sum().replace(0, np.nan)


def up_down_volume_ratio(df: pd.DataFrame, n: int = 50) -> pd.Series:
    """Volume on up days / volume on down days over n sessions (accumulation > 1)."""
    chg = df["close"].diff()
    up = df["volume"].where(chg > 0, 0.0).rolling(n, min_periods=n).sum()
    down = df["volume"].where(chg < 0, 0.0).rolling(n, min_periods=n).sum()
    return up / down.replace(0, np.nan)


def dollar_volume(df: pd.DataFrame) -> pd.Series:
    return df["close"] * df["volume"]


# ---------------------------------------------------------------- returns / risk
def log_returns(close: pd.Series) -> pd.Series:
    return np.log(close / close.shift(1))


def realized_vol(close: pd.Series, n: int = 20) -> pd.Series:
    return log_returns(close).rolling(n, min_periods=n).std() * math.sqrt(TRADING_DAYS)


def drawdown(close: pd.Series) -> pd.Series:
    return close / close.cummax() - 1.0


def max_drawdown(close: pd.Series) -> float:
    if len(close) == 0:
        return float("nan")
    return float(drawdown(close).min())


def ulcer_index(close: pd.Series) -> float:
    dd = drawdown(close) * 100
    return float(np.sqrt(np.mean(np.square(dd)))) if len(dd) else float("nan")


def sharpe(returns: pd.Series) -> float:
    r = returns.dropna()
    if len(r) < 20 or r.std() == 0:
        return float("nan")
    return float(r.mean() / r.std() * math.sqrt(TRADING_DAYS))


def sortino(returns: pd.Series) -> float:
    r = returns.dropna()
    if len(r) < 20:
        return float("nan")
    downside = np.sqrt(np.mean(np.square(np.minimum(r, 0.0))))
    if downside == 0:
        return float("nan")
    return float(r.mean() / downside * math.sqrt(TRADING_DAYS))


def linreg_trend(log_close: pd.Series) -> tuple[float, float]:
    """OLS of log price on time -> (annualised slope, R^2)."""
    y = np.asarray(log_close.dropna(), dtype=float)
    n = len(y)
    if n < 20:
        return float("nan"), float("nan")
    x = np.arange(n, dtype=float)
    x -= x.mean()
    yc = y - y.mean()
    sxx = float(np.dot(x, x))
    slope = float(np.dot(x, yc) / sxx)
    ss_tot = float(np.dot(yc, yc))
    r2 = 0.0 if ss_tot == 0 else (slope * slope * sxx) / ss_tot
    return slope * TRADING_DAYS, float(r2)


def information_discreteness(returns: pd.Series) -> float:
    """Frog-in-the-pan ID (Da, Gurun & Warachka 2014): sign(PRET) * (%neg - %pos).
    More negative = smoother, more continuous trend (momentum tends to persist)."""
    r = returns.dropna()
    if len(r) < 20:
        return float("nan")
    total = float(r.sum())
    pos = float((r > 0).mean())
    neg = float((r < 0).mean())
    return float(np.sign(total) * (neg - pos))


def beta_and_residuals(ret: pd.Series, bench: pd.Series) -> tuple[float, pd.Series]:
    """Market-model beta and residual returns over the overlapping window."""
    df = pd.concat([ret, bench], axis=1, join="inner").dropna()
    if len(df) < 40:
        return float("nan"), pd.Series(dtype=float)
    y, x = df.iloc[:, 0].to_numpy(), df.iloc[:, 1].to_numpy()
    vx = float(np.var(x))
    b = float(np.cov(x, y, ddof=0)[0, 1] / vx) if vx > 0 else float("nan")
    a = float(y.mean() - b * x.mean())
    resid = pd.Series(y - (a + b * x), index=df.index)
    return b, resid


# ---------------------------------------------------------------- structure
def pivots(high: np.ndarray, low: np.ndarray, left: int = 3, right: int = 3
           ) -> tuple[np.ndarray, np.ndarray]:
    """Boolean masks of swing highs/lows. A pivot at i is only *known* at i + right."""
    high = np.asarray(high, dtype=float)
    low = np.asarray(low, dtype=float)
    n = len(high)
    ph = np.zeros(n, dtype=bool)
    pl = np.zeros(n, dtype=bool)
    for i in range(left, n - right):
        h = high[i]
        if h > high[i - left:i].max() and h >= high[i + 1:i + right + 1].max():
            ph[i] = True
        lo = low[i]
        if lo < low[i - left:i].min() and lo <= low[i + 1:i + right + 1].min():
            pl[i] = True
    return ph, pl


def anchored_vwap_at(cum_pv: np.ndarray, cum_v: np.ndarray, anchor: int, t: int) -> float:
    """AVWAP from bar `anchor` through bar `t` using precomputed cumulative sums."""
    if anchor < 0 or anchor > t:
        return float("nan")
    pv = cum_pv[t] - (cum_pv[anchor - 1] if anchor > 0 else 0.0)
    v = cum_v[t] - (cum_v[anchor - 1] if anchor > 0 else 0.0)
    return float(pv / v) if v > 0 else float("nan")


def volume_profile(high: np.ndarray, low: np.ndarray, volume: np.ndarray, bins: int = 40
                   ) -> tuple[np.ndarray, np.ndarray]:
    """Volume-at-price histogram; each bar's volume is spread evenly over its high-low range."""
    high = np.asarray(high, dtype=float)
    low = np.asarray(low, dtype=float)
    volume = np.asarray(volume, dtype=float)
    lo, hi = float(np.nanmin(low)), float(np.nanmax(high))
    if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
        return np.array([]), np.array([])
    edges = np.linspace(lo, hi, bins + 1)
    b_lo, b_hi = edges[:-1], edges[1:]
    rng = np.maximum(high - low, 1e-12)
    overlap = np.clip(np.minimum(high[:, None], b_hi[None, :]) - np.maximum(low[:, None], b_lo[None, :]), 0, None)
    frac = overlap / rng[:, None]
    # zero-range bars: put all volume in their bin
    flat = (high - low) <= 1e-12
    if flat.any():
        idx = np.clip(np.searchsorted(edges, high[flat], side="right") - 1, 0, bins - 1)
        frac[flat] = 0.0
        frac[np.where(flat)[0], idx] = 1.0
    vol_at = (frac * volume[:, None]).sum(axis=0)
    centers = (b_lo + b_hi) / 2
    return centers, vol_at


def profile_peaks(centers: np.ndarray, vols: np.ndarray, max_peaks: int = 3, min_share: float = 0.04
                  ) -> list[tuple[float, float]]:
    """Point of control + high-volume nodes as (price, share_of_total), strongest first."""
    if len(vols) == 0 or vols.sum() <= 0:
        return []
    total = vols.sum()
    smooth = np.convolve(vols, np.array([0.25, 0.5, 0.25]), mode="same")
    peaks = []
    for i in range(len(smooth)):
        left = smooth[i - 1] if i > 0 else -1
        right = smooth[i + 1] if i < len(smooth) - 1 else -1
        if smooth[i] >= left and smooth[i] >= right and smooth[i] / total >= min_share:
            peaks.append((float(centers[i]), float(smooth[i] / total)))
    peaks.sort(key=lambda x: -x[1])
    return peaks[:max_peaks]
