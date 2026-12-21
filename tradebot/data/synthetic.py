"""Deterministic synthetic market data for tests, demos and offline development.

Prices follow a regime-switching random walk with GARCH-like volatility clustering, overnight
gaps and occasional jumps, so indicators/levels/backtests see realistic texture.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

DEFAULT_END = "2026-12-18"


def _index(n: int, end: str | pd.Timestamp | None) -> pd.DatetimeIndex:
    return pd.bdate_range(end=pd.Timestamp(end or DEFAULT_END), periods=n, name="date")


def make_ohlcv(n: int = 504, seed: int = 0, start_price: float = 5.0, drift: float = 0.0004,
               vol: float = 0.03, regimes: bool = True, jump_prob: float = 0.004,
               base_volume: float = 2_000_000, end: str | None = None,
               drift_path: np.ndarray | None = None) -> pd.DataFrame:
    """One synthetic daily OHLCV frame (split/dividend adjusted, like yfinance auto_adjust)."""
    rng = np.random.default_rng(seed)
    if drift_path is None:
        drift_path = np.full(n, drift)
        if regimes:
            i = 0
            while i < n:
                seg = int(rng.integers(30, 120))
                drift_path[i:i + seg] = drift + rng.normal(0, 0.0015)
                i += seg
    # GARCH(1,1)-ish variance process
    omega, alpha, beta = vol ** 2 * 0.05, 0.08, 0.87
    var = vol ** 2
    rets = np.empty(n)
    gaps = np.empty(n)
    for t in range(n):
        z = rng.standard_normal()
        sig = np.sqrt(var)
        jump = 0.0
        if rng.random() < jump_prob:
            jump = rng.choice([-1, 1]) * rng.uniform(0.08, 0.25)
        total = drift_path[t] + sig * z + jump
        gaps[t] = 0.35 * sig * rng.standard_normal() + 0.6 * jump
        rets[t] = total
        var = omega + alpha * (total - drift_path[t]) ** 2 + beta * var
    close = start_price * np.exp(np.cumsum(rets))
    prev_close = np.concatenate([[start_price], close[:-1]])
    open_ = prev_close * np.exp(gaps)
    hi_ext = np.abs(rng.normal(0, 0.45 * vol, n))
    lo_ext = np.abs(rng.normal(0, 0.45 * vol, n))
    high = np.maximum(open_, close) * np.exp(hi_ext)
    low = np.minimum(open_, close) * np.exp(-lo_ext)
    volume = base_volume * np.exp(rng.normal(0, 0.35, n)) * (1 + 4 * np.abs(rets) / max(vol, 1e-6))
    df = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                       "volume": np.round(volume)}, index=_index(n, end))
    return df


def make_uptrend_with_pullbacks(n: int = 400, seed: int = 1, start_price: float = 3.0,
                                end: str | None = None) -> pd.DataFrame:
    """Clean staircase uptrend: rallies followed by orderly pullbacks (good for level tests)."""
    rng = np.random.default_rng(seed)
    drift = np.empty(n)
    i = 0
    up = True
    while i < n:
        seg = int(rng.integers(12, 25)) if up else int(rng.integers(5, 10))
        drift[i:i + seg] = 0.006 if up else -0.006
        i += seg
        up = not up
    return make_ohlcv(n=n, seed=seed, start_price=start_price, vol=0.018, regimes=False,
                      jump_prob=0.0, drift_path=drift, end=end)


ARCHETYPES = ("leader", "steady", "choppy", "faller", "lottery", "pinned", "pump", "reverse_split",
              "illiquid")


def make_archetype(kind: str, n: int = 504, seed: int = 0, end: str | None = None
                   ) -> tuple[pd.DataFrame, dict]:
    """Return (ohlcv, events) where events may contain {'splits': {date: ratio}}."""
    rng = np.random.default_rng(seed + 1000)
    events: dict = {}
    if kind == "leader":
        df = make_ohlcv(n, seed, start_price=rng.uniform(1.5, 3.0), drift=0.0022, vol=0.022,
                        regimes=True, jump_prob=0.001, base_volume=5e6, end=end)
    elif kind == "steady":
        df = make_ohlcv(n, seed, start_price=rng.uniform(3, 6), drift=0.0009, vol=0.018,
                        regimes=True, jump_prob=0.0, base_volume=3e6, end=end)
    elif kind == "choppy":
        df = make_ohlcv(n, seed, start_price=rng.uniform(3, 8), drift=0.0, vol=0.04,
                        regimes=True, jump_prob=0.006, base_volume=2.5e6, end=end)
    elif kind == "faller":
        df = make_ohlcv(n, seed, start_price=rng.uniform(15, 25), drift=-0.0025, vol=0.035,
                        regimes=False, jump_prob=0.004, base_volume=3e6, end=end)
    elif kind == "lottery":
        df = make_ohlcv(n, seed, start_price=rng.uniform(1.5, 4), drift=0.0006, vol=0.07,
                        regimes=True, jump_prob=0.03, base_volume=6e6, end=end)
    elif kind == "pinned":
        df = make_ohlcv(n, seed, start_price=rng.uniform(4, 7), drift=0.0008, vol=0.025,
                        regimes=False, jump_prob=0.0, base_volume=2e6, end=end)
        # Acquisition announced 40 sessions ago: price jumps then pins near the deal price
        k = n - 40
        deal = float(df["close"].iloc[k - 1]) * 1.35
        pin = deal * (1 - 0.01 + 0.004 * np.random.default_rng(seed).standard_normal(40).cumsum() / 40)
        df.iloc[k:, df.columns.get_loc("close")] = pin
        df.iloc[k:, df.columns.get_loc("open")] = pin * (1 + 0.001)
        df.iloc[k:, df.columns.get_loc("high")] = pin * 1.003
        df.iloc[k:, df.columns.get_loc("low")] = pin * 0.997
    elif kind == "pump":
        df = make_ohlcv(n, seed, start_price=rng.uniform(1.2, 2.5), drift=0.0, vol=0.04,
                        regimes=False, jump_prob=0.0, base_volume=3e6, end=end)
        k = n - 60
        scale = np.ones(n)
        scale[k:] = 2.6 * np.exp(-np.linspace(0, 0.8, n - k))  # +160% day, then fade
        for col in ("open", "high", "low", "close"):
            df[col] = df[col] * scale
        df.iloc[k:k + 3, df.columns.get_loc("volume")] *= 25
    elif kind == "reverse_split":
        df = make_ohlcv(n, seed, start_price=rng.uniform(0.8, 1.5), drift=-0.0012, vol=0.05,
                        regimes=False, jump_prob=0.005, base_volume=4e6, end=end)
        # Adjusted data is continuous; scale up as if the 1:10 split happened (history adjusted)
        for col in ("open", "high", "low", "close"):
            df[col] = df[col] * 10
        df["volume"] = np.round(df["volume"] / 10)
        events["splits"] = {df.index[n - 90]: 0.1}
    elif kind == "illiquid":
        df = make_ohlcv(n, seed, start_price=rng.uniform(2, 6), drift=0.0012, vol=0.03,
                        regimes=True, jump_prob=0.0, base_volume=60_000, end=end)
        zero = np.random.default_rng(seed).choice(n - 60, size=8, replace=False) + 60
        df.iloc[zero, df.columns.get_loc("volume")] = 0
    else:
        raise ValueError(f"unknown archetype {kind}")
    return df, events


SECTORS = ["Technology", "Health Care", "Finance", "Energy", "Industrials", "Consumer Discretionary",
           "Real Estate", "Utilities", "Basic Materials", "Telecommunications"]


def make_universe(n_per_kind: int = 6, n: int = 504, seed: int = 0, end: str | None = None,
                  kinds: tuple[str, ...] = ARCHETYPES
                  ) -> tuple[dict[str, pd.DataFrame], pd.DataFrame, dict[str, dict]]:
    """Synthetic universe -> (prices by ticker, metadata frame, events by ticker)."""
    prices: dict[str, pd.DataFrame] = {}
    events: dict[str, dict] = {}
    rows = []
    rng = np.random.default_rng(seed)
    k = 0
    for kind in kinds:
        for j in range(n_per_kind):
            ticker = f"{kind[:3].upper()}{chr(65 + j % 26)}{chr(65 + j // 26) if j >= 26 else ''}"
            df, ev = make_archetype(kind, n=n, seed=seed * 1000 + k, end=end)
            prices[ticker] = df
            events[ticker] = ev
            last = float(df["close"].iloc[-1])
            sector = SECTORS[int(rng.integers(len(SECTORS)))]
            rows.append({
                "ticker": ticker, "name": f"{kind.title()} Corp {j}", "exchange": "NASDAQ",
                "sector": sector, "industry": f"{sector} Industry {int(rng.integers(3))}",
                "last_price": last, "market_cap": last * float(rng.uniform(30e6, 400e6)),
                "volume": float(df["volume"].iloc[-1]), "country": "United States",
                "archetype": kind,
            })
            k += 1
    meta = pd.DataFrame(rows).set_index("ticker")
    return prices, meta, events


def make_benchmark(n: int = 504, seed: int = 99, end: str | None = None, drift: float = 0.0004
                   ) -> pd.DataFrame:
    return make_ohlcv(n, seed, start_price=200.0, drift=drift, vol=0.012, regimes=True,
                      jump_prob=0.0, base_volume=3e7, end=end)
