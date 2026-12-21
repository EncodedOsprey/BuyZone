import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tradebot import pipeline as pl
from tradebot.backtest import backtest_ticker
from tradebot.config import Config
from tradebot.data.synthetic import make_archetype
from tradebot.schema import STATUSES, Setup, validate_watchlist
from tradebot.selection import breadth_series

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    root = tmp_path_factory.mktemp("bz")
    cfg = Config(data_dir=str(root / "data"), reports_dir=str(root / "reports"),
                 docs_dir=str(root / "docs"), cache_dir=str(root / "cache"))
    cfg.notify.channels = ["console"]
    assert pl.run_scan(cfg, offline=True, notify=False) == 0
    wl = json.loads((root / "data" / "watchlist.json").read_text())
    return cfg, root, wl


def test_offline_scan_writes_a_valid_top10(run):
    cfg, root, wl = run
    assert validate_watchlist(wl) == []
    tickers = [s["ticker"] for s in wl["stocks"]]
    assert len(tickers) == 10 == len(set(tickers))
    assert [s["rank"] for s in wl["stocks"]] == list(range(1, 11))
    for s in wl["stocks"]:
        assert 1 <= s["last_close"] <= 10
        assert s["setup"]["status"] in STATUSES
        assert len(s["spark"]) == 60
        assert (root / s["chart"]).exists()
    assert wl["validation"]["months"] >= 1 and isinstance(wl["validation"]["note"], str)
    assert 0 <= wl["validation"]["hit_rate"] <= 1
    assert (root / "reports" / "validation.json").exists()
    assert (root / "reports" / "scan_report.md").read_text().count("| ✅ pick |") == 10


def test_output_honours_the_dashboard_contract(run):
    """Every key the phone UI reads (fixture) must be present in real pipeline output."""
    _, _, wl = run
    fx = json.loads((FIX / "watchlist_sample.json").read_text())
    missing = lambda a, b: sorted(set(b) - set(a))  # noqa: E731
    s, f = wl["stocks"][0], fx["stocks"][0]
    assert missing(wl, fx) == []
    assert missing(s, f) == []
    assert missing(s["setup"], f["setup"]) == []
    assert missing(s["backtest"], f["backtest"]) == []
    assert missing(s["metrics"], f["metrics"]) == []
    assert missing(s["score_breakdown"], f["score_breakdown"]) == []
    assert missing(wl["validation"], fx["validation"]) == []
    assert missing(wl["scan"], fx["scan"]) == []
    assert missing(wl["market"], fx["market"]) == []


def test_rescan_keeps_picks_and_eod_reconciles(run):
    cfg, root, wl = run
    assert pl.run_scan(cfg, offline=True, validate=False, notify=False) == 0
    again = json.loads((root / "data" / "watchlist.json").read_text())
    assert [s["ticker"] for s in again["stocks"]] == [s["ticker"] for s in wl["stocks"]]
    assert again["validation"] == wl["validation"]  # kept when validation is skipped
    assert pl.run_eod(cfg, offline=True, notify=False) == 0
    assert (root / "data" / "ledger.json").exists()
    assert pl.run_report(cfg) == 0
    assert pl.print_status(cfg) == 0


def test_stale_bars_get_no_new_orders_and_eod_refreshes_the_account(tmp_path, monkeypatch):
    cfg = Config(data_dir=str(tmp_path / "data"), reports_dir=str(tmp_path / "reports"),
                 docs_dir=str(tmp_path / "docs"), cache_dir=str(tmp_path / "cache"))
    cfg.notify.channels = ["console"]
    assert pl.run_scan(cfg, offline=True, validate=False, notify=False) == 0
    load = lambda name: json.loads((tmp_path / "data" / name).read_text())  # noqa: E731
    wl = load("watchlist.json")
    lag = wl["stocks"][0]["ticker"]
    real = pl._offline_universe

    def lagging(c):                          # one pick's feed misses the latest bar
        prices, *rest = real(c)
        return {**prices, lag: prices[lag].iloc[:-1]}, *rest

    monkeypatch.setattr(pl, "_offline_universe", lagging)
    cfg.account.size = 5_000.0
    for _ in range(2):                       # held again the next night: one note, not two
        assert pl.run_eod(cfg, offline=True, notify=False) == 0
    after = load("watchlist.json")
    s = next(x for x in after["stocks"] if x["ticker"] == lag)
    assert s["setup"]["tradeable"] is False and s["setup"]["breakout"] is None
    assert [w for w in s["setup"]["warnings"] if w.startswith(pl.STALE_NOTE)] == [
        f"{pl.STALE_NOTE} for {pd.Timestamp(after['asof']):%b %d}: these levels are from an earlier "
        "session, so no new orders until the data updates."]
    assert lag not in [o["ticker"] for o in load("ledger.json")["pending"]]
    assert after["account"]["size"] == 5_000.0          # order sizes follow the config change
    fresh = [x for x in after["stocks"] if x["ticker"] != lag]
    assert not any(pl.STALE_NOTE in " ".join(x["setup"]["warnings"]) for x in fresh)

    assert pl.run_scan(cfg, offline=True, validate=False, notify=False) == 0
    rescan = next(x for x in load("watchlist.json")["stocks"] if x["ticker"] == lag)
    assert rescan["setup"]["tradeable"] is False and rescan["setup"]["breakout"] is None


def _setup(**kw):
    base = dict(asof="2026-01-05", close=5.0, atr=0.2, regime="uptrend", trend_strength=0.8,
                status="waiting", signal_score=55.0, tradeable=True, zone_low=4.6, zone_high=4.8,
                entry=4.7, stop=4.4, target1=5.3, target2=5.6)
    return Setup(**(base | kw))


def test_earnings_blackout_and_holding_window():
    cfg, asof = Config(), pd.Timestamp("2026-01-05")                  # Mon: the next session is Tue 01-06
    s = _setup()
    pl.apply_earnings(s, "2026-01-12", asof, cfg)                     # 4 sessions after the next one
    assert s.earnings_blackout and not s.tradeable and s.signal_score == 45.0
    assert s.warnings == ["Earnings Jan 12 (in 7 days): no new buys until after the report (earnings "
                          "blackout); the price can gap straight through a stop."]
    assert s.to_dict()["earnings_blackout"] is True
    strong = _setup(signal_score=80.0)
    pl.apply_earnings(strong, "2026-01-12", asof, cfg)                # a high score doesn't lift it
    assert strong.earnings_blackout and not strong.tradeable
    today = _setup()
    pl.apply_earnings(today, "2026-01-05", asof, cfg)                 # may report after tonight's close
    assert today.earnings_blackout and "(today)" in today.warnings[0]
    window = _setup(signal_score=70.0)
    pl.apply_earnings(window, "2026-01-14", asof, cfg)                # 6 sessions: holding window only
    assert not window.earnings_blackout and window.tradeable and window.signal_score == 60.0
    assert "a gap through the stop is possible" in window.warnings[0]
    weak = _setup()
    pl.apply_earnings(weak, "2026-01-14", asof, cfg)                  # -10 drops it under the 50 gate
    assert not weak.tradeable and not weak.earnings_blackout
    far = _setup()
    pl.apply_earnings(far, "2026-03-30", asof, cfg)
    assert far.signal_score == 55.0 and far.tradeable and not far.warnings and not far.earnings_blackout
    past = _setup()
    pl.apply_earnings(past, "2025-12-20", asof, cfg)
    assert past.tradeable and not past.warnings and not past.earnings_blackout
    cfg.signals.earnings_blackout_days = 0                            # off: just the window warning
    off = _setup(signal_score=70.0)
    pl.apply_earnings(off, "2026-01-12", asof, cfg)
    assert not off.earnings_blackout and off.tradeable and "a gap through" in off.warnings[0]


def test_earnings_sessions_away_counts_trading_days():
    fri = pd.Timestamp("2026-12-18")                                  # the next session is Mon 12-21

    def away(day: str) -> int:
        return pl.earnings_sessions_away(pd.Timestamp(day), fri)

    assert away("2026-12-21") == 0 and away("2026-12-24") == 3
    assert away("2026-12-28") == 4                                    # Christmas Day is skipped
    assert away("2026-12-18") == -1 and away("2026-12-19") == -1      # tonight / over the weekend


def test_compact_validation_maps_walk_forward_summary():
    v = {"periods": 12, "picks_avg_fwd_pct": 3.1, "universe_avg_fwd_pct": 1.0,
         "excess_vs_universe_pct": 2.1, "months_beat_universe": 9, "ic_mean": 0.05,
         "ic_tstat": 2.2, "verdict": "ok", "rows": [], "signals": {}}
    c = pl.compact_validation(v)
    assert c["months"] == 12 and c["hit_rate"] == 0.75 and c["note"] == "ok"
    assert c["top10_avg_monthly_pct"] == 3.1 and c["excess_avg_monthly_pct"] == 2.1
    assert pl.compact_validation(None) is None
    assert pl.compact_validation({"periods": 0, "verdict": "no data"}) == {"months": 0, "note": "no data"}


def test_backfill_listing_fills_unknown_sectors_so_caps_apply():
    """Yahoo's screener has no sector/industry; without the backfill every pick is "Unknown" and
    select_top's sector and industry caps never fire."""
    sl = pd.DataFrame({"sector": ["Unknown", "Energy", np.nan], "industry": ["", "Oil", "Unknown"]},
                      index=["A", "B", "C"])
    funda = {"A": {"sector": "Energy", "industry": "Oil & Gas Midstream"},
             "B": {"sector": "Utilities", "industry": "Utilities"},  # the listing's own value wins
             "C": {"sector": None}}  # nothing to fill with: stays missing
    pl.backfill_listing(sl, funda)
    assert sl.loc["A"].tolist() == ["Energy", "Oil & Gas Midstream"]
    assert sl.loc["B"].tolist() == ["Energy", "Oil"]
    assert pd.isna(sl.loc["C", "sector"]) and sl.loc["C", "industry"] == "Unknown"
    only_industry = pd.DataFrame(index=["A"])
    pl.backfill_listing(only_industry, funda)
    assert only_industry.loc["A"].tolist() == ["Energy", "Oil & Gas Midstream"]


def test_regime_breadth_uses_each_days_price_cohort():
    """Three ~$5 stocks, two of which later rose above $10: back then the cohort was all three
    (1 of 3 above its 50-day average), not just today's $1-$10 name (1 of 1)."""
    idx = pd.bdate_range(end="2026-01-30", periods=300)

    def frame(c):
        return pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": 1e6}, index=idx)

    prices = {"A": frame(np.linspace(4, 6, 300)),
              "B": frame(np.r_[np.linspace(6, 4.5, 151), np.linspace(4.5, 14, 150)[1:]]),
              "C": frame(np.r_[np.linspace(6.5, 4.6, 151), np.linspace(4.6, 13, 150)[1:]])}
    meta = pd.DataFrame({"market_cap": [5e8, 1.4e9, 1.3e9]}, index=list(prices))
    md = pl.MarketData(prices=prices, events={}, meta=meta, selection=["A"],
                       bench=frame(np.linspace(200, 220, 300)), others={}, source="synthetic",
                       universe_total=3, listing_reasons={}, failed=[])
    d = idx[150]
    assert breadth_series(prices, md.selection).loc[d] == 100.0  # today's cohort
    br = pl.cohort_breadth(md, Config(), today=42.0)
    assert br.loc[d] == pytest.approx(100 / 3)
    assert br.index[-1] == md.asof and br.iloc[-1] == 42.0  # ends on the live breadth


def test_short_history_backtest_still_renders():
    df, _ = make_archetype("leader", n=100, seed=5)
    bt = pl.compact_backtest(backtest_ticker(df, Config()))
    assert bt["trades"] == 0 and bt["random_entry_pctile"] is None
    assert "history" in bt["details"]["note"]


def test_reconcile_missed_fills_uses_the_levels_that_were_live():
    from tradebot.ledger import Ledger
    setup = _setup().to_dict()                       # levels for 2026-01-06: limit 4.70, stop 4.40

    def bars(low, days=("2026-01-05", "2026-01-06")):
        n = len(days)
        return pd.DataFrame({"open": [5.0, 4.9, 4.9][:n], "high": [5.1, 5.0, 5.0][:n],
                             "low": [4.9, low, 4.8][:n], "close": [5.0, 4.8, 4.9][:n], "volume": 1e6},
                            index=pd.to_datetime(list(days)))

    wl = {"asof": "2026-01-05", "next_session": "2026-01-06",
          "stocks": [{"ticker": t, "setup": dict(setup)} for t in ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF")]}
    prices = {"AAA": bars(4.6), "BBB": bars(4.6), "CCC": bars(4.6), "DDD": bars(4.75),
              "EEE": bars(4.6, days=("2026-01-05",)),
              "FFF": bars(4.6, days=("2026-01-05", "2026-01-06", "2026-01-07"))}
    events = {"CCC": {"splits": {pd.Timestamp("2026-01-06"): 0.5}}}   # levels are pre-split
    led = Ledger()
    led.open_position("BBB", "pullback", 4.7, 4.4, 5.3, None, "2026-01-05")
    led.close_position("BBB", 4.4, "2026-01-06", "stop")             # already traded that session
    assert pl.reconcile_missed_fills(wl, prices, events, led, Config()) == ["AAA", "FFF"]
    assert led.get_open("AAA")["entry_date"] == "2026-01-06" and led.get_open("AAA")["signal_price"] == 4.7
    assert pl.reconcile_missed_fills(wl, prices, events, led, Config()) == []
    assert pl.reconcile_missed_fills({**wl, "next_session": None}, prices, events, Ledger(), Config()) == []
