"""Paper-trading journal persisted at data/ledger.json.

Pullback positions open when the suggested limit order would have filled (live: the session's
low reached the limit; after the close: the daily bar, for fills the watcher missed). Breakouts
open at the live price when the volume-confirmed breakout alert fires. Positions are reconciled
with daily bars after the close (`update_eod`) using the same fill/exit rules as the backtester
(tradebot.trade_rules), so the paper record is directly comparable with backtest statistics.
R multiples use the initial risk; slippage is applied against us on entries and exits.
"""
from __future__ import annotations

import datetime as dt
import logging
import math
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from tradebot import trade_rules as tr
from tradebot.schema import read_json, write_json

log = logging.getLogger(__name__)

LEDGER_VERSION = 1
DEFAULT_MAX_HOLD = 15
DEFAULT_BREAKEVEN_R = 1.0
RECENT_N = 10
OPEN_KEYS = ("ticker", "setup", "entry_date", "entry_price", "stop", "target", "last", "unrealized_r",
             "bars_held")
RECENT_KEYS = ("ticker", "setup", "entry_date", "exit_date", "entry_price", "exit_price", "r", "reason")
SPLIT_FIELDS = ("entry_price", "stop", "initial_stop", "target", "target2", "last", "signal_price",
                "entry_low", "entry_high")


def _num(x: Any) -> float | None:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _day(d: Any = None) -> str:
    """ISO date string from a date / datetime / Timestamp / string (aware datetimes -> ET date)."""
    from tradebot.marketcal import ET, now_et
    if d is None:
        return now_et().date().isoformat()
    if isinstance(d, dt.datetime):
        return (d.astimezone(ET) if d.tzinfo else d).date().isoformat()
    if isinstance(d, dt.date):
        return d.isoformat()
    return str(d)[:10]


def _col(df: Any, name: str) -> Any:
    for key in (name, name.capitalize(), name.upper()):
        if key in getattr(df, "columns", ()):
            return df[key]
    raise KeyError(name)


def _bar_day(ts: Any) -> str:
    """Session date of a daily bar label (no timezone conversion: bars are labelled by session)."""
    if isinstance(ts, dt.datetime):
        return ts.date().isoformat()
    return _day(ts)


def _bars(df: Any) -> list[tuple[str, tr.Bar]]:
    """(ISO date, Bar) pairs from a daily OHLC DataFrame, oldest first; incomplete rows dropped."""
    out = []
    cols = [_col(df, c) for c in ("open", "high", "low", "close")]
    for ts, *ohlc in zip(df.index, *cols):
        vals = [_num(v) for v in ohlc]
        if any(v is None for v in vals):
            continue
        o, h, lo, c = vals
        out.append((_bar_day(ts), tr.Bar(open=o, high=max(h, o, c), low=min(lo, o, c), close=c)))
    out.sort(key=lambda x: x[0])
    return out


def _trading_days_between(start: str, end: str) -> int:
    """Number of NYSE sessions in (start, end]."""
    from tradebot.marketcal import trading_days
    a, b = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    return len(trading_days(a + dt.timedelta(days=1), b)) if b > a else 0


class Ledger:
    """Open paper positions + closed trades. One open position per ticker."""

    def __init__(self, data: Mapping[str, Any] | None = None, path: str | os.PathLike | None = None) -> None:
        data = dict(data or {})
        raw_open = data.get("open") or []
        if isinstance(raw_open, Mapping):  # tolerate {ticker: position}
            raw_open = [dict(v, ticker=v.get("ticker", k)) for k, v in raw_open.items()]
        self.open: list[dict[str, Any]] = [dict(p) for p in raw_open if isinstance(p, Mapping)]
        self.pending: list[dict[str, Any]] = [dict(p) for p in data.get("pending") or []]
        self.closed: list[dict[str, Any]] = [dict(t) for t in data.get("closed") or []]
        self.path = Path(path) if path else None

    # -- persistence -------------------------------------------------------------------------
    @classmethod
    def load(cls, path: str | os.PathLike) -> Ledger:
        data = read_json(path, None)
        if data is not None and not isinstance(data, Mapping):
            log.warning("ledger: %s is not a JSON object; starting a new ledger", path)
            data = None
        return cls(data, path)

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": LEDGER_VERSION,
                "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "open": self.open, "pending": self.pending, "closed": self.closed,
                "summary": self.summary()}

    def save(self, path: str | os.PathLike | None = None) -> None:
        target = Path(path) if path else self.path
        if target is None:
            raise ValueError("Ledger.save: no path")
        target.parent.mkdir(parents=True, exist_ok=True)
        write_json(target, self.to_dict())
        self.path = target

    # -- positions ---------------------------------------------------------------------------
    def has_open(self, ticker: str) -> bool:
        return self.get_open(ticker) is not None

    def get_open(self, ticker: str) -> dict[str, Any] | None:
        for p in self.open:
            if p.get("ticker") == ticker:
                return p
        return None

    def open_tickers(self) -> list[str]:
        return [str(p["ticker"]) for p in self.open if p.get("ticker")]

    def traded_on(self, ticker: str, date: Any) -> bool:
        """True if `ticker` was bought or sold on session `date`. Like the backtest, a ticker gets
        at most one entry per session and no re-entry on the day of an exit."""
        d = _day(date)
        return (any(p.get("ticker") == ticker and p.get("entry_date") == d for p in self.open)
                or any(t.get("ticker") == ticker and d in (t.get("entry_date"), t.get("exit_date"))
                       for t in self.closed))

    def apply_splits(self, events_by_ticker: Mapping[str, Any] | None) -> list[str]:
        """Rescale open positions for splits that took effect after their entry.

        Daily history is split-adjusted, so without this a 1:10 reverse split would look like a
        10x jump through the target. yfinance ratios: 2.0 = 2-for-1, 0.1 = 1-for-10 reverse.
        Idempotent (applied split dates are stored on the position). Returns log notes.
        """
        notes: list[str] = []
        for rec in self.open:
            ev = (events_by_ticker or {}).get(rec.get("ticker"))
            splits = ev.get("splits") if isinstance(ev, Mapping) else None
            if not splits:
                continue
            done = set(rec.get("splits_applied") or [])
            for d, ratio in sorted((_bar_day(k), _num(v)) for k, v in splits.items()):
                if ratio is None or ratio <= 0 or ratio == 1 or d <= rec["entry_date"] or d in done:
                    continue
                for k in SPLIT_FIELDS:
                    v = _num(rec.get(k))
                    if v is not None:
                        rec[k] = v / ratio
                done.add(d)
                notes.append(f"{rec['ticker']}: split {ratio:g} on {d}, position levels rescaled")
            if done:
                rec["splits_applied"] = sorted(done)
        return notes

    def pending_from(self, watchlist: Mapping[str, Any] | None, session: str | None = None
                     ) -> list[dict[str, Any]]:
        """Pullback limit orders working in `session` (default: the watchlist's next session) for
        tickers not held or traded that day. Breakouts are entered on the live alert instead."""
        wl = watchlist or {}
        regime = (wl.get("market") or {}).get("regime")
        session = str(session or wl.get("next_session") or "")[:10] or None
        out: list[dict[str, Any]] = []
        for s in wl.get("stocks") or []:
            t = s.get("ticker") if isinstance(s, Mapping) else None
            if not t or self.has_open(t) or (session and self.traded_on(t, session)):
                continue
            for o in tr.planned_orders(s.get("setup"), regime, breakout=False):
                out.append({"ticker": t, "setup": o.setup, "kind": o.kind, "entry": round(o.price, 4),
                            "stop": round(o.stop, 4), "target": round(o.target, 4), "session": session})
        return out

    def drop_pending(self, ticker: str) -> None:
        self.pending = [o for o in self.pending if o.get("ticker") != ticker]

    def fill_order(self, ticker: str, order: tr.Order, bar: tr.Bar, date: Any,
                   slippage_bps: float = 0) -> float | None:
        """Open a position if `order` fills during `bar` (same rules as the backtest). Returns the
        fill price before slippage, or None. The whole entry-day bar counts for the stop."""
        bps = _num(slippage_bps) or 0.0
        if self.has_open(ticker) or tr.fill_price(order, bar, bps / 1e4) is None:
            return None
        raw = tr.fill_price(order, bar, 0.0)
        if raw is None or not self.open_position(
                ticker, order.setup, raw, order.stop, order.target, order.target2, date, order.signal_score,
                bps, max_hold=order.max_hold, breakeven_at_r=order.breakeven_at_r):
            return None
        self.drop_pending(ticker)
        return raw

    def open_position(self, ticker: str, setup_type: str, price: float, stop: float, target: float,
                      target2: float | None = None, date: Any = None, signal_score: float | None = None,
                      slippage_bps: float = 0, *, max_hold: int | None = None,
                      breakeven_at_r: float | None = DEFAULT_BREAKEVEN_R, entry_low: float | None = None,
                      entry_high: float | None = None) -> bool:
        """Open a paper position at `price` (+ slippage). No-op (False) if one is already open
        for `ticker` or the levels are unusable (stop ≥ entry or target ≤ entry)."""
        if self.has_open(ticker):
            return False
        px, stop_f, target_f = _num(price), _num(stop), _num(target)
        if px is None or stop_f is None or target_f is None or px <= 0:
            log.info("ledger: %s not opened (missing price/stop/target)", ticker)
            return False
        bps = _num(slippage_bps) or 0.0
        entry = px * (1 + bps / 1e4)
        if stop_f >= entry or target_f <= entry:
            log.info("ledger: %s not opened (entry %.4f vs stop %.4f / target %.4f)", ticker, entry,
                     stop_f, target_f)
            return False
        pos = tr.Position(ticker=ticker, setup=setup_type, entry_date=_day(date), entry_price=entry,
                          stop=stop_f, initial_stop=stop_f, target=target_f,
                          max_hold=int(max_hold or DEFAULT_MAX_HOLD), breakeven_at_r=breakeven_at_r,
                          signal_score=_num(signal_score))
        rec = pos.to_dict()
        rec.update(target2=_num(target2), signal_price=px, slippage_bps=bps, last=px, last_date=None,
                   entry_low=_num(entry_low), entry_high=_num(entry_high),
                   opened_at=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.open.append(rec)
        return True

    def close_position(self, ticker: str, price: float, date: Any, reason: str,
                       slippage_bps: float | None = None) -> dict[str, Any] | None:
        """Close at `price` (− slippage; default: the bps used at entry). Returns the closed trade."""
        rec = self.get_open(ticker)
        px = _num(price)
        if rec is None or px is None:
            return None
        bps = _num(slippage_bps if slippage_bps is not None else rec.get("slippage_bps")) or 0.0
        exit_date = _day(date)
        held = max(int(rec.get("bars_held") or 0), _trading_days_between(rec["entry_date"], exit_date))
        rec["bars_held"] = held
        return self._close(rec, px * (1 - bps / 1e4), exit_date, reason)

    def _close(self, rec: dict[str, Any], exit_price: float, exit_date: str, reason: str) -> dict[str, Any]:
        pos = tr.Position.from_dict(rec)
        trade = {"ticker": rec["ticker"], "setup": rec.get("setup"), "entry_date": rec["entry_date"],
                 "exit_date": exit_date, "entry_price": rec["entry_price"], "exit_price": exit_price,
                 "r": round(tr.r_multiple(pos, exit_price), 4), "reason": reason,
                 "initial_stop": rec.get("initial_stop"), "target": rec.get("target"),
                 "bars_held": rec.get("bars_held", 0), "mfe_r": rec.get("mfe_r"), "mae_r": rec.get("mae_r"),
                 "signal_score": rec.get("signal_score")}
        self.open = [p for p in self.open if p is not rec]
        self.closed.append(trade)
        return trade

    # -- end-of-day reconciliation -------------------------------------------------------------
    def update_eod(self, bars_by_ticker: Mapping[str, Any], asof: Any, max_hold: int | None = None,
                   breakeven_at_r: float | None = DEFAULT_BREAKEVEN_R, slippage_bps: float = 0.0
                   ) -> list[dict[str, Any]]:
        """Apply daily bars dated (last processed, asof] to every open position: stops, targets and
        time exits missed intraday. Idempotent. Returns the trades closed by this call."""
        asof_s = _day(asof)
        slip = (_num(slippage_bps) or 0.0) / 1e4
        closed: list[dict[str, Any]] = []
        for rec in list(self.open):
            df = bars_by_ticker.get(rec.get("ticker"))
            if df is None or len(df) == 0:
                continue
            pos = tr.Position.from_dict(rec)
            if max_hold:
                pos.max_hold = int(max_hold)
            pos.breakeven_at_r = breakeven_at_r
            last = rec.get("last_date")
            for d, bar in _bars(df):
                if d < rec["entry_date"] or d > asof_s or (last and d <= last):
                    continue
                is_entry = d == rec["entry_date"]
                ex = tr.update_position(pos, self._post_entry(rec, bar) if is_entry else bar, d, slip,
                                        is_entry_bar=is_entry)
                rec.update(stop=pos.stop, bars_held=pos.bars_held, mfe_r=round(pos.mfe_r, 4),
                           mae_r=round(pos.mae_r, 4), max_hold=pos.max_hold,
                           breakeven_at_r=pos.breakeven_at_r, last=bar.close, last_date=d)
                if ex is not None:
                    closed.append(self._close(rec, ex.price, ex.date, ex.reason))
                    break
        return closed

    @staticmethod
    def _post_entry(rec: Mapping[str, Any], bar: tr.Bar) -> tr.Bar:
        """Entry-day bar limited to what happened after an intraday entry.

        The day's low/high made *before* the alert (recorded as entry_low/entry_high) must not
        stop us out; if no new extreme was set later, approximate it by the entry price / close.
        """
        lo0, hi0, px = _num(rec.get("entry_low")), _num(rec.get("entry_high")), _num(rec.get("signal_price"))
        if px is None:
            return bar
        low = bar.low if lo0 is None or bar.low < lo0 else min(px, bar.close)
        high = bar.high if hi0 is None or bar.high > hi0 else max(px, bar.close)
        return tr.Bar(open=bar.open, high=high, low=low, close=bar.close)

    # -- statistics ----------------------------------------------------------------------------
    def summary(self, last_prices: Mapping[str, float] | None = None) -> dict[str, Any]:
        """Scorecard in the format of tests/fixtures/ledger_summary_sample.json."""
        last_prices = last_prices or {}
        open_rows = []
        for p in self.open:
            last = _num(last_prices.get(p["ticker"])) or _num(p.get("last"))
            risk = (_num(p.get("entry_price")) or 0) - (_num(p.get("initial_stop", p.get("stop"))) or 0)
            unreal = round((last - p["entry_price"]) / risk, 2) if last is not None and risk > 0 else None
            open_rows.append({"ticker": p["ticker"], "setup": p.get("setup"), "entry_date": p["entry_date"],
                              "entry_price": p["entry_price"], "stop": p.get("stop"),
                              "target": p.get("target"), "last": last, "unrealized_r": unreal,
                              "bars_held": int(p.get("bars_held") or 0)})
        trades = sorted(self.closed, key=lambda t: str(t.get("exit_date") or ""))
        rs = [float(t.get("r") or 0.0) for t in trades]
        n = len(rs)
        wins = [r for r in rs if r > 0]
        losses = [r for r in rs if r <= 0]
        gross_loss = -sum(losses)
        equity, cum = [], 0.0
        for r in rs:
            cum += r
            equity.append(round(cum, 2))
        return {
            "open": open_rows,
            "pending": list(self.pending),
            "closed_count": n,
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / n, 3) if n else 0.0,
            "avg_r": round(sum(rs) / n, 2) if n else 0.0,
            "total_r": round(sum(rs), 2),
            "profit_factor": round(sum(wins) / gross_loss, 2) if n and gross_loss > 0 else None,
            "expectancy_r": round(sum(rs) / n, 2) if n else 0.0,
            "recent": [{k: (round(t[k], 2) if k == "r" and _num(t.get(k)) is not None else t.get(k))
                        for k in RECENT_KEYS} for t in reversed(trades[-RECENT_N:])],
            "equity_r": equity,
        }
