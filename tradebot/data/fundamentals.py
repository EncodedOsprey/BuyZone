"""Company fundamentals for the shortlist (yfinance `Ticker.info`, share-count history, earnings date)."""
from __future__ import annotations

import datetime as dt
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import pandas as pd

log = logging.getLogger(__name__)

# Yahoo lists many closed-end funds as EQUITY under names like "... Dividend Trust", so the name
# filter misses them; their profile says what they are ("a closed ended equity mutual fund").
FUND_RE = re.compile(r"\bclosed[- ]end(?:ed)?\b[^.]{0,80}?\bfund\b|\bexchange[- ]traded (?:fund|note)s?\b"
                     r"|\bmutual fund\b|\bunit investment trust\b|\binterval fund\b", re.I)
FUND_QUOTE_TYPES = {"ETF", "MUTUALFUND", "CLOSEDENDFUND", "MONEYMARKET"}


def looks_like_fund(info: dict[str, Any]) -> bool:
    """A fund rather than a company's stock. Business development companies are operating
    lenders, so they stay even when described as closed-end investment companies."""
    if str(info.get("quoteType") or "").upper() in FUND_QUOTE_TYPES or info.get("legalType"):
        return True
    text = str(info.get("longBusinessSummary") or "")
    return bool(FUND_RE.search(text)) and "business development compan" not in text.lower()

INFO_FIELDS = [
    "longName", "shortName", "sector", "industry", "country", "marketCap", "enterpriseValue",
    "sharesOutstanding", "floatShares", "shortPercentOfFloat", "shortRatio",
    "heldPercentInstitutions", "heldPercentInsiders", "profitMargins", "operatingMargins",
    "grossMargins", "returnOnAssets", "returnOnEquity", "revenueGrowth", "earningsGrowth",
    "totalRevenue", "totalCash", "totalDebt", "freeCashflow", "operatingCashflow", "currentRatio",
    "debtToEquity", "trailingPE", "forwardPE", "priceToSalesTrailing12Months", "priceToBook",
    "beta", "recommendationMean", "numberOfAnalystOpinions", "targetMeanPrice", "quoteType",
]


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def share_change_pct(shares: pd.Series | None, window_days: int = 365) -> float | None:
    """% change in shares outstanding over ~1 year, robust to Yahoo's noisy share-count series."""
    if shares is None or len(shares) < 2:
        return None
    s = pd.to_numeric(pd.Series(shares), errors="coerce").dropna()
    s = s[s > 0]
    if len(s) < 2:
        return None
    idx = pd.DatetimeIndex(pd.to_datetime(s.index))
    s.index = idx.tz_localize(None) if idx.tz is not None else idx
    s = s.sort_index()
    s = s[s.index >= s.index[-1] - pd.Timedelta(days=window_days + 30)]
    med = s.median()
    s = s[(s > med / 3) & (s < med * 3)]  # drop obvious unit/scale glitches
    if len(s) < 2 or (s.index[-1] - s.index[0]).days < 120:
        return None
    first = s[s.index <= s.index[0] + pd.Timedelta(days=45)].median()
    last = s[s.index >= s.index[-1] - pd.Timedelta(days=30)].median()
    return float((last / first - 1) * 100) if first > 0 else None


def next_earnings_date(tk: Any, today: dt.date) -> str | None:
    try:
        cal = tk.calendar
        dates = cal.get("Earnings Date") if isinstance(cal, dict) else None
        future = sorted(d for d in (dates or []) if isinstance(d, dt.date) and d >= today)
        if future:
            return future[0].isoformat()
    except Exception as e:
        log.debug("calendar failed: %s", e)
    try:
        ed = tk.get_earnings_dates(limit=8)
        if ed is not None and len(ed):
            idx = pd.DatetimeIndex(ed.index)
            days = sorted({d.date() for d in idx if d.date() >= today})
            if days:
                return days[0].isoformat()
    except Exception as e:
        log.debug("earnings dates failed: %s", e)
    return None


def fetch_one(ticker: str, today: dt.date, factory: Callable[[str], Any] | None = None) -> dict:
    if factory is None:
        import yfinance as yf
        factory = yf.Ticker
    tk = factory(ticker)
    out: dict[str, Any] = {}
    try:
        info = tk.info or {}
    except Exception as e:
        info = {}
        out["error"] = f"info: {e}"
    for k in INFO_FIELDS:
        v = info.get(k)
        out[k] = v if isinstance(v, str) or v is None else _f(v)
    out["is_fund"] = looks_like_fund(info)
    try:
        sh = tk.get_shares_full(start=(today - dt.timedelta(days=430)).isoformat())
        out["share_change_1y_pct"] = share_change_pct(sh)
    except Exception as e:
        out["share_change_1y_pct"] = None
        log.debug("%s shares failed: %s", ticker, e)
    out["earnings_date"] = next_earnings_date(tk, today)
    return out


def fetch_fundamentals(tickers: list[str], today: dt.date | None = None, max_workers: int = 4,
                       factory: Callable[[str], Any] | None = None) -> dict[str, dict]:
    today = today or dt.date.today()
    results: dict[str, dict] = {}

    def job(t: str) -> tuple[str, dict]:
        try:
            return t, fetch_one(t, today, factory)
        except Exception as e:  # never let one ticker kill the scan
            return t, {"error": str(e)}

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for t, d in ex.map(job, tickers):
            results[t] = d
    ok = sum(1 for d in results.values() if d.get("marketCap") or d.get("totalRevenue"))
    log.info("fundamentals: %d/%d tickers with data", ok, len(tickers))
    return results
