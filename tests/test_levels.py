import math

import numpy as np
import pytest

from tradebot.config import SignalCfg
from tradebot.data.synthetic import make_archetype, make_benchmark, make_ohlcv, make_uptrend_with_pullbacks
from tradebot.levels import LevelEngine, compute_setup, tick_size, to_tick
from tradebot.schema import (BELOW_ZONE, DOWNTREND, EXTENDED, IN_ZONE, NO_SETUP, RISK_OFF, RISK_ON,
                             STATUSES, WAITING)


@pytest.fixture(scope="module")
def trend():
    return make_uptrend_with_pullbacks(504, seed=2)


def test_setup_is_causal(trend):
    cfg = SignalCfg()
    bench = make_benchmark()["close"]
    eng = LevelEngine(trend, cfg, bench)
    for t in (260, 333, 420, 503):
        full = eng.setup_at(t, RISK_ON).to_dict()
        trunc = compute_setup(trend.iloc[:t + 1], cfg, RISK_ON, bench.iloc[:t + 1]).to_dict()
        assert full == trunc


def test_zone_geometry_invariants(trend):
    cfg = SignalCfg()
    eng = LevelEngine(trend, cfg)
    seen = set()
    for t in range(215, len(trend)):
        s = eng.setup_at(t, RISK_ON)
        assert s.status in STATUSES
        seen.add(s.status)
        if s.zone_low is None:
            assert not s.tradeable
            continue
        assert s.stop < s.zone_low <= s.entry <= s.zone_high < s.target1 < s.target2
        tick = tick_size(s.stop) + 1e-9                                   # levels sit on valid prices
        assert cfg.min_stop_atr * s.atr - tick <= s.entry - s.stop <= cfg.max_stop_atr * s.atr + tick
        assert s.reward_risk == pytest.approx(cfg.target_r[0], abs=tick / (s.entry - s.stop))
        if s.status in (WAITING, EXTENDED):
            assert s.close > s.zone_high and s.distance_to_zone_pct > 0
        elif s.status == IN_ZONE:
            assert s.zone_low <= s.close <= s.zone_high and s.distance_to_zone_pct == 0
        elif s.status == BELOW_ZONE:
            assert s.stop <= s.close < s.zone_low and s.distance_to_zone_pct < 0
        assert s.confluence and s.reasons
    assert {WAITING, IN_ZONE} <= seen


def test_downtrend_has_no_setup_and_risk_off_blocks_alerts():
    down = make_ohlcv(400, seed=3, start_price=9, drift=-0.003, vol=0.02, regimes=False, jump_prob=0)
    s = compute_setup(down, SignalCfg(), RISK_ON)
    assert s.regime == DOWNTREND and s.status == NO_SETUP and not s.tradeable
    assert "Downtrend" in s.reasons[0]
    leader, _ = make_archetype("leader", seed=5)
    eng = LevelEngine(leader, SignalCfg())
    ts = [t for t in range(260, len(leader)) if eng.setup_at(t, RISK_ON).tradeable]
    assert ts, "a leader should have tradeable setups in a risk-on market"
    assert not any(eng.setup_at(t, RISK_OFF).tradeable for t in ts[:20])


def test_breakout_armed_near_high():
    up = make_ohlcv(400, seed=8, start_price=3, drift=0.004, vol=0.012, regimes=False, jump_prob=0)
    s = compute_setup(up, SignalCfg(), RISK_ON)
    b = s.breakout
    assert b is not None and b.trigger > b.reference_high > b.stop
    assert b.target1 > b.trigger and b.volume_mult == SignalCfg().breakout_volume_mult
    off = compute_setup(up, SignalCfg(breakout=False), RISK_ON)
    assert off.breakout is None


def test_levels_are_valid_order_prices(trend):
    """Shown, sized and paper-traded prices are identical: cents from $1 up, $0.0001 below."""
    def on_tick(x):
        return x is None or abs(x / tick_size(x) - round(x / tick_size(x))) < 1e-6

    eng = LevelEngine(trend, SignalCfg())
    setups = [eng.setup_at(t, RISK_ON) for t in range(215, len(trend), 5)]
    assert any(s.entry for s in setups) and any(s.breakout for s in setups)
    for s in setups:
        assert all(on_tick(x) for x in (s.zone_low, s.zone_high, s.entry, s.stop, s.target1, s.target2))
        if s.breakout:
            b = s.breakout
            assert all(on_tick(x) for x in (b.trigger, b.stop, b.target1, b.target2))
    assert (to_tick(1.1051), to_tick(0.98767), to_tick(3.4799999)) == (1.11, 0.9877, 3.48)


def test_setup_serialises_cleanly(trend):
    d = compute_setup(trend, SignalCfg(), RISK_ON, make_benchmark()["close"]).to_dict()
    for k in ("zone_low", "zone_high", "entry", "stop", "target1", "signal_score"):
        assert d[k] is None or math.isfinite(d[k])
    assert isinstance(d["indicators"]["avg_vol50"], float)
    assert all(np.isfinite(lv["price"]) for lv in d["confluence"] + d["resistance"])
