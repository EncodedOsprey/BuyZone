"""Pick the final top-N from a ranked table with diversification + hysteresis; market regime."""
from __future__ import annotations

import math
from typing import Any, Mapping

import numpy as np
import pandas as pd

from tradebot.config import Config, UniverseCfg
from tradebot.data.prices import dividend_factor, split_factors
from tradebot.schema import RISK_NEUTRAL, RISK_OFF, RISK_ON


def returns_matrix(prices: dict[str, pd.DataFrame], tickers: list[str], days: int = 126,
                   asof: pd.Timestamp | None = None) -> pd.DataFrame:
    cols = {}
    for t in tickers:
        df = prices.get(t)
        if df is None or df.empty:
            continue
        c = df["close"] if asof is None else df["close"].loc[:asof]
        cols[t] = np.log(c).diff().iloc[-days:]
    return pd.DataFrame(cols)


def shortlist(ranked: pd.DataFrame, cfg: Config, current: list[str] | None = None) -> list[str]:
    """Names that go on to the diversified selection (and, live, the fundamentals check).

    Shared by the live scan and the walk-forward so both use the same order: names below their
    200-day average are removed first (when `require_above_sma200`), then the best
    `shortlist_size` technical ranks are taken, plus current picks still ranked within
    `keep_rank` of that pool (hysteresis). `ranked` is sorted best-first.
    """
    s = cfg.scan
    pool = ranked
    if s.require_above_sma200 and "above_sma200" in ranked:
        pool = ranked[ranked["above_sma200"] != 0]
    short = list(pool.index[:s.shortlist_size])
    keep = set(pool.index[:s.keep_rank])
    for t in current or []:
        if t in keep and t not in short:
            short.append(t)
    return short


def select_top(ranked: pd.DataFrame, rets: pd.DataFrame, cfg: Config,
               current: list[str] | None = None, top_n: int | None = None
               ) -> tuple[list[str], dict[str, str]]:
    """Greedy diversified selection.

    `ranked` is sorted best-first with columns sector, industry and (optionally) above_sma200,
    exclude_reason. Current picks ranked within `keep_rank` are kept first (hysteresis), so the
    watchlist doesn't churn on small score changes. Returns (picks, {ticker: skip reason}).
    """
    s = cfg.scan
    top_n = top_n or s.top_n
    skipped: dict[str, str] = {}
    picks: list[str] = []
    sectors: dict[str, int] = {}
    industries: dict[str, int] = {}
    corr = rets.corr(min_periods=60) if not rets.empty else pd.DataFrame()

    def blocked(t: str) -> str | None:
        row = ranked.loc[t]
        reason = row.get("exclude_reason")
        if isinstance(reason, str) and reason:
            return reason
        if s.require_above_sma200 and row.get("above_sma200") == 0:
            return "below its 200-day average (long-term downtrend)"
        sec, indus = str(row.get("sector") or "Unknown"), str(row.get("industry") or "Unknown")
        if sec != "Unknown" and sectors.get(sec, 0) >= s.max_per_sector:
            return f"sector cap ({sec})"
        if indus != "Unknown" and industries.get(indus, 0) >= s.max_per_industry:
            return f"industry cap ({indus})"
        if t in corr.index:
            for p in picks:
                if p in corr.columns:
                    rho = corr.at[t, p]
                    if rho is not None and math.isfinite(rho) and rho > s.max_correlation:
                        return f"moves with {p} (correlation {rho:.2f})"
        return None

    def take(t: str) -> None:
        row = ranked.loc[t]
        picks.append(t)
        sec, indus = str(row.get("sector") or "Unknown"), str(row.get("industry") or "Unknown")
        sectors[sec] = sectors.get(sec, 0) + 1
        industries[indus] = industries.get(indus, 0) + 1

    order = list(ranked.index)
    position = {t: i + 1 for i, t in enumerate(order)}
    keep = [t for t in (current or []) if t in position and position[t] <= s.keep_rank]
    for t in sorted(keep, key=position.get):
        if len(picks) < top_n and blocked(t) is None:
            take(t)
    for t in order:
        if len(picks) >= top_n:
            break
        if t in picks:
            continue
        why = blocked(t)
        if why is None:
            take(t)
        else:
            skipped[t] = why
    if len(picks) < top_n:  # thin pool: relax the diversification caps, never the hard rules
        for t in order:
            if len(picks) >= top_n:
                break
            row = ranked.loc[t]
            reason = row.get("exclude_reason")
            if t in picks or (isinstance(reason, str) and reason) or (
                    s.require_above_sma200 and row.get("above_sma200") == 0):
                continue
            take(t)
            skipped.pop(t, None)
    picks.sort(key=position.get)
    return picks, skipped


def classify_regime(above200: bool, above50: bool, breadth_pct: float | None) -> str:
    br = 50.0 if breadth_pct is None or not math.isfinite(breadth_pct) else breadth_pct
    if above200 and above50 and br >= 50:
        return RISK_ON
    if not above200 and (not above50 or br < 40):
        return RISK_OFF
    return RISK_NEUTRAL


def regime_series(bench: pd.DataFrame | None, breadth: pd.Series | None = None) -> pd.Series:
    """Daily market regime (same rule as `market_regime`) for backtests."""
    if bench is None or bench.empty:
        return pd.Series(dtype=object)
    c = bench["close"]
    s50, s200 = c.rolling(50).mean(), c.rolling(200).mean()
    br = breadth.reindex(c.index).ffill() if breadth is not None else pd.Series(np.nan, index=c.index)
    out = [classify_regime(bool(ci > b2), bool(ci > b5), float(bi)) if np.isfinite(b2) else RISK_NEUTRAL
           for ci, b5, b2, bi in zip(c, s50, s200, br)]
    return pd.Series(out, index=c.index)


def universe_membership(prices: dict[str, pd.DataFrame], events: dict[str, dict] | None,
                        meta: pd.DataFrame | None, u: UniverseCfg) -> dict[str, pd.Series]:
    """Daily membership of the live universe, per ticker (boolean Series on its own bars).

    A stock is a member on a day when the price that actually traded (later splits and
    dividends undone) was within [min_price, max_price] and its estimated market cap then
    (today's, scaled by the price change) was at least min_market_cap. Listing-level rules
    (common stock, exchange, ...) are today's. Use with `breadth_series`.
    """
    mcaps = meta["market_cap"] if meta is not None and "market_cap" in meta else None
    out: dict[str, pd.Series] = {}
    for t, df in prices.items():
        if df is None or df.empty:
            continue
        ev = (events or {}).get(t) or {}
        close = df["close"].to_numpy(dtype=float)
        if ev.get("dividends"):
            close = close / dividend_factor(df["close"], ev["dividends"]).to_numpy()
        traded = close * split_factors(df.index, ev.get("splits")) if ev.get("splits") else close
        ok = (traded >= u.min_price) & (traded <= u.max_price)
        mc = _as_float(mcaps.get(t)) if mcaps is not None else None
        if mc is not None and mc > 0 and close[-1] > 0:
            ok &= mc * close / close[-1] >= u.min_market_cap
        out[t] = pd.Series(ok, index=df.index)
    return out


def _as_float(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def breadth_series(prices: dict[str, pd.DataFrame], tickers: list[str],
                   members: Mapping[str, pd.Series] | None = None) -> pd.Series:
    """% of `tickers` closing above their own 50-day average, per day.

    `members` (ticker -> daily boolean mask, e.g. `universe_membership` or a date x ticker
    DataFrame) limits each day to that day's cohort; tickers without a mask are left out.
    """
    cols = []
    for t in tickers:
        df = prices.get(t)
        if df is None or len(df) < 50:
            continue
        c = df["close"]
        sma = c.rolling(50, min_periods=50).mean().to_numpy()
        ok = np.isfinite(sma)
        if members is not None:
            m = members.get(t)
            if m is None:
                continue
            m = m.reindex(c.index, fill_value=False)
            if m.dtype != bool:
                m = m.astype("boolean").fillna(False)
            ok &= m.to_numpy(dtype=bool)
        cols.append((c.index, ok, (c.to_numpy() > sma) & ok))
    if not cols:
        return pd.Series(dtype=float)
    idx = cols[0][0]
    for ix, _, _ in cols[1:]:
        if not ix.equals(idx):
            idx = idx.union(ix)
    n, above = np.zeros(len(idx)), np.zeros(len(idx))
    for ix, ok, up in cols:
        pos = slice(None) if ix.equals(idx) else idx.get_indexer(ix)
        n[pos] += ok
        above[pos] += up
    pct = np.full(len(idx), np.nan)
    np.divide(100.0 * above, n, out=pct, where=n > 0)
    return pd.Series(pct, index=idx).dropna()


def market_regime(bench: pd.DataFrame | None, breadth_pct: float | None,
                  others: dict[str, pd.DataFrame] | None = None) -> dict:
    """Small-cap market regime from IWM trend + breadth of the scanned universe."""
    out = {"regime": RISK_NEUTRAL, "label": "Neutral", "summary": "", "breadth_above_sma50_pct":
           None if breadth_pct is None else round(breadth_pct, 1), "benchmarks": {}}
    for name, df in {"IWM": bench, **(others or {})}.items():
        if df is None or len(df) < 210:
            continue
        c = df["close"]
        out["benchmarks"][name] = {
            "close": float(c.iloc[-1]), "sma50": float(c.rolling(50).mean().iloc[-1]),
            "sma200": float(c.rolling(200).mean().iloc[-1]),
            "ret_1m_pct": float((c.iloc[-1] / c.iloc[-22] - 1) * 100),
            "ret_3m_pct": float((c.iloc[-1] / c.iloc[-64] - 1) * 100),
        }
    b = out["benchmarks"].get("IWM")
    if not b:
        out["summary"] = "Benchmark data unavailable; treating the market as neutral."
        return out
    above200, above50 = b["close"] > b["sma200"], b["close"] > b["sma50"]
    out["regime"] = classify_regime(above200, above50, breadth_pct)
    out["label"] = {RISK_ON: "Risk-on", RISK_NEUTRAL: "Neutral", RISK_OFF: "Risk-off"}[out["regime"]]
    parts = [f"Small caps (IWM) are {'above' if above50 else 'below'} their 50-day and "
             f"{'above' if above200 else 'below'} their 200-day average"]
    if breadth_pct is not None:
        parts.append(f"{breadth_pct:.0f}% of scanned stocks are above their 50-day")
    tail = {RISK_ON: "Conditions favour buying pullbacks.",
            RISK_NEUTRAL: "Mixed conditions: be selective and size down.",
            RISK_OFF: "Risk-off: new buy alerts are paused until conditions improve."}
    out["summary"] = "; ".join(parts) + ". " + tail[out["regime"]]
    return out


def breadth_above_sma50(prices: dict[str, pd.DataFrame], tickers: list[str],
                        asof: pd.Timestamp | None = None) -> float | None:
    above = total = 0
    for t in tickers:
        df = prices.get(t)
        if df is None:
            continue
        c = df["close"] if asof is None else df["close"].loc[:asof]
        if len(c) < 50:
            continue
        total += 1
        above += int(c.iloc[-1] > c.iloc[-50:].mean())
    return 100.0 * above / total if total else None
