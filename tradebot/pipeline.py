"""Orchestration (the "cloud brain"): weekly scan, after-close refresh, backtests, dashboards.

    scan      universe -> 3y daily bars -> filters -> factor ranks -> fundamentals -> diversified
              top 10 -> buy zones -> per-pick backtests -> walk-forward validation -> JSON/charts
    eod       refresh each pick's buy zone for the next session + reconcile the paper ledger
    backtest  walk-forward validation + per-pick backtests only
    report    re-render dashboards from data/*.json (no network)
    status    print the watchlist
"""
from __future__ import annotations

import dataclasses as dc
import datetime as dt
import logging
import math
import time
import zlib
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from tradebot.backtest import backtest_ticker
from tradebot.config import Config
from tradebot.levels import LevelEngine
from tradebot.schema import (BELOW_ZONE, EXTENDED, IN_ZONE, INVALIDATED, NO_SETUP, RISK_NEUTRAL,
                             SCHEMA_VERSION, WAITING, Setup, clean, position_size, read_json,
                             validate_watchlist, write_json)
from tradebot.scoring import (COMPONENTS, MISSING_RANK, compute_factors, fundamental_flags,
                              hard_filter, score_fundamentals, score_technical, technical_notes)
from tradebot.selection import (breadth_above_sma50, breadth_series, market_regime, regime_series,
                                returns_matrix, select_top, shortlist, universe_membership)

log = logging.getLogger("tradebot.pipeline")

BENCH = "IWM"
OTHERS = ("SPY",)
OFFLINE_SEED = 11
OFFLINE_BARS = 756
METHOD = ("Each stock's last year of daily data is scored against every other eligible $1-$10 "
          "stock: momentum (12-1 and 6-1 month returns, market-adjusted momentum, closeness to the "
          "52-week high), trend quality (R², Clenow slope, consistency of up days, moving-average "
          "alignment), risk-adjusted return (Sharpe, max drawdown, ulcer index), risk (volatility, "
          "lottery-like spikes, gap frequency) and liquidity/accumulation. Those percentile ranks "
          "are 75% of the score; business quality (margins, growth, cash runway, dilution, short "
          "interest, institutional ownership) is 25%. The top 10 are then diversified (max 3 per "
          "sector, 2 per industry, no two stocks >0.75 correlated).")


# ======================================================================== helpers
def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso_utc(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _round(x: Any, nd: int = 2) -> float | None:
    v = _f(x)
    return None if v is None else round(v, nd)


def _pct(x: Any, nd: int = 2) -> float | None:
    v = _f(x)
    return None if v is None else round(100 * v, nd)


def _next_session(asof: pd.Timestamp) -> str:
    try:
        from tradebot import marketcal
        return marketcal.next_trading_day(asof.date()).isoformat()
    except Exception:  # pragma: no cover - calendar is optional
        d = asof + pd.offsets.BDay(1)
        return d.date().isoformat()


@dc.dataclass
class MarketData:
    prices: dict[str, pd.DataFrame]
    events: dict[str, dict]
    meta: pd.DataFrame                 # listing info for every fetched ticker
    selection: list[str]               # $1-$10 listings that have price history
    bench: pd.DataFrame | None
    others: dict[str, pd.DataFrame]
    source: str
    universe_total: int
    listing_reasons: dict[str, int]
    failed: list[str]
    sel_listed: int = 0                # $1-$10 listings before price download

    @property
    def asof(self) -> pd.Timestamp:
        if self.bench is not None and len(self.bench):
            return self.bench.index[-1]
        return max(df.index[-1] for df in self.prices.values())


# ======================================================================== data
def _offline_universe(cfg: Config) -> tuple[dict, pd.DataFrame, dict, pd.DataFrame, dict]:
    from tradebot.data import synthetic as syn
    prices, meta, events = syn.make_universe(n_per_kind=12, n=OFFLINE_BARS, seed=OFFLINE_SEED)
    bench = syn.make_benchmark(n=OFFLINE_BARS)
    spy = syn.make_benchmark(n=OFFLINE_BARS, seed=98)
    return prices, meta, events, bench, {"SPY": spy}


def load_market_data(cfg: Config, offline: bool = False, max_tickers: int | None = None,
                     include_validation: bool = True) -> MarketData:
    from tradebot.data.universe import filter_universe, load_universe, save_universe
    u = cfg.universe
    if offline:
        prices, raw, events, bench, others = _offline_universe(cfg)
        source = "synthetic"
        failed: list[str] = []
    else:
        cache = cfg.path("data_dir") / "universe.csv"
        raw, source = load_universe(u, cache)
    sel, reasons = filter_universe(raw, u)
    val, _ = filter_universe(raw, u, max_price=u.validation_max_price,
                             min_price=u.validation_min_price,
                             min_market_cap=u.validation_min_market_cap)
    sel_t = list(sel.index)
    extra = [t for t in val.index if t not in sel.index] if include_validation else []
    if max_tickers:
        sel_t, extra = sel_t[:max_tickers], extra[:max_tickers]
    if not offline:
        if source != "cache":
            save_universe(val, cfg.path("data_dir") / "universe.csv", u.validation_max_price)
        log.info("universe (%s): %d listings, %d in $%g-$%g, %d extra for validation", source,
                 len(raw), len(sel_t), u.min_price, u.max_price, len(extra))
        from tradebot.data.prices import fetch_history
        # benchmarks first, then today's $1-$10 names, validation extras last: if the download
        # deadline hits, what's missing is the least important
        prices, events, failed = fetch_history(
            [BENCH, *OTHERS] + sel_t + extra, period=cfg.scan.history_period,
            cache_dir=cfg.path("cache_dir") / "prices")
        bench = prices.pop(BENCH, None)
        others = {k: prices.pop(k) for k in OTHERS if k in prices}
        source = f"yfinance (listings: {source})"
    keep = set(sel_t) | set(extra)
    prices = {t: df for t, df in prices.items() if t in keep}
    meta = raw.loc[[t for t in raw.index if t in keep]]
    selection = [t for t in sel_t if t in prices]
    return MarketData(prices=prices, events=events, meta=meta, selection=selection, bench=bench,
                      others=others, source=source, universe_total=int(len(raw)),
                      listing_reasons=reasons, failed=[t for t in failed if t in keep],
                      sel_listed=len(sel_t))


def synthetic_fundamentals(tickers: list[str], asof: pd.Timestamp) -> dict[str, dict]:
    """Deterministic fake fundamentals so offline runs exercise the whole pipeline."""
    out = {}
    for t in tickers:
        rng = np.random.default_rng(zlib.crc32(t.encode()))
        cash = float(rng.uniform(20e6, 400e6))
        out[t] = {
            "operatingMargins": float(rng.normal(0.02, 0.15)),
            "profitMargins": float(rng.normal(-0.02, 0.2)),
            "returnOnAssets": float(rng.normal(0.01, 0.08)),
            "revenueGrowth": float(rng.normal(0.10, 0.3)),
            "totalCash": cash, "totalDebt": float(rng.uniform(0, 300e6)),
            "operatingCashflow": float(rng.normal(5e6, 60e6)),
            "share_change_1y_pct": float(rng.normal(4, 8)),
            "shortPercentOfFloat": float(rng.uniform(0.01, 0.2)),
            "heldPercentInstitutions": float(rng.uniform(0.1, 0.9)),
            "debtToEquity": float(rng.uniform(0, 150)),
            "targetMeanPrice": None,
            "earnings_date": (asof + pd.Timedelta(days=int(rng.integers(3, 90)))).date().isoformat(),
        }
    return out


# ======================================================================== per-stock pieces
def earnings_window_days(cfg: Config) -> int:
    return int(math.ceil(cfg.signals.max_hold_days * 7 / 5)) + 1


def earnings_sessions_away(earnings: pd.Timestamp, asof: pd.Timestamp) -> int:
    """Sessions from the one after `asof` to the earnings date: 0 = that next session, -1 = before
    it (on `asof` itself, when the report may come after that close)."""
    from tradebot import marketcal
    nxt = marketcal.next_trading_day(asof.date())
    if earnings.date() < nxt:
        return -1
    return len(marketcal.trading_days(nxt, earnings.date())) - 1


def apply_earnings(setup: Setup, earnings_date: str | None, asof: pd.Timestamp, cfg: Config) -> None:
    """Earnings inside the holding window: warn, cut the signal score and re-check the gate.
    Within `earnings_blackout_days` sessions (or on the `asof` day): no new buys at all."""
    if not earnings_date:
        return
    try:
        d = pd.Timestamp(earnings_date)
    except (TypeError, ValueError):
        return
    days = (d - asof.normalize()).days
    if days < 0:
        return
    n_blackout = int(cfg.signals.earnings_blackout_days or 0)
    blackout = n_blackout > 0 and earnings_sessions_away(d, asof) <= n_blackout
    if not blackout and days > earnings_window_days(cfg):
        return
    when = "today" if days == 0 else f"in {days} day{'s' if days != 1 else ''}"
    setup.signal_score = max(0.0, setup.signal_score - 10.0)
    if blackout:
        setup.earnings_blackout = True
        setup.tradeable = False
        setup.warnings.append(f"Earnings {d:%b %d} ({when}): no new buys until after the report "
                              "(earnings blackout); the price can gap straight through a stop.")
        return
    setup.warnings.append(f"Earnings {d:%b %d} ({when}): a gap through the stop is possible; "
                          "consider waiting until after the report or sizing down.")
    setup.tradeable = bool(setup.tradeable and setup.signal_score >= cfg.signals.min_signal_score)


def position_for(setup: Setup, cfg: Config) -> dict[str, float] | None:
    a = cfg.account
    if setup.entry and setup.stop:
        return position_size(setup.entry, setup.stop, a.size, a.risk_per_trade_pct, a.max_position_pct)
    b = setup.breakout
    if b is not None:
        return position_size(b.trigger, b.stop, a.size, a.risk_per_trade_pct, a.max_position_pct)
    return None


def display_fundamentals(info: dict[str, Any], fscore: float | None) -> dict[str, Any]:
    if not info:
        return {}
    g = lambda k: _f(info.get(k))  # noqa: E731
    cash, debt, ocf = g("totalCash"), g("totalDebt"), g("operatingCashflow")
    runway = None
    if cash is not None and ocf is not None:
        runway = None if ocf >= 0 else round(cash / -ocf, 1)
    out = {
        "revenue_growth_pct": _pct(info.get("revenueGrowth"), 1),
        "profit_margin_pct": _pct(info.get("profitMargins"), 1),
        "operating_margin_pct": _pct(info.get("operatingMargins"), 1),
        "debt_to_equity": _round(info.get("debtToEquity"), 1),
        "shares_change_1y_pct": _round(info.get("share_change_1y_pct"), 1),
        "short_pct_float": _pct(info.get("shortPercentOfFloat"), 1),
        "inst_pct": _pct(info.get("heldPercentInstitutions"), 1),
        "analyst_target": _round(info.get("targetMeanPrice"), 2),
        "analysts": _round(info.get("numberOfAnalystOpinions"), 0),
        "cash": _round(cash, 0), "debt": _round(debt, 0), "cash_runway_years": runway,
        "fundamental_score": None if fscore is None or not math.isfinite(fscore) else round(fscore, 1),
    }
    return {k: v for k, v in out.items() if v is not None}


def stock_metrics(f: dict[str, float]) -> dict[str, Any]:
    return {
        "ret_1y_pct": _pct(f.get("ret_1y"), 1), "ret_6m_pct": _pct(f.get("ret_6m"), 1),
        "ret_3m_pct": _pct(f.get("ret_3m"), 1), "ret_1m_pct": _pct(f.get("ret_1m"), 1),
        "vol_ann_pct": _pct(f.get("vol_ann"), 1), "max_dd_pct": _pct(f.get("max_dd"), 1),
        "sharpe": None if _f(f.get("sharpe")) is None else round(float(f["sharpe"]), 2),
        "dollar_vol_med": None if _f(f.get("dollar_vol_med")) is None else round(f["dollar_vol_med"]),
        "pct_from_52w_high": None if _f(f.get("pct_from_52w_high")) is None
        else round(f["pct_from_52w_high"], 1),
        "beta": None if _f(f.get("beta")) is None else round(f["beta"], 2),
        "rs_3m_pct": _pct(f.get("rs_3m"), 1),
    }


def compact_backtest(bt: dict[str, Any]) -> dict[str, Any]:
    """Per-pick 1-year signal backtest in the dashboard's format (+ details)."""
    s, r = bt["summary"], bt.get("random") or {}
    out = {
        "trades": s.get("trades", 0), "win_rate": _round(s.get("win_rate"), 3),
        "avg_r": _round(s.get("avg_r")), "expectancy_r": _round(s.get("expectancy_r")),
        "profit_factor": _round(s.get("profit_factor")), "avg_hold_days": _round(s.get("avg_bars"), 1),
        "strategy_return_pct": _round(bt.get("strategy_return_pct"), 1),
        "buy_hold_pct": _round(bt.get("buy_hold_pct"), 1),
        "random_entry_pctile": r.get("percentile") if s.get("trades") else None,
        "details": {
            "window": bt.get("window"), "total_r": _round(s.get("total_r")),
            "account_return_pct": _round(bt.get("account_return_pct"), 1),
            "max_consec_losses": s.get("max_consec_losses"), "exits": s.get("exits"),
            "random_avg_r": r.get("avg_r_mean"), "edge_r": r.get("edge_r"),
            "p_value": r.get("p_value"), "open_trade": bt.get("open_trade"),
            "recent_trades": [{k: x.get(k) for k in ("setup", "entry_date", "exit_date", "entry",
                                                     "exit", "r", "reason")}
                              for x in bt.get("trades", [])[-5:]],
            "note": bt.get("note") or (
                "In-sample: this stock was picked *because* it did well this year, so treat "
                "these numbers as a sanity check; the walk-forward test is the honest one."),
        },
    }
    return out


def compact_validation(v: dict[str, Any] | None) -> dict[str, Any] | None:
    """Walk-forward summary for watchlist.json (dashboard keys first, full detail nested)."""
    if not v or not v.get("periods"):
        return None if not v else {"months": 0, "note": v.get("verdict")}
    n = v["periods"]
    details = {k: v.get(k) for k in (
        "method", "horizon_days", "universe_size", "avg_eligible", "iwm_avg_fwd_pct",
        "universe_avg_fwd_pct", "excess_tstat", "months_beat_universe", "months_beat_iwm",
        "cum_picks_pct", "cum_universe_pct", "cum_iwm_pct", "top_decile_avg_fwd_pct",
        "bottom_decile_avg_fwd_pct", "ic_positive_pct", "hit_rate_pct", "patience", "caveats")}
    sig = v.get("signals") or {}
    if sig:
        details["signals"] = {"summary": {k: sig["summary"].get(k) for k in (
            "trades", "win_rate", "avg_r", "total_r", "profit_factor", "avg_bars", "exits")},
            "by_setup": sig.get("by_setup"), "random": sig.get("random")}
    details["rows"] = [{k: r.get(k) for k in ("date", "n_eligible", "picks", "picks_fwd_pct",
                                               "universe_fwd_pct", "iwm_fwd_pct", "ic")}
                       for r in v.get("rows", [])]
    return {
        "months": n,
        "top10_avg_monthly_pct": v.get("picks_avg_fwd_pct"),
        "universe_avg_monthly_pct": v.get("universe_avg_fwd_pct"),
        "excess_avg_monthly_pct": v.get("excess_vs_universe_pct"),
        "hit_rate": round(v.get("months_beat_universe", 0) / n, 2) if n else None,
        "mean_ic": v.get("ic_mean"),
        "ic_tstat": v.get("ic_tstat"),
        "note": v.get("verdict"),
        "details": details,
    }


def refresh_price_fields(entry: dict[str, Any], df: pd.DataFrame) -> None:
    c = df["close"]
    entry["last_close"] = round(float(c.iloc[-1]), 4)
    entry["prev_close"] = round(float(c.iloc[-2]), 4) if len(c) > 1 else None
    entry["chg_1d_pct"] = (round((float(c.iloc[-1]) / float(c.iloc[-2]) - 1) * 100, 2)
                           if len(c) > 1 else None)
    entry["asof"] = df.index[-1].date().isoformat()
    entry["spark"] = [round(float(x), 4) for x in c.iloc[-60:]]


def build_setup(df: pd.DataFrame, cfg: Config, regime: str, bench_close: pd.Series | None,
                earnings_date: str | None) -> Setup:
    setup = LevelEngine(df, cfg.signals, bench_close)._setup_at(len(df) - 1, regime)
    apply_earnings(setup, earnings_date, df.index[-1], cfg)
    return setup


STALE_NOTE = "No fresh prices"


def hold_stale_setup(stock: dict[str, Any], asof: pd.Timestamp) -> None:
    """Bars missing or lagging the market's `asof`: keep the last levels for reference, but no new
    limit orders or breakout entries on them (zone, gates and earnings blackout are out of date)."""
    setup = stock.get("setup")
    if not isinstance(setup, dict):
        return
    setup["tradeable"] = False
    setup["breakout"] = None
    kept = [w for w in setup.get("warnings") or [] if not str(w).startswith(STALE_NOTE)]
    setup["warnings"] = kept + [f"{STALE_NOTE} for {asof:%b %d}: these levels are from an earlier "
                                "session, so no new orders until the data updates."]


# ======================================================================== scan
def cohort_breadth(md: MarketData, cfg: Config, today: float | None = None) -> pd.Series:
    """Daily breadth for the regime series: % of that day's $1-$10 cohort above its 50-day
    average. The cohort is rebuilt each day from every downloaded stock (validation extras
    included) whose traded price and estimated market cap were in range *then*, so stocks that
    later left the band still count while they were in it. The last day uses the live
    definition (`today`, the % of today's universe), so the series ends on the live regime."""
    members = universe_membership(md.prices, md.events, md.meta, cfg.universe)
    br = breadth_series(md.prices, list(md.prices), members)
    if today is not None and len(br):
        br.loc[md.asof] = today
        br = br.sort_index()
    return br


def rank_universe(md: MarketData, cfg: Config, asof: pd.Timestamp
                  ) -> tuple[pd.DataFrame, dict[str, int], list[dict[str, str]]]:
    """Hard filters + technical factor ranks for the $1-$10 universe on the latest bar."""
    bench_close = md.bench["close"] if md.bench is not None else None
    reasons: dict[str, int] = {}
    examples: list[dict[str, str]] = []
    rows: dict[str, dict[str, float]] = {}
    for t in md.selection:
        df = md.prices.get(t)
        why = hard_filter(df, cfg, md.events.get(t), asof=asof)
        if why is not None:
            key = why.split(":")[0].split("$")[0].split("(")[0].strip()
            reasons[key] = reasons.get(key, 0) + 1
            if len(examples) < 40 and not why.startswith("price"):
                examples.append({"ticker": t, "reason": why})
            continue
        rows[t] = compute_factors(df, bench_close, cfg.scan.lookback_days)
    if md.sel_listed > len(md.selection):
        reasons["no price history"] = md.sel_listed - len(md.selection)
    fac = pd.DataFrame.from_dict(rows, orient="index")
    if fac.empty:
        return fac, reasons, examples
    tech = score_technical(fac, cfg.scan.weights)
    meta_cols = [c for c in ("name", "sector", "industry", "exchange", "market_cap") if c in md.meta]
    ranked = tech.join(fac).join(md.meta[meta_cols], how="left")
    ranked = ranked.sort_values("technical_score", ascending=False)
    return ranked, reasons, examples


def run_scan(cfg: Config, offline: bool = False, max_tickers: int | None = None,
             fundamentals: bool = True, validate: bool = True, notify: bool = True,
             fresh: bool = False) -> int:
    t0 = time.time()
    data_dir, reports_dir = cfg.path("data_dir"), cfg.path("reports_dir")
    prev = read_json(data_dir / "watchlist.json", None)
    prev_tickers = [s["ticker"] for s in (prev or {}).get("stocks", []) if s.get("ticker")] or None
    if prev and prev.get("data_source") == "synthetic" and not offline:
        prev_tickers = None  # don't carry synthetic picks into a real scan

    md = load_market_data(cfg, offline, max_tickers, include_validation=validate)
    if not md.selection:
        log.error("scan: no price data for the universe; aborting without touching the watchlist")
        return 1
    asof = md.asof
    bench_close = md.bench["close"] if md.bench is not None else None
    breadth = breadth_above_sma50(md.prices, md.selection)
    market = market_regime(md.bench, breadth, md.others)
    regimes = (regime_series(md.bench, cohort_breadth(md, cfg, breadth))
               if md.bench is not None else None)
    log.info("scan asof %s: %d priced stocks in range, market %s", asof.date(), len(md.selection),
             market["regime"])

    ranked, reasons, examples = rank_universe(md, cfg, asof)
    if len(ranked) < cfg.scan.top_n:
        log.error("scan: only %d stocks passed the filters; aborting", len(ranked))
        return 1

    # Shortlist: best technical ranks that can actually be picked (+ current picks for hysteresis)
    short = shortlist(ranked, cfg, current=prev_tickers)

    funda: dict[str, dict] = {}
    if fundamentals:
        funda = (synthetic_fundamentals(short, asof) if offline
                 else _fetch_fundamentals(short, asof))
    fs = score_fundamentals(funda, short)
    sl = ranked.loc[short].copy()
    backfill_listing(sl, funda)
    sl["fundamental_score"] = fs["fundamental_score"]
    w = cfg.scan.fundamental_weight if funda else 0.0
    sl["score"] = ((1 - w) * sl["technical_score"]
                   + w * sl["fundamental_score"].fillna(MISSING_RANK * 100))
    notes: dict[str, tuple[list[str], list[str]]] = {}
    excl: dict[str, str] = {}
    for t in short:
        hi, fl, ex = fundamental_flags(funda.get(t) or {}, cfg)
        notes[t] = (hi, fl)
        if ex:
            excl[t] = ex
    sl["exclude_reason"] = pd.Series(excl, dtype=object).reindex(sl.index)
    sl = sl.sort_values("score", ascending=False)

    rets = returns_matrix(md.prices, short, 126)
    picks, skipped = select_top(sl, rets, cfg, current=None if fresh else prev_tickers)

    stocks = []
    for rank, t in enumerate(picks, 1):
        stocks.append(build_entry(t, rank, sl, md, cfg, market, regimes, funda.get(t) or {},
                                  notes.get(t, ([], []))))
    overall = {t: i + 1 for i, t in enumerate(sl.index)}
    alternates = [{"ticker": t, "name": _s(sl.at[t, "name"]) if "name" in sl else t,
                   "rank": overall[t], "score": round(float(sl.at[t, "score"]), 1),
                   "sector": _s(sl.at[t, "sector"]) if "sector" in sl else None,
                   "last_close": round(float(md.prices[t]["close"].iloc[-1]), 4),
                   "skipped": skipped.get(t)}
                  for t in sl.index if t not in picks][:10]

    validation, full_val = None, None
    if validate:
        from tradebot.validation import walk_forward
        tv = time.time()
        full_val = walk_forward(md.prices, md.events, md.meta, md.bench, cfg, regimes=regimes) \
            if md.bench is not None else None
        validation = compact_validation(full_val)
        log.info("walk-forward done in %.0fs: %s", time.time() - tv,
                 (full_val or {}).get("verdict"))
    elif prev and not (prev.get("data_source") == "synthetic" and not offline):
        validation = prev.get("validation")

    now = _utcnow()
    watchlist = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _iso_utc(now),
        "asof": asof.date().isoformat(),
        "next_session": _next_session(asof),
        "data_source": md.source if not offline else "synthetic",
        "account": dc.asdict(cfg.account),
        "market": market,
        "scan": {
            "run_at": _iso_utc(now), "asof": asof.date().isoformat(),
            "universe_total": md.universe_total,
            "in_price_range": len(md.selection),
            "eligible": int(len(ranked)), "shortlisted": len(short),
            "lookback_days": cfg.scan.lookback_days, "method": METHOD,
            "filters": {"min_price": cfg.universe.min_price, "max_price": cfg.universe.max_price,
                        "min_market_cap": cfg.universe.min_market_cap,
                        "min_dollar_volume": cfg.universe.min_dollar_volume},
            "excluded_counts": dict(sorted(reasons.items(), key=lambda kv: -kv[1])),
            "listing_excluded_counts": md.listing_reasons,
            "excluded_examples": _diverse_examples(examples, excl),
            "download_failures": len(md.failed),
            "runtime_s": round(time.time() - t0, 1),
        },
        "validation": validation,
        "stocks": stocks,
        "alternates": alternates,
    }
    errors = validate_watchlist(clean(watchlist))
    if errors:
        log.error("watchlist failed validation: %s", errors[:5])
        return 1
    write_outputs(cfg, watchlist, md.prices)
    if full_val is not None:
        write_json(reports_dir / "validation.json", full_val)
    write_scan_report(cfg, watchlist, sl, ranked, full_val)
    log.info("scan done in %.0fs: %s", time.time() - t0, ", ".join(picks))

    if notify:
        try:
            from tradebot.notify import broadcast, build_notifiers, format_scan_summary
            broadcast(format_scan_summary(watchlist, prev_tickers), build_notifiers(cfg))
        except Exception as e:  # notifications must never fail the scan
            log.error("scan notification failed: %s", e)
    return 0


def _s(x: Any) -> str | None:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else str(x)


def backfill_listing(sl: pd.DataFrame, funda: dict[str, dict]) -> None:
    """Fill the sector/industry a listing source lacks from each stock's own profile, in place.

    Yahoo's screener (the fallback when Nasdaq's blocks cloud runners) has neither, and
    `select_top` skips the sector and industry caps for "Unknown".
    """
    for col in ("sector", "industry"):
        have = sl[col] if col in sl else pd.Series(None, index=sl.index, dtype=object)
        info = pd.Series({t: (funda.get(t) or {}).get(col) for t in sl.index}, index=sl.index, dtype=object)
        missing = have.isna() | have.astype(str).str.strip().isin(["", "Unknown", "nan", "None"])
        usable = info.notna() & (info.astype(str).str.strip() != "")
        sl[col] = have.astype(object).where(~(missing & usable), info)


def _fetch_fundamentals(tickers: list[str], asof: pd.Timestamp) -> dict[str, dict]:
    from tradebot.data.fundamentals import fetch_fundamentals
    try:
        return fetch_fundamentals(tickers, today=asof.date())
    except Exception as e:
        log.error("fundamentals failed (%s); ranking on technicals only", e)
        return {}


def _diverse_examples(examples: list[dict[str, str]], excl: dict[str, str]) -> list[dict[str, str]]:
    """A few exclusion examples, one per reason type, for the 'how picks are made' section."""
    out, seen = [], set()
    for e in [{"ticker": t, "reason": why} for t, why in excl.items()] + examples:
        key = e["reason"].split(" ")[0]
        if key not in seen:
            seen.add(key)
            out.append(e)
    return out[:8]


def build_entry(t: str, rank: int, sl: pd.DataFrame, md: MarketData, cfg: Config,
                market: dict[str, Any], regimes: pd.Series | None, info: dict[str, Any],
                notes: tuple[list[str], list[str]]) -> dict[str, Any]:
    df = md.prices[t]
    row = sl.loc[t]
    f = {k: row[k] for k in row.index}
    bench_close = md.bench["close"] if md.bench is not None else None
    earnings = info.get("earnings_date")
    setup = build_setup(df, cfg, market.get("regime", RISK_NEUTRAL), bench_close, earnings)
    comp_ranks = pd.Series({k: float(row[k]) for k in COMPONENTS})
    th, tf = technical_notes(f, comp_ranks)
    fh, ff = notes
    bt = backtest_ticker(df, cfg, t, bench_close, regimes)
    fscore = _f(row.get("fundamental_score"))
    name = _s(row.get("name")) or info.get("longName") or info.get("shortName") or t
    entry = {
        "ticker": t, "name": name,
        "sector": _s(row.get("sector")) or info.get("sector") or "Unknown",
        "industry": _s(row.get("industry")) or info.get("industry") or "Unknown",
        "exchange": _s(row.get("exchange")),
        "market_cap": _f(row.get("market_cap")) or _f(info.get("marketCap")),
        "rank": rank,
        "score": round(float(row["score"]), 1),
        "technical_score": round(float(row["technical_score"]), 1),
        "fundamental_score": None if fscore is None else round(fscore, 1),
        "score_breakdown": {**{k: round(float(row[k]), 1) for k in COMPONENTS},
                            "fundamentals": None if fscore is None else round(fscore, 1)},
        "metrics": stock_metrics(f),
        "fundamentals": display_fundamentals(info, fscore),
        "highlights": (th + fh)[:6],
        "flags": (tf + ff)[:5],
        "setup": setup.to_dict(),
        "position": position_for(setup, cfg),
        "backtest": compact_backtest(bt),
        "earnings_date": earnings,
        "chart": None,
    }
    refresh_price_fields(entry, df)
    if df.index[-1] < md.asof:
        hold_stale_setup(entry, md.asof)
    return entry


# ======================================================================== outputs
def write_outputs(cfg: Config, watchlist: dict[str, Any], prices: dict[str, pd.DataFrame] | None,
                  ledger_summary: dict[str, Any] | None = None) -> None:
    """watchlist.json + charts + dashboards. Chart/dashboard failures never block the JSON."""
    data_dir, reports_dir = cfg.path("data_dir"), cfg.path("reports_dir")
    data_dir.mkdir(parents=True, exist_ok=True)
    if prices:
        chart_dir = reports_dir / "charts"
        try:
            from tradebot.report import render_all_charts
            charts = render_all_charts(watchlist, prices, chart_dir, site_root(cfg))
            for s in watchlist["stocks"]:
                s["chart"] = charts.get(s["ticker"], s.get("chart"))
            keep = {Path(str(s["chart"])).name for s in watchlist["stocks"] if s.get("chart")}
            for png in chart_dir.glob("*.png"):  # drop charts of stocks no longer on the list
                if png.name not in keep:
                    png.unlink(missing_ok=True)
        except Exception as e:
            log.error("charts failed: %s", e)
    write_json(data_dir / "watchlist.json", watchlist)
    render_dashboards(cfg, watchlist, ledger_summary)


def site_root(cfg: Config) -> Path:
    """Folder holding DASHBOARD.md and docs/ (the repo root by default); chart paths are relative to it."""
    return cfg.path("docs_dir").parent


def _ledger_summary(cfg: Config, watchlist: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Scorecard from data/ledger.json, with pending orders re-derived from `watchlist`."""
    from tradebot.ledger import Ledger
    path = cfg.path("data_dir") / "ledger.json"
    if not path.exists() and not watchlist:
        return None
    try:
        led = Ledger.load(path)
    except (OSError, ValueError) as e:
        log.error("ledger unreadable: %s", e)
        return None
    if watchlist:
        led.pending = led.pending_from(watchlist)
    return led.summary()


def render_dashboards(cfg: Config, watchlist: dict[str, Any] | None = None,
                      ledger_summary: dict[str, Any] | None = None) -> bool:
    """DASHBOARD.md (GitHub app) + docs/index.html (Safari / Pages). Never raises."""
    data_dir = cfg.path("data_dir")
    try:
        from tradebot.report import write_dashboards
        wl = watchlist or read_json(data_dir / "watchlist.json", None)
        if not wl:
            return False
        alerts = read_json(data_dir / "alerts.json", None)
        write_dashboards(wl, ledger_summary or _ledger_summary(cfg, wl),
                         alerts if isinstance(alerts, list) else None, site_root(cfg))
        return True
    except Exception as e:
        log.error("dashboards failed: %s", e)
        return False


def write_scan_report(cfg: Config, wl: dict[str, Any], sl: pd.DataFrame, ranked: pd.DataFrame,
                      val: dict[str, Any] | None) -> None:
    """reports/scan_report.md: the full ranking table + validation detail (for the curious)."""
    L = [f"# BuyZone scan — {wl['asof']}", "",
         f"Data: {wl['data_source']} · universe {wl['scan']['universe_total']:,} listings · "
         f"{wl['scan']['in_price_range']:,} priced $1–$10 · {wl['scan']['eligible']:,} passed the "
         f"filters · shortlist {wl['scan']['shortlisted']}", "",
         f"**Market:** {wl['market'].get('summary', '')}", "", "## Method", "", METHOD, "",
         "## Top 10", "",
         "| # | Ticker | Score | Tech | Fund | 1y | Status | Buy zone | Stop | Signal |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for s in wl["stocks"]:
        st = s["setup"]
        zone = (f"{st['zone_low']:.2f}–{st['zone_high']:.2f}" if st.get("zone_low") else "—")
        stop = f"{st['stop']:.2f}" if st.get("stop") else "—"
        fs = s.get("fundamental_score")
        L.append(f"| {s['rank']} | {s['ticker']} | {s['score']:.0f} | {s['technical_score']:.0f} | "
                 f"{'—' if fs is None else f'{fs:.0f}'} | {_fmt_pct(s['metrics'].get('ret_1y_pct'))} | "
                 f"{st['status']} | {zone} | {stop} | {st.get('signal_score') or 0:.0f} |")
    L += ["", "## Shortlist (top 30 by final score)", "",
          "| Rank | Ticker | Score | Tech | Fund | Mom | Trend | RiskAdj | Risk | Liq | Excluded / skipped |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    picks = {s["ticker"] for s in wl["stocks"]}
    skipped = {a["ticker"]: a.get("skipped") for a in wl.get("alternates", [])}
    for i, (t, r) in enumerate(sl.head(30).iterrows(), 1):
        fs = _f(r.get("fundamental_score"))
        why = "✅ pick" if t in picks else (_s(r.get("exclude_reason")) or skipped.get(t) or "")
        L.append(f"| {i} | {t} | {r['score']:.1f} | {r['technical_score']:.1f} | "
                 f"{'—' if fs is None else f'{fs:.0f}'} | " + " | ".join(
                     f"{float(r[k]):.0f}" for k in COMPONENTS) + f" | {why} |")
    L += ["", "## Exclusions", ""]
    for k, n in wl["scan"]["excluded_counts"].items():
        L.append(f"- {k}: {n}")
    if val and val.get("rows"):
        L += ["", "## Walk-forward validation", "", val.get("method", ""), "",
              f"**Verdict:** {val.get('verdict')}", "",
              "| Month-end | Eligible | Picks fwd | All eligible | IWM | Rank IC |",
              "|---|---|---|---|---|---|"]
        for r in val["rows"]:
            L.append(f"| {r['date']} | {r['n_eligible']} | {_fmt_pct(r.get('picks_fwd_pct'))} | "
                     f"{_fmt_pct(r.get('universe_fwd_pct'))} | {_fmt_pct(r.get('iwm_fwd_pct'))} | "
                     f"{'' if r.get('ic') is None else r['ic']} |")
        L += ["", f"Average per month: picks {_fmt_pct(val.get('picks_avg_fwd_pct'))}, all eligible "
              f"{_fmt_pct(val.get('universe_avg_fwd_pct'))}, IWM {_fmt_pct(val.get('iwm_avg_fwd_pct'))}; "
              f"excess t-stat {val.get('excess_tstat')}; top decile "
              f"{_fmt_pct(val.get('top_decile_avg_fwd_pct'))} vs bottom decile "
              f"{_fmt_pct(val.get('bottom_decile_avg_fwd_pct'))}.", ""]
        pat = val.get("patience") or {}
        if pat:
            L += [f"**Entry timing:** {pat.get('note', '')} Buy right away "
                  f"{_fmt_pct(pat.get('buy_now_avg_ret_pct'))} vs follow the alerts "
                  f"{_fmt_pct(pat.get('follow_alerts_avg_ret_pct'))} per pick-month; alerts filled "
                  f"{pat.get('fill_rate_pct')}% of the time.", ""]
        sig = val.get("signals") or {}
        if sig:
            s, r = sig["summary"], sig.get("random") or {}
            kr, kk = _f(r.get("k_realized_mean")), r.get("k")
            fit = (f"; random trials averaged {kr:g} of {kk} trades, the rest didn't fit before "
                   f"their window or the data ended" if kr is not None and kk and kr < kk else "")
            L += [f"**Signal trades (out-of-sample):** {s.get('trades')} trades, win rate "
                  f"{_fmt_pct(100 * (s.get('win_rate') or 0))}, avg {s.get('avg_r', 0) or 0:+.2f}R, "
                  f"profit factor {s.get('profit_factor')}; random timing (same stocks, windows, "
                  f"trade count, stop/target distances and exits, one position at a time) averaged "
                  f"{(r.get('avg_r_mean') or 0):+.2f}R (p={r.get('p_value')}{fit}).", ""]
        L += ["### Caveats", ""] + [f"- {c}" for c in val.get("caveats", [])]
    L += ["", "*Not financial advice. Paper-trade first.*", ""]
    path = cfg.path("reports_dir") / "scan_report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L), encoding="utf-8")


def _fmt_pct(x: Any) -> str:
    v = _f(x)
    return "—" if v is None else f"{v:+.1f}%"


# ======================================================================== eod
def _bar_on(df: pd.DataFrame | None, day: str) -> pd.Series | None:
    """The daily bar dated `day` (searching back from the latest few rows), else None."""
    if df is None or len(df) == 0:
        return None
    for i in range(len(df) - 1, max(len(df) - 6, -1), -1):
        d = df.index[i].date().isoformat()
        if d == day:
            return df.iloc[i]
        if d < day:
            break
    return None


def reconcile_missed_fills(wl: dict[str, Any], prices: dict[str, pd.DataFrame], events: dict[str, Any],
                           ledger: Any, cfg: Config) -> list[str]:
    """Paper limit orders the live watcher missed (skipped cron run, outage): test the session's
    daily bar against the levels that were live during it, before they are recomputed."""
    from tradebot.trade_rules import Bar, planned_orders
    session = str(wl.get("next_session") or "")[:10]
    if not session:
        return []
    sig = cfg.signals
    filled = []
    for s in wl.get("stocks") or []:
        t, setup = s.get("ticker"), s.get("setup") or {}
        row = _bar_on(prices.get(t), session)
        if row is None or ledger.has_open(t) or ledger.traded_on(t, session):
            continue
        levels_asof = str(setup.get("asof") or wl.get("asof") or "")[:10]
        splits = ((events or {}).get(t) or {}).get("splits") or {}
        if any(pd.Timestamp(d).date().isoformat() > levels_asof for d in splits):
            continue   # the old levels are in the pre-split price scale
        orders = planned_orders(setup, None, breakout=False, max_hold=sig.max_hold_days,
                                breakeven_at_r=sig.breakeven_at_r)
        ohlc = [_f(row[k]) for k in ("open", "high", "low", "close")]
        if not orders or None in ohlc:
            continue
        bar = Bar(*ohlc)
        if ledger.fill_order(t, orders[0], bar, session, cfg.backtest.slippage_bps) is not None:
            filled.append(t)
    return filled


def run_eod(cfg: Config, offline: bool = False, notify: bool = True) -> int:
    """After the close: recompute each pick's buy zone for the next session, reconcile the paper
    ledger with the day's bars, refresh charts/dashboards and send the daily digest."""
    data_dir = cfg.path("data_dir")
    wl = read_json(data_dir / "watchlist.json", None)
    if not wl or not wl.get("stocks"):
        log.warning("eod: no watchlist yet; running a full scan instead")
        return run_scan(cfg, offline=offline, notify=notify)
    from tradebot.ledger import Ledger
    ledger = Ledger.load(data_dir / "ledger.json")
    tickers = list(dict.fromkeys([s["ticker"] for s in wl["stocks"]] + ledger.open_tickers()))
    if offline:
        prices, _meta, events, bench, others = _offline_universe(cfg)
        prices = {t: prices[t] for t in tickers if t in prices}
    else:
        from tradebot.data.prices import fetch_history
        prices, events, failed = fetch_history(tickers + [BENCH, *OTHERS], period="2y",
                                               cache_dir=cfg.path("cache_dir") / "prices",
                                               cache_hours=1.0)
        bench = prices.pop(BENCH, None)
        others = {k: prices.pop(k) for k in OTHERS if k in prices}
        if failed:
            log.warning("eod: no data for %s", failed)
    if not prices:
        log.error("eod: no price data; leaving the watchlist unchanged")
        return 1
    for note in ledger.apply_splits(events):
        log.warning("eod: %s", note)
    filled = reconcile_missed_fills(wl, prices, events, ledger, cfg)
    if filled:
        log.info("eod: paper limit orders filled on the daily bar: %s", ", ".join(filled))
    bench_close = bench["close"] if bench is not None else None
    breadth = (wl.get("market") or {}).get("breadth_above_sma50_pct")
    market = market_regime(bench, breadth, others)
    if breadth is not None:
        market["summary"] += " (Breadth from the weekly scan.)"
    asof = max(df.index[-1] for df in prices.values())
    if bench is not None:
        asof = max(asof, bench.index[-1])
    for s in wl["stocks"]:
        df = prices.get(s["ticker"])
        if df is None or len(df) < 30 or df.index[-1] < asof:
            hold_stale_setup(s, asof)
            continue
        setup = build_setup(df, cfg, market["regime"], bench_close, s.get("earnings_date"))
        s["setup"] = setup.to_dict()
        s["position"] = position_for(setup, cfg)
        refresh_price_fields(s, df)
    closed = ledger.update_eod(prices, asof.date().isoformat(), max_hold=cfg.signals.max_hold_days,
                               breakeven_at_r=cfg.signals.breakeven_at_r,
                               slippage_bps=cfg.backtest.slippage_bps)
    wl.update(generated_at=_iso_utc(_utcnow()), asof=asof.date().isoformat(),
              next_session=_next_session(asof), market=market, account=dc.asdict(cfg.account))
    ledger.pending = ledger.pending_from(wl)
    ledger.save(data_dir / "ledger.json")
    summary = ledger.summary({t: float(df["close"].iloc[-1]) for t, df in prices.items()})
    errors = validate_watchlist(clean(wl))
    if errors:
        log.error("eod watchlist failed validation: %s", errors[:5])
        return 1
    write_outputs(cfg, wl, prices, summary)
    log.info("eod %s: %d setups refreshed, %d paper trades closed", asof.date(), len(wl["stocks"]),
             len(closed))
    if notify and cfg.notify.daily_digest:
        try:
            from tradebot.notify import broadcast, build_notifiers, format_digest
            broadcast(format_digest(wl, summary), build_notifiers(cfg))
        except Exception as e:
            log.error("digest notification failed: %s", e)
    return 0


# ======================================================================== backtest / report / status
def run_backtest(cfg: Config, offline: bool = False, max_tickers: int | None = None) -> int:
    """Walk-forward validation + refreshed per-pick backtests (monthly job)."""
    from tradebot.validation import walk_forward
    md = load_market_data(cfg, offline, max_tickers, include_validation=True)
    if md.bench is None or not md.prices:
        log.error("backtest: no data")
        return 1
    regimes = regime_series(md.bench, cohort_breadth(
        md, cfg, breadth_above_sma50(md.prices, md.selection)))
    val = walk_forward(md.prices, md.events, md.meta, md.bench, cfg, regimes=regimes)
    write_json(cfg.path("reports_dir") / "validation.json", val)
    print(val.get("verdict"))
    wl = read_json(cfg.path("data_dir") / "watchlist.json", None)
    if wl and wl.get("stocks") and (wl.get("data_source") == "synthetic") == offline:
        wl["validation"] = compact_validation(val)
        bench_close = md.bench["close"]
        for s in wl["stocks"]:
            df = md.prices.get(s["ticker"])
            if df is not None:
                s["backtest"] = compact_backtest(backtest_ticker(df, cfg, s["ticker"], bench_close,
                                                                 regimes))
        write_json(cfg.path("data_dir") / "watchlist.json", wl)
        render_dashboards(cfg, wl)
    return 0


def run_report(cfg: Config) -> int:
    wl = read_json(cfg.path("data_dir") / "watchlist.json", None)
    if not wl:
        print("No data/watchlist.json yet: run `python -m tradebot scan` first.")
        return 1
    if not render_dashboards(cfg, wl):
        return 1
    print(f"Dashboards updated: {site_root(cfg) / 'DASHBOARD.md'} and {cfg.path('docs_dir') / 'index.html'}")
    return 0


STATUS_TEXT = {WAITING: "waiting for pullback", IN_ZONE: "IN BUY ZONE", BELOW_ZONE: "below zone",
               EXTENDED: "extended (don't chase)", INVALIDATED: "invalidated", NO_SETUP: "no setup"}


def print_status(cfg: Config) -> int:
    wl = read_json(cfg.path("data_dir") / "watchlist.json", None)
    if not wl:
        print("No data/watchlist.json yet: run `python -m tradebot scan` first.")
        return 1
    m = wl.get("market") or {}
    print(f"BuyZone watchlist as of {wl.get('asof')} (levels for {wl.get('next_session')}) · "
          f"source: {wl.get('data_source')}")
    print(f"Market: {m.get('label')} — {m.get('summary', '')}")
    print(f"{'#':>2} {'Ticker':<6} {'Close':>7} {'Score':>5}  {'Buy zone':<13} {'Stop':>6} "
          f"{'Dist':>6}  {'Sig':>3}  Status")
    for s in wl.get("stocks", []):
        st = s.get("setup") or {}
        zone = (f"{st['zone_low']:.2f}-{st['zone_high']:.2f}" if st.get("zone_low") else "-")
        stop = f"{st['stop']:.2f}" if st.get("stop") else "-"
        dist = st.get("distance_to_zone_pct")
        dist_s = "-" if dist is None else f"{dist:+.1f}%"
        flag = "*" if st.get("tradeable") else " "
        print(f"{s['rank']:>2} {s['ticker']:<6} {s['last_close']:>7.2f} {s['score']:>5.0f}  "
              f"{zone:<13} {stop:>6} {dist_s:>6}  {st.get('signal_score') or 0:>3.0f}{flag} "
              f"{STATUS_TEXT.get(st.get('status'), st.get('status'))}")
    print("* = alert-eligible setup (score, trend, market and reward:risk gates passed)")
    v = wl.get("validation") or {}
    if v.get("note"):
        print(f"Walk-forward: {v['note']}")
    return 0
