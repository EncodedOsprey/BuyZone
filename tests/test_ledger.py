"""Paper ledger: entries/exits with slippage, EOD reconciliation via trade_rules, summary format."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from tradebot.ledger import Ledger
from tradebot.schema import RISK_ON
from tradebot.trade_rules import Bar, Order, fill_price, planned_orders

FIX = Path(__file__).parent / "fixtures"
DAYS = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]


def bars(rows: list[tuple[float, float, float, float]], start: int = 0) -> pd.DataFrame:
    idx = pd.to_datetime(DAYS[start:start + len(rows)])
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)
    df["volume"] = 1_000_000
    return df


def opened(**kw: object) -> Ledger:
    led = Ledger()
    args = dict(ticker="ABC", setup_type="pullback", price=4.00, stop=3.80, target=4.40, target2=4.60,
                date="2026-12-14")
    args.update(kw)
    assert led.open_position(**args)
    return led


def test_open_applies_slippage_and_is_idempotent() -> None:
    led = opened(slippage_bps=25)
    pos = led.get_open("ABC")
    assert pos["entry_price"] == pytest.approx(4.01) and pos["initial_stop"] == 3.80
    assert pos["signal_price"] == 4.00 and pos["target2"] == 4.60 and led.has_open("ABC")
    assert not led.open_position("ABC", "pullback", 3.9, 3.7, 4.3, None, "2026-12-15")
    assert len(led.open) == 1 and led.get_open("XYZ") is None
    assert not led.open_position("BAD", "pullback", 4.0, 4.1, 4.5, None, "2026-12-14")   # stop above entry
    assert not led.open_position("BAD", "breakout", 4.0, 3.5, 3.9, None, "2026-12-14")   # target below


def test_close_position_r_uses_initial_risk_and_slippage() -> None:
    led = opened(slippage_bps=0)
    led.get_open("ABC")["stop"] = 4.00     # e.g. moved to breakeven: R still uses the initial stop
    trade = led.close_position("ABC", 4.40, "2026-12-16", "target", slippage_bps=50)
    assert trade["exit_price"] == pytest.approx(4.378)
    assert trade["r"] == pytest.approx((4.378 - 4.0) / 0.2)
    assert trade["bars_held"] == 2 and not led.has_open("ABC")
    assert led.close_position("ABC", 4.4, "2026-12-16", "target") is None


def test_eod_gap_through_stop_exits_at_open() -> None:
    led = opened()
    df = bars([(4.02, 4.10, 3.95, 4.05), (3.60, 3.70, 3.50, 3.65)])
    closed = led.update_eod({"ABC": df}, "2026-12-15", 15, 1.0, 10)
    assert len(closed) == 1 and closed[0]["reason"] == "stop_gap"
    assert closed[0]["exit_price"] == pytest.approx(3.60 * 0.999)
    assert closed[0]["r"] == pytest.approx((3.60 * 0.999 - 4.0) / 0.2)
    assert closed[0]["exit_date"] == "2026-12-15" and not led.open


def test_eod_target_not_on_entry_bar_but_next_bar() -> None:
    led = opened()
    df = bars([(4.00, 4.50, 3.90, 4.10), (4.12, 4.45, 4.05, 4.30)])
    assert led.update_eod({"ABC": df.iloc[:1]}, "2026-12-14", 15, None, 0) == []   # entry bar: stop only
    closed = led.update_eod({"ABC": df}, "2026-12-15", 15, None, 0)
    assert closed[0]["reason"] == "target" and closed[0]["exit_price"] == pytest.approx(4.40)
    assert closed[0]["r"] == pytest.approx(2.0) and closed[0]["bars_held"] == 1


def test_eod_entry_bar_stop() -> None:
    led = opened()
    closed = led.update_eod({"ABC": bars([(4.05, 4.10, 3.75, 3.85)])}, "2026-12-14", 15, 1.0, 0)
    assert closed[0]["reason"] == "stop" and closed[0]["exit_price"] == pytest.approx(3.80)
    assert closed[0]["r"] == pytest.approx(-1.0)


def test_eod_ignores_pre_entry_extremes_on_entry_day() -> None:
    # Breakout bought at 4.00 after the day's low (3.70, below the 3.80 stop) had already printed.
    led = opened(setup_type="breakout", entry_low=3.70, entry_high=4.02)
    assert led.update_eod({"ABC": bars([(3.75, 4.20, 3.70, 4.15)])}, "2026-12-14", 15, None, 0) == []
    assert led.get_open("ABC")["last_date"] == "2026-12-14"
    # A new low after the entry does count.
    led2 = opened(setup_type="breakout", entry_low=3.90, entry_high=4.02)
    closed = led2.update_eod({"ABC": bars([(3.95, 4.20, 3.70, 3.75)])}, "2026-12-14", 15, None, 0)
    assert closed and closed[0]["reason"] == "stop"


def test_eod_time_exit() -> None:
    led = opened()
    df = bars([(4.00, 4.10, 3.95, 4.05), (4.05, 4.15, 3.95, 4.08), (4.08, 4.12, 3.96, 4.02),
               (4.02, 4.10, 3.90, 4.06)])
    closed = led.update_eod({"ABC": df}, "2026-12-17", 3, None, 0)
    assert closed[0]["reason"] == "time" and closed[0]["exit_date"] == "2026-12-17"
    assert closed[0]["exit_price"] == pytest.approx(4.06) and closed[0]["bars_held"] == 3


def test_eod_breakeven_then_stopped_at_entry() -> None:
    led = opened()
    df = bars([(4.00, 4.10, 3.95, 4.05), (4.10, 4.30, 4.08, 4.25), (4.20, 4.22, 3.97, 4.00)])
    closed = led.update_eod({"ABC": df.iloc[:2]}, "2026-12-15", 15, 1.0, 0)
    assert closed == [] and led.get_open("ABC")["stop"] == pytest.approx(4.00)   # close >= entry + 1R
    closed = led.update_eod({"ABC": df}, "2026-12-16", 15, 1.0, 0)
    assert closed[0]["reason"] == "stop" and closed[0]["r"] == pytest.approx(0.0)


def test_eod_is_idempotent_and_respects_asof() -> None:
    led = opened()
    df = bars([(4.00, 4.10, 3.95, 4.05), (4.05, 4.15, 3.95, 4.08), (4.08, 4.39, 3.96, 4.02)])
    assert led.update_eod({"ABC": df}, "2026-12-15", 15, 1.0, 0) == []   # 12-16 is after asof
    snap = json.dumps(led.open, sort_keys=True)
    assert led.get_open("ABC")["bars_held"] == 1 and led.get_open("ABC")["last_date"] == "2026-12-15"
    assert led.update_eod({"ABC": df}, "2026-12-15", 15, 1.0, 0) == []
    assert json.dumps(led.open, sort_keys=True) == snap
    led.update_eod({"ABC": df}, "2026-12-16", 15, 1.0, 0)
    led.update_eod({"ABC": df}, "2026-12-16", 15, 1.0, 0)
    assert led.get_open("ABC")["bars_held"] == 2 and led.get_open("ABC")["last"] == 4.02
    assert led.update_eod({}, "2026-12-16", 15, 1.0, 0) == []                # missing bars: untouched


def test_summary_matches_sample_format_and_stats() -> None:
    sample = json.loads((FIX / "ledger_summary_sample.json").read_text())
    led = Ledger()
    for i, (exit_px, day) in enumerate([(11.0, "2026-12-02"), (9.0, "2026-12-03"), (12.0, "2026-12-04")]):
        t = f"T{i}"
        led.open_position(t, "pullback", 10.0, 9.0, 12.0, None, "2026-12-01")
        led.close_position(t, exit_px, day, "target" if exit_px > 10 else "stop")
    led.open_position("RIGL", "pullback", 4.19, 3.92, 4.73, 5.0, "2026-12-18")
    s = led.summary({"RIGL": 4.30})
    assert set(s) == set(sample)
    assert set(s["open"][0]) == set(sample["open"][0]) and set(s["recent"][0]) == set(sample["recent"][0])
    assert (s["closed_count"], s["wins"], s["losses"]) == (3, 2, 1)
    assert s["win_rate"] == pytest.approx(0.667) and s["avg_r"] == pytest.approx(0.67)
    assert s["total_r"] == pytest.approx(2.0) and s["profit_factor"] == pytest.approx(3.0)
    assert s["expectancy_r"] == pytest.approx(0.67) and s["equity_r"] == [1.0, 0.0, 2.0]
    assert [r["ticker"] for r in s["recent"]] == ["T2", "T1", "T0"]          # newest first
    assert s["open"][0]["last"] == 4.30 and s["open"][0]["unrealized_r"] == pytest.approx(0.41)
    assert s["pending"] == []


def test_summary_empty_and_recent_cap() -> None:
    s = Ledger().summary()
    assert s["closed_count"] == 0 and s["profit_factor"] is None and s["equity_r"] == [] and s["open"] == []
    led = Ledger()
    for i in range(12):
        led.open_position(f"T{i:02d}", "pullback", 10.0, 9.0, 12.0, None, "2026-11-02")
        led.close_position(f"T{i:02d}", 10.5, f"2026-11-{i + 3:02d}", "time")
    s = led.summary()
    assert len(s["recent"]) == 10 and s["recent"][0]["ticker"] == "T11" and s["profit_factor"] is None
    assert len(s["equity_r"]) == 12 and s["equity_r"][-1] == pytest.approx(6.0)


def test_save_load_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "data" / "ledger.json"
    assert Ledger.load(path).open == []
    led = opened(slippage_bps=15)
    led.open_position("XYZ", "breakout", 2.0, 1.8, 2.5, None, "2026-12-15")
    led.close_position("XYZ", 2.5, "2026-12-16", "target")
    led.save(path)
    raw = json.loads(path.read_text())
    assert {"schema_version", "open", "pending", "closed", "summary"} <= set(raw)
    again = Ledger.load(path)
    assert again.has_open("ABC") and again.summary() == led.summary()
    path.write_text("[1, 2]")
    assert Ledger.load(path).open == []


def test_fill_order_uses_limit_rules_and_blocks_same_day_reentry() -> None:
    led = Ledger()
    order = Order("limit", 4.00, 3.80, 4.40, "pullback", 15, 1.0, 4.60, 55.0)
    assert led.fill_order("ABC", order, Bar(4.10, 4.15, 4.01, 4.05), "2026-12-14", 15) is None  # low > limit
    assert led.fill_order("ABC", order, Bar(3.78, 4.00, 3.70, 3.90), "2026-12-14", 15) is None  # open <= stop
    led.pending = [{"ticker": "ABC"}, {"ticker": "XYZ"}]
    assert led.fill_order("ABC", order, Bar(3.95, 4.05, 3.90, 4.00), "2026-12-14", 15) == 3.95  # gapped under
    pos = led.get_open("ABC")
    assert pos["entry_price"] == pytest.approx(3.95 * 1.0015) and pos["target2"] == 4.60
    assert pos["signal_score"] == 55.0 and led.pending == [{"ticker": "XYZ"}]
    assert led.fill_order("ABC", order, Bar(3.95, 4.05, 3.90, 4.00), "2026-12-14", 15) is None  # held
    led.close_position("ABC", 3.80, "2026-12-15", "stop")
    assert led.traded_on("ABC", "2026-12-14") and led.traded_on("ABC", "2026-12-15")
    assert not led.traded_on("ABC", "2026-12-16") and not led.traded_on("XYZ", "2026-12-15")


def test_fill_cancelled_when_slippage_reaches_the_target() -> None:
    tight = Order("limit", 4.00, 3.80, 4.005, "pullback")
    assert fill_price(tight, Bar(4.10, 4.15, 3.95, 4.0)) == 4.00
    assert fill_price(tight, Bar(4.10, 4.15, 3.95, 4.0), slip=0.0015) is None       # inverted bracket
    assert Ledger().fill_order("ABC", tight, Bar(4.10, 4.15, 3.95, 4.0), "2026-12-14", 15) is None


def test_apply_splits_rescales_once_and_only_after_entry() -> None:
    led = opened(slippage_bps=0)
    events = {"ABC": {"splits": {pd.Timestamp("2026-12-10"): 2.0, pd.Timestamp("2026-12-16"): 0.1}},
              "ZZZ": {"splits": {pd.Timestamp("2026-12-16"): 0.5}}}
    notes = led.apply_splits(events)
    pos = led.get_open("ABC")
    assert notes == ["ABC: split 0.1 on 2026-12-16, position levels rescaled"]
    assert (pos["entry_price"], pos["stop"], pos["initial_stop"], pos["target"], pos["target2"]) == \
        pytest.approx((40.0, 38.0, 38.0, 44.0, 46.0))
    assert pos["splits_applied"] == ["2026-12-16"]
    assert led.apply_splits(events) == [] and pos["stop"] == pytest.approx(38.0)
    assert led.apply_splits(None) == [] and led.apply_splits({"ABC": {}}) == []


def test_pending_orders_from_watchlist() -> None:
    wl = json.loads((FIX / "watchlist_sample.json").read_text())
    led = Ledger()
    pending = led.pending_from(wl)
    # tradeable waiting/in-zone setups only (GRAB is below its zone, PLUG not tradeable, ...)
    assert [o["ticker"] for o in pending] == ["SOFI", "RIGL", "NU", "KOS", "HL", "AAL"]
    assert pending[0] == {"ticker": "SOFI", "setup": "pullback", "kind": "limit", "entry": 3.74,
                          "stop": 3.51, "target": 4.2, "session": "2026-12-21"}
    led.open_position("RIGL", "pullback", 4.19, 3.92, 4.73, None, "2026-12-18")
    led.open_position("NU", "pullback", 6.16, 5.90, 6.68, None, "2026-12-18")
    led.close_position("NU", 5.90, "2026-12-21", "stop")
    assert [o["ticker"] for o in led.pending_from(wl)] == ["SOFI", "KOS", "HL", "AAL"]
    assert [o["ticker"] for o in led.pending_from(wl, "2026-12-22")] == ["SOFI", "NU", "KOS", "HL", "AAL"]
    wl["market"]["regime"] = "risk_off"        # pullback limits keep the setup's own `tradeable` verdict
    assert len(led.pending_from(wl)) == 4 and led.pending_from({}) == []


def test_earnings_blackout_blocks_every_order() -> None:
    wl = json.loads((FIX / "watchlist_sample.json").read_text())
    sofi = next(s for s in wl["stocks"] if s["ticker"] == "SOFI")["setup"]
    assert [o.setup for o in planned_orders(sofi, RISK_ON)] == ["pullback", "breakout"]
    sofi["earnings_blackout"] = True                                   # even with tradeable still True
    assert planned_orders(sofi, RISK_ON) == []
    assert [o["ticker"] for o in Ledger().pending_from(wl)] == ["RIGL", "NU", "KOS", "HL", "AAL"]
