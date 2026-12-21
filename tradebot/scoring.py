"""Stock ranking: hard filters, technical factors, fundamentals, composite score.

Everything here is *causal*: `hard_filter` and `compute_factors` only look at the frame they are
given, so the walk-forward validator can call them on history truncated at any past date.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from tradebot import indicators as ind
from tradebot.config import Config
from tradebot.data.prices import reverse_splits

# component -> [(factor, direction)], direction +1 = higher is better
COMPONENTS: dict[str, list[tuple[str, int]]] = {
    "momentum": [("ret_12_1", 1), ("ret_6_1", 1), ("resid_mom", 1), ("high_52w_prox", 1)],
    "trend": [("trend_r2", 1), ("clenow", 1), ("fip", 1), ("sma_align", 1)],
    "risk_adjusted": [("sharpe", 1), ("max_dd", 1), ("ulcer", -1)],
    "risk": [("vol_ann", -1), ("max_effect", -1), ("gap_freq", -1)],
    "liquidity": [("log_dollar_vol", 1), ("updown_vol", 1)],
}
FUNDAMENTAL_FACTORS: list[tuple[str, int]] = [
    ("operatingMargins", 1), ("returnOnAssets", 1), ("revenueGrowth", 1), ("cash_to_debt", 1),
    ("cash_runway_years", 1), ("share_change_1y_pct", -1), ("shortPercentOfFloat", -1),
    ("heldPercentInstitutions", 1),
]
MISSING_RANK = 0.4  # unknown data is treated as slightly below average


# ---------------------------------------------------------------- filters
def hard_filter(df: pd.DataFrame, cfg: Config, events: dict | None = None,
                asof: pd.Timestamp | None = None, max_price: float | None = None,
                price: float | None = None, div_factor: Any = None) -> str | None:
    """Reason a stock is ineligible on the last bar of `df` (None = eligible).

    `price` overrides the (split-adjusted) last close for the price-band check; the walk-forward
    passes the price that actually traded on that day. `div_factor` (one value per row of `df`,
    see `prices.dividend_factor`) undoes the dividend adjustment in the dollar-volume check.
    """
    u, s = cfg.universe, cfg.scan
    if len(df) < u.min_history_days + 1:
        return "less than 1 year of trading history"
    last = df.index[-1]
    asof = asof if asof is not None else last
    if (asof - last).days > 7:
        return "stale data (halted or delisted?)"
    if int((df.index > last - pd.Timedelta(days=365)).sum()) < u.min_history_days:
        return "too many missing days in the last year"
    close = float(df["close"].iloc[-1]) if price is None else float(price)
    hi = u.max_price if max_price is None else max_price
    if not (u.min_price <= close <= hi):
        return f"price ${close:.2f} outside ${u.min_price:g}-${hi:g}"
    recent = df.iloc[-60:]
    dollars = recent["close"] * recent["volume"]
    if div_factor is not None:
        dollars = dollars / np.asarray(div_factor, dtype=float)[-len(recent):]
    dv = float(dollars.median())
    if dv < u.min_dollar_volume:
        return f"illiquid: median $ volume ${dv / 1e6:.2f}M < ${u.min_dollar_volume / 1e6:.1f}M"
    zero = int((recent["volume"] <= 0).sum())
    if zero > u.max_zero_volume_days:
        return f"{zero} zero-volume days in the last 60 sessions"
    rs = reverse_splits(events, last, s.reverse_split_lookback_days)
    if rs:
        d, ratio = rs[-1]
        return f"reverse split 1:{round(1 / ratio):g} on {d}"
    last20 = df.iloc[-21:]
    lr = np.diff(np.log(last20["close"].to_numpy()))
    vol20 = float(np.std(lr, ddof=1) * math.sqrt(252)) if len(lr) > 2 else math.nan
    rng20 = float(last20["high"].max() / last20["low"].min() - 1)
    if vol20 < s.pinned_max_vol and rng20 < s.pinned_max_range:
        return "price pinned (pending merger/buyout?)"
    c6 = df["close"].iloc[-127:].to_numpy()
    if len(c6) > 1 and float(np.max(c6[1:] / c6[:-1] - 1)) > s.max_single_day_gain:
        return f"one-day spike > {s.max_single_day_gain:.0%} in the last 6 months (pump/news risk)"
    return None


# ---------------------------------------------------------------- factors
def compute_factors(df: pd.DataFrame, bench_close: pd.Series | None = None, lookback: int = 252
                    ) -> dict[str, float]:
    """Raw factor values on the last bar of `df` (needs >= lookback + 1 bars)."""
    c = df["close"].to_numpy(dtype=float)
    h = df["high"].to_numpy(dtype=float)
    o = df["open"].to_numpy(dtype=float)
    v = df["volume"].to_numpy(dtype=float)
    n = len(c)
    t = n - 1
    nan = math.nan
    f: dict[str, float] = {}
    L = min(lookback, t)

    def ret(a: int, b: int) -> float:  # close[t-a] / close[t-b] - 1
        return c[t - a] / c[t - b] - 1 if t - b >= 0 else nan

    f["ret_1y"] = ret(0, L)
    f["ret_12_1"] = ret(21, L)
    f["ret_6_1"] = ret(21, 126)
    f["ret_6m"] = ret(0, 126)
    f["ret_3m"] = ret(0, 63)
    f["ret_1m"] = ret(0, 21)
    hi52 = float(np.max(h[t - L + 1:]))
    f["high_52w_prox"] = c[t] / hi52
    f["pct_from_52w_high"] = (c[t] / hi52 - 1) * 100

    lr = pd.Series(np.diff(np.log(c[t - L:])), index=df.index[t - L + 1:])
    f["beta"] = nan
    f["resid_mom"] = nan
    if bench_close is not None and len(bench_close) > 30:
        br = np.log(bench_close).diff()
        beta, _ = ind.beta_and_residuals(lr, br)
        f["beta"] = beta
        if np.isfinite(beta):
            # Market-neutral (beta-adjusted) return, skipping the last month (Blitz et al. 2011)
            pair = pd.concat([lr, br], axis=1, join="inner").dropna()
            idio = (pair.iloc[:, 0] - beta * pair.iloc[:, 1]).iloc[:-21]
            sd = float(idio.std())
            if len(idio) > 40 and sd > 0:
                f["resid_mom"] = float(idio.mean() / sd * math.sqrt(252))
        b = bench_close.reindex(df.index).ffill()
        if len(b) > 64 and np.isfinite(b.iloc[-64]):
            f["rs_3m"] = f["ret_3m"] - (float(b.iloc[-1] / b.iloc[-64]) - 1)

    logc = pd.Series(np.log(c[t - L:]))
    slope, r2 = ind.linreg_trend(logc)
    f["trend_r2"] = math.copysign(r2, slope) if np.isfinite(slope) else nan
    s126, r126 = ind.linreg_trend(pd.Series(np.log(c[max(0, t - 125):])))
    f["clenow"] = (math.exp(s126) - 1) * r126 if np.isfinite(s126) else nan
    # Frog-in-the-pan: share of up days minus down days (continuous, not jumpy, gains score high)
    f["fip"] = float((lr > 0).mean() - (lr < 0).mean())
    closes = pd.Series(c)
    sma50 = closes.rolling(50).mean().to_numpy()
    sma200 = closes.rolling(200).mean().to_numpy()
    if n > 220:
        f["sma_align"] = float(np.mean([c[t] > sma50[t], sma50[t] > sma200[t],
                                        sma200[t] > sma200[t - 20], c[t] > sma200[t]]))
        f["above_sma200"] = float(c[t] > sma200[t])
        f["sma50"], f["sma200"] = float(sma50[t]), float(sma200[t])
    else:
        f["sma_align"] = f["above_sma200"] = nan

    f["sharpe"] = ind.sharpe(lr)
    win_c = pd.Series(c[t - L:])
    f["max_dd"] = ind.max_drawdown(win_c)
    f["ulcer"] = ind.ulcer_index(win_c)
    f["vol_ann"] = float(lr.std() * math.sqrt(252))
    simple = np.exp(lr.to_numpy()[-21:]) - 1
    f["max_effect"] = float(np.mean(np.sort(simple)[-5:])) if len(simple) >= 5 else nan
    gaps = np.abs(o[t - L + 1:] / c[t - L:t] - 1)
    f["gap_freq"] = float(np.mean(gaps > 0.05))
    f["n_gaps_5pct"] = float(np.sum(gaps > 0.05))
    dv = c[-60:] * v[-60:]
    f["dollar_vol_med"] = float(np.median(dv))
    f["log_dollar_vol"] = math.log(max(f["dollar_vol_med"], 1.0))
    chg = np.diff(c[-51:])
    vv = v[-50:]
    up, down = float(vv[chg > 0].sum()), float(vv[chg < 0].sum())
    f["updown_vol"] = up / down if down > 0 else nan
    f["max_1d_gain_6m"] = float(np.max(c[-126:] / c[-127:-1] - 1)) if n > 127 else nan
    f["close"] = float(c[t])
    return f


def pct_rank(s: pd.Series, direction: int) -> pd.Series:
    r = s.rank(pct=True, method="average", na_option="keep")
    return r if direction > 0 else (1.0 - r + 1.0 / max(s.notna().sum(), 1))


def score_technical(factors: pd.DataFrame, weights: dict[str, float]) -> pd.DataFrame:
    """Cross-sectional percentile scores (0-100) per component and overall."""
    out = pd.DataFrame(index=factors.index)
    for comp, items in COMPONENTS.items():
        ranks = pd.concat([pct_rank(factors[f], d) for f, d in items if f in factors], axis=1)
        out[comp] = (ranks.mean(axis=1, skipna=True).fillna(MISSING_RANK) * 100).round(2)
    total_w = sum(weights.get(k, 0) for k in COMPONENTS) or 1.0
    out["technical_score"] = sum(out[k] * weights.get(k, 0) for k in COMPONENTS) / total_w
    return out


# ---------------------------------------------------------------- fundamentals
def fundamental_inputs(info: dict[str, Any]) -> dict[str, float | None]:
    def g(k: str) -> float | None:
        v = info.get(k)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return v if math.isfinite(v) else None

    cash, debt, ocf = g("totalCash"), g("totalDebt"), g("operatingCashflow")
    out = {k: g(k) for k, _ in FUNDAMENTAL_FACTORS if k in info}
    out["cash_to_debt"] = (cash / max(debt or 0.0, 1e6)) if cash is not None else None
    if ocf is not None and cash is not None:
        out["cash_runway_years"] = 10.0 if ocf >= 0 else min(cash / -ocf, 10.0)
    else:
        out["cash_runway_years"] = None
    out["share_change_1y_pct"] = g("share_change_1y_pct")
    return out


def score_fundamentals(funda: dict[str, dict[str, Any]], tickers: list[str]) -> pd.DataFrame:
    rows = {t: fundamental_inputs(funda.get(t) or {}) for t in tickers}
    df = pd.DataFrame.from_dict(rows, orient="index").reindex(tickers)
    ranks = []
    for f, d in FUNDAMENTAL_FACTORS:
        col = df[f] if f in df else pd.Series(np.nan, index=df.index)
        ranks.append(pct_rank(pd.to_numeric(col, errors="coerce"), d).fillna(MISSING_RANK))
    score = pd.concat(ranks, axis=1).mean(axis=1) * 100
    has_any = df.notna().sum(axis=1) >= 3
    out = pd.DataFrame({"fundamental_score": score.where(has_any)}, index=df.index)
    return out.join(df)


def fundamental_flags(info: dict[str, Any], cfg: Config) -> tuple[list[str], list[str], str | None]:
    """(highlights, flags, exclusion reason) from a ticker's fundamentals."""
    x = fundamental_inputs(info)
    hi, fl = [], []
    excl = None
    if info.get("is_fund"):
        excl = "fund (closed-end or ETF), not an operating company"
    elif info.get("industry") in cfg.universe.exclude_industries:
        excl = f"excluded industry ({info['industry']})"
    dil = x.get("share_change_1y_pct")
    if dil is not None:
        if dil > cfg.scan.max_dilution_pct:
            excl = excl or f"share count +{dil:.0f}% in a year (serial dilution)"
        elif dil > 20:
            fl.append(f"Dilution: shares +{dil:.0f}% in 1y")
        elif dil < -2:
            hi.append(f"Buying back stock ({dil:.0f}% shares in 1y)")
    run = x.get("cash_runway_years")
    if run is not None and run < 10:
        if run < cfg.scan.min_cash_runway_years:
            excl = excl or f"cash runway ~{run * 12:.0f} months (financing risk)"
        elif run < 1.5:
            fl.append(f"Burning cash: ~{run * 12:.0f} months of runway")
    om = x.get("operatingMargins")
    if om is not None and om > 0.05:
        hi.append(f"Profitable (operating margin {om:.0%})")
    rg = x.get("revenueGrowth")
    if rg is not None:
        if rg > 0.15:
            hi.append(f"Revenue growing {rg:+.0%} y/y")
        elif rg < -0.15:
            fl.append(f"Revenue shrinking {rg:+.0%} y/y")
    ctd = x.get("cash_to_debt")
    if ctd is not None and ctd > 1.5 and (info.get("totalCash") or 0) > 0:
        hi.append("More cash than debt")
    si = x.get("shortPercentOfFloat")
    if si is not None and si > 0.15:
        fl.append(f"High short interest ({si:.0%} of float)")
    inst = x.get("heldPercentInstitutions")
    if inst is not None and inst > 0.5:
        hi.append(f"Institutions own {inst:.0%}")
    return hi, fl, excl


# ---------------------------------------------------------------- narrative
def technical_notes(f: dict[str, float], ranks: pd.Series | None = None) -> tuple[list[str], list[str]]:
    hi, fl = [], []
    r1 = f.get("ret_1y")
    if r1 is not None and np.isfinite(r1):
        pct = f"; top {100 - ranks['momentum']:.0f}% momentum" if ranks is not None else ""
        hi.append(f"{r1:+.0%} over the last year{pct}")
    tr = f.get("trend_r2")
    if tr is not None and tr > 0.6:
        hi.append(f"Smooth, steady trend (R² {tr:.2f})")
    if f.get("sma_align") == 1.0:
        hi.append("Above rising 50- and 200-day averages")
    ud = f.get("updown_vol")
    if ud is not None and np.isfinite(ud) and ud > 1.25:
        hi.append(f"Accumulation: up-day volume {ud:.1f}× down-day volume")
    p52 = f.get("pct_from_52w_high")
    if p52 is not None and p52 > -5:
        hi.append("Within 5% of its 52-week high")
    g = f.get("n_gaps_5pct")
    if g is not None and g >= 12:
        fl.append(f"Gappy: {g:.0f} overnight gaps >5% in a year")
    mx = f.get("max_1d_gain_6m")
    if mx is not None and np.isfinite(mx) and mx > 0.4:
        fl.append(f"News spike: +{mx:.0%} in one day within 6 months")
    vol = f.get("vol_ann")
    if vol is not None and vol > 0.8:
        fl.append(f"Very volatile ({vol:.0%} annualised)")
    if f.get("close", 99) < 2:
        fl.append("Under $2: wider spreads, use limit orders")
    dd = f.get("max_dd")
    if dd is not None and dd < -0.45:
        fl.append(f"Deep drawdown in the last year ({dd:.0%})")
    return hi, fl
