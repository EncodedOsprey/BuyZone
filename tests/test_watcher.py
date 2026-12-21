"""Watcher alert rules (pure evaluate_stock) and run_watch end-to-end with mocked/offline quotes."""
from __future__ import annotations

import copy
import datetime as dt
import json
import shutil
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import requests

from tradebot import marketcal, watcher
from tradebot import notify as notify_pkg
from tradebot.config import Config
from tradebot.ledger import Ledger
from tradebot.notify import base
from tradebot.schema import RISK_NEUTRAL, RISK_OFF

FIX = Path(__file__).parent / "fixtures"
UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 21, 16, 0, tzinfo=UTC)            # Mon 11:00 ET
FRAC = marketcal.session_fraction_elapsed(NOW)                   # 1.5 h of 6.5 h
NOTIFY_ENV = ("NTFY_TOPIC", "NTFY_SERVER", "NTFY_TOKEN", "GITHUB_TOKEN", "GITHUB_REPOSITORY", "DASHBOARD_URL",
              "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "PUSHOVER_TOKEN", "PUSHOVER_USER", "TELEGRAM_BOT_TOKEN",
              "TELEGRAM_CHAT_ID", "DISCORD_WEBHOOK_URL", "SLACK_WEBHOOK_URL", "SMTP_HOST", "SMTP_PORT",
              "SMTP_USER", "SMTP_PASSWORD", "EMAIL_TO", "EMAIL_FROM")
LOG_KEYS = {"ts", "ticker", "type", "subtype", "price", "title", "message"}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in NOTIFY_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(base, "RETRY_DELAY_S", 0.0)

    def no_network(*a: Any, **k: Any) -> None:
        raise AssertionError("real network access attempted in a test")

    monkeypatch.setattr(requests, "request", no_network)
    monkeypatch.setattr(requests.Session, "request", no_network)

    def no_sleep(s: float) -> None:
        raise AssertionError("watch loop should not sleep in tests")

    monkeypatch.setattr(watcher.time, "sleep", no_sleep)


@pytest.fixture
def wl() -> dict:
    return json.loads((FIX / "watchlist_sample.json").read_text())


@pytest.fixture
def cfg() -> Config:
    return Config()


def stock(wl: dict, ticker: str) -> dict:
    return copy.deepcopy(next(s for s in wl["stocks"] if s["ticker"] == ticker))


def quote(price: float, low: float | None = None, high: float | None = None, volume: float = 1e6,
          day_open: float | None = None, ts: str = "2026-12-21T16:00:00Z") -> dict:
    return {"price": price, "day_open": day_open if day_open is not None else price,
            "day_high": high if high is not None else price, "day_low": low if low is not None else price,
            "volume": volume, "prev_close": price, "ts": ts, "source": "test", "market_state": "REGULAR"}


def ev(s: dict, q: dict, st: dict, cfg: Config, position: dict | None = None, frac: float = FRAC,
       now: dt.datetime = NOW) -> list[dict]:
    return watcher.evaluate_stock(s, q, st, cfg, now, frac, position=position)


def kinds(alerts: list[dict]) -> list[tuple[str, str | None]]:
    return [(a["type"], a["subtype"]) for a in alerts]


# --------------------------------------------------------------------------------------------- rules
def test_in_zone_alert_once_per_session(wl: dict, cfg: Config) -> None:
    s, st = stock(wl, "SOFI"), {}            # zone 3.67-3.78, stop 3.51, ATR 0.183
    alerts = ev(s, quote(3.72, 3.70, 3.80), st, cfg)
    assert kinds(alerts) == [("buy_zone", "in_zone")]
    a = alerts[0]
    assert a["priority"] == 4 and a["price"] == 3.72 and a["ts"] == "2026-12-21T16:00:00Z"
    assert (a["zone_low"], a["zone_high"], a["entry"], a["stop"], a["target1"], a["target2"]) == \
        (3.67, 3.78, 3.74, 3.51, 4.2, 4.43)
    assert ev(s, quote(3.70, 3.69, 3.80), st, cfg) == []
    assert ev(s, quote(3.75, 3.69, 3.80), st, cfg) == []


def test_deeper_realert(wl: dict, cfg: Config) -> None:
    s, st = stock(wl, "SOFI"), {}
    ev(s, quote(3.72, 3.70, 3.80), st, cfg)
    assert ev(s, quote(3.64, 3.63, 3.80), st, cfg) == []             # not 0.5 ATR deeper yet
    alerts = ev(s, quote(3.62, 3.60, 3.80), st, cfg)                  # <= 3.72 - 0.0915
    assert kinds(alerts) == [("buy_zone", "deeper")] and alerts[0]["priority"] == 3
    assert ev(s, quote(3.58, 3.57, 3.80), st, cfg) == []              # next re-alert needs <= 3.5285


def test_below_zone_alert(wl: dict, cfg: Config) -> None:
    alerts = ev(stock(wl, "SOFI"), quote(3.60, 3.58, 3.70), {}, cfg)
    assert kinds(alerts) == [("buy_zone", "below_zone")] and alerts[0]["priority"] == 3


def test_no_buy_alerts_after_day_low_below_stop(wl: dict, cfg: Config) -> None:
    s, st = stock(wl, "SOFI"), {}
    assert ev(s, quote(3.70, 3.50, 3.80), st, cfg) == []              # low 3.50 < stop 3.51
    assert st["broken"] is True
    assert ev(s, quote(3.72, 3.65, 3.80), st, cfg) == []              # sticky for the session
    assert ev(s, quote(3.80, 3.79, 3.81), st, cfg) == []              # no "approaching" either


def test_touched_then_in_zone(wl: dict, cfg: Config) -> None:
    s, st = stock(wl, "SOFI"), {}
    alerts = ev(s, quote(3.84, 3.77, 3.90), st, cfg)                  # low touched 3.78, bounced
    assert kinds(alerts) == [("buy_zone", "touched")] and alerts[0]["priority"] == 3
    assert ev(s, quote(3.83, 3.77, 3.90), st, cfg) == []
    assert kinds(ev(s, quote(3.76, 3.75, 3.90), st, cfg)) == [("buy_zone", "in_zone")]
    # bounce larger than 0.5 ATR above the zone: no touched alert
    assert ev(s, quote(3.90, 3.77, 3.95), {}, cfg) == []


def test_approaching_once(wl: dict, cfg: Config) -> None:
    s, st = stock(wl, "SOFI"), {}
    alerts = ev(s, quote(3.80, 3.79, 3.85), st, cfg)
    assert kinds(alerts) == [("approaching", None)] and alerts[0]["priority"] == 2
    assert alerts[0]["pct_above"] == pytest.approx(0.53, abs=0.01)
    assert ev(s, quote(3.81, 3.79, 3.85), st, cfg) == []
    assert ev(s, quote(3.85, 3.84, 3.86), {}, cfg) == []              # > 1.5% above the zone
    cfg.watch.send_approaching = False
    assert ev(s, quote(3.80, 3.79, 3.85), {}, cfg) == []


def test_breakout_needs_volume_pace(wl: dict, cfg: Config) -> None:
    s = stock(wl, "SOFI")                    # trigger 4.12, avg vol 47.4M, mult 1.5
    need = 1.5 * 47_442_682 * FRAC
    assert ev(s, quote(4.15, 4.0, 4.16, volume=need * 0.9), {}, cfg) == []
    st: dict = {}
    alerts = ev(s, quote(4.15, 4.0, 4.16, volume=need * 1.1), st, cfg)
    assert kinds(alerts) == [("breakout", None)]
    a = alerts[0]
    assert (a["trigger"], a["stop"], a["target1"], a["target2"], a["priority"]) == (4.12, 3.79, 4.78, 5.11, 4)
    assert a["volume_pace"] == pytest.approx(1.65, abs=0.01) and a["shares"] > 0
    assert ev(s, quote(4.20, 4.0, 4.22, volume=need * 2), st, cfg) == []     # once per session
    assert ev(s, quote(4.10, 4.0, 4.16, volume=need * 5), {}, cfg) == []     # below the trigger
    # Early in the session the pace uses a 15% floor instead of extrapolating a few minutes
    early = 5_000_000
    assert ev(s, quote(4.15, 4.0, 4.16, volume=early), {}, cfg, frac=0.03) == []
    s["setup"]["regime"] = "downtrend"
    assert ev(s, quote(4.15, 4.0, 4.16, volume=need * 3), {}, cfg) == []
    cfg.watch.send_breakouts = False
    assert ev(stock(wl, "SOFI"), quote(4.15, 4.0, 4.16, volume=need * 3), {}, cfg) == []


def test_breakout_for_untradeable_extended_pick(wl: dict, cfg: Config) -> None:
    s = stock(wl, "PLUG")                    # extended, tradeable False, trigger 8.79
    assert ev(s, quote(7.70, 7.65, 7.80), {}, cfg) == []                  # in zone but not tradeable
    alerts = ev(s, quote(8.85, 8.40, 8.90, volume=16_576_580 * 1.5 * FRAC * 1.2), {}, cfg)
    assert kinds(alerts) == [("breakout", None)]


def test_invalidated(wl: dict, cfg: Config) -> None:
    s, st = stock(wl, "RIGL"), {}            # in_zone status, stop 3.92
    alerts = ev(s, quote(3.90, 3.88, 4.20), st, cfg)
    assert kinds(alerts) == [("invalidated", None)] and alerts[0]["priority"] == 4
    assert ev(s, quote(3.85, 3.80, 4.20), st, cfg) == []
    sofi = stock(wl, "SOFI")                 # waiting, never alerted, no position: stay quiet
    assert ev(sofi, quote(3.45, 3.40, 3.60), {}, cfg) == []
    st2: dict = {}
    ev(sofi, quote(3.70, 3.69, 3.75), st2, cfg)                           # buy alert first...
    assert kinds(ev(sofi, quote(3.48, 3.47, 3.75), st2, cfg)) == [("invalidated", None)]
    cfg.watch.send_invalidations = False
    assert ev(stock(wl, "RIGL"), quote(3.90, 3.88, 4.20), {}, cfg) == []


@pytest.mark.parametrize("status", ["no_setup", "invalidated"])
def test_inactive_setups_never_buy(wl: dict, cfg: Config, status: str) -> None:
    s = stock(wl, "SOFI")
    s["setup"]["status"] = status
    assert ev(s, quote(3.72, 3.70, 3.80), {}, cfg) == []
    assert ev(s, quote(3.80, 3.79, 3.85), {}, cfg) == []
    assert ev(s, quote(4.15, 4.0, 4.16, volume=1e9), {}, cfg) == []
    assert ev(stock(wl, "AMCR"), quote(7.95, 7.90, 8.0), {}, cfg) == []
    assert ev(stock(wl, "RXRX"), quote(2.80, 2.79, 2.85), {}, cfg) == []


def test_earnings_blackout_blocks_buys_not_exits(wl: dict, cfg: Config) -> None:
    s = stock(wl, "SOFI")
    s["setup"]["earnings_blackout"] = True             # the flag alone is enough, even if tradeable
    assert ev(s, quote(3.72, 3.70, 3.80), {}, cfg) == []                        # in zone
    assert ev(s, quote(3.80, 3.79, 3.85), {}, cfg) == []                        # approaching
    assert ev(s, quote(4.15, 4.0, 4.16, volume=1e9), {}, cfg) == []             # breakout
    pos = {"ticker": "SOFI", "entry_date": "2026-12-18", "entry_price": 3.73, "stop": 3.51, "target": 4.2}
    assert kinds(ev(s, quote(4.18, 4.05, 4.22, day_open=4.10), {}, cfg, position=pos)) == [("target", "target")]
    assert kinds(ev(s, quote(3.55, 3.45, 3.70, day_open=3.65), {}, cfg, position=pos)) == [("stop", "stop")]


def test_position_target_and_stop(wl: dict, cfg: Config) -> None:
    s = stock(wl, "SOFI")
    pos = {"ticker": "SOFI", "entry_date": "2026-12-18", "entry_price": 3.73, "stop": 3.51, "target": 4.2,
           "target2": 4.43}
    st: dict = {}
    alerts = ev(s, quote(4.18, 4.05, 4.22, day_open=4.10), st, cfg, position=pos)
    assert kinds(alerts) == [("target", "target")]
    assert alerts[0]["exit_price"] == 4.2 and alerts[0]["entry"] == 3.73
    assert ev(s, quote(4.25, 4.05, 4.30), st, cfg, position=pos) == []           # once
    gap = ev(s, quote(4.35, 4.28, 4.40, day_open=4.30), {}, cfg, position=pos)
    assert kinds(gap) == [("target", "target_gap")] and gap[0]["exit_price"] == 4.30
    stop = ev(s, quote(3.55, 3.45, 3.70, day_open=3.65), {}, cfg, position=pos)
    assert kinds(stop) == [("stop", "stop")] and stop[0]["exit_price"] == 3.51
    gap_stop = ev(s, quote(3.40, 3.38, 3.45, day_open=3.42), {}, cfg, position=pos)
    assert kinds(gap_stop) == [("stop", "stop_gap")] and gap_stop[0]["exit_price"] == 3.42
    both = ev(s, quote(3.60, 3.45, 4.25, day_open=3.70), {}, cfg, position=pos)
    assert kinds(both) == [("stop", "stop")]                                   # conservative


def test_position_opened_today_ignores_earlier_extremes(wl: dict, cfg: Config) -> None:
    s = stock(wl, "SOFI")
    pos = {"ticker": "SOFI", "entry_date": "2026-12-21", "entry_price": 3.73, "stop": 3.70, "target": 3.85}
    st = {"buy": 3.73, "pos_hl": [3.69, 3.86]}      # day range when the position was opened
    assert ev(s, quote(3.75, 3.69, 3.86), st, cfg, position=pos) == []
    assert kinds(ev(s, quote(3.74, 3.68, 3.86), st, cfg, position=pos)) == [("stop", "stop")]


def test_gap_at_the_open_beats_later_extremes(wl: dict, cfg: Config) -> None:
    s = stock(wl, "SOFI")                     # held since Friday: stop 3.51, target 4.20
    pos = {"ticker": "SOFI", "entry_date": "2026-12-18", "entry_price": 3.73, "stop": 3.51, "target": 4.2}
    up = ev(s, quote(3.45, 3.40, 4.30, day_open=4.25), {}, cfg, position=pos)    # opened over the target
    assert kinds(up) == [("target", "target_gap")] and up[0]["exit_price"] == 4.25
    down = ev(s, quote(4.25, 3.40, 4.30, day_open=3.45), {}, cfg, position=pos)  # opened under the stop
    assert kinds(down) == [("stop", "stop_gap")] and down[0]["exit_price"] == 3.45


def test_no_target_exit_on_the_entry_day(wl: dict, cfg: Config) -> None:
    s = stock(wl, "SOFI")
    pos = {"ticker": "SOFI", "entry_date": "2026-12-21", "entry_price": 3.73, "stop": 3.51, "target": 4.2,
           "entry_low": None, "entry_high": None}                                # a limit fill today
    assert ev(s, quote(4.25, 3.70, 4.30, day_open=3.75), {}, cfg, position=pos) == []
    assert kinds(ev(s, quote(3.60, 3.50, 3.80), {}, cfg, position=pos)) == [("stop", "stop")]


def test_breakout_needs_market_trend_and_no_position(wl: dict, cfg: Config) -> None:
    s = stock(wl, "SOFI")                     # trigger 4.12 above the 3.96 close, trend 0.81
    q = quote(4.15, 4.0, 4.16, volume=1.5 * 47_442_682 * FRAC * 1.2)
    run = lambda s, **k: kinds(watcher.evaluate_stock(s, q, {}, cfg, NOW, FRAC, **k))  # noqa: E731
    assert run(s, market_regime=RISK_NEUTRAL) == [("breakout", None)]
    assert run(s, market_regime=RISK_OFF) == []
    weak = stock(wl, "SOFI")
    weak["setup"]["trend_strength"] = 0.4
    assert run(weak) == []
    held = {"ticker": "SOFI", "entry_date": "2026-12-18", "entry_price": 3.73, "stop": 3.51, "target": 4.5}
    assert run(s, position=held) == []
    cfg.signals.breakout = False
    assert run(s) == []


def test_paper_limit_fill_follows_backtest_rules(wl: dict, cfg: Config) -> None:
    s = stock(wl, "SOFI")                     # limit 3.74, stop 3.51, target 4.20

    def fill(q: dict, led: Ledger | None = None) -> float | None:
        return watcher._paper_limit_fill(s, q, led if led is not None else Ledger(), cfg, "2026-12-21")

    assert fill(quote(3.76, 3.73, 3.90, day_open=3.85)) == 3.74          # traded down through the limit
    assert fill(quote(3.70, 3.66, 3.72, day_open=3.70)) == 3.70          # opened below it
    assert fill(quote(3.80, 3.75, 3.90, day_open=3.85)) is None          # low never reached it
    assert fill(quote(3.60, 3.45, 3.70, day_open=3.50)) is None          # opened through the stop
    assert fill({"price": 3.72, "day_low": 3.70, "day_high": 3.95}) == 3.74   # unknown open: the limit
    led = Ledger()
    assert fill(quote(3.72, 3.70, 3.80), led) == 3.72
    pos = led.get_open("SOFI")
    assert pos["setup"] == "pullback" and pos["entry_date"] == "2026-12-21" and pos["entry_low"] is None
    assert pos["entry_price"] == pytest.approx(3.72 * 1.0015)
    assert fill(quote(3.70, 3.69, 3.80), led) is None                    # already holding
    led.close_position("SOFI", 3.51, "2026-12-21", "stop")
    assert fill(quote(3.70, 3.69, 3.80), led) is None                    # no re-entry on an exit day
    s["setup"]["tradeable"] = False
    assert fill(quote(3.72, 3.70, 3.80)) is None


def test_announce_fill_merges_or_adds_an_alert(wl: dict) -> None:
    s = stock(wl, "SOFI")
    pos = {"setup": "pullback", "stop": 3.51, "target": 4.2, "target2": 4.43}
    q = quote(3.73, 3.72, 3.80)
    buy = [{"type": "buy_zone", "ticker": "SOFI"}]
    watcher._announce_fill(buy, s, q, pos, 3.74, NOW)
    assert buy == [{"type": "buy_zone", "ticker": "SOFI", "paper": "opened", "fill_price": 3.74}]
    stop = [{"type": "stop", "ticker": "SOFI"}]
    watcher._announce_fill(stop, s, q, pos, 3.74, NOW)
    assert stop == [{"type": "stop", "ticker": "SOFI", "fill_price": 3.74}]
    alone: list[dict] = []                    # the buy alert went out on an earlier pass
    watcher._announce_fill(alone, s, q, pos, 3.74, NOW)
    assert kinds(alone) == [("filled", "pullback")] and alone[0]["fill_price"] == 3.74
    assert (alone[0]["stop"], alone[0]["target1"], alone[0]["priority"]) == (3.51, 4.2, 3)


def test_missing_fields_are_skipped(wl: dict, cfg: Config) -> None:
    s = stock(wl, "SOFI")
    for key in ("zone_low", "zone_high", "stop", "atr", "breakout", "indicators"):
        s["setup"][key] = None
    assert ev(s, quote(3.72, 3.70, 3.80, volume=1e9), {}, cfg) == []
    assert ev(stock(wl, "SOFI"), {"price": None}, {}, cfg) == []
    bare = {"price": 3.72, "ts": "2026-12-21T16:00:00Z"}             # no day range: uses the price
    assert kinds(ev(stock(wl, "SOFI"), bare, {}, cfg)) == [("buy_zone", "in_zone")]
    assert ev({"ticker": "ZZZ"}, quote(1.0), {}, cfg) == []


# --------------------------------------------------------------------------------------------- run_watch
def data_dir(tmp_path: Path, wl: dict | None = None) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    if wl is None:
        shutil.copy(FIX / "watchlist_sample.json", d / "watchlist.json")
    else:
        (d / "watchlist.json").write_text(json.dumps(wl))
    return d


def cfg_at(d: Path, channels: list[str] | None = None, premarket: bool = False) -> Config:
    cfg = Config()
    cfg.data_dir = str(d)
    site = d.parent / "site"                     # dashboards refresh after alerts: keep them out of the repo
    cfg.docs_dir, cfg.reports_dir, cfg.cache_dir = str(site / "docs"), str(site / "reports"), str(site / "cache")
    cfg.notify.channels = channels or ["console"]
    cfg.notify.premarket_orders = premarket      # off unless tested: it reads the wall clock in run_watch
    return cfg


def fake_quotes_module(monkeypatch: pytest.MonkeyPatch, quotes: dict[str, dict]) -> list[list[str]]:
    calls: list[list[str]] = []
    mod = types.ModuleType("tradebot.data.quotes")

    def fetch_quotes(tickers: list[str], offline: bool = False) -> dict[str, dict]:
        calls.append(list(tickers))
        return {t: q for t, q in quotes.items() if t in tickers}

    mod.fetch_quotes = fetch_quotes  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "tradebot.data.quotes", mod)
    return calls


def test_run_watch_market_closed_returns_fast(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(marketcal, "is_market_open", lambda *a, **k: False)
    calls = fake_quotes_module(monkeypatch, {})
    assert watcher.run_watch(cfg_at(tmp_path / "nothing-here"), once=True) == 0
    assert "market closed" in capsys.readouterr().out and calls == []


def test_run_watch_offline_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                      capsys: pytest.CaptureFixture[str]) -> None:
    d = data_dir(tmp_path)
    out_file, summary_file = tmp_path / "gh_output", tmp_path / "gh_summary"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    monkeypatch.setattr(watcher, "_utcnow", lambda: NOW)
    cfg = cfg_at(d)
    assert watcher.run_watch(cfg, once=True, force=True, offline=True, notify=False) == 0
    printed = capsys.readouterr().out
    assert "🟢 SOFI" in printed and "🚀 PLUG breaking out above $8.79" in printed
    alerts = json.loads((d / "alerts.json").read_text())
    assert [(a["ticker"], a["type"]) for a in alerts] == [
        ("SOFI", "buy_zone"), ("RIGL", "approaching"), ("PLUG", "breakout"), ("GRAB", "approaching"),
        ("AAL", "buy_zone")]
    assert all(set(a) == LOG_KEYS for a in alerts) and alerts[0]["title"].startswith("🟢 SOFI $")
    led = Ledger.load(d / "ledger.json")
    assert led.open_tickers() == ["SOFI", "PLUG", "AAL"]
    assert led.get_open("PLUG")["setup"] == "breakout" and led.get_open("PLUG")["stop"] == 8.02
    sofi = led.get_open("SOFI")
    assert sofi["setup"] == "pullback" and sofi["target"] == 4.2 and sofi["entry_date"] == "2026-12-21"
    # limit 3.74 rested from the open (3.732, below it) -> paper fill at the open, not the alert price
    assert sofi["entry_price"] == pytest.approx(3.732 * 1.0015, abs=1e-4)   # backtest slippage (15 bps)
    assert sofi["entry_low"] is None and "🟢 SOFI" in printed and "Paper limit filled at $3.73" in printed
    state = json.loads((d / "state.json").read_text())
    assert state["session"] == "2026-12-21" and set(state["tickers"]) == {"SOFI", "RIGL", "PLUG", "GRAB", "AAL"}
    assert out_file.read_text() == "alerts=5\n" and "BuyZone alerts" in summary_file.read_text()
    # second pass in the same session: deduped, nothing rewritten
    state_before = (d / "state.json").read_text()
    assert watcher.run_watch(cfg, once=True, force=True, offline=True, notify=False) == 0
    assert len(json.loads((d / "alerts.json").read_text())) == 5
    assert (d / "state.json").read_text() == state_before
    assert out_file.read_text() == "alerts=5\nalerts=0\n"


def test_watch_pass_live_quotes_manage_positions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                 wl: dict) -> None:
    d = data_dir(tmp_path)
    led = Ledger()
    led.open_position("RIGL", "pullback", 4.19, 3.92, 4.73, 5.0, "2026-12-18", slippage_bps=15)
    led.open_position("ZZZ", "pullback", 2.00, 1.80, 2.40, None, "2026-12-17")      # no longer a pick
    led.save(d / "ledger.json")
    (d / "alerts.json").write_text(json.dumps([{"ts": f"old{i}", "ticker": "X", "type": "info", "subtype": None,
                                                "price": 1, "title": "t", "message": "m"} for i in range(299)]))
    quotes = {"RIGL": quote(4.70, 4.40, 4.75, day_open=4.45), "ZZZ": quote(1.75, 1.74, 1.95, day_open=1.90),
              "SOFI": quote(3.80, 3.79, 3.82), "NU": quote(6.40, 6.35, 6.45, ts="2026-12-18T20:59:00Z")}
    calls = fake_quotes_module(monkeypatch, quotes)
    cfg = cfg_at(d)
    assert watcher.watch_pass(cfg, offline=False, notify=False, now_utc=NOW) == 0
    assert set(calls[0]) == {s["ticker"] for s in wl["stocks"]} | {"ZZZ"}
    log = json.loads((d / "alerts.json").read_text())
    assert len(log) == 300 and log[0]["ts"] == "old2"
    new = [(a["ticker"], a["type"], a["subtype"]) for a in log[-3:]]
    assert new == [("SOFI", "approaching", None), ("RIGL", "target", "target"), ("ZZZ", "stop", "stop")]
    led = Ledger.load(d / "ledger.json")
    assert led.open == []
    trades = {t["ticker"]: t for t in led.closed}
    assert trades["RIGL"]["reason"] == "target"
    assert trades["RIGL"]["exit_price"] == pytest.approx(4.73 * 0.9985, abs=1e-4)   # same bps as entry
    assert trades["ZZZ"]["reason"] == "stop" and trades["ZZZ"]["r"] == pytest.approx(-1.0)
    assert "🎯 RIGL hit target $4.73" in log[-2]["title"]


def test_limit_fill_and_stop_in_one_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = data_dir(tmp_path)
    fake_quotes_module(monkeypatch, {"SOFI": quote(3.55, 3.45, 3.85, day_open=3.80)})   # through 3.74 and 3.51
    assert watcher.watch_pass(cfg_at(d), notify=False, now_utc=NOW) == 0
    log = json.loads((d / "alerts.json").read_text())
    assert [(a["ticker"], a["type"], a["subtype"]) for a in log] == [("SOFI", "stop", "stop")]
    assert "Limit filled at $3.74, then the stop hit" in log[0]["message"]
    led = Ledger.load(d / "ledger.json")
    (trade,) = led.closed
    assert trade["entry_date"] == trade["exit_date"] == "2026-12-21" and trade["reason"] == "stop"
    assert led.open == [] and trade["entry_price"] == pytest.approx(3.74 * 1.0015, abs=1e-4)
    assert (tmp_path / "site" / "DASHBOARD.md").exists() and (tmp_path / "site" / "docs" / "index.html").exists()


def test_split_like_quotes_pause_the_ticker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    d = data_dir(tmp_path)
    led = Ledger()
    led.open_position("RIGL", "pullback", 4.19, 3.92, 4.73, 5.0, "2026-12-18")
    led.save(d / "ledger.json")
    sofi = quote(3.72, 3.70, 3.80)
    sofi["prev_close"] = 0.396                # Yahoo's previous close already rescaled 1:10
    rigl = quote(42.0, 41.5, 42.5)            # 10x our last close of 4.21 (would "hit" the 4.73 target)
    rigl["prev_close"] = 4.21
    fake_quotes_module(monkeypatch, {"SOFI": sofi, "RIGL": rigl})
    for _ in range(2):
        assert watcher.watch_pass(cfg_at(d), notify=False, now_utc=NOW) == 0
    log = json.loads((d / "alerts.json").read_text())
    assert [(a["ticker"], a["type"], a["subtype"]) for a in log] == [("SOFI", "unusual", "split?"),
                                                                     ("RIGL", "unusual", "split?")]
    assert log[1]["title"] == "⚠️ RIGL $42.00 vs $4.21 close — split?"
    assert "reconciled after the close" in log[1]["message"]
    assert "paused, possible split: SOFI, RIGL" in capsys.readouterr().out
    after = Ledger.load(d / "ledger.json")
    assert after.closed == [] and after.get_open("RIGL")["stop"] == 3.92


def test_stale_quotes_skipped_unless_forced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = data_dir(tmp_path)
    fake_quotes_module(monkeypatch, {"SOFI": quote(3.72, 3.70, 3.80, ts="2026-12-18T20:59:00Z")})
    assert watcher.watch_pass(cfg_at(d), notify=False, now_utc=NOW) == 0
    assert not (d / "alerts.json").exists()
    assert watcher.watch_pass(cfg_at(d), notify=False, now_utc=NOW, force=True) == 0
    assert len(json.loads((d / "alerts.json").read_text())) == 1


def test_state_resets_on_new_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = data_dir(tmp_path)
    fake_quotes_module(monkeypatch, {"SOFI": quote(3.72, 3.70, 3.80, ts="2026-12-22T16:00:00Z")})
    (d / "state.json").write_text(json.dumps({"session": "2026-12-21", "tickers": {"SOFI": {"buy": 3.7}}}))
    assert watcher.watch_pass(cfg_at(d), notify=False, now_utc=NOW + dt.timedelta(days=1)) == 0
    state = json.loads((d / "state.json").read_text())
    assert state["session"] == "2026-12-22" and state["tickers"]["SOFI"]["buy"] == 3.72


def test_notifications_go_to_configured_channels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = data_dir(tmp_path)
    fake_quotes_module(monkeypatch, {"SOFI": quote(3.72, 3.70, 3.80), "HL": quote(9.30, 9.28, 9.35)})
    posted: list[dict] = []

    class Resp:
        status_code, ok, text = 200, True, ""

    def fake_request(method: str, url: str, **kw: Any) -> Resp:
        posted.append({"url": url, **kw})
        return Resp()

    monkeypatch.setattr(requests, "request", fake_request)
    monkeypatch.setenv("NTFY_TOPIC", "buyzone-test")
    monkeypatch.setenv("DASHBOARD_URL", "https://x.test/dash")
    assert watcher.watch_pass(cfg_at(d, ["ntfy"]), notify=True, now_utc=NOW) == 0
    assert [p["json"]["title"] for p in posted] == ["🟢 SOFI $3.72 in buy zone", "👀 HL 0.9% above buy zone"]
    assert posted[0]["json"]["priority"] == 4 and posted[0]["json"]["click"] == "https://x.test/dash"
    posted.clear()
    (d / "state.json").unlink()                                       # alerts fire again...
    assert watcher.watch_pass(cfg_at(d, ["ntfy"]), notify=False, now_utc=NOW) == 0
    assert posted == []                                               # ...but only on the console
    assert len(json.loads((d / "alerts.json").read_text())) == 4


def test_run_watch_without_watchlist_fails(tmp_path: Path) -> None:
    assert watcher.run_watch(cfg_at(tmp_path / "empty"), once=True, force=True, offline=True) == 1


def test_loop_mode_stops_when_market_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = data_dir(tmp_path)
    monkeypatch.setattr(marketcal, "is_market_open", lambda *a, **k: False)
    passes: list[int] = []
    real = watcher.watch_pass

    def counting(*a: Any, **k: Any) -> int:
        passes.append(1)
        return real(*a, **k)

    monkeypatch.setattr(watcher, "watch_pass", counting)
    assert watcher.run_watch(cfg_at(d), once=False, force=True, offline=True, notify=False) == 0
    assert passes == [1]


# --------------------------------------------------------------------------------------------- pre-market orders
PRE = dt.datetime(2026, 12, 21, 14, 10, tzinfo=UTC)               # Mon 9:10 ET, before the 9:30 open


def test_premarket_orders_push_once_per_session(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    d = data_dir(tmp_path)
    led = Ledger()
    led.open_position("RIGL", "pullback", 4.19, 3.92, 4.73, None, "2026-12-18")
    led.save(d / "ledger.json")
    before = (d / "ledger.json").read_text()
    cfg = cfg_at(d, premarket=True)
    assert watcher.premarket_orders(cfg, now_utc=PRE) is True
    out = capsys.readouterr().out
    assert "📝 Today's orders (Mon 12/21): 5 limit buys" in out and "📒 RIGL held" in out
    assert "premarket 2026-12-21: 5 limit orders, push sent" in out
    assert json.loads((d / "premarket.json").read_text()) == {
        "session": "2026-12-21", "sent_at": "2026-12-21T14:10:00Z", "orders": 5, "pushed": True,
        "channels": {}}
    assert (d / "ledger.json").read_text() == before                              # read-only
    assert watcher.premarket_orders(cfg, now_utc=PRE + dt.timedelta(minutes=15)) is False
    assert capsys.readouterr().out == ""                                          # once a session


@pytest.mark.parametrize("now", [
    dt.datetime(2026, 12, 21, 13, 55, tzinfo=UTC),       # 8:55 ET: too early
    dt.datetime(2026, 12, 21, 16, 0, tzinfo=UTC),        # 11:00 ET: too late to be useful
    dt.datetime(2026, 12, 20, 14, 10, tzinfo=UTC),       # Sunday
    dt.datetime(2026, 12, 25, 14, 10, tzinfo=UTC),       # Christmas
])
def test_premarket_orders_only_on_trading_mornings(tmp_path: Path, wl: dict, now: dt.datetime) -> None:
    wl["next_session"] = now.astimezone(marketcal.ET).date().isoformat()
    d = data_dir(tmp_path, wl)
    assert watcher.premarket_orders(cfg_at(d, premarket=True), now_utc=now) is False
    assert not (d / "premarket.json").exists()


def test_premarket_orders_catch_up_dry_run_and_off(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    d = data_dir(tmp_path)
    cfg = cfg_at(d, premarket=True)
    late = dt.datetime(2026, 12, 21, 15, 40, tzinfo=UTC)                         # 10:40 ET catch-up
    assert watcher.premarket_orders(cfg, now_utc=late, notify=False) is True
    assert "6 limit orders, printed (dry run)" in capsys.readouterr().out
    assert not (d / "premarket.json").exists()                                    # the real push still goes
    cfg.notify.premarket_orders = False
    assert watcher.premarket_orders(cfg, now_utc=late) is False
    assert capsys.readouterr().out == ""


def test_premarket_orders_need_todays_levels(tmp_path: Path, wl: dict, caplog: pytest.LogCaptureFixture) -> None:
    wl["next_session"] = "2026-12-18"                                             # last night's EOD failed
    d = data_dir(tmp_path, wl)
    with caplog.at_level("WARNING"):
        assert watcher.premarket_orders(cfg_at(d, premarket=True), now_utc=PRE) is False
    assert "no levels for 2026-12-21" in caplog.text and not (d / "premarket.json").exists()


def test_premarket_orders_nothing_to_send(tmp_path: Path, wl: dict, capsys: pytest.CaptureFixture[str]) -> None:
    for s in wl["stocks"]:
        s["setup"]["tradeable"] = False
    d = data_dir(tmp_path, wl)
    assert watcher.premarket_orders(cfg_at(d, premarket=True), now_utc=PRE) is False
    assert json.loads((d / "premarket.json").read_text())["pushed"] is False
    assert "0 limit orders, nothing to send" in capsys.readouterr().out


def test_premarket_orders_retry_after_a_failed_push(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = data_dir(tmp_path)
    status, titles = [500], []

    class Resp:
        text = ""

        def __init__(self, code: int) -> None:
            self.status_code, self.ok = code, code < 400

    def fake_request(method: str, url: str, **kw: Any) -> Resp:
        titles.append(kw["json"]["title"])
        return Resp(status[0])

    monkeypatch.setattr(requests, "request", fake_request)
    monkeypatch.setenv("NTFY_TOPIC", "buyzone-test")
    cfg = cfg_at(d, ["ntfy"], premarket=True)
    marker = lambda: json.loads((d / "premarket.json").read_text())  # noqa: E731
    assert watcher.premarket_orders(cfg, now_utc=PRE) is False
    assert len(titles) == 1 and marker()["channels"] == {"ntfy": False} and marker()["pushed"] is False
    status[0] = 200
    assert watcher.premarket_orders(cfg, now_utc=PRE + dt.timedelta(minutes=15)) is True
    assert titles[-1] == "📝 Today's orders (Mon 12/21): 6 limit buys"
    assert marker()["channels"] == {"ntfy": True} and marker()["pushed"] is True
    assert watcher.premarket_orders(cfg, now_utc=PRE + dt.timedelta(minutes=30)) is False
    assert len(titles) == 2


def test_premarket_orders_retry_only_the_channel_that_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    class Channel:
        def __init__(self, name: str, ok: bool) -> None:
            self.name, self.ok, self.sent = name, ok, 0

        def send(self, msg: Any) -> bool:
            self.sent += 1
            return self.ok

    ntfy, github = Channel("ntfy", False), Channel("github", True)
    monkeypatch.setattr(notify_pkg, "build_notifiers", lambda cfg: [ntfy, github])
    d = data_dir(tmp_path)
    cfg = cfg_at(d, premarket=True)
    assert watcher.premarket_orders(cfg, now_utc=PRE) is True                     # GitHub took it
    assert json.loads((d / "premarket.json").read_text())["channels"] == {"ntfy": False, "github": True}
    ntfy.ok = True
    assert watcher.premarket_orders(cfg, now_utc=PRE + dt.timedelta(minutes=15)) is True
    assert (ntfy.sent, github.sent) == (2, 1)                                     # no duplicate issue comment
    assert "push sent (retry: ntfy)" in capsys.readouterr().out
    assert json.loads((d / "premarket.json").read_text())["channels"] == {"ntfy": True, "github": True}
    assert watcher.premarket_orders(cfg, now_utc=PRE + dt.timedelta(minutes=30)) is False
    assert (ntfy.sent, github.sent) == (2, 1)


def test_run_watch_checks_the_orders_push_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(watcher, "premarket_orders", lambda cfg, **k: calls.append(k) or True)
    monkeypatch.setattr(marketcal, "is_market_open", lambda *a, **k: False)
    assert watcher.run_watch(cfg_at(tmp_path / "x"), once=True) == 0
    assert calls == [{"notify": True}] and "market closed" in capsys.readouterr().out

    def boom(cfg: Config, **k: Any) -> bool:
        raise RuntimeError("ntfy down")

    monkeypatch.setattr(watcher, "premarket_orders", boom)
    assert watcher.run_watch(cfg_at(tmp_path / "x"), once=True) == 0              # never blocks the watch


def test_synthetic_quotes_are_deterministic(wl: dict) -> None:
    a = watcher.synthetic_quotes(wl, NOW)
    assert a == watcher.synthetic_quotes(wl, NOW) and set(a) == {s["ticker"] for s in wl["stocks"]}
    sofi = a["SOFI"]
    assert 3.67 <= sofi["price"] <= 3.78 and sofi["day_low"] <= sofi["price"] <= sofi["day_high"]
    assert sofi["source"] == "synthetic" and sofi["ts"] == "2026-12-21T16:00:00Z"
