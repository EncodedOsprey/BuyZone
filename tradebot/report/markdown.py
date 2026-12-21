"""DASHBOARD.md — the watchlist as Markdown, laid out for the narrow GitHub iOS app.

No wide tables: every stock gets its own section with short bullet lines.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from tradebot.report.common import (
    DISCLAIMER, REGIME_EMOJI, REGIME_LABEL, STATUS_EMOJI, STATUS_LABEL, closeness_key, compact,
    distance_text, fmt_day, fmt_et, money, num, parse_ts, pct, short_name, signed, status_of,
)
from tradebot.schema import size_for_account

_MD_SPECIAL = re.compile(r"([\\`*_\[\]|~])")


def md(text: Any) -> str:
    """Escape user/data text for inline Markdown (and neutralise raw HTML)."""
    s = re.sub(r"\s+", " ", str(text if text is not None else "")).strip()
    s = s.replace("&", "&amp;").replace("<", "&lt;")
    return _MD_SPECIAL.sub(r"\\\1", s)


def _pct_from(base: Any, value: Any) -> str:
    b, v = num(base), num(value)
    if not b or v is None:
        return ""
    return f" ({pct((v - b) / b * 100)})"


def _ratio_pct(x: Any) -> str:
    """0.51 -> '51%' (accepts 51 too)."""
    v = num(x)
    if v is None:
        return "—"
    return f"{v * 100:.0f}%" if abs(v) <= 1 else f"{v:.0f}%"


def _humanize(code: str) -> str:
    return str(code).replace("_", " ").strip().capitalize()


def _header(wl: dict[str, Any], repo_url: str | None) -> list[str]:
    market = wl.get("market") or {}
    regime = str(market.get("regime") or "")
    lines = [
        "# 📈 BuyZone",
        "",
        f"**Updated {fmt_et(wl.get('generated_at'))}** · prices through {fmt_day(wl.get('asof'))}"
        + (f" · levels for {fmt_day(wl.get('next_session'))}" if wl.get("next_session") else ""),
        "",
    ]
    label = market.get("label") or REGIME_LABEL.get(regime, regime.replace("_", " ").title() or "Unknown")
    line = f"{REGIME_EMOJI.get(regime, '⚪')} **Market: {md(label)}**"
    if market.get("summary"):
        line += f" — {md(market['summary'])}"
    lines.append(line)
    bench = market.get("benchmarks") or {}
    parts = []
    for sym, b in list(bench.items())[:3]:
        if isinstance(b, dict) and num(b.get("close")) is not None:
            extra = f" ({pct(b.get('ret_1m_pct'))} 1M)" if num(b.get("ret_1m_pct")) is not None else ""
            parts.append(f"{md(sym)} {money(b.get('close'))}{extra}")
    if num(market.get("breadth_above_sma50_pct")) is not None:
        parts.append(f"{num(market['breadth_above_sma50_pct']):.0f}% of stocks above 50-day")
    if parts:
        lines += ["", " · ".join(parts)]
    if market.get("regime") == "risk_off":
        lines += ["", "> 🛑 Risk-off market: new buy alerts are paused or need extra confirmation."]
    links = ["[📱 iPhone setup](docs/IPHONE_SETUP.md)", "[⚙️ Settings](config.yaml)"]
    if repo_url:
        base = repo_url.rstrip("/")
        links += [f"[🔔 Alerts]({base}/issues)", f"[▶️ Run a scan]({base}/actions/workflows/scan.yml)"]
    lines += ["", " · ".join(links), ""]
    return lines


def _closest(stocks: list[dict[str, Any]]) -> list[str]:
    lines = ["## 🎯 Closest to a buy", ""]
    for i, s in enumerate(sorted(stocks, key=closeness_key), 1):
        setup = s.get("setup") or {}
        status = status_of(s)
        zone = ""
        if num(setup.get("zone_low")) is not None and status not in ("no_setup",):
            zone = f" · zone {money(setup.get('zone_low'))}–{money(setup.get('zone_high'))}"
        lines.append(f"{i}. {STATUS_EMOJI.get(status, '⚪')} **{md(s.get('ticker'))}** "
                     f"{money(s.get('last_close'))} — {distance_text(s)}{zone}")
    return lines + [""]


def _orders(wl: dict[str, Any], ledger: dict[str, Any] | None) -> list[str]:
    """The next session's paper limit buys (the same list as the evening digest and 9 am push)."""
    session = str(wl.get("next_session") or "")[:10]
    pending = [o for o in (ledger or {}).get("pending") or [] if isinstance(o, dict) and o.get("ticker")]
    orders = [o for o in pending if not session or str(o.get("session") or session)[:10] == session]
    blocked = [md(s.get("ticker")) for s in wl.get("stocks") or []
               if isinstance(s, dict) and (s.get("setup") or {}).get("earnings_blackout")]
    if not isinstance(ledger, dict) or not (orders or blocked or ledger.get("open")):
        return []
    lines = [f"## 📝 Orders for {fmt_day(session)}" if session else "## 📝 Orders", ""]
    if orders:
        lines += ["Limit buys as **day orders** (cancel any unfilled at the close):", ""]
        stocks = {s.get("ticker"): s for s in wl.get("stocks") or [] if isinstance(s, dict)}

        def closest_first(o: dict[str, Any]) -> tuple:  # same order as the pushes
            s = stocks.get(o["ticker"]) or {}
            d = num((s.get("setup") or {}).get("distance_to_zone_pct"))
            return (d is None, d if d is not None else 0.0, num(s.get("rank")) or 999)

        for o in sorted(orders, key=closest_first):
            size = size_for_account(o.get("entry"), o.get("stop"), wl.get("account"))
            shares = f" · {size['shares']:,.0f} sh" if size else ""
            lines.append(f"- **{md(o['ticker'])}** buy {money(o.get('entry'))} · stop {money(o.get('stop'))}"
                         f" · target {money(o.get('target'))}{shares}")
    else:
        lines.append("No limit buys for this session.")
    if blocked:
        lines += ["", "⛔ Earnings soon, no buys: " + ", ".join(blocked)]
    return lines + [""]


def _backtest_line(bt: dict[str, Any] | None) -> str | None:
    if not isinstance(bt, dict) or not bt:
        return None
    trades = num(bt.get("trades"))
    if trades is not None and trades == 0:
        return "**Backtest (1y):** no signals in the last year"
    parts = []
    if trades is not None:
        parts.append(f"{trades:.0f} trades")
    if num(bt.get("win_rate")) is not None:
        parts.append(f"{_ratio_pct(bt['win_rate'])} wins")
    if num(bt.get("avg_r")) is not None:
        parts.append(f"avg {signed(bt['avg_r'])}R")
    if num(bt.get("profit_factor")) is not None:
        parts.append(f"PF {num(bt['profit_factor']):.2f}")
    if num(bt.get("avg_hold_days")) is not None:
        parts.append(f"~{num(bt['avg_hold_days']):.0f} days held")
    if num(bt.get("random_entry_pctile")) is not None:
        parts.append(f"beat {num(bt['random_entry_pctile']):.0f}% of random entries")
    return "**Backtest (1y):** " + " · ".join(parts) if parts else None


def _fundamentals_line(f: dict[str, Any] | None) -> str | None:
    if not isinstance(f, dict) or not f:
        return None
    spec = [
        ("revenue_growth_pct", lambda v: f"revenue {pct(v)} y/y"),
        ("profit_margin_pct", lambda v: f"margin {pct(v, sign=False)}"),
        ("debt_to_equity", lambda v: f"debt/equity {v:.0f}"),
        ("shares_change_1y_pct", lambda v: f"shares {pct(v)}/yr"),
        ("short_pct_float", lambda v: f"short {pct(v, sign=False)}"),
        ("inst_pct", lambda v: f"institutions {pct(v, 0, sign=False)}"),
        ("analyst_target", lambda v: f"analyst target {money(v)}"),
    ]
    parts = [fmt(num(f[k])) for k, fmt in spec if num(f.get(k)) is not None]
    return "**Fundamentals:** " + " · ".join(parts) if parts else None


def _stock_section(s: dict[str, Any]) -> list[str]:
    setup = s.get("setup") or {}
    status = status_of(s)
    ticker = md(s.get("ticker"))
    rank = s.get("rank", "")
    lines = [f"### {rank}. {ticker} · {md(short_name(s.get('name')))} — {money(s.get('last_close'))} "
             f"{STATUS_EMOJI.get(status, '⚪')} {STATUS_LABEL.get(status, md(status))}", ""]
    chg = num(s.get("chg_1d_pct"))
    sub = [f"{pct(chg, 2)} today" if chg is not None else "", distance_text(s)]
    lines.append(f"*{md(' · '.join(p for p in sub if p))}*")
    lines.append("")
    if s.get("chart"):
        lines += [f"![{ticker} chart]({quote(str(s['chart']))})", ""]

    entry = num(setup.get("entry"))
    bullets: list[str] = []
    if num(setup.get("zone_low")) is not None and num(setup.get("zone_high")) is not None:
        bullets.append(f"**Buy zone:** {money(setup['zone_low'])} – {money(setup['zone_high'])}")
    if entry is not None or num(setup.get("stop")) is not None:
        bullets.append(f"**Limit entry:** {money(entry)} · **Stop:** {money(setup.get('stop'))}"
                       f"{_pct_from(entry, setup.get('stop'))}")
    targets = [f"{money(setup.get(k))}{_pct_from(entry, setup.get(k))}"
               for k in ("target1", "target2") if num(setup.get(k)) is not None]
    if targets:
        bullets.append("**Targets:** " + " · ".join(targets))
    rr = []
    if num(setup.get("reward_risk")) is not None:
        rr.append(f"**R:R** {num(setup['reward_risk']):.1f}")
    if num(setup.get("signal_score")) is not None:
        rr.append(f"**Signal score** {num(setup['signal_score']):.0f}/100")
    if setup.get("earnings_blackout"):
        rr.append("⛔ no buys until after earnings")
    elif "tradeable" in setup:
        rr.append("alerts ✅ on" if setup.get("tradeable") else "alerts 🚫 off")
    if rr:
        bullets.append(" · ".join(rr))
    pos = s.get("position")
    if isinstance(pos, dict) and num(pos.get("shares")):
        bullets.append(f"**Position size:** {num(pos['shares']):.0f} sh ≈ {money(pos.get('cost'), 0)}"
                       f" ({num(pos.get('pct_of_account')) or 0:.1f}% of account) · max loss "
                       f"{money(pos.get('risk_dollars'))} if stopped")
    bo = setup.get("breakout")
    if isinstance(bo, dict) and num(bo.get("trigger")) is not None:
        vol = f" on ≥{num(bo['volume_mult']):.1f}× volume" if num(bo.get("volume_mult")) else ""
        bullets.append(f"**Breakout plan:** buy-stop {money(bo['trigger'])}{vol} · stop "
                       f"{money(bo.get('stop'))} · targets {money(bo.get('target1'))} / "
                       f"{money(bo.get('target2'))}")
    if s.get("highlights"):
        bullets.append("**Why picked:** " + " · ".join(md(h) for h in s["highlights"]))
    if setup.get("reasons"):
        bullets.append("**Setup:** " + " · ".join(md(r) for r in setup["reasons"]))
    warnings = [str(w) for w in setup.get("warnings") or []]
    low = " ".join(warnings).lower()
    warnings += [_humanize(f) for f in s.get("flags") or []
                 if str(f).split("_")[0].lower() not in low]
    if s.get("earnings_date") and "earnings" not in " ".join(warnings).lower():
        warnings.append(f"Earnings {fmt_day(s['earnings_date'])}")
    if warnings:
        bullets.append("⚠️ **Watch out:** " + " · ".join(md(w) for w in warnings))
    for line in (_backtest_line(s.get("backtest")), _fundamentals_line(s.get("fundamentals"))):
        if line:
            bullets.append(line)
    m = s.get("metrics") or {}
    perf = [f"{lbl} {pct(m.get(k), 0)}" for k, lbl in
            (("ret_1y_pct", "1Y"), ("ret_6m_pct", "6M"), ("ret_1m_pct", "1M"))
            if num(m.get(k)) is not None]
    if num(m.get("max_dd_pct")) is not None:
        perf.append(f"max drawdown {pct(m['max_dd_pct'], 0)}")
    if perf:
        bullets.append("**Performance:** " + " · ".join(perf))
    score = [f"**Score** {num(s.get('score')) or 0:.0f}/100"]
    if num(s.get("technical_score")) is not None:
        score.append(f"technical {num(s['technical_score']):.0f}")
    if num(s.get("fundamental_score")) is not None:
        score.append(f"fundamentals {num(s['fundamental_score']):.0f}")
    meta = [md(x) for x in (s.get("sector"), s.get("exchange")) if x]
    if num(s.get("market_cap")):
        meta.append(f"cap {compact(s['market_cap'], '$')}")
    bullets.append(" · ".join(score + meta))
    lines += [f"- {b}" for b in bullets]
    return lines + [""]


def _scorecard(ledger: dict[str, Any] | None) -> list[str]:
    lines = ["## 🧾 Paper-trading scorecard", ""]
    if not isinstance(ledger, dict) or not ledger:
        return lines + ["No paper trades yet — the bot paper-trades its limit orders and breakout alerts automatically.", ""]
    closed = int(num(ledger.get("closed_count")) or 0)
    if closed:
        bits = [f"**{closed} closed trades**"]
        if num(ledger.get("wins")) is not None:
            bits.append(f"{num(ledger['wins']):.0f} wins / {num(ledger.get('losses')) or 0:.0f} losses")
        if num(ledger.get("win_rate")) is not None:
            bits.append(f"win rate {_ratio_pct(ledger['win_rate'])}")
        lines.append(" · ".join(bits))
        lines.append("")
        stats = []
        if num(ledger.get("avg_r")) is not None:
            stats.append(f"avg {signed(ledger['avg_r'])}R per trade")
        if num(ledger.get("total_r")) is not None:
            stats.append(f"total **{signed(ledger['total_r'])}R**")
        if num(ledger.get("profit_factor")) is not None:
            stats.append(f"profit factor {num(ledger['profit_factor']):.2f}")
        if stats:
            lines += [" · ".join(stats), ""]
    else:
        lines += ["No closed paper trades yet.", ""]
    opened = [p for p in ledger.get("open") or [] if isinstance(p, dict)]
    lines.append(f"**Open positions ({len(opened)})**" if opened else "**Open positions:** none")
    lines.append("")
    for p in opened:
        lines.append(f"- **{md(p.get('ticker'))}** in at {money(p.get('entry_price'))}"
                     f" ({fmt_day(p.get('entry_date'))}) · now {money(p.get('last'))}"
                     f" ({signed(p.get('unrealized_r'))}R) · stop {money(p.get('stop'))}"
                     f" · target {money(p.get('target'))}")
    recent = [r for r in ledger.get("recent") or [] if isinstance(r, dict)]
    if recent:
        lines += ["", "**Recently closed**", ""]
        for r in recent[-5:][::-1]:
            res = num(r.get("r"))
            icon = "✅" if res is not None and res > 0 else "❌" if res is not None and res < 0 else "➖"
            lines.append(f"- {icon} **{md(r.get('ticker'))}** {signed(res)}R · "
                         f"{money(r.get('entry_price'))} → {money(r.get('exit_price'))} · "
                         f"{md(r.get('reason') or '')} · {fmt_day(r.get('exit_date'))}")
    lines.append("")
    lines.append("*R = the risk you took (entry − stop). +2R means you made twice what you risked.*")
    return lines + [""]


def _alerts(alerts: list[dict[str, Any]] | None) -> list[str]:
    lines = ["## 🔔 Recent alerts", ""]
    items = [a for a in alerts or [] if isinstance(a, dict)]
    if not items:
        return lines + ["No alerts yet.", ""]
    items = sorted(items, key=lambda a: parse_ts(a.get("ts")).timestamp() if parse_ts(a.get("ts")) else 0)
    for a in items[-10:][::-1]:
        title = a.get("title") or f"{a.get('ticker', '')} {str(a.get('type', '')).replace('_', ' ')}"
        price = f" · {money(a.get('price'))}" if num(a.get("price")) is not None else ""
        lines.append(f"- {fmt_et(a.get('ts'))} — {md(title)}{price}")
    return lines + [""]


def _alternates(alts: list[dict[str, Any]] | None) -> list[str]:
    items = [a for a in alts or [] if isinstance(a, dict)]
    if not items:
        return []
    parts = [f"**{md(a.get('ticker'))}** {money(a.get('last_close'))}"
             + (f" ({num(a['score']):.0f})" if num(a.get("score")) is not None else "")
             for a in items[:10]]
    return ["## 🔁 Alternates", "", "Next in line if a pick drops out (score in brackets):", "",
            " · ".join(parts), ""]


_VALIDATION_FMT = {
    "top10_avg_monthly_pct": lambda v: f"top-10 picks averaged {pct(v)}/month",
    "universe_avg_monthly_pct": lambda v: f"vs {pct(v)} for all eligible stocks",
    "excess_avg_monthly_pct": lambda v: f"excess {pct(v)}/month",
    "hit_rate": lambda v: f"beat the universe in {_ratio_pct(v)} of months",
    "mean_ic": lambda v: f"rank IC {v:.2f}",
    "ic_tstat": lambda v: f"t-stat {v:.1f}",
}


def _methodology(wl: dict[str, Any]) -> list[str]:
    scan = wl.get("scan") or {}
    lines = ["## 🔬 How the picks are made", ""]
    if scan.get("method"):
        lines += [md(scan["method"]), ""]
    funnel = []
    for key, label in (("universe_total", "US stocks"), ("eligible", "passed the filters"),
                       ("shortlisted", "shortlisted")):
        if num(scan.get(key)) is not None:
            funnel.append(f"{num(scan[key]):,.0f} {label}")
    if funnel:
        lines += ["Funnel: " + " → ".join(funnel + [f"top {len(wl.get('stocks') or [])}"]) + ".", ""]
    flt = scan.get("filters") or {}
    rules = []
    if num(flt.get("min_price")) is not None and num(flt.get("max_price")) is not None:
        rules.append(f"price {money(flt['min_price'])}–{money(flt['max_price'])}")
    if num(flt.get("min_market_cap")):
        rules.append(f"market cap ≥ {compact(flt['min_market_cap'], '$')}")
    if num(flt.get("min_dollar_volume")):
        rules.append(f"≥ {compact(flt['min_dollar_volume'], '$')}/day traded")
    if rules:
        lines += ["Filters: " + " · ".join(rules) + ".", ""]
    excluded = [e for e in scan.get("excluded_examples") or [] if isinstance(e, dict)]
    if excluded:
        lines += ["Examples excluded: " + "; ".join(
            f"{md(e.get('ticker'))} ({md(e.get('reason'))})" for e in excluded[:5]) + ".", ""]
    val = wl.get("validation")
    if isinstance(val, dict) and val:
        months = num(val.get("months"))
        head = f"**Walk-forward check ({months:.0f} months):** " if months else "**Walk-forward check:** "
        parts = [fmt(num(val[k])) for k, fmt in _VALIDATION_FMT.items() if num(val.get(k)) is not None]
        skip = set(_VALIDATION_FMT) | {"months", "note"}
        for k, v in val.items():
            if k in skip or isinstance(v, (dict, list)) or v is None:
                continue
            fv = num(v)
            parts.append(f"{_humanize(k).lower()} {fv:g}" if fv is not None else f"{_humanize(k).lower()}: {md(v)}")
        lines.append(head + (" · ".join(parts) if parts else "see data/watchlist.json"))
        if val.get("note"):
            lines += ["", f"*{md(val['note'])}*"]
        lines.append("")
    return lines


def render_dashboard_md(watchlist: dict, ledger_summary: dict | None = None,
                        alerts: list[dict] | None = None, repo_url: str | None = None) -> str:
    """Return the contents of DASHBOARD.md (repo root; chart paths are relative to the root)."""
    wl = watchlist or {}
    stocks = sorted([s for s in wl.get("stocks") or [] if isinstance(s, dict)],
                    key=lambda s: num(s.get("rank")) or 999)
    out = _header(wl, repo_url)
    if stocks:
        out += _closest(stocks)
        out += _orders(wl, ledger_summary)
        out += [f"## 📋 Top {len(stocks)} watchlist", "",
                "Status as of the last close. Legend: 🟢 in zone · 🟡 below zone · ⏳ waiting for a "
                "dip · 🔥 extended · 🔴 invalidated · ⚪ no setup", ""]
        for s in stocks:
            out += _stock_section(s)
            out += ["---", ""]
    else:
        out += ["## 📋 Watchlist", "", "No stocks passed the filters on the last scan.", ""]
    out += _scorecard(ledger_summary)
    out += _alerts(alerts)
    out += _alternates(wl.get("alternates"))
    out += _methodology(wl)
    out += [f"> ⚠️ {DISCLAIMER}", ""]
    text = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", text)


__all__ = ["render_dashboard_md"]
