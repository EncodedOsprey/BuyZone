"""Order-fill and exit rules shared by the backtester and the live paper-trading ledger.

Conventions (deliberately conservative):
* Signals are computed after the close of day t; orders work during day t+1.
* Limit buys fill at min(open, limit). If the open gaps below the stop the order is cancelled
  (setup invalidated before we could buy).
* Buy-stops fill at max(open, trigger).
* A fill at or above the target (the open gapped through it) is cancelled: nothing is left to
  gain, so the bot doesn't chase.
* Within a bar the stop is assumed to be hit before the target. On the entry bar only the stop
  can trigger (we don't know whether the high came before or after the fill).
* Gaps through the stop/target exit at the open.
* Slippage is applied against us on both sides.

`planned_orders` turns a setup (a `Setup` object or its JSON dict) into the orders that work
during the next session; the backtest, the live watcher and the paper ledger all use it.
"""
from __future__ import annotations

import dataclasses as dc
from collections.abc import Mapping
from typing import Any

from tradebot.schema import EXTENDED, IN_ZONE, RISK_OFF, WAITING

ORDER_STATUSES = (WAITING, IN_ZONE, EXTENDED)   # setup statuses that keep a pullback limit working
MIN_BREAKOUT_TREND = 0.5                         # trend strength needed to buy a breakout


@dc.dataclass
class Bar:
    open: float
    high: float
    low: float
    close: float


@dc.dataclass
class Order:
    kind: str                 # "limit" | "stop" (buy-stop) | "open" (market-on-open)
    price: float | None       # limit price / stop trigger (None for "open")
    stop: float
    target: float
    setup: str = "pullback"
    max_hold: int = 15
    breakeven_at_r: float | None = 1.0
    target2: float | None = None
    signal_score: float | None = None


@dc.dataclass
class Position:
    ticker: str
    setup: str
    entry_date: str
    entry_price: float
    stop: float
    initial_stop: float
    target: float
    max_hold: int
    breakeven_at_r: float | None
    bars_held: int = 0
    mfe_r: float = 0.0        # max favourable excursion, in R
    mae_r: float = 0.0        # max adverse excursion, in R
    signal_score: float | None = None

    @property
    def risk(self) -> float:
        return max(self.entry_price - self.initial_stop, 1e-9)

    def to_dict(self) -> dict:
        return dc.asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Position":
        names = {f.name for f in dc.fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


@dc.dataclass
class Exit:
    date: str
    price: float
    reason: str               # stop | stop_gap | target | target_gap | time | invalidated


def fill_price(order: Order, bar: Bar, slip: float = 0.0) -> float | None:
    """Price at which `order` fills during `bar`, or None if it doesn't fill."""
    if order.kind == "limit":
        if order.price is None or bar.open <= order.stop or bar.low > order.price:
            return None
        px = min(bar.open, order.price)
    elif order.kind == "stop":
        if order.price is None or bar.high < order.price:
            return None
        px = max(bar.open, order.price)
    elif order.kind == "open":
        px = bar.open
    else:
        raise ValueError(f"unknown order kind {order.kind}")
    if px <= order.stop:
        return None
    px *= 1.0 + slip
    if px >= order.target:
        return None
    return px


def open_position(order: Order, bar: Bar, date: str, slip: float = 0.0, ticker: str = ""
                  ) -> tuple[Position | None, Exit | None]:
    """Try to fill `order` on `bar`. Returns (position, same-bar exit or None)."""
    px = fill_price(order, bar, slip)
    if px is None:
        return None, None
    # Keep the planned risk distance if slippage moved the fill above the plan
    pos = Position(ticker=ticker, setup=order.setup, entry_date=date, entry_price=px,
                   stop=order.stop, initial_stop=order.stop, target=order.target,
                   max_hold=order.max_hold, breakeven_at_r=order.breakeven_at_r,
                   signal_score=order.signal_score)
    ex = update_position(pos, bar, date, slip, is_entry_bar=True)
    return pos, ex


def update_position(pos: Position, bar: Bar, date: str, slip: float = 0.0,
                    is_entry_bar: bool = False) -> Exit | None:
    """Advance an open position by one bar; return an Exit if it closes on this bar."""
    if not is_entry_bar:
        pos.bars_held += 1
        if bar.open <= pos.stop:
            return Exit(date, bar.open * (1 - slip), "stop_gap")
        if bar.open >= pos.target:
            return Exit(date, bar.open * (1 - slip), "target_gap")
    r = pos.risk
    pos.mae_r = min(pos.mae_r, (bar.low - pos.entry_price) / r)
    if bar.low <= pos.stop:
        return Exit(date, min(pos.stop, bar.open if not is_entry_bar else pos.stop) * (1 - slip), "stop")
    pos.mfe_r = max(pos.mfe_r, (bar.high - pos.entry_price) / r)
    if not is_entry_bar and bar.high >= pos.target:
        return Exit(date, pos.target * (1 - slip), "target")
    if pos.bars_held >= pos.max_hold:
        return Exit(date, bar.close * (1 - slip), "time")
    if pos.breakeven_at_r is not None and bar.close >= pos.entry_price + pos.breakeven_at_r * r:
        pos.stop = max(pos.stop, pos.entry_price)
    return None


def r_multiple(pos: Position, exit_price: float) -> float:
    return (exit_price - pos.entry_price) / pos.risk


# ---------------------------------------------------------------- planned orders
def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, Mapping) else getattr(obj, key, None)


def _float(x: Any) -> float | None:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def breakout_allowed(market_regime: str | None, trend_strength: Any, trigger: Any, close: Any) -> bool:
    """Breakout entries need a market that isn't risk-off, a solid trend and a trigger that is
    still above the last close (otherwise the "breakout" already happened)."""
    ts, trig, c = _float(trend_strength), _float(trigger), _float(close)
    return (market_regime != RISK_OFF and ts is not None and ts >= MIN_BREAKOUT_TREND
            and trig is not None and c is not None and trig > c)


def planned_orders(setup: Any, market_regime: str | None, *, pullback: bool = True,
                   breakout: bool = True, max_hold: int = 15, breakeven_at_r: float | None = 1.0
                   ) -> list[Order]:
    """Orders working during the session after `setup` was computed (pullback limit first).

    `setup` is a `schema.Setup` or its dict form from watchlist.json. The pullback limit needs a
    tradeable setup (score, trend, market and reward/risk gates are folded into `tradeable`); the
    breakout buy-stop needs `breakout_allowed`. An earnings blackout blocks both.
    """
    if not setup or _get(setup, "earnings_blackout"):
        return []
    orders: list[Order] = []
    score = _float(_get(setup, "signal_score"))
    entry, stop, t1 = (_float(_get(setup, k)) for k in ("entry", "stop", "target1"))
    if (pullback and bool(_get(setup, "tradeable")) and _get(setup, "status") in ORDER_STATUSES
            and None not in (entry, stop, t1) and stop < entry < t1):
        orders.append(Order("limit", entry, stop, t1, "pullback", max_hold, breakeven_at_r,
                            _float(_get(setup, "target2")), score))
    b = _get(setup, "breakout")
    if breakout and b:
        trig, bstop, bt1 = (_float(_get(b, k)) for k in ("trigger", "stop", "target1"))
        if (breakout_allowed(market_regime, _get(setup, "trend_strength"), trig, _get(setup, "close"))
                and None not in (bstop, bt1) and bstop < trig < bt1):
            orders.append(Order("stop", trig, bstop, bt1, "breakout", max_hold, breakeven_at_r,
                                _float(_get(b, "target2")), score))
    return orders
