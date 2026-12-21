import numpy as np
import pandas as pd
import pytest

from tradebot.backtest import (account_return_pct, backtest_ticker, random_baseline,
                               random_schedule_trades, simulate)
from tradebot.config import Config
from tradebot.data.synthetic import make_archetype
from tradebot.levels import LevelEngine


def _flat(n=300):
    """Stops 5% / targets 10% away are never touched: every random trade hits the time stop."""
    c = 5.0 * (1 + 0.001 * np.sin(np.arange(n)))
    return pd.DataFrame({"open": c, "high": c * 1.002, "low": c * 0.998, "close": c,
                         "volume": 1e6}, index=pd.bdate_range(end="2026-01-30", periods=n))


def _ref(entry=5.0, stop=4.75, target=5.5, bars=15):
    return {"entry": entry, "stop": stop, "target": target, "bars": bars, "reason": "time", "r": 0.0}


@pytest.fixture(scope="module")
def leader():
    cfg = Config()
    df, _ = make_archetype("leader", n=600, seed=3)
    eng = LevelEngine(df, cfg.signals)
    refs = [t for t in simulate(df, cfg, 260, engine=eng) if t["reason"] != "open"]
    return cfg, df, eng, refs


def test_random_trades_copy_each_reference_geometry_one_position_at_a_time(leader):
    cfg, df, eng, refs = leader
    slip = cfg.backtest.slippage_bps / 1e4
    assert len(refs) >= 5
    for seed in range(4):
        sched = random_schedule_trades(df, cfg, 260, len(df) - 1, refs, seed=seed, engine=eng)
        assert [x["ref"] for x in sched] == list(range(len(refs)))  # exactly k trades
        prev_exit = 260
        for x in sched:
            ref = refs[x["ref"]]
            assert x["entry_bar"] > prev_exit  # no overlap, no shared entry bars
            prev_exit = x["exit_bar"]
            assert x["entry"] == pytest.approx(df["open"].iat[x["entry_bar"]] * (1 + slip))
            assert (x["entry"] - x["stop"]) / x["entry"] == pytest.approx(
                (ref["entry"] - ref["stop"]) / ref["entry"])
            assert (x["target"] - x["entry"]) / x["entry"] == pytest.approx(
                (ref["target"] - ref["entry"]) / ref["entry"])


def test_random_positions_never_overlap_on_a_flat_series():
    cfg = Config()
    df = _flat()
    eng = LevelEngine(df, cfg.signals)
    for seed in (7, 8, 9):
        a, b = random_schedule_trades(df, cfg, 250, len(df) - 1, [_ref(), _ref()], seed=seed,
                                      engine=eng)
        assert a["exit_bar"] - a["entry_bar"] == cfg.signals.max_hold_days
        assert b["entry_bar"] > a["exit_bar"]


def test_random_baseline_is_deterministic_and_realizes_k_trades_when_they_fit():
    cfg = Config()
    df = _flat()
    eng = LevelEngine(df, cfg.signals)
    n = len(df)
    items = [(df, eng, 250, n - 1, [_ref(), _ref()]),
             (df.copy(), eng, n - 20, n - 1, [_ref()])]  # a trade decided near the data's end
    out = random_baseline(items, cfg, 0.1)
    assert out == random_baseline(items, cfg, 0.1)
    assert out["trials"] == cfg.backtest.random_trials
    assert out["k"] == 3 and out["k_realized_min"] == 3 and out["complete_trials_pct"] == 100
    assert random_schedule_trades(df, cfg, 250, n - 1, [_ref()] * 2, seed=1, engine=eng) == \
        random_schedule_trades(df, cfg, 250, n - 1, [_ref()] * 2, seed=1, engine=eng)


def test_random_baseline_reports_trades_that_cannot_fit():
    cfg = Config()
    df = _flat()
    eng = LevelEngine(df, cfg.signals)
    n = len(df)
    # three 15-session trades can't fit in 25 sessions: each trial realizes one
    out = random_baseline([(df, eng, n - 26, n - 1, [_ref()] * 3)], cfg, 0.0)
    assert out["trials"] == cfg.backtest.random_trials and out["k"] == 3
    assert out["k_realized_mean"] == 1 and out["complete_trials_pct"] == 0


def test_consecutive_windows_of_one_stock_hold_one_position_at_a_time():
    cfg = Config()
    df = _flat()
    eng = LevelEngine(df, cfg.signals)
    n = len(df)

    def run(second_df):
        return random_baseline([(df, eng, n - 40, n - 24, [_ref()]),
                                (second_df, eng, n - 24, n - 1, [_ref()])], cfg, 0.0)

    assert run(df.copy())["complete_trials_pct"] == 100  # another stock: both always fit
    same = run(df)  # same stock: the 2nd window's trade waits for the 1st one's exit
    assert same["k_realized_min"] == 1 and 0 < same["complete_trials_pct"] < 100


def test_account_return_respects_the_position_size_cap():
    acct = Config().account  # $10k, 1% risk per trade, 20% max position
    capped = {"entry": 5.0, "stop": 4.90, "exit": 5.20, "reason": "target", "r": 2.0}
    assert account_return_pct([capped], acct) == pytest.approx(0.8)  # 400 shares, not 1,000
    uncapped = {"entry": 5.0, "stop": 4.50, "exit": 6.0, "reason": "target", "r": 2.0}
    assert account_return_pct([uncapped], acct) == pytest.approx(2.0)  # 200 shares
    assert account_return_pct([capped, dict(capped, reason="open")], acct) == pytest.approx(0.8)


@pytest.mark.parametrize("n", [100, 211, 212])
def test_short_history_backtest_does_not_crash(n):
    cfg = Config()
    df, _ = make_archetype("leader", n=n, seed=5)
    out = backtest_ticker(df, cfg)
    full = backtest_ticker(make_archetype("leader", n=400, seed=5)[0], cfg)
    assert set(full) <= set(out)
    if n < 212:
        assert out["summary"]["trades"] == 0 and out["trades"] == []
        assert out["random"] == {"trials": 0} and "history" in out["note"]
