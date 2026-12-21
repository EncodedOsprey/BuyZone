import math

import numpy as np
import pandas as pd
import pytest

from tradebot import indicators as ind
from tradebot.data.synthetic import make_ohlcv


def _wilder_loop(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    alpha = 1.0 / n
    prev = None
    for i, v in enumerate(x):
        prev = v if prev is None else prev + alpha * (v - prev)
        if i >= n - 1:
            out[i] = prev
    return out


def test_atr_matches_reference_loop():
    df = make_ohlcv(200, seed=3)
    tr = ind.true_range(df).to_numpy()
    expected = _wilder_loop(tr, 14)
    got = ind.atr(df, 14).to_numpy()
    np.testing.assert_allclose(got[20:], expected[20:], rtol=1e-10)


def test_rsi_bounds_and_monotonic_series():
    up = pd.Series(np.linspace(1, 2, 60))
    assert ind.rsi(up, 14).iloc[-1] == pytest.approx(100.0)
    down = pd.Series(np.linspace(2, 1, 60))
    assert ind.rsi(down, 14).iloc[-1] == pytest.approx(0.0, abs=1e-9)
    r = ind.rsi(make_ohlcv(300, seed=5)["close"], 14).dropna()
    assert r.between(0, 100).all()


def test_indicators_are_causal():
    df = make_ohlcv(300, seed=11)
    full = ind.atr(df, 14)
    partial = ind.atr(df.iloc[:200], 14)
    np.testing.assert_allclose(full.iloc[:200].to_numpy(), partial.to_numpy(), equal_nan=True)
    full_ema = ind.ema(df["close"], 20)
    part_ema = ind.ema(df["close"].iloc[:150], 20)
    np.testing.assert_allclose(full_ema.iloc[:150].to_numpy(), part_ema.to_numpy(), equal_nan=True)


def test_linreg_trend_perfect_exponential():
    g = 0.002
    s = pd.Series(np.log(5.0) + g * np.arange(100))
    slope, r2 = ind.linreg_trend(s)
    assert slope == pytest.approx(g * 252)
    assert r2 == pytest.approx(1.0)


def test_pivots_simple():
    high = np.array([1, 2, 3, 2, 1, 2, 5, 2, 1, 1, 1], dtype=float)
    low = high - 0.5
    ph, pl = ind.pivots(high, low, left=2, right=2)
    assert list(np.where(ph)[0]) == [2, 6]
    assert 4 in list(np.where(pl)[0])


def test_anchored_vwap_matches_manual():
    df = make_ohlcv(50, seed=2)
    tp = (df["high"] + df["low"] + df["close"]) / 3
    cum_pv = (tp * df["volume"]).cumsum().to_numpy()
    cum_v = df["volume"].cumsum().to_numpy()
    a, t = 10, 30
    manual = float((tp.iloc[a:t + 1] * df["volume"].iloc[a:t + 1]).sum() / df["volume"].iloc[a:t + 1].sum())
    assert ind.anchored_vwap_at(cum_pv, cum_v, a, t) == pytest.approx(manual)


def test_volume_profile_conserves_volume_and_finds_poc():
    high = np.array([10.0, 10.2, 10.1, 12.0])
    low = np.array([9.8, 9.9, 9.9, 11.8])
    vol = np.array([1e6, 2e6, 3e6, 1e5])
    centers, v = ind.volume_profile(high, low, vol, bins=20)
    assert v.sum() == pytest.approx(vol.sum())
    peaks = ind.profile_peaks(centers, v)
    assert 9.8 <= peaks[0][0] <= 10.2


def test_drawdown_and_ulcer():
    s = pd.Series([1.0, 2.0, 1.0, 1.5, 3.0])
    assert ind.max_drawdown(s) == pytest.approx(-0.5)
    assert ind.ulcer_index(pd.Series([1.0, 1.1, 1.2])) == pytest.approx(0.0)


def test_information_discreteness_smooth_vs_jumpy():
    smooth = pd.Series([0.002] * 200)
    jumpy = pd.Series([-0.001] * 190 + [0.05] * 10)
    assert ind.information_discreteness(smooth) == pytest.approx(-1.0)
    assert ind.information_discreteness(jumpy) > 0.5


def test_beta_and_residuals():
    rng = np.random.default_rng(0)
    m = pd.Series(rng.normal(0, 0.01, 300))
    r = 1.5 * m + pd.Series(rng.normal(0, 0.002, 300))
    b, resid = ind.beta_and_residuals(r, m)
    assert b == pytest.approx(1.5, abs=0.05)
    assert abs(resid.mean()) < 1e-3


def test_sharpe_sortino_signs():
    rng = np.random.default_rng(1)
    r = pd.Series(rng.normal(0.001, 0.01, 500))
    assert ind.sharpe(r) > 0
    assert ind.sortino(r) > ind.sharpe(r) * 0.9
    assert math.isnan(ind.sharpe(pd.Series([0.01] * 5)))
