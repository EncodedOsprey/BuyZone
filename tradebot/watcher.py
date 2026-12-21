"""Live buy-zone watcher: one pass per cron run (GitHub Actions) or a loop while the market is open.

Each pass: load data/watchlist.json -> fetch quotes -> per ticker: pause on split-like quotes
(`_split_suspect`), fill the setup's paper limit order if the day's range reached it
(`_paper_limit_fill`), then `evaluate_stock` (pure rules) -> notify -> append data/alerts.json ->
update the paper ledger (data/ledger.json) -> save data/state.json -> refresh the dashboards.
Paper fills and exits use tradebot.trade_rules, like the backtest and the after-close update.
Before the open (from 9:00 ET, once per session) `premarket_orders` pushes the day's limit orders.
Top-level imports stay light so a closed-market run exits in well under a second.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
import time
import zlib
from pathlib import Path
from typing import Any

from tradebot import marketcal
from tradebot.schema import (BELOW_ZONE, IN_ZONE, INVALIDATED, NO_SETUP, position_size, read_json,
                             write_json)
from tradebot.trade_rules import Bar, breakout_allowed, planned_orders

log = logging.getLogger(__name__)

POST_CLOSE_GRACE_MIN = 20     # one last pass shortly after the close catches the final prints
PREMARKET_FROM = dt.time(9, 0)    # ET: the day's orders push goes out from here (cron ~9:07/9:22)...
PREMARKET_UNTIL = dt.time(11, 0)  # ...and is still sent by a later run if those were skipped
MAX_ALERTS_LOG = 300
MIN_SESSION_FRACTION = 0.15   # volume-pace floor so the first minutes don't extrapolate wildly
SPLIT_BAND = (0.4, 2.5)       # live price / last close outside this: likely a split -> pause the ticker
PREV_CLOSE_TOL = 1.5          # Yahoo's previous close this far from ours: it was split-adjusted
INACTIVE = (NO_SETUP, INVALIDATED)


def _num(x: Any) -> float | None:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# ---------------------------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------------------------
def evaluate_stock(stock: dict, quote: dict, tstate: dict, cfg: Any, now_utc: dt.datetime,
                   session_fraction: float, position: dict | None = None,
                   market_regime: str | None = None) -> list[dict]:
    """Alerts for one ticker given a live quote. Pure: only mutates `tstate` (this ticker's
    per-session memory: "buy" last buy-alert price, "touched", "sent" one-shot kinds, "broken",
    "pos_hl" session low/high when a paper position was opened today at the live price).

    Order: position exits (gap at the open, then stop, then target - never a target on the entry
    day, like trade_rules), invalidated, buy_zone, approaching, breakout. No buy-side alerts while
    a paper position from an earlier session is open or during an earnings blackout; breakouts
    need `breakout_allowed`.
    """
    setup = stock.get("setup") or {}
    ticker = str(stock.get("ticker") or quote.get("ticker") or "?")
    p = _num(quote.get("price"))
    if p is None or p <= 0:
        return []
    lo, hi = _num(quote.get("day_low")), _num(quote.get("day_high"))
    lo = p if lo is None else min(lo, p)
    hi = p if hi is None else max(hi, p)
    atr = _num(setup.get("atr"))
    zl, zh = _num(setup.get("zone_low")), _num(setup.get("zone_high"))
    stop = _num(setup.get("stop"))
    status = setup.get("status")
    active = status not in INACTIVE
    tradeable = setup.get("tradeable") is True and not setup.get("earnings_blackout")
    sent: list[str] = tstate.setdefault("sent", [])
    w = cfg.watch
    now_s = _iso(now_utc)
    alerts: list[dict] = []

    def alert(typ: str, subtype: str | None, priority: int, **extra: Any) -> dict:
        a = {"ts": now_s, "ticker": ticker, "type": typ, "subtype": subtype, "price": p,
             "zone_low": zl, "zone_high": zh, "entry": _num(setup.get("entry")), "stop": stop,
             "target1": _num(setup.get("target1")), "target2": _num(setup.get("target2")),
             "priority": priority, "day_low": lo, "day_high": hi}
        a.update(extra)
        alerts.append(a)
        return a

    # e) open paper position. Entry day: only the stop, and only the range after an alert-price
    #    entry (pos_hl / entry_low-high; limit fills count the whole day like the backtest).
    held_before = False
    if position:
        pstop, ptgt = _num(position.get("stop")), _num(position.get("target"))
        held_before = str(position.get("entry_date") or "") < marketcal.session_date(now_utc).isoformat()
        plo, phi = lo, hi
        ref = tstate.get("pos_hl") or (None if held_before else
                                       [position.get("entry_low"), position.get("entry_high")])
        if ref:
            r_lo, r_hi = _num(ref[0]), _num(ref[1])
            plo = lo if r_lo is None or lo < r_lo else p
            phi = hi if r_hi is None or hi > r_hi else p
        day_open = _num(quote.get("day_open")) if held_before else None
        levels = {"entry": _num(position.get("entry_price")), "stop": pstop, "target1": ptgt,
                  "target2": _num(position.get("target2"))}
        hit = None
        if "stop" in sent or "target" in sent:
            pass
        elif pstop is not None and day_open is not None and day_open <= pstop:
            hit = ("stop", "stop_gap", day_open)
        elif ptgt is not None and day_open is not None and day_open >= ptgt:
            hit = ("target", "target_gap", day_open)
        elif pstop is not None and plo <= pstop:
            hit = ("stop", "stop", pstop)
        elif held_before and ptgt is not None and phi >= ptgt:
            hit = ("target", "target", ptgt)
        if hit:
            alert(hit[0], hit[1], 4, exit_price=hit[2], **levels)
            sent.append(hit[0])

    if stop is not None and lo < stop:
        tstate["broken"] = True     # traded below the stop today: no buy alerts this session
    broken = bool(tstate.get("broken"))

    # a) invalidated
    if (getattr(w, "send_invalidations", True) and stop is not None and p < stop
            and "invalidated" not in sent and "stop" not in sent and "target" not in sent
            and ("buy" in tstate or position is not None or status in (IN_ZONE, BELOW_ZONE))):
        alert("invalidated", None, 4)
        sent.append("invalidated")

    # b) buy zone (dedupe: once per session, re-alert only `realert_atr` ATRs deeper)
    can_buy = active and tradeable and None not in (zl, zh, stop) and not broken and not held_before
    if can_buy and p <= zh:
        last = _num(tstate.get("buy"))
        sub = "in_zone" if p >= zl else "below_zone"
        if last is None:
            alert("buy_zone", sub, 4 if sub == "in_zone" else 3)
            tstate["buy"] = p
        elif atr and p <= last - w.realert_atr * atr:
            alert("buy_zone", "deeper", 4 if sub == "in_zone" else 3, previous_price=last)
            tstate["buy"] = p
    elif (can_buy and atr and "buy" not in tstate and "touched" not in tstate
          and lo <= zh < p <= zh + 0.5 * atr):
        alert("buy_zone", "touched", 3)
        tstate["touched"] = p

    # c) approaching
    if (w.send_approaching and can_buy and "buy" not in tstate and "touched" not in tstate
            and "approaching" not in sent and zh < p <= zh * (1 + w.approach_pct / 100.0)):
        alert("approaching", None, 2, pct_above=round((p / zh - 1) * 100, 2))
        sent.append("approaching")

    # d) breakout on volume pace (same market / trend gates as the backtest's buy-stop)
    bo = setup.get("breakout") or None
    if (w.send_breakouts and getattr(cfg.signals, "breakout", True) and active and bo and not position
            and not setup.get("earnings_blackout")
            and setup.get("regime") != "downtrend" and "breakout" not in sent
            and breakout_allowed(market_regime, setup.get("trend_strength"), bo.get("trigger"),
                                 setup.get("close"))):
        trigger, bstop = _num(bo.get("trigger")), _num(bo.get("stop"))
        mult = _num(bo.get("volume_mult")) or _num(getattr(cfg.signals, "breakout_volume_mult", None)) or 1.5
        avg = _num((setup.get("indicators") or {}).get("avg_vol50"))
        vol = _num(quote.get("volume"))
        if trigger is not None and p >= trigger and avg and vol is not None:
            projected = vol / max(float(session_fraction), MIN_SESSION_FRACTION)
            if projected >= mult * avg:
                acct = cfg.account
                size = position_size(p, bstop, acct.size, acct.risk_per_trade_pct, acct.max_position_pct) or {}
                alert("breakout", None, 4, trigger=trigger, entry=trigger, stop=bstop,
                      target1=_num(bo.get("target1")), target2=_num(bo.get("target2")),
                      volume_pace=round(projected / avg, 2), projected_volume=round(projected), **size)
                sent.append("breakout")

    if not sent:
        tstate.pop("sent", None)
    return alerts


# ---------------------------------------------------------------------------------------------
# Offline demo quotes
# ---------------------------------------------------------------------------------------------
def synthetic_quotes(watchlist: dict, now_utc: dt.datetime | None = None,
                     extra: dict[str, float] | None = None) -> dict[str, dict]:
    """Deterministic fake quotes from the watchlist so `watch --offline` demonstrates alerts:
    extended picks break out on heavy volume, every 3rd pick trades mid-zone, the next sits just
    above its zone, the rest near the last close. `extra` maps other tickers to a price."""
    now = now_utc or _utcnow()
    frac = max(marketcal.session_fraction_elapsed(now), MIN_SESSION_FRACTION)
    out: dict[str, dict] = {}

    def quote(price: float, volume: float, prev: float | None) -> dict:
        r = 4 if price < 1 else 3
        return {"price": round(price, r), "day_open": round(price * 1.002, r),
                "day_high": round(price * 1.006, r), "day_low": round(price * 0.998, r),
                "volume": float(round(volume)), "prev_close": prev, "ts": _iso(now),
                "source": "synthetic", "market_state": "REGULAR"}

    for i, s in enumerate(watchlist.get("stocks") or []):
        t = s.get("ticker")
        setup = s.get("setup") or {}
        last = _num(s.get("last_close")) or _num(setup.get("close"))
        zl, zh = _num(setup.get("zone_low")), _num(setup.get("zone_high"))
        bo = setup.get("breakout") or {}
        trig = _num(bo.get("trigger"))
        avg = _num((setup.get("indicators") or {}).get("avg_vol50")) or 1e6
        vol = avg * frac * 0.8
        if setup.get("status") == "extended" and trig:
            price = trig * 1.01
            vol = avg * (_num(bo.get("volume_mult")) or 1.5) * 1.5 * frac
        elif i % 3 == 0 and zl and zh:
            price = (zl + zh) / 2
        elif i % 3 == 1 and zh:
            price = zh * 1.006
        elif last:
            price = last * (1 + ((zlib.crc32(str(t).encode()) % 201) - 100) / 10000)
        else:
            continue
        out[t] = quote(price, vol, last)
    for t, px in (extra or {}).items():
        if t not in out and _num(px):
            out[t] = quote(float(px), 1e6 * frac, float(px))
    return out


# ---------------------------------------------------------------------------------------------
# State / persistence helpers
# ---------------------------------------------------------------------------------------------
def _load_state(path: Path, session: str) -> dict[str, dict]:
    try:
        state = read_json(path, {}) or {}
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict) or state.get("session") != session:
        return {}
    tickers = state.get("tickers")
    return {k: v for k, v in tickers.items() if isinstance(v, dict)} if isinstance(tickers, dict) else {}


def _save_state(path: Path, session: str, tickers: dict[str, dict], before: str) -> bool:
    tickers = {t: s for t, s in sorted(tickers.items()) if s}
    if json.dumps(tickers, sort_keys=True) == before:
        return False
    write_json(path, {"session": session, "updated_at": _iso(_utcnow()), "tickers": tickers})
    return True


def _append_alerts(path: Path, entries: list[dict]) -> None:
    try:
        log_entries = read_json(path, []) or []
    except (OSError, ValueError):
        log_entries = []
    if not isinstance(log_entries, list):
        log_entries = []
    log_entries.extend(entries)
    write_json(path, log_entries[-MAX_ALERTS_LOG:])


def _apply_to_ledger(a: dict, ledger: Any, stock: dict, tstate: dict, cfg: Any, session: str) -> bool:
    """Breakout alerts open a paper position at the live price; exit alerts close one. (Pullbacks
    open only when their limit order fills: see `_paper_limit_fill`.) True when the ledger changed."""
    t, typ, sub = a["ticker"], a["type"], a.get("subtype")
    sig = cfg.signals
    if typ == "breakout" and not ledger.has_open(t) and not ledger.traded_on(t, session):
        opened = ledger.open_position(t, "breakout", a["price"], a.get("stop"), a.get("target1"),
                                      a.get("target2"), session,
                                      signal_score=(stock.get("setup") or {}).get("signal_score"),
                                      slippage_bps=cfg.backtest.slippage_bps, max_hold=sig.max_hold_days,
                                      breakeven_at_r=sig.breakeven_at_r, entry_low=a.get("day_low"),
                                      entry_high=a.get("day_high"))
        if opened:
            ledger.drop_pending(t)
            tstate["pos_hl"] = [a.get("day_low"), a.get("day_high")]
            a["paper"] = "opened"
            return True
    if typ in ("target", "stop") and a.get("exit_price") is not None:
        trade = ledger.close_position(t, a["exit_price"], session, sub or typ)
        if trade:
            a["r"] = trade["r"]
            a["paper"] = "closed"
            tstate.pop("pos_hl", None)
            return True
    return False


def _paper_limit_fill(stock: dict, quote: dict, ledger: Any, cfg: Any, session: str) -> float | None:
    """Fill the setup's pullback limit order if today's range reached it (as the backtest would).
    Returns the fill price before slippage, or None."""
    t = stock["ticker"]
    if ledger.has_open(t) or ledger.traded_on(t, session):
        return None
    sig = cfg.signals
    orders = planned_orders(stock.get("setup"), None, breakout=False, max_hold=sig.max_hold_days,
                            breakeven_at_r=sig.breakeven_at_r)
    p = _num(quote.get("price"))
    if not orders or p is None or p <= 0:
        return None
    lo, hi = _num(quote.get("day_low")), _num(quote.get("day_high"))
    lo = p if lo is None else min(lo, p)
    hi = p if hi is None else max(hi, p)
    o = _num(quote.get("day_open"))
    o = hi if o is None else min(max(o, lo), hi)   # unknown open: assume the worst (fill at the limit)
    return ledger.fill_order(t, orders[0], Bar(o, hi, lo, p), session, cfg.backtest.slippage_bps)


def _split_suspect(stock: dict, quote: dict, position: dict | None) -> str | None:
    """Why this quote looks rescaled by a split (or an extreme move), else None. Watchlist levels
    are in the pre-split scale until tonight's update, so the ticker is paused for the day."""
    ref = (_num(stock.get("last_close")) or _num((stock.get("setup") or {}).get("close"))
           or _num((position or {}).get("last")))
    p, pc = _num(quote.get("price")), _num(quote.get("prev_close"))
    if ref is None or ref <= 0 or p is None or p <= 0:
        return None
    if pc is not None and pc > 0 and max(pc / ref, ref / pc) > PREV_CLOSE_TOL:
        return f"Yahoo's previous close {pc:g} vs our {ref:g}"
    if not SPLIT_BAND[0] <= p / ref <= SPLIT_BAND[1]:
        return f"price {p:g} is {p / ref:.2f}x the last close {ref:g}"
    return None


def _unusual_alert(stock: dict, quote: dict, position: dict | None, now: dt.datetime, why: str) -> dict:
    ref = (_num(stock.get("last_close")) or _num((stock.get("setup") or {}).get("close"))
           or _num((position or {}).get("last")))
    return {"ts": _iso(now), "ticker": stock["ticker"], "type": "unusual", "subtype": "split?",
            "price": _num(quote.get("price")), "last_close": ref, "reason": why, "priority": 3,
            "held": position is not None}


def _announce_fill(alerts: list[dict], stock: dict, quote: dict, position: dict, fill: float,
                   now: dt.datetime) -> None:
    """Report a paper limit fill: folded into this pass's buy-zone (or same-pass stop) alert, else
    its own alert."""
    for a in alerts:
        if a["type"] == "stop":
            a["fill_price"] = fill
            return
    for a in alerts:
        if a["type"] == "buy_zone":
            a.update(paper="opened", fill_price=fill)
            return
    setup = stock.get("setup") or {}
    p = _num(quote.get("price"))
    alerts.insert(0, {
        "ts": _iso(now), "ticker": stock["ticker"], "type": "filled", "subtype": position.get("setup"),
        "price": p, "fill_price": fill, "zone_low": _num(setup.get("zone_low")),
        "zone_high": _num(setup.get("zone_high")), "entry": _num(setup.get("entry")),
        "stop": _num(position.get("stop")), "target1": _num(position.get("target")),
        "target2": _num(position.get("target2")), "priority": 3, "paper": "opened",
        "day_low": _num(quote.get("day_low")), "day_high": _num(quote.get("day_high"))})


def _refresh_dashboards(cfg: Any, wl: dict, ledger: Any, live: dict[str, Any], session: str) -> None:
    """Re-render DASHBOARD.md + docs/index.html (no charts) so the phone sees new alerts/trades."""
    try:
        from tradebot.report import write_dashboards
        ledger.pending = ledger.pending_from(wl, session)
        prices = {t: v for t, v in ((t, _num(px)) for t, px in live.items()) if v}
        alerts = read_json(Path(cfg.path("data_dir")) / "alerts.json", None)
        write_dashboards(wl, ledger.summary(prices), alerts if isinstance(alerts, list) else None,
                         Path(cfg.path("docs_dir")).parent)
    except Exception as exc:  # noqa: BLE001 - dashboards are a convenience; never fail the pass
        log.error("watch: dashboards not refreshed: %s: %s", type(exc).__name__, exc)


def _github_outputs(alerts: list[dict]) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"alerts={len(alerts)}\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and alerts:
        lines = ["### BuyZone alerts", ""]
        for a in alerts:
            lines.append(f"- **{a.get('title', a['ticker'])}**  ")
            lines += [f"  {ln}  " for ln in str(a.get("message") or "").splitlines()]
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


def _fetch_live(tickers: list[str]) -> dict[str, dict]:
    try:
        from tradebot.data.quotes import fetch_quotes
        return fetch_quotes(tickers) or {}
    except Exception as exc:  # noqa: BLE001 - a quote outage must not crash the cron job
        log.error("quotes: fetch failed: %s: %s", type(exc).__name__, exc)
        return {}


def _quote_is_stale(q: dict, session: str) -> bool:
    ts = str(q.get("ts") or "")
    if not ts:
        return False
    try:
        t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return False
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return marketcal.session_date(t).isoformat() < session


# ---------------------------------------------------------------------------------------------
# Passes
# ---------------------------------------------------------------------------------------------
def watch_pass(cfg: Any, offline: bool = False, notify: bool = True, now_utc: dt.datetime | None = None,
               force: bool = False) -> int:
    """One check of every watchlist ticker (+ open paper positions). 0 ok, 1 fatal (no watchlist)."""
    from tradebot.ledger import Ledger
    from tradebot.notify import ConsoleNotifier, broadcast, build_notifiers, format_alert, resolve_dashboard_url

    now = now_utc or _utcnow()
    data_dir = Path(cfg.path("data_dir"))
    try:
        wl = read_json(data_dir / "watchlist.json", None)
    except (OSError, ValueError) as exc:
        wl = None
        log.error("watch: cannot read watchlist: %s", exc)
    if not isinstance(wl, dict) or not isinstance(wl.get("stocks"), list):
        print(f"watch: no watchlist at {data_dir / 'watchlist.json'} — run `python -m tradebot scan` first")
        return 1

    session = marketcal.session_date(now).isoformat()
    state_path, ledger_path = data_dir / "state.json", data_dir / "ledger.json"
    tickers_state = _load_state(state_path, session)
    state_before = json.dumps({t: s for t, s in sorted(tickers_state.items()) if s}, sort_keys=True)
    ledger = Ledger.load(ledger_path)

    stocks = {s["ticker"]: s for s in wl["stocks"] if isinstance(s, dict) and s.get("ticker")}
    for t in ledger.open_tickers():   # keep managing paper positions that dropped off the list
        stocks.setdefault(t, {"ticker": t, "setup": {"status": NO_SETUP}})
    if offline:
        extra = {t: (ledger.get_open(t) or {}).get("last") for t in ledger.open_tickers()}
        quotes = synthetic_quotes(wl, now, extra)
    else:
        quotes = _fetch_live(list(stocks))
    frac = marketcal.session_fraction_elapsed(now)
    notifiers = build_notifiers(cfg) if notify else [ConsoleNotifier()]
    dash = resolve_dashboard_url(cfg) or ""
    market = wl.get("market") or {}

    fired: list[dict] = []
    missing, stale, paused = [], [], []
    ledger_changed = False
    for t, stock in stocks.items():
        q = quotes.get(t)
        if not q:
            missing.append(t)
            continue
        if not force and _quote_is_stale(q, session):
            stale.append(t)
            continue
        tstate = tickers_state.setdefault(t, {})
        position = ledger.get_open(t)
        why = _split_suspect(stock, q, position)
        if why:
            paused.append(t)
            alerts = []
            if "unusual" not in tstate.setdefault("sent", []):
                tstate["sent"].append("unusual")
                log.warning("watch: %s paused for the session: %s", t, why)
                alerts.append(_unusual_alert(stock, q, position, now, why))
        else:
            fill = _paper_limit_fill(stock, q, ledger, cfg, session) if position is None else None
            if fill is not None:
                ledger_changed = True
                position = ledger.get_open(t)
            alerts = evaluate_stock(stock, q, tstate, cfg, now, frac, position=position,
                                    market_regime=market.get("regime"))
            if fill is not None and position is not None:
                _announce_fill(alerts, stock, q, position, fill, now)
        for a in alerts:
            ledger_changed |= _apply_to_ledger(a, ledger, stock, tstate, cfg, session)
            msg = format_alert(a, stock, market, dashboard_url=dash)
            a["title"], a["message"] = msg.title, msg.body
            results = broadcast(msg, notifiers)
            failed = [k for k, ok in results.items() if not ok]
            if failed:
                log.warning("watch: %s not delivered via %s", msg.title, ", ".join(failed))
            fired.append(a)

    if fired:
        _append_alerts(data_dir / "alerts.json",
                       [{k: a.get(k) for k in ("ts", "ticker", "type", "subtype", "price", "title", "message")}
                        for a in fired])
    if ledger_changed:
        ledger.save(ledger_path)
    _save_state(state_path, session, tickers_state, state_before)
    _github_outputs(fired)
    if fired or ledger_changed:
        live = {t: q.get("price") for t, q in quotes.items() if t not in paused}
        _refresh_dashboards(cfg, wl, ledger, live, session)
    note = f" (no quote: {', '.join(missing)})" if missing else ""
    note += f" (stale: {', '.join(stale)})" if stale else ""
    note += f" (paused, possible split: {', '.join(paused)})" if paused else ""
    print(f"watch {_iso(now)}: {len(stocks)} tickers, {len(quotes)} quotes, {len(fired)} alerts{note}")
    return 0


def premarket_orders(cfg: Any, now_utc: dt.datetime | None = None, notify: bool = True) -> bool:
    """Once per trading day from 9:00 ET: push the session's paper limit buys and the exits of open
    paper positions. Skipped when tonight's levels are missing (watchlist not for today) or there
    is nothing to do. data/premarket.json records each channel's result, and later runs in the
    window retry only the channels that failed (no duplicate posts); `notify=False` only prints.
    True when sent."""
    if not getattr(cfg.notify, "premarket_orders", True):
        return False
    now = now_utc or _utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    et = now.astimezone(marketcal.ET)
    session = et.date().isoformat()
    if not marketcal.is_trading_day(et.date()) or not PREMARKET_FROM <= et.time() < PREMARKET_UNTIL:
        return False
    data_dir = Path(cfg.path("data_dir"))
    marker = data_dir / "premarket.json"
    try:
        done = read_json(marker, {}) or {}
    except (OSError, ValueError):
        done = {}
    prior = done if isinstance(done, dict) and done.get("session") == session else None
    failed_before = {k for k, ok in ((prior or {}).get("channels") or {}).items() if not ok}
    if prior is not None and not failed_before:
        return False
    try:
        wl = read_json(data_dir / "watchlist.json", None)
    except (OSError, ValueError):
        wl = None
    if not isinstance(wl, dict) or str(wl.get("next_session") or "")[:10] != session:
        log.warning("premarket: no levels for %s yet (watchlist next_session=%s); orders push skipped",
                    session, (wl or {}).get("next_session") if isinstance(wl, dict) else None)
        return False
    from tradebot.ledger import Ledger
    from tradebot.notify import ConsoleNotifier, broadcast, build_notifiers, format_orders, resolve_dashboard_url
    ledger = Ledger.load(data_dir / "ledger.json")
    ledger.pending = ledger.pending_from(wl, session)
    msg = format_orders(wl, ledger.summary(), session, dashboard_url=resolve_dashboard_url(cfg) or "")
    notifiers = build_notifiers(cfg) if notify else [ConsoleNotifier()]
    if prior is not None:                        # a retry: only where it failed and is still configured
        notifiers = [n for n in notifiers if n.name in failed_before]
        if not notifiers:
            return False
    channels = dict((prior or {}).get("channels") or {})
    delivered = True
    if msg is not None:
        pushes = {k: ok for k, ok in broadcast(msg, notifiers).items() if k != "console"}
        channels.update(pushes)
        delivered = not pushes or any(pushes.values())
        failed = sorted(k for k, ok in pushes.items() if not ok)
        if failed:
            log.warning("premarket: orders push failed on %s; retrying next run", ", ".join(failed))
    else:
        channels = {k: ok for k, ok in channels.items() if ok}                  # nothing left to retry
    if notify:                                   # a --no-notify dry run must not use up today's push
        write_json(marker, {"session": session, "sent_at": _iso(now), "orders": len(ledger.pending),
                            "pushed": msg is not None and (not channels or any(channels.values())),
                            "channels": channels})
    outcome = ("nothing to send" if msg is None else "push failed" if not delivered
               else "push sent" if notify else "printed (dry run)")
    retried = f" (retry: {', '.join(sorted(failed_before))})" if prior is not None else ""
    print(f"premarket {session}: {len(ledger.pending)} limit orders, {outcome}{retried}")
    return msg is not None and delivered


def run_watch(cfg: Any, once: bool = True, force: bool = False, interval: int = 300, offline: bool = False,
              notify: bool = True) -> int:
    """Cron entry point: the pre-market orders push when due, then (market open or `force`) watch
    passes. Market closed (and not `force`) -> exit 0 right after the orders check.
    Loop mode (`once=False`) repeats every `interval` seconds until the market closes."""
    try:
        premarket_orders(cfg, notify=notify)
    except Exception:  # noqa: BLE001 - the orders reminder must never block the price checks
        log.exception("premarket: orders push failed")
    if not force and not marketcal.is_market_open(grace_minutes=POST_CLOSE_GRACE_MIN):
        log.info("market closed")
        print("market closed — nothing to check")
        return 0
    while True:
        try:
            rc = watch_pass(cfg, offline=offline, notify=notify, force=force)
        except Exception:  # noqa: BLE001
            log.exception("watch: pass failed")
            if once:
                return 1
            rc = 0
        if rc or once or not marketcal.is_market_open():
            return rc
        time.sleep(max(1.0, float(interval)))
