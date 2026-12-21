"""Phone-friendly message text: lock-screen titles (≤ ~45 chars) and bodies of ≤ 5 short lines."""
from __future__ import annotations

import datetime as dt
import math
from typing import Any

from tradebot.notify.base import Message, resolve_dashboard_url
from tradebot.schema import (BELOW_ZONE, EXTENDED, IN_ZONE, INVALIDATED, NO_SETUP, RISK_OFF, WAITING,
                             size_for_account)

STATUS_EMOJI = {IN_ZONE: "🟢", BELOW_ZONE: "🟡", WAITING: "⏳", EXTENDED: "🔥", INVALIDATED: "🔴",
                NO_SETUP: "⚪"}
MARKET_LABEL = {"risk_on": "risk-on", "neutral": "neutral", "risk_off": "risk-off"}
DEFAULT_PRIORITY = {"buy_zone": 4, "breakout": 4, "invalidated": 4, "approaching": 2, "target": 4,
                    "stop": 4, "filled": 3, "unusual": 3}
TITLE_MAX = 45
BODY_MAX_LINES = 5
DIGEST_MAX_LINES = 12   # orders header + 10 picks + paper scorecard
ORDERS_MAX_LINES = 12
NEAR_PCT = 3.0          # digest: a waiting setup within this % of its zone counts as "near"


def _num(x: Any) -> float | None:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def fmt_price(x: Any) -> str:
    """$0.4321 under $1, else $7.42 / $1,234.50; '–' when missing."""
    v = _num(x)
    if v is None:
        return "–"
    return f"${v:,.4f}" if abs(v) < 1 else f"${v:,.2f}"


def fmt_money(x: Any) -> str:
    """Whole dollars with thousands separators: $1,579."""
    v = _num(x)
    return "–" if v is None else f"${v:,.0f}"


def _short_date(s: Any) -> str:
    try:
        d = dt.date.fromisoformat(str(s)[:10])
    except ValueError:
        return str(s)
    return f"{d.month}/{d.day}"


def _day_label(s: Any) -> str:
    """'Mon 12/21' for an ISO date ('' when missing)."""
    try:
        d = dt.date.fromisoformat(str(s)[:10])
    except ValueError:
        return ""
    return f"{d:%a} {d.month}/{d.day}"


def _order_size(order: dict, account: dict | None) -> dict | None:
    """Shares for a limit order with the watchlist's account settings (same rule as the dashboards)."""
    return size_for_account(order.get("entry"), order.get("stop"), account)


def _order_text(order: dict, size: dict | None) -> str:
    text = (f"buy {fmt_price(order.get('entry'))} · stop {fmt_price(order.get('stop'))} · "
            f"tgt {fmt_price(order.get('target'))}")
    shares = _num((size or {}).get("shares"))
    return text + (f" · {shares:,.0f} sh" if shares else "")


def _orders_for(summary: dict | None, session: str) -> list[dict]:
    """Pending limit orders working in `session` (all of them when `session` is unknown)."""
    pending = [o for o in (summary or {}).get("pending") or [] if isinstance(o, dict) and o.get("ticker")]
    return [o for o in pending if not session or str(o.get("session") or session)[:10] == session]


def _fit(*candidates: str) -> str:
    """First candidate that fits the lock screen, else the shortest one."""
    for c in candidates:
        if len(c) <= TITLE_MAX:
            return c
    return min(candidates, key=len)


def _pick(alert: dict, setup: dict, key: str) -> float | None:
    v = _num(alert.get(key))
    return v if v is not None else _num(setup.get(key))


def _targets_line(stop: float | None, t1: float | None, t2: float | None) -> str | None:
    parts = []
    if stop is not None:
        parts.append(f"Stop {fmt_price(stop)}")
    targets = [fmt_price(t) for t in (t1, t2) if t is not None]
    if targets:
        parts.append(("targets " if parts else "Targets ") + " / ".join(targets))
    return " · ".join(parts) or None


def _size_line(alert: dict, stock: dict) -> str | None:
    size = alert if _num(alert.get("shares")) else (stock.get("position") or {})
    shares = _num(size.get("shares"))
    if not shares:
        return None
    line = f"Size {shares:,.0f} sh ≈ {fmt_money(size.get('cost'))}"
    if _num(size.get("risk_dollars")) is not None:
        line += f" · risk {fmt_money(size.get('risk_dollars'))}"
    return line


def _score_line(stock: dict, setup: dict, market: dict | None) -> str | None:
    parts = []
    if _num(stock.get("score")) is not None:
        parts.append(f"Score {_num(stock.get('score')):.0f}")
    if setup.get("regime"):
        parts.append(str(setup["regime"]))
    regime = (market or {}).get("regime")
    if regime:
        parts.append(f"market {MARKET_LABEL.get(regime, str(regime).replace('_', '-'))}")
    return " · ".join(parts) or None


# Warnings about the pullback plan (levels.py). A breakout is its own buy-stop with its own stop, so
# "Extended …: don't chase" or "Wide stop" would contradict or misdescribe a breakout alert.
PULLBACK_ONLY_WARNINGS = ("Extended ", "Closed below the zone", "Wide stop", "Resistance is close overhead")


def _warn_line(stock: dict, setup: dict, breakout: bool = False) -> str | None:
    warnings = [str(w) for w in (setup.get("warnings") or []) if w]
    if breakout:
        warnings = [w for w in warnings if not w.startswith(PULLBACK_ONLY_WARNINGS)]
    earnings_flag = "earnings_soon" in (stock.get("flags") or [])
    if not warnings and not earnings_flag:
        return None
    parts = []
    earn_warn = [w for w in warnings if "earning" in w.lower()]
    if earnings_flag or earn_warn:
        if stock.get("earnings_date"):
            parts.append(f"Earnings {_short_date(stock['earnings_date'])}")
        else:
            parts.append(earn_warn[0] if earn_warn else "Earnings soon")
    parts += [w for w in warnings if w not in earn_warn][:1]
    line = "⚠️ " + " · ".join(parts)
    if len(line) > 60:  # keep the fact, drop the advice ("Wide stop (14% of price): size down")
        line = "⚠️ " + " · ".join(w.split(": ", 1)[0] for w in parts)
    return line if len(line) <= 60 else line[:59].rsplit(" ", 1)[0].rstrip(" ·:;,") + "…"


def format_alert(alert: dict, stock: dict, market: dict | None = None,
                 dashboard_url: str | None = None) -> Message:
    """Render a watcher alert (see watcher.evaluate_stock) as a push notification.

    `dashboard_url=None` falls back to resolve_dashboard_url() (env); pass "" for no link.
    """
    stock = stock or {}
    setup = stock.get("setup") or {}
    t = str(alert.get("ticker") or stock.get("ticker") or "?")
    typ = str(alert.get("type") or "info")
    sub = alert.get("subtype")
    p = _num(alert.get("price"))
    zl, zh = _pick(alert, setup, "zone_low"), _pick(alert, setup, "zone_high")
    entry, stop = _pick(alert, setup, "entry"), _pick(alert, setup, "stop")
    t1, t2 = _pick(alert, setup, "target1"), _pick(alert, setup, "target2")
    lo, hi = _num(alert.get("day_low")), _num(alert.get("day_high"))
    zone = f"{fmt_price(zl)}–{fmt_price(zh)}"
    lines: list[str | None] = []

    if typ == "buy_zone":
        below = sub == "below_zone" or (sub == "deeper" and p is not None and zl is not None and p < zl)
        zone_line = f"Zone {zone}" + (f" · limit {fmt_price(entry)}" if entry is not None else "")
        if below:
            title = (f"🟡 {t} {fmt_price(p)} deeper below zone" if sub == "deeper"
                     else _fit(f"🟡 {t} {fmt_price(p)} below buy zone — riskier",
                               f"🟡 {t} {fmt_price(p)} below buy zone"))
            reclaim = f"wait for reclaim of {fmt_price(zl)} · zone {zone}"
            lines.append("W" + reclaim[1:] if "riskier" in title else f"Riskier: {reclaim}")
        elif sub == "touched":
            title = _fit(f"🟢 {t} touched zone (low {fmt_price(lo)}), now {fmt_price(p)}",
                         f"🟢 {t} touched zone, now {fmt_price(p)}")
            lines.append(zone_line if "(low" in title else f"Low {fmt_price(lo)} · {zone_line}")
        elif sub == "deeper":
            title = f"🟢 {t} {fmt_price(p)} deeper in buy zone"
            lines.append(zone_line)
        else:
            title = f"🟢 {t} {fmt_price(p)} in buy zone"
            lines.append(zone_line)
        if alert.get("paper") == "opened" and _num(alert.get("fill_price")) is not None:
            lines.append(f"📝 Paper limit filled at {fmt_price(alert.get('fill_price'))}")
        lines += [_targets_line(stop, t1, t2), _size_line(alert, stock)]
    elif typ == "filled":
        fill = _num(alert.get("fill_price"))
        title = _fit(f"✅ {t} limit filled at {fmt_price(fill)} (paper)", f"✅ {t} filled {fmt_price(fill)}")
        lines += [f"Now {fmt_price(p)} · zone {zone}" + (f" · limit {fmt_price(entry)}" if entry else ""),
                  _targets_line(stop, t1, t2), _size_line(alert, stock)]
    elif typ == "unusual":
        last = _num(alert.get("last_close"))
        title = _fit(f"⚠️ {t} {fmt_price(p)} vs {fmt_price(last)} close — split?",
                     f"⚠️ {t} {fmt_price(p)} — split?")
        lines += ["Price jumped scale: likely a stock split (or a huge move)",
                  "Alerts for it pause until tonight's level update",
                  "Paper position is reconciled after the close" if alert.get("held") else None]
    elif typ == "approaching":
        pct = _num(alert.get("pct_above"))
        if pct is None and p is not None and zh:
            pct = (p / zh - 1) * 100
        title = f"👀 {t} {pct or 0:.1f}% above buy zone"
        lines += [f"Now {fmt_price(p)} · zone {zone}" + (f" · limit {fmt_price(entry)}" if entry else ""),
                  _targets_line(stop, t1, t2), _size_line(alert, stock)]
    elif typ == "breakout":
        trigger = _num(alert.get("trigger")) or entry
        title = f"🚀 {t} breaking out above {fmt_price(trigger)}"
        pace = _num(alert.get("volume_pace"))
        lines += [f"Now {fmt_price(p)}" + (f" · volume pace {pace:.1f}× avg" if pace else ""),
                  _targets_line(stop, t1, t2), _size_line(alert, stock)]
    elif typ == "invalidated":
        title = _fit(f"🔴 {t} broke stop {fmt_price(stop)} — setup invalidated",
                     f"🔴 {t} broke stop {fmt_price(stop)}")
        lines += [f"Now {fmt_price(p)}" + (f" · day low {fmt_price(lo)}" if lo is not None else ""),
                  "No new buys today; exit per plan if holding",
                  f"Zone was {zone}" if zl is not None and zh is not None else None]
    elif typ in ("target", "stop"):
        exit_px = _num(alert.get("exit_price"))
        level = exit_px if exit_px is not None else (t1 if typ == "target" else stop)
        title = (f"🎯 {t} hit target {fmt_price(level)}" if typ == "target"
                 else f"🛑 {t} hit stop {fmt_price(level)}")
        r = _num(alert.get("r"))
        if typ == "stop" and _num(alert.get("fill_price")) is not None:
            lines.append(f"📝 Limit filled at {fmt_price(alert.get('fill_price'))}, then the stop hit")
        trade = f"Paper trade closed {fmt_price(entry)} → {fmt_price(level)}"
        lines.append(trade + (f" ({r:+.1f}R)" if r is not None else ""))
        extreme = (f" · day high {fmt_price(hi)}" if typ == "target" and hi is not None
                   else f" · day low {fmt_price(lo)}" if typ == "stop" and lo is not None else "")
        lines.append(f"Now {fmt_price(p)}{extreme}")
    else:
        title = f"ℹ️ {t} {typ.replace('_', ' ')}"
        lines.append(f"Now {fmt_price(p)}")

    if typ in ("buy_zone", "approaching", "breakout"):
        lines += [_score_line(stock, setup, market), _warn_line(stock, setup, breakout=typ == "breakout")]
    body = "\n".join([ln for ln in lines if ln][:BODY_MAX_LINES])
    url = dashboard_url if dashboard_url is not None else resolve_dashboard_url()
    priority = int(_num(alert.get("priority")) or DEFAULT_PRIORITY.get(typ, 3))
    return Message(title=title, body=body, priority=priority, tags=[t, typ], url=url or None,
                   kind=typ, ticker=t)


def _digest_sort_key(stock: dict) -> tuple:
    setup = stock.get("setup") or {}
    d = _num(setup.get("distance_to_zone_pct"))
    inactive = setup.get("status") in (NO_SETUP, INVALIDATED)
    return (d is None or inactive, d if d is not None else 0.0, _num(stock.get("rank")) or 999)


def _digest_line(stock: dict, order: dict | None = None, account: dict | None = None) -> str:
    """One pick: status, then its limit order for the next session (or the zone if none)."""
    setup = stock.get("setup") or {}
    status = setup.get("status")
    t = stock.get("ticker", "?")
    zl, zh = _num(setup.get("zone_low")), _num(setup.get("zone_high"))
    zone = f" {fmt_price(zl)}–{fmt_price(zh)}" if zl is not None and zh is not None and not order else ""
    d = _num(setup.get("distance_to_zone_pct"))
    blackout = bool(setup.get("earnings_blackout"))
    if status == IN_ZONE:
        text = f"in zone{zone}"
    elif status == BELOW_ZONE:
        text = f"below zone{zone}"
    elif status == WAITING:
        above = "% above" if order else "% above zone"
        text = f"{d:.1f}{above}{zone}" if d is not None else f"waiting · zone{zone}"
    elif status == EXTENDED:
        trigger = _num((setup.get("breakout") or {}).get("trigger"))
        text = "extended" + (f" · breakout {fmt_price(trigger)}"
                             if trigger is not None and not order and not blackout else "")
    elif status == INVALIDATED:
        text = "invalidated"
    elif status == NO_SETUP:
        text = "no setup"
    else:
        text = str(status or "?")
    line = f"{t} {STATUS_EMOJI.get(status, '•')} {text}"
    if order:
        line += " · " + _order_text(order, _order_size(order, account))
    elif blackout:
        when = _short_date(stock["earnings_date"]) if stock.get("earnings_date") else "soon"
        return line + f" · ⛔ earnings {when}, no buys"
    elif status in (IN_ZONE, BELOW_ZONE, WAITING) and setup.get("tradeable") is False:
        line += " · watch only"
    if setup.get("warnings") or "earnings_soon" in (stock.get("flags") or []):
        line += " ⚠️"
    return line


def _scorecard_line(summary: dict) -> str:
    n = int(_num(summary.get("closed_count")) or 0)
    n_open = len(summary.get("open") or [])
    if not n:
        return f"📒 Paper: no closed trades yet · {n_open} open"
    win = _num(summary.get("win_rate")) or 0.0
    total = _num(summary.get("total_r")) or 0.0
    return f"📒 Paper: {n} trades · {win:.0%} win · {total:+.1f}R · {n_open} open"


def format_digest(watchlist: dict, ledger_summary: dict | None = None,
                  dashboard_url: str | None = None) -> Message:
    """After-close digest: the next session's limit buys (when a ledger summary is given), one line
    per pick (picks with an order first, then nearest to its zone) + the paper scorecard."""
    wl = watchlist or {}
    stocks = [s for s in wl.get("stocks") or [] if isinstance(s, dict)]
    statuses = [(s.get("setup") or {}).get("status") for s in stocks]
    n_in = statuses.count(IN_ZONE)
    n_below = statuses.count(BELOW_ZONE)
    n_near = sum(1 for s in stocks if (s.get("setup") or {}).get("status") == WAITING
                 and (d := _num((s.get("setup") or {}).get("distance_to_zone_pct"))) is not None
                 and 0 < d <= NEAR_PCT)
    title = f"📋 BuyZone: {n_in} in zone · {n_near} near" + (f" · {n_below} below" if n_below else "")
    head: list[str] = []
    orders: dict[str, dict] = {}
    if ledger_summary is not None and stocks:
        session = str(wl.get("next_session") or "")[:10]
        orders = {o["ticker"]: o for o in _orders_for(ledger_summary, session)}
        day = _day_label(session) or "the next session"
        n = len(orders)
        paused = (wl.get("market") or {}).get("regime") == RISK_OFF
        head.append(f"📝 {n} limit buy{'s' if n != 1 else ''} for {day} (day orders)" if n
                    else f"📝 No limit buys for {day}" + (" · market risk-off, buys paused" if paused else ""))
    ordered = sorted(stocks, key=lambda s: (s.get("ticker") not in orders, *_digest_sort_key(s)))
    account = wl.get("account")
    room = DIGEST_MAX_LINES - len(head) - (1 if ledger_summary is not None else 0)
    line = lambda s: _digest_line(s, orders.get(s.get("ticker")), account)  # noqa: E731
    if len(ordered) > room:
        shown, rest = ordered[:room - 1], ordered[room - 1:]
        lines = head + [line(s) for s in shown]
        lines.append(f"+{len(rest)} more: " + ", ".join(str(s.get("ticker", "?")) for s in rest))
    else:
        lines = head + [line(s) for s in ordered]
    if not stocks:
        lines = ["No watchlist yet — the weekly scan will pick the top 10."]
    if ledger_summary is not None:
        lines.append(_scorecard_line(ledger_summary))
    url = dashboard_url if dashboard_url is not None else resolve_dashboard_url()
    return Message(title=title, body="\n".join(lines[:DIGEST_MAX_LINES]), priority=3, tags=["digest"],
                   url=url or None, kind="digest")


def format_orders(watchlist: dict, ledger_summary: dict | None, session: str | None = None,
                  dashboard_url: str | None = None) -> Message | None:
    """Pre-market reminder: the session's paper limit buys (as day orders) and the current exits of
    open paper positions. None when there is nothing to do."""
    wl = watchlist or {}
    summary = ledger_summary or {}
    session = str(session or wl.get("next_session") or "")[:10]
    stocks = {s.get("ticker"): s for s in wl.get("stocks") or [] if isinstance(s, dict)}
    orders = _orders_for(summary, session)
    held = [p for p in summary.get("open") or [] if isinstance(p, dict) and p.get("ticker")]
    if not orders and not held:
        return None
    n = len(orders)
    day = _day_label(session)
    if n:
        buys = f"{n} limit buy{'s' if n != 1 else ''}"
        title = _fit(f"📝 Today's orders ({day}): {buys}", f"📝 Today: {buys}")
    else:
        title = f"📝 No new buys today · {len(held)} held"
    rank = {t: _digest_sort_key(s) for t, s in stocks.items()}
    lines = [f"{o['ticker']} " + _order_text(o, _order_size(o, wl.get("account")))
             for o in sorted(orders, key=lambda o: rank.get(o["ticker"], (True, 0.0, 999)))]
    held_lines = [f"📒 {p['ticker']} held · stop {fmt_price(p.get('stop'))} · tgt {fmt_price(p.get('target'))}"
                  for p in held]
    blocked = [str(t) for t, s in stocks.items() if (s.get("setup") or {}).get("earnings_blackout")]
    tail = ["⛔ Earnings soon, no buys: " + ", ".join(blocked)] if blocked else []
    if n:
        tail.append("Day orders: cancel any unfilled at the close")
    room = max(2, ORDERS_MAX_LINES - len(tail) - len(held_lines))     # exits of held positions always fit
    if len(lines) > room:
        lines = lines[:room - 1] + [f"+{len(lines) - room + 1} more buys on the dashboard"]
    url = dashboard_url if dashboard_url is not None else resolve_dashboard_url()
    return Message(title=title, body="\n".join(lines + held_lines + tail), priority=3, tags=["orders"],
                   url=url or None, kind="orders")


def format_scan_summary(watchlist: dict, previous_tickers: list[str] | None = None,
                        dashboard_url: str | None = None) -> Message:
    """Weekly scan result: the new top N with additions and drops vs. the previous list."""
    stocks = sorted([s for s in (watchlist or {}).get("stocks") or [] if isinstance(s, dict)],
                    key=lambda s: _num(s.get("rank")) or 999)
    tickers = [str(s.get("ticker")) for s in stocks if s.get("ticker")]
    n = len(tickers)
    lines = [f"Top {n}: " + ", ".join(tickers) if tickers else "No stocks passed the filters this week."]
    if previous_tickers is None:
        title = f"🔎 New top {n} picked"
    else:
        prev = [str(t) for t in previous_tickers]
        adds = [t for t in tickers if t not in prev]
        drops = [t for t in prev if t not in tickers]
        title = f"🔎 New top {n}: +{len(adds)} / −{len(drops)}" if adds or drops else f"🔎 Top {n} unchanged"
        if adds:
            lines.append("➕ In: " + ", ".join(adds))
        if drops:
            lines.append("➖ Out: " + ", ".join(drops))
    in_zone = [str(s.get("ticker")) for s in stocks
               if (s.get("setup") or {}).get("status") in (IN_ZONE, BELOW_ZONE)]
    if in_zone:
        lines.append("🟢 In/near zone now: " + ", ".join(in_zone))
    market = (watchlist or {}).get("market") or {}
    if market.get("label") or market.get("regime"):
        label = market.get("label") or MARKET_LABEL.get(market["regime"], market["regime"])
        breadth = _num(market.get("breadth_above_sma50_pct"))
        lines.append(f"Market: {label}" + (f" · {breadth:.0f}% above 50-day" if breadth is not None else ""))
    url = dashboard_url if dashboard_url is not None else resolve_dashboard_url()
    return Message(title=title, body="\n".join(lines[:BODY_MAX_LINES]), priority=3, tags=["scan"],
                   url=url or None, kind="scan")
