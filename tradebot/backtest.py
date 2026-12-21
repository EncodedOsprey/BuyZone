"""Event-driven daily backtest of the buy-zone (and breakout) signals + a random-entry baseline.

Each day after the close the LevelEngine produces a setup; if it is tradeable a limit order at
the suggested entry (and optionally a buy-stop at the breakout trigger) works during the next
session. Fills/exits use `trade_rules` (the same code that runs the live paper ledger).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from tradebot.config import Config, SignalCfg
from tradebot.levels import LevelEngine
from tradebot.schema import EXTENDED, IN_ZONE, RISK_NEUTRAL, RISK_OFF, WAITING, Setup
from tradebot.trade_rules import (Bar, Order, Position, open_position, planned_orders, r_multiple,
                                  update_position)
from tradebot.schema import position_size


def _bar(df_arr: tuple[np.ndarray, ...], i: int) -> Bar:
    o, h, l, c = df_arr
    return Bar(float(o[i]), float(h[i]), float(l[i]), float(c[i]))


def _trade(pos: Position, ex_date: str, ex_price: float, reason: str) -> dict[str, Any]:
    return {
        "ticker": pos.ticker, "setup": pos.setup, "entry_date": pos.entry_date,
        "entry": pos.entry_price, "stop": pos.initial_stop, "target": pos.target,
        "exit_date": ex_date, "exit": ex_price, "reason": reason,
        "r": r_multiple(pos, ex_price), "ret_pct": (ex_price / pos.entry_price - 1) * 100,
        "bars": pos.bars_held, "mfe_r": pos.mfe_r, "mae_r": pos.mae_r,
        "signal_score": pos.signal_score,
    }


def entry_orders(s: Setup, market_regime: str, sig: SignalCfg, breakouts: bool = True) -> list[Order]:
    """Orders the bot would have working the next session for setup `s` (pullback first).

    Same rules as the live watcher and paper ledger (`trade_rules.planned_orders`). Breakouts are
    taken without the live volume confirmation (intraday volume isn't knowable from daily bars).
    """
    return planned_orders(s, market_regime, breakout=breakouts and sig.breakout,
                          max_hold=sig.max_hold_days, breakeven_at_r=sig.breakeven_at_r)


def simulate(df: pd.DataFrame, cfg: Config, start: int, end: int | None = None, ticker: str = "",
             engine: LevelEngine | None = None, regimes: pd.Series | None = None,
             breakouts: bool = True, last_entry: int | None = None) -> list[dict[str, Any]]:
    """Trade the signals for decisions made at bars start..end-1 (fills happen at t+1).

    `last_entry` (bar index) stops opening new trades after that bar while letting open trades
    run to their exit (used by the walk-forward so each month's trades are attributed fairly).
    """
    engine = engine or LevelEngine(df, cfg.signals)
    sig, bt = cfg.signals, cfg.backtest
    slip = bt.slippage_bps / 1e4
    n = len(df)
    end = n - 1 if end is None else min(end, n - 1)
    arr = (engine.o, engine.h, engine.l, engine.c)
    dates = engine.dates
    trades: list[dict[str, Any]] = []
    pos: Position | None = None
    t = start
    while t < end or (pos is not None and t < n - 1):
        nb = t + 1
        if pos is not None:
            ex = update_position(pos, _bar(arr, nb), dates[nb], slip)
            if ex:
                trades.append(_trade(pos, ex.date, ex.price, ex.reason))
                pos = None
            t += 1
            continue
        if t >= end or (last_entry is not None and t > last_entry):
            break
        mreg = RISK_NEUTRAL
        if regimes is not None:
            mreg = regimes.get(df.index[t], RISK_NEUTRAL)
        orders = entry_orders(engine.setup_at(t, mreg), mreg, sig, breakouts)
        for od in orders:  # one-cancels-other: the pullback limit has priority
            p, ex = open_position(od, _bar(arr, nb), dates[nb], slip, ticker)
            if p is None:
                continue
            if ex:
                trades.append(_trade(p, ex.date, ex.price, ex.reason))
            else:
                pos = p
            break
        t += 1
    if pos is not None:  # still open at the end of the data: mark to market
        last = n - 1
        trades.append(_trade(pos, dates[last], float(engine.c[last]) * (1 - slip), "open"))
    return trades


def summarize(trades: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [t for t in trades if t["reason"] != "open"]
    rs = np.array([t["r"] for t in closed], dtype=float)
    out: dict[str, Any] = {"trades": len(closed), "open": len(trades) - len(closed)}
    if len(rs) == 0:
        return out | {"win_rate": None, "avg_r": None, "total_r": 0.0, "profit_factor": None,
                      "expectancy_r": None, "avg_bars": None, "max_consec_losses": 0}
    wins, losses = rs[rs > 0], rs[rs <= 0]
    streak = best = 0
    for r in rs:
        streak = streak + 1 if r <= 0 else 0
        best = max(best, streak)
    exits: dict[str, int] = {}
    for t in closed:
        exits[t["reason"]] = exits.get(t["reason"], 0) + 1
    return out | {
        "win_rate": float(len(wins) / len(rs)),
        "avg_r": float(rs.mean()),
        "median_r": float(np.median(rs)),
        "total_r": float(rs.sum()),
        "profit_factor": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else None,
        "expectancy_r": float(rs.mean()),
        "avg_ret_pct": float(np.mean([t["ret_pct"] for t in closed])),
        "avg_bars": float(np.mean([t["bars"] for t in closed])),
        "best_r": float(rs.max()), "worst_r": float(rs.min()),
        "max_consec_losses": int(best),
        "exits": exits,
    }


SETUP_WARMUP = 210      # bars LevelEngine needs before its first setup
RANDOM_ATTEMPTS = 25    # schedules tried per window and trial to realize every reference trade


class _Uniforms:
    """Buffered U[0, 1) draws from one generator (deterministic for a given seed)."""

    def __init__(self, rng: np.random.Generator, size: int = 4096):
        self.rng, self.size = rng, size
        self.buf, self.i = rng.random(size), 0

    def __call__(self) -> float:
        if self.i >= self.size:
            self.buf, self.i = self.rng.random(self.size), 0
        self.i += 1
        return float(self.buf[self.i - 1])


def _num(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


class _RandomWindow:
    """Random market-on-open trades for one (stock, window) of the baseline.

    Random trade j copies reference trade j: stop and target at the same fractions of its fill
    (so the same R geometry), the same max hold and breakeven rule. Legacy `refs` = k (an int)
    means k trades with `risk_atr` x ATR stops and the first configured target. Entries are on
    bars start+1..end (decisions at start..end-1, like `simulate`); outcomes are memoised.
    """

    def __init__(self, df: pd.DataFrame, eng: LevelEngine, start: int, end: int, refs: Any,
                 cfg: Config, risk_atr: float):
        sig = cfg.signals
        self.sig, self.eng, self.n = sig, eng, len(df)
        self.slip = cfg.backtest.slippage_bps / 1e4
        self.risk_atr = risk_atr
        self.arr = (eng.o, eng.h, eng.l, eng.c)
        self.geo: list[tuple[float, float, int, float | None] | None] = []
        est: list[int] = []
        self.risk_atrs: list[float] = []
        if isinstance(refs, (int, np.integer)):
            self.geo = [None] * max(int(refs), 0)
            est = [1 + sig.max_hold_days // 2] * len(self.geo)
        else:
            for x in refs or []:
                entry, stop, target = (_num(x.get(k)) for k in ("entry", "stop", "target"))
                if entry is None or stop is None or target is None or not 0 < stop < entry:
                    continue
                self.geo.append(((entry - stop) / entry, max((target - entry) / entry, 1e-6),
                                 int(x.get("max_hold") or sig.max_hold_days),
                                 x.get("breakeven_at_r", sig.breakeven_at_r)))
                est.append(int(x.get("bars") or 0) + 1)
            self.risk_atrs = _risk_atr_values(list(refs or []), eng, df)
        self.k = len(self.geo)
        self.lo = start + 1
        hi = min(end, self.n - 1)
        # where possible, enter early enough for the time stop to close the trade inside the data
        longest = max((g[2] if g else sig.max_hold_days) for g in self.geo) if self.geo else 0
        self.hi = min(hi, self.n - 1 - longest) if self.n - 1 - longest >= self.lo else hi
        # bars the remaining trades need: est. duration of each but the last, + its entry bar
        self.need = [sum(est[j:self.k - 1]) + 1 for j in range(self.k)]
        self.memo: dict[tuple[int, int], tuple[int, float, float, float, float] | None] = {}

    def _bracket(self, j: int, e: int) -> tuple[float, float, int, float | None] | None:
        o = float(self.eng.o[e])
        if not (math.isfinite(o) and o > 0):
            return None
        g = self.geo[j]
        if g is None:
            a = float(self.eng.atr[e - 1])
            if not (math.isfinite(a) and a > 0) or o - self.risk_atr * a <= 0:
                return None
            risk = self.risk_atr * a
            return (o - risk, o + self.sig.target_r[0] * risk, self.sig.max_hold_days,
                    self.sig.breakeven_at_r)
        fill = o * (1 + self.slip)
        return fill * (1 - g[0]), fill * (1 + g[1]), g[2], g[3]

    def outcome(self, j: int, e: int) -> tuple[int, float, float, float, float] | None:
        """(exit bar, R, entry, stop, target) of random trade j entered at the open of bar e;
        None if it can't be placed or is still open at the end of the data."""
        key = (0 if self.geo[j] is None else j, e)
        if key in self.memo:
            return self.memo[key]
        res = None
        br = self._bracket(j, e)
        if br is not None:
            od = Order("open", None, br[0], br[1], "random", br[2], br[3])
            p, ex = open_position(od, _bar(self.arr, e), "", self.slip)
            if p is not None:
                x = e
                while ex is None and x < self.n - 1:
                    x += 1
                    ex = update_position(p, _bar(self.arr, x), "", self.slip)
                if ex is not None:
                    res = (x, r_multiple(p, ex.price), p.entry_price, p.initial_stop, p.target)
        self.memo[key] = res
        return res

    def schedule(self, u: _Uniforms, after: int = -1
                 ) -> list[tuple[int, int, tuple[int, float, float, float, float]]]:
        """One random schedule [(j, entry bar, outcome)]: one position at a time (the next entry
        comes after the previous exit, and after bar `after`, the exit of this stock's previous
        random trade), entry bars spread uniformly over the room left. Retries until all k
        trades are realized when feasible; otherwise the longest schedule found."""
        best: list = []
        first = max(self.lo, after + 1)
        if self.k == 0 or self.hi < first:
            return best
        for _ in range(RANDOM_ATTEMPTS):
            got, cur = [], first
            for j in range(self.k):
                slack = max(self.hi - cur + 1 - self.need[j], 0)
                inv_m = 1.0 / (self.k - j)
                res = None
                for _try in range(4):
                    # first of the k-j+1 gaps of a uniform split of the slack: slack*Beta(1, k-j)
                    e = cur + min(int((slack + 1) * (1.0 - u() ** inv_m)), slack)
                    if e > self.hi:
                        break
                    res = self.outcome(j, e)
                    if res is not None:
                        break
                if res is None:
                    break
                got.append((j, e, res))
                cur = res[0] + 1
            if len(got) > len(best):
                best = got
            if len(best) == self.k:
                break
        return best


def random_schedule_trades(df: pd.DataFrame, cfg: Config, start: int, end: int, refs: Any,
                           seed: int | None = None, engine: LevelEngine | None = None,
                           risk_atr: float = 1.5) -> list[dict[str, Any]]:
    """One random schedule of `random_baseline` with the trade details (for inspection/tests)."""
    eng = engine or LevelEngine(df, cfg.signals)
    w = _RandomWindow(df, eng, start, end, refs, cfg, risk_atr)
    u = _Uniforms(np.random.default_rng(cfg.backtest.seed if seed is None else seed))
    return [{"ref": j, "entry_bar": e, "exit_bar": res[0], "entry_date": eng.dates[e],
             "exit_date": eng.dates[res[0]], "entry": res[2], "stop": res[3], "target": res[4],
             "r": res[1]} for j, e, res in w.schedule(u)]


def random_baseline(items: list[tuple[pd.DataFrame, LevelEngine, int, int, Any]], cfg: Config,
                    strategy_avg_r: float | None, risk_atr: float = 1.5,
                    trials: int | None = None) -> dict[str, Any]:
    """Null distribution of the *average* R of random-timing trades.

    items = (df, engine, start, end, refs): refs are the strategy's closed trades in that window
    (decisions at bars start..end-1). Each trial draws one random market-on-open entry per
    reference trade, one position at a time, copying that trade's stop/target distances, max
    hold and breakeven rule (see `_RandomWindow`). Windows of the same stock (same `df`) are
    chained in the given order, so a random trade still open from one window also blocks the
    next. Same stocks, windows, trade count, geometry and exits: only the entry timing differs,
    so `edge_r` isolates timing skill. When a window can't fit all its trades, the trial
    averages that window's realized trades with the window's full weight; `k_realized_*` /
    `complete_trials_pct` report how often that happened.
    """
    trials = trials or cfg.backtest.random_trials
    wins = [(id(df), w) for df, w in ((df, _RandomWindow(df, eng, start, end, refs, cfg, risk_atr))
                                      for df, eng, start, end, refs in items) if w.k > 0]
    if not wins:
        return {"trials": 0}
    u = _Uniforms(np.random.default_rng(cfg.backtest.seed))
    k_total = sum(w.k for _, w in wins)
    avgs, realized = [], []
    for _ in range(trials):
        num = den = 0.0
        got = 0
        last_exit: dict[int, int] = {}
        for key, w in wins:
            sched = w.schedule(u, last_exit.get(key, -1))
            if sched:
                last_exit[key] = sched[-1][2][0]
                num += w.k * sum(res[1] for _, _, res in sched) / len(sched)
                den += w.k
                got += len(sched)
        realized.append(got)
        if den > 0:
            avgs.append(num / den)
    if not avgs:
        return {"trials": 0}
    a = np.array(avgs)
    ra = [v for _, w in wins for v in w.risk_atrs]
    out: dict[str, Any] = {"trials": len(a), "avg_r_mean": float(a.mean()),
                           "avg_r_p05": float(np.percentile(a, 5)),
                           "avg_r_p95": float(np.percentile(a, 95)),
                           "risk_atr": float(np.median(ra)) if ra else risk_atr,
                           "k": k_total, "k_realized_mean": round(float(np.mean(realized)), 2),
                           "k_realized_min": int(min(realized)),
                           "complete_trials_pct": round(100.0 * float(np.mean(
                               np.array(realized) == k_total)), 1)}
    if strategy_avg_r is not None:
        out["strategy_avg_r"] = strategy_avg_r
        out["edge_r"] = strategy_avg_r - float(a.mean())
        out["p_value"] = float((np.sum(a >= strategy_avg_r) + 1) / (len(a) + 1))
        out["percentile"] = float(np.mean(a < strategy_avg_r) * 100)
    return out


def _risk_atr_values(trades: list[dict[str, Any]], engine: LevelEngine, df: pd.DataFrame
                     ) -> list[float]:
    """Stop distances of `trades` in ATR units (descriptive: reported as `risk_atr`)."""
    pos = {d: i for i, d in enumerate(engine.dates)} if trades else {}
    vals = []
    for t in trades:
        i = pos.get(str(t.get("entry_date")))
        if i is not None and i > 0 and engine.atr[i - 1] > 0:
            vals.append((t["entry"] - t["stop"]) / engine.atr[i - 1])
    return vals


def account_return_pct(trades: list[dict[str, Any]], account: Any) -> float:
    """Closed trades' cash P&L as % of the account, each sized like the bot sizes a position
    (`schema.position_size` at the fill: `risk_per_trade_pct` of the account at risk, cost capped
    at `max_position_pct`, whole shares); one position at a time, not compounded."""
    if not account.size or account.size <= 0:
        return 0.0
    pnl = 0.0
    for t in trades:
        if t.get("reason") == "open":
            continue
        pos = position_size(t["entry"], t["stop"], account.size, account.risk_per_trade_pct,
                            account.max_position_pct)
        if pos:
            pnl += pos["shares"] * (t["exit"] - t["entry"])
    return 100.0 * pnl / account.size


def backtest_ticker(df: pd.DataFrame, cfg: Config, ticker: str = "", bench_close: pd.Series | None = None,
                    regimes: pd.Series | None = None, days: int | None = None) -> dict[str, Any]:
    """1-year signal backtest for one stock + its random-entry baseline (in-sample for picks).

    Histories too short for the signals' warm-up (plus a bar to trade on) return the same keys
    with no trades and a `note`."""
    days = days or cfg.scan.lookback_days
    n = len(df)
    start = max(SETUP_WARMUP, n - days - 1)
    if start >= n - 1:
        return {"summary": summarize([]), "random": {"trials": 0}, "buy_hold_pct": None,
                "strategy_return_pct": 0.0, "account_return_pct": 0.0, "open_trade": None,
                "trades": [], "window": None,
                "note": f"Not enough history to backtest: {n} daily bars, the signals need "
                        f"{SETUP_WARMUP + 2}."}
    eng = LevelEngine(df, cfg.signals, bench_close)
    trades = simulate(df, cfg, start, ticker=ticker, engine=eng, regimes=regimes)
    summ = summarize(trades)
    closed = [t for t in trades if t["reason"] != "open"]
    base = random_baseline([(df, eng, start, n - 1, closed)], cfg, summ.get("avg_r"))
    bh = float(df["close"].iloc[-1] / df["close"].iloc[start] - 1) * 100
    growth = float(np.prod([1 + t["ret_pct"] / 100 for t in closed])) if closed else 1.0
    open_trade = trades[-1] if trades and trades[-1]["reason"] == "open" else None
    return {"summary": summ, "random": base, "buy_hold_pct": bh,
            # whole stake in every closed signal trade, compounded, net of slippage
            "strategy_return_pct": (growth - 1) * 100,
            # sized like the live bot (risk % per trade, position-size cap), not compounded
            "account_return_pct": account_return_pct(closed, cfg.account),
            "open_trade": open_trade, "trades": trades[-12:],
            "window": {"start": df.index[start].date().isoformat(),
                       "end": df.index[-1].date().isoformat()}}
