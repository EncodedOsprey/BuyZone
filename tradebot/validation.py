"""Walk-forward (out-of-sample) validation of the stock ranking and the buy-zone signals.

At each of the last N month-ends we pretend it is that day and use only data up to it:

1. Universe = *today's* listings priced up to $40 (and down to a few cents, small caps included),
   so stocks that were $1-$10 back then but have since run up or collapsed are still tested.
2. Point-in-time eligibility: the price that actually traded that day (later splits and
   dividends undone) was $1-$10, plus the liquidity / history / reverse-split / pump filters on
   bars up to that day and an estimated market cap above the minimum.
3. Technical factors -> percentile score -> shortlist -> diversified top 10 (same order, caps
   and hysteresis as live).
4. Score the next 21 sessions: picks vs. every eligible stock vs. IWM, rank IC and deciles.
   Every per-stock window (returns, patience test, signal entries) ends on the same calendar
   date as the benchmark's 21-session horizon.
5. Trade the buy-zone / breakout signals on that month's picks during that month only and compare
   with random market-on-open entries in the same windows (one position at a time, each copying a
   real trade's stop/target distances, hold limit and breakeven rule).

Fundamentals are not used here (free data isn't point-in-time), so this validates the
price/volume engine that carries 75% of the live score, plus the entry signals.
"""
from __future__ import annotations

import logging
import math
from typing import Any

import numpy as np
import pandas as pd

from tradebot.backtest import entry_orders, random_baseline, simulate, summarize
from tradebot.config import Config
from tradebot.data.prices import dividend_factor
from tradebot.levels import LevelEngine
from tradebot.schema import RISK_NEUTRAL
from tradebot.trade_rules import Bar, fill_price
from tradebot.scoring import compute_factors, hard_filter, score_technical
from tradebot.selection import returns_matrix, select_top, shortlist

log = logging.getLogger(__name__)

HORIZON = 21  # sessions held after each monthly rebalance

CAVEATS = [
    "Survivorship: free data has no delisted stocks, which flatters the 'all eligible stocks' "
    "average (and could flatter the picks).",
    "Fundamentals aren't available point-in-time, so the test covers the price/volume ranking "
    "(75% of the live score) and the entry signals, not the 25% business-quality overlay.",
    "Monthly re-ranking here vs. weekly live; returns are before costs except the signal trades, "
    "which pay 0.15% slippage per side.",
    "One year is a short sample: a t-stat below ~2 means 'promising, not proven'.",
]


def rebalance_positions(index: pd.DatetimeIndex, months: int, horizon: int = HORIZON,
                        min_bars: int = 252) -> list[int]:
    """Positions of month-end sessions that have `horizon` sessions after them."""
    pos = pd.Series(np.arange(len(index)), index=index)
    ends = pos.groupby([index.year, index.month]).max().to_numpy()
    ok = [int(i) for i in ends if i >= min_bars and i + horizon <= len(index) - 1]
    return ok[-months:]


def split_factor(events: dict | None, d: pd.Timestamp) -> float:
    """Multiply a split-adjusted price on day `d` by this to get the price that actually traded."""
    f = 1.0
    for sd, ratio in ((events or {}).get("splits") or {}).items():
        if pd.Timestamp(sd) > d and ratio and ratio > 0:
            f *= float(ratio)
    return f


def _finite(x: Any) -> bool:
    try:
        return x is not None and math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def dividend_factors(prices: dict[str, pd.DataFrame], events: dict[str, dict]
                     ) -> dict[str, np.ndarray]:
    """`prices.dividend_factor` per bar for every ticker whose history is dividend-adjusted."""
    out = {}
    for t, df in prices.items():
        divs = (events.get(t) or {}).get("dividends")
        if divs:
            f = dividend_factor(df["close"], divs).to_numpy()
            if (f < 1).any():
                out[t] = f
    return out


def eligible_factors(prices: dict[str, pd.DataFrame], events: dict[str, dict], meta: pd.DataFrame,
                     cfg: Config, d: pd.Timestamp, bench_close: pd.Series | None,
                     div_factors: dict[str, np.ndarray] | None = None
                     ) -> tuple[pd.DataFrame, dict[str, int]]:
    """Factor table for every stock eligible on day `d`, using only bars up to `d`.

    Bars are split- and dividend-adjusted, so the price, dollar-volume and market-cap checks
    first undo the adjustments for later splits and dividends (`div_factors`, computed when not
    given) to get what actually traded that day.
    """
    u = cfg.universe
    rows: dict[str, dict[str, float]] = {}
    reasons: dict[str, int] = {}
    mcaps = meta["market_cap"] if "market_cap" in meta else pd.Series(dtype=float)
    bench = bench_close.loc[:d] if bench_close is not None else None
    if div_factors is None:
        div_factors = dividend_factors(prices, events)

    def skip(why: str) -> None:
        reasons[why] = reasons.get(why, 0) + 1

    for t, df in prices.items():
        k = int(df.index.searchsorted(d, side="right"))
        if k < u.min_history_days + 1:
            skip("not enough history")
            continue
        divf = div_factors.get(t)
        fd = float(divf[k - 1]) if divf is not None else 1.0
        px_adj = float(df["close"].iat[k - 1]) / fd  # undo later dividends
        px = px_adj * split_factor(events.get(t), d)
        if not (u.min_price <= px <= u.max_price):
            skip("price outside range")
            continue
        sub = df.iloc[:k]
        sub_f = divf[:k] if divf is not None else None
        why = hard_filter(sub, cfg, events.get(t), asof=d, max_price=u.max_price, price=px,
                          div_factor=sub_f)
        if why is None:
            mc = mcaps.get(t)
            last = float(df["close"].iat[-1]) / (float(divf[-1]) if divf is not None else 1.0)
            if _finite(mc) and float(mc) > 0 and last > 0:
                if float(mc) * px_adj / last < u.min_market_cap:
                    why = "market cap too small"
        if why is not None:
            skip(why.split(":")[0].split("$")[0].strip() or why)
            continue
        f = compute_factors(sub, bench, cfg.scan.lookback_days)
        if sub_f is not None:
            dv = float(np.median((sub["close"].to_numpy() / sub_f * sub["volume"].to_numpy())[-60:]))
            f["dollar_vol_med"], f["log_dollar_vol"] = dv, math.log(max(dv, 1.0))
        rows[t] = f
    return pd.DataFrame.from_dict(rows, orient="index"), reasons


def _window(index: pd.DatetimeIndex, d: pd.Timestamp, d_end: pd.Timestamp) -> tuple[int, int] | None:
    """Positions of a stock's last bars on or before `d` and `d_end` (benchmark dates), so every
    measurement covers the same calendar window even if the stock missed a session. None if the
    stock has no bar after `d` by `d_end`."""
    k = int(index.searchsorted(d, side="right")) - 1
    j = int(index.searchsorted(d_end, side="right")) - 1
    return (k, j) if k >= 0 and j > k else None


def forward_returns(prices: dict[str, pd.DataFrame], tickers: list[str], d: pd.Timestamp,
                    d_end: pd.Timestamp) -> pd.Series:
    out = {}
    for t in tickers:
        df = prices[t]
        w = _window(df.index, d, d_end)
        if w is not None:
            out[t] = float(df["close"].iat[w[1]] / df["close"].iat[w[0]] - 1)
    return pd.Series(out, dtype=float)


def patience_trial(df: pd.DataFrame, eng: LevelEngine, k: int, end: int, cfg: Config,
                   regimes: pd.Series | None = None) -> dict[str, Any] | None:
    """Buy at the next open vs. wait for the bot's first entry alert (buy-zone limit or
    breakout buy-stop); both sold at the close of bar `end` (the stock's last bar on or before
    the ranking horizon's end date) with no stops or targets, so only the entry decision differs."""
    if not 0 <= k < end < len(df):
        return None
    slip = cfg.backtest.slippage_bps / 1e4
    exit_px = float(eng.c[end]) * (1 - slip)
    now_px = float(eng.o[k + 1]) * (1 + slip)
    bot_px, kind = None, None
    for t in range(k, end):
        reg = regimes.get(df.index[t], RISK_NEUTRAL) if regimes is not None else RISK_NEUTRAL
        bar = Bar(float(eng.o[t + 1]), float(eng.h[t + 1]), float(eng.l[t + 1]), float(eng.c[t + 1]))
        for od in entry_orders(eng.setup_at(t, reg), reg, cfg.signals):
            px = fill_price(od, bar, slip)
            if px is not None:
                bot_px, kind = px, od.setup
                break
        if bot_px is not None:
            break
    return {"now": exit_px / now_px - 1,
            "zone": (exit_px / bot_px - 1) if bot_px else 0.0,
            "filled": bot_px is not None, "kind": kind,
            "discount": (now_px - bot_px) / now_px if bot_px else None,
            "exit_date": df.index[end].date().isoformat()}


def summarize_patience(trials: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not trials:
        return None
    now = np.array([x["now"] for x in trials])
    zone = np.array([x["zone"] for x in trials])
    filled = np.array([x["filled"] for x in trials])
    out = {
        "pick_months": len(trials),
        "fill_rate_pct": _pct(float(filled.mean()), 0),
        "pullback_fills": sum(1 for x in trials if x.get("kind") == "pullback"),
        "breakout_fills": sum(1 for x in trials if x.get("kind") == "breakout"),
        "buy_now_avg_ret_pct": _pct(float(now.mean())),
        "follow_alerts_avg_ret_pct": _pct(float(zone.mean())),
        "advantage_pct": _pct(float((zone - now).mean())),
        "advantage_tstat": _round(_tstat(zone - now)),
        "note": ("Each month's picks: buy at the next open vs. wait for the bot's first buy-zone "
                 "or breakout fill (cash if none); both sold after 21 sessions."),
    }
    if filled.any():
        out["avg_discount_pct"] = _pct(float(np.mean([x["discount"] for x in trials if x["filled"]])))
        out["filled_alert_avg_ret_pct"] = _pct(float(zone[filled].mean()))
        out["filled_now_avg_ret_pct"] = _pct(float(now[filled].mean()))
    if (~filled).any():
        out["missed_now_avg_ret_pct"] = _pct(float(now[~filled].mean()))
    return out


def _tstat(x: list[float] | np.ndarray) -> float | None:
    a = np.asarray(x, dtype=float)
    a = a[np.isfinite(a)]
    if len(a) < 3:
        return None
    sd = float(a.std(ddof=1))
    return float(a.mean() / (sd / math.sqrt(len(a)))) if sd > 0 else None


def _pct(x: float | None, nd: int = 2) -> float | None:
    return None if x is None or not math.isfinite(x) else round(100 * x, nd)


def _rank_by_score(fac: pd.DataFrame, meta: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    scores = score_technical(fac, cfg.scan.weights)
    ranked = scores.join(fac[["above_sma200"]])
    for col in ("sector", "industry"):
        ranked[col] = meta[col].reindex(ranked.index) if col in meta else "Unknown"
    return ranked.sort_values("technical_score", ascending=False)


def walk_forward(prices: dict[str, pd.DataFrame], events: dict[str, dict], meta: pd.DataFrame,
                 bench: pd.DataFrame, cfg: Config, regimes: pd.Series | None = None,
                 months: int | None = None, signals: bool = True) -> dict[str, Any]:
    """Run the monthly walk-forward. Returns a JSON-ready summary (see module docstring)."""
    months = months or cfg.backtest.walkforward_months
    bidx = bench.index
    bclose = bench["close"]
    positions = rebalance_positions(bidx, months, HORIZON, min_bars=cfg.universe.min_history_days)
    rows: list[dict[str, Any]] = []
    prev: list[str] = []
    engines: dict[str, LevelEngine] = {}
    busy_until: dict[str, int] = {}
    trades: list[dict[str, Any]] = []
    rand_items: list[tuple[pd.DataFrame, LevelEngine, int, int, list[dict[str, Any]]]] = []
    patience: list[dict[str, Any]] = []
    eligible_counts: list[int] = []
    top_n = cfg.scan.top_n
    div_factors = dividend_factors(prices, events)

    for i in positions:
        d, d_end = bidx[i], bidx[i + HORIZON]
        fac, _reasons = eligible_factors(prices, events, meta, cfg, d, bclose, div_factors)
        if len(fac) < max(30, 3 * top_n):
            log.info("walk-forward %s: only %d eligible stocks, skipped", d.date(), len(fac))
            continue
        ranked = _rank_by_score(fac, meta, cfg)
        short = shortlist(ranked, cfg, current=prev)
        rets = returns_matrix(prices, short, 126, asof=d)
        picks, _ = select_top(ranked.loc[short], rets, cfg, current=prev, top_n=top_n)
        prev = picks
        fwd = forward_returns(prices, list(ranked.index), d, d_end)
        sc = ranked["technical_score"].reindex(fwd.index)
        ic = float(sc.rank().corr(fwd.rank())) if len(fwd) > 10 else math.nan  # Spearman
        q = max(int(len(fwd) * 0.1), 1)
        order = sc.sort_values(ascending=False).index
        pf = fwd.reindex(picks).dropna()
        bench_fwd = float(bclose.iat[i + HORIZON] / bclose.iat[i] - 1)
        uni_med = float(fwd.median())
        row = {
            "date": d.date().isoformat(), "n_eligible": int(len(fac)), "picks": picks,
            "picks_fwd_pct": _pct(float(pf.mean()) if len(pf) else math.nan),
            "universe_fwd_pct": _pct(float(fwd.mean())),
            "universe_median_fwd_pct": _pct(uni_med),
            "iwm_fwd_pct": _pct(bench_fwd),
            "top_decile_fwd_pct": _pct(float(fwd.reindex(order[:q]).mean())),
            "bottom_decile_fwd_pct": _pct(float(fwd.reindex(order[-q:]).mean())),
            "ic": None if not math.isfinite(ic) else round(ic, 3),
            "hit_rate_pct": _pct(float((pf > uni_med).mean()) if len(pf) else math.nan, 0),
        }
        if len(pf):
            row["best"] = {"ticker": pf.idxmax(), "fwd_pct": _pct(float(pf.max()))}
            row["worst"] = {"ticker": pf.idxmin(), "fwd_pct": _pct(float(pf.min()))}
        rows.append(row)
        eligible_counts.append(len(fac))

        if not signals:
            continue
        for t in picks:
            df = prices[t]
            w = _window(df.index, d, d_end)  # same calendar window as the ranking returns
            if w is None:
                continue
            k, j = w
            eng = engines.get(t)
            if eng is None:
                eng = engines[t] = LevelEngine(df, cfg.signals, bclose)
            pt = patience_trial(df, eng, k, j, cfg, regimes)
            if pt is not None:
                patience.append(pt)
            start = max(k, busy_until.get(t, -1))
            if start > j - 1:
                continue
            # decisions at bars start..j-1 (fills by bar j); trades then run to their exit
            tr = simulate(df, cfg, start, ticker=t, engine=eng, regimes=regimes, last_entry=j - 1)
            for x in tr:
                x["month"] = row["date"]
                # one position at a time: no new entry before this one exits (or the data ends)
                busy_until[t] = int(df.index.get_loc(pd.Timestamp(x["exit_date"])))
            trades += tr
            rand_items.append((df, eng, start, j, [x for x in tr if x["reason"] != "open"]))
        log.info("walk-forward %s: %d eligible, picks %+.1f%% vs universe %+.1f%% (IC %.3f)",
                 d.date(), len(fac), (pf.mean() if len(pf) else math.nan) * 100,
                 fwd.mean() * 100, ic)

    out = summarize_walk_forward(rows, trades, rand_items, eligible_counts, cfg,
                                 universe_size=len(prices))
    out["patience"] = summarize_patience(patience)
    out["verdict"] = verdict(out)
    return out


def summarize_walk_forward(rows: list[dict[str, Any]], trades: list[dict[str, Any]],
                           rand_items: list, eligible_counts: list[int],
                           cfg: Config, universe_size: int) -> dict[str, Any]:
    out: dict[str, Any] = {
        "method": ("Monthly walk-forward: at each month-end the ranking was rebuilt from data up to "
                   "that day only (point-in-time $1-$10 price, liquidity and history filters), the "
                   f"top {cfg.scan.top_n} picked with the live diversification rules, then held "
                   f"{HORIZON} sessions and compared with every other eligible stock and IWM."),
        "periods": len(rows), "horizon_days": HORIZON, "universe_size": universe_size,
        "avg_eligible": int(np.mean(eligible_counts)) if eligible_counts else 0,
        "caveats": CAVEATS,
    }
    if not rows:
        out["verdict"] = "Not enough history for a walk-forward test."
        return out

    def col(k: str) -> np.ndarray:
        return np.array([r[k] if r.get(k) is not None else np.nan for r in rows], dtype=float) / 100

    p, u, b = col("picks_fwd_pct"), col("universe_fwd_pct"), col("iwm_fwd_pct")
    top, bot = col("top_decile_fwd_pct"), col("bottom_decile_fwd_pct")
    ics = np.array([r["ic"] if r.get("ic") is not None else np.nan for r in rows], dtype=float)
    ex = p - u
    fin = np.isfinite(ex)

    def cum(x: np.ndarray) -> float | None:
        x = x[np.isfinite(x)]
        return _pct(float(np.prod(1 + x) - 1)) if len(x) else None

    out.update({
        "picks_avg_fwd_pct": _pct(float(np.nanmean(p))),
        "universe_avg_fwd_pct": _pct(float(np.nanmean(u))),
        "iwm_avg_fwd_pct": _pct(float(np.nanmean(b))),
        "excess_vs_universe_pct": _pct(float(np.nanmean(ex))) if fin.any() else None,
        "excess_tstat": _round(_tstat(ex)),
        "months_beat_universe": int(np.sum(ex[fin] > 0)),
        "months_beat_iwm": int(np.sum((p - b)[np.isfinite(p - b)] > 0)),
        "cum_picks_pct": cum(p), "cum_universe_pct": cum(u), "cum_iwm_pct": cum(b),
        "top_decile_avg_fwd_pct": _pct(float(np.nanmean(top))),
        "bottom_decile_avg_fwd_pct": _pct(float(np.nanmean(bot))),
        "ic_mean": _round(float(np.nanmean(ics)), 3) if np.isfinite(ics).any() else None,
        "ic_tstat": _round(_tstat(ics)),
        "ic_positive_pct": _pct(float(np.mean(ics[np.isfinite(ics)] > 0)), 0)
        if np.isfinite(ics).any() else None,
        "hit_rate_pct": _round(float(np.nanmean([r["hit_rate_pct"] for r in rows
                                                  if r.get("hit_rate_pct") is not None] or [np.nan])), 0),
        "rows": rows,
    })

    if trades or rand_items:
        summ = summarize(trades)
        by_setup = {}
        for kind in ("pullback", "breakout"):
            sub = [t for t in trades if t["setup"] == kind]
            if sub:
                s = summarize(sub)
                by_setup[kind] = {k: s.get(k) for k in ("trades", "win_rate", "avg_r", "total_r",
                                                        "profit_factor")}
        base = random_baseline(rand_items, cfg, summ.get("avg_r"))
        out["signals"] = {"summary": summ, "by_setup": by_setup, "random": base,
                          "recent_trades": trades[-15:]}
    out["verdict"] = verdict(out)
    return out


def _round(x: float | None, nd: int = 2) -> float | None:
    return None if x is None or not math.isfinite(x) else round(float(x), nd)


def verdict(v: dict[str, Any]) -> str:
    """One plain-English sentence for the phone UI."""
    ex, ts, n = v.get("excess_vs_universe_pct"), v.get("excess_tstat"), v.get("periods", 0)
    beat = v.get("months_beat_universe", 0)
    if ex is None:
        return "Walk-forward inconclusive (no forward returns)."
    if ex > 0 and (ts or 0) >= 2:
        head = f"Ranking beat the sub-$10 field by {ex:+.1f}%/month (t={ts:.1f}), {beat}/{n} months"
    elif ex > 0:
        head = f"Ranking edged the sub-$10 field by {ex:+.1f}%/month ({beat}/{n} months) - promising, not proven"
    else:
        head = f"Ranking trailed the sub-$10 field by {ex:.1f}%/month ({beat}/{n} months) - treat picks with caution"
    parts = [head]
    pat = v.get("patience") or {}
    if pat.get("advantage_pct") is not None and pat.get("pick_months", 0) >= 10:
        adv = pat["advantage_pct"]
        how = "beat" if adv > 0 else "lagged"
        disc = pat.get("avg_discount_pct")
        price = ""
        if disc is not None:
            price = (f" at {disc:.1f}% below the next-day open" if disc >= 0
                     else f" at {-disc:.1f}% above the next-day open, mostly breakouts")
        parts.append(f"following the bot's entry alerts {how} buying right away by {abs(adv):.1f}% "
                     f"per pick-month (filled {pat.get('fill_rate_pct', 0):.0f}% of the time{price})")
    sig = (v.get("signals") or {}).get("random") or {}
    if sig.get("edge_r") is not None and (v["signals"]["summary"].get("trades") or 0) >= 5:
        parts.append(f"signal trades {v['signals']['summary']['avg_r']:+.2f}R each vs "
                     f"{sig['avg_r_mean']:+.2f}R for random timing (p={sig.get('p_value', 1):.2f})")
    return "; ".join(parts) + "."
