import dataclasses as dc

import pytest

from tradebot.backtest import entry_orders, random_baseline, simulate, summarize
from tradebot.config import Config
from tradebot.data.synthetic import make_archetype
from tradebot.levels import LevelEngine
from tradebot.schema import EXTENDED, INVALIDATED, RISK_NEUTRAL, RISK_OFF, WAITING


@pytest.fixture(scope="module")
def leader():
    df, _ = make_archetype("leader", n=600, seed=3)
    return df


def _iso(ts):
    return ts.date().isoformat()


def test_simulate_has_no_lookahead(leader):
    """Rewriting the future must not change any trade that closed before it."""
    cfg = Config()
    cut = 480
    future = leader.copy()
    future.iloc[cut:, :4] *= 3.0
    future.iloc[cut:, 4] *= 0.1
    a = simulate(leader, cfg, start=260, end=cut - 20)
    b = simulate(future, cfg, start=260, end=cut - 20)
    before = lambda ts: [t for t in ts if t["reason"] != "open" and t["exit_date"] < _iso(leader.index[cut])]  # noqa: E731
    assert len(before(a)) >= 3
    assert before(a) == before(b)


def test_simulate_trades_never_overlap_and_fill_after_decision(leader):
    cfg = Config()
    trades = simulate(leader, cfg, start=260)
    assert trades
    for prev, nxt in zip(trades, trades[1:]):
        assert nxt["entry_date"] >= prev["exit_date"]
    for t in trades:
        assert t["exit_date"] >= t["entry_date"] > _iso(leader.index[260])
        assert t["stop"] < t["entry"] < t["target"]


def test_entry_orders_gates(leader):
    cfg = Config()
    eng = LevelEngine(leader, cfg.signals)
    s = next(s for t in range(300, 600) if (s := eng.setup_at(t, RISK_NEUTRAL)).tradeable
             and s.breakout is not None and s.breakout.trigger > s.close and s.trend_strength >= 0.5)
    s = dc.replace(s, status=WAITING)
    kinds = [o.setup for o in entry_orders(s, RISK_NEUTRAL, cfg.signals)]
    assert kinds == ["pullback", "breakout"]  # pullback limit has priority
    assert [o.setup for o in entry_orders(s, RISK_OFF, cfg.signals)] == ["pullback"]
    assert [o.setup for o in entry_orders(s, RISK_NEUTRAL, cfg.signals, breakouts=False)] == ["pullback"]
    assert [o.setup for o in entry_orders(dc.replace(s, tradeable=False), RISK_NEUTRAL, cfg.signals)] == ["breakout"]
    assert entry_orders(dc.replace(s, status=INVALIDATED, breakout=None), RISK_NEUTRAL, cfg.signals) == []
    assert [o.kind for o in entry_orders(dc.replace(s, status=EXTENDED), RISK_NEUTRAL, cfg.signals)][0] == "limit"


def test_random_baseline_brackets_the_strategy(leader):
    cfg = Config()
    cfg.backtest.random_trials = 60
    eng = LevelEngine(leader, cfg.signals)
    items = [(leader, eng, 260, len(leader) - 1, 8)]
    hi = random_baseline(items, cfg, strategy_avg_r=10.0)
    lo = random_baseline(items, cfg, strategy_avg_r=-10.0)
    assert hi["trials"] == 60 and hi["percentile"] == 100.0 and hi["p_value"] < 0.05
    assert lo["percentile"] == 0.0 and lo["p_value"] == 1.0
    assert hi["avg_r_p05"] <= hi["avg_r_mean"] <= hi["avg_r_p95"]
    assert random_baseline([(leader, eng, 260, 500, 0)], cfg, 1.0) == {"trials": 0}


def test_summarize_ignores_open_trades_and_counts_streaks():
    mk = lambda r, reason="stop": {"r": r, "reason": reason, "ret_pct": r * 5, "bars": 3}  # noqa: E731
    s = summarize([mk(2.0, "target"), mk(-1.0), mk(-1.0), mk(0.0, "time"), mk(1.5, "target"),
                   mk(9.0, "open")])
    assert s["trades"] == 5 and s["open"] == 1
    assert s["win_rate"] == pytest.approx(0.4)
    assert s["max_consec_losses"] == 3  # a scratch trade (0R) counts as a loss
    assert s["profit_factor"] == pytest.approx(3.5 / 2.0)
    assert s["exits"] == {"target": 2, "stop": 2, "time": 1}
    assert summarize([mk(1.0, "open")])["trades"] == 0
