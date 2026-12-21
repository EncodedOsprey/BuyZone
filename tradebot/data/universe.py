"""The tradeable universe: US-listed common stocks with price, market cap, sector and industry.

Source chain (first that works wins):
1. Nasdaq stock screener API (all NASDAQ / NYSE / AMEX listings, includes sector + industry)
2. Yahoo Finance equity screener via yfinance (price/market-cap filtered server-side)
3. The last universe that loaded successfully (`data/universe.csv`)
"""
from __future__ import annotations

import logging
import math
import re
import time
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from tradebot.config import UniverseCfg

log = logging.getLogger(__name__)

NASDAQ_URL = "https://api.nasdaq.com/api/screener/stocks"
BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.nasdaq.com",
    "Referer": "https://www.nasdaq.com/",
}
COLUMNS = ["name", "exchange", "sector", "industry", "last_price", "market_cap", "volume",
           "country", "ipo_year"]
YAHOO_EXCHANGES = {"NMS": "NASDAQ", "NGM": "NASDAQ", "NCM": "NASDAQ", "NYQ": "NYSE", "ASE": "AMEX"}
SYMBOL_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z])?$")


def _num(x: Any) -> float:
    if x is None:
        return math.nan
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).strip().replace("$", "").replace(",", "").replace("%", "")
    if s in ("", "NA", "N/A", "--", "None", "null"):
        return math.nan
    try:
        return float(s)
    except ValueError:
        return math.nan


def normalize_symbol(sym: str) -> str:
    """Nasdaq uses BRK/B, Yahoo uses BRK-B."""
    return str(sym).strip().upper().replace("/", "-").replace(".", "-")


def parse_nasdaq_rows(rows: list[dict], exchange: str) -> pd.DataFrame:
    recs = []
    for r in rows or []:
        sym = str(r.get("symbol") or "").strip()
        if not sym:
            continue
        recs.append({
            "ticker": normalize_symbol(sym),
            "raw_symbol": sym,
            "name": str(r.get("name") or "").strip(),
            "exchange": exchange,
            "sector": (str(r.get("sector") or "").strip() or "Unknown"),
            "industry": (str(r.get("industry") or "").strip() or "Unknown"),
            "last_price": _num(r.get("lastsale")),
            "market_cap": _num(r.get("marketCap")),
            "volume": _num(r.get("volume")),
            "country": str(r.get("country") or "").strip(),
            "ipo_year": _num(r.get("ipoyear")),
        })
    df = pd.DataFrame(recs, columns=["ticker", "raw_symbol"] + COLUMNS)
    return df.drop_duplicates("ticker").set_index("ticker")


def _nasdaq_rows(payload: dict) -> list[dict]:
    data = (payload or {}).get("data") or {}
    rows = data.get("rows")
    if rows is None:
        rows = (data.get("table") or {}).get("rows")
    return rows or []


def fetch_nasdaq(get_json: Callable[[str, dict], dict] | None = None, retries: int = 3) -> pd.DataFrame:
    """All NASDAQ/NYSE/AMEX listings from the Nasdaq screener (one request per exchange)."""
    get_json = get_json or _http_get_json
    frames = []
    for exch in ("nasdaq", "nyse", "amex"):
        params = {"tableonly": "true", "limit": "10000", "offset": "0", "download": "true",
                  "exchange": exch}
        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                rows = _nasdaq_rows(get_json(NASDAQ_URL, params))
                if not rows:
                    raise ValueError("empty response")
                frames.append(parse_nasdaq_rows(rows, exch.upper()))
                last_err = None
                break
            except Exception as e:  # network / JSON / schema problems -> retry then give up
                last_err = e
                if _is_timeout(e):  # blocked cloud IPs (e.g. Actions runners) hang every time:
                    break           # skip the retries and let load_universe fall back to Yahoo
                time.sleep(2 * (attempt + 1))
        if last_err is not None:
            raise RuntimeError(f"nasdaq screener failed for {exch}: {last_err}")
    df = pd.concat(frames)
    df = df[~df.index.duplicated(keep="first")]
    log.info("nasdaq screener: %d listings", len(df))
    return df


def _is_timeout(e: Exception) -> bool:
    """requests' ConnectTimeout/ReadTimeout, urllib3's ReadTimeoutError and the builtin TimeoutError."""
    return any("Timeout" in cls.__name__ for cls in type(e).__mro__)


def _http_get_json(url: str, params: dict) -> dict:
    import requests
    r = requests.get(url, params=params, headers=BROWSER_HEADERS, timeout=(10, 30))
    r.raise_for_status()
    return r.json()


def parse_yahoo_quotes(quotes: list[dict]) -> pd.DataFrame:
    recs = []
    for q in quotes or []:
        sym = q.get("symbol")
        exch = YAHOO_EXCHANGES.get(str(q.get("exchange") or ""))
        if not sym or exch is None or q.get("quoteType", "EQUITY") != "EQUITY":
            continue
        recs.append({
            "ticker": normalize_symbol(sym), "raw_symbol": sym,
            "name": str(q.get("longName") or q.get("shortName") or sym),
            "exchange": exch,
            "sector": str(q.get("sector") or "Unknown"),
            "industry": str(q.get("industry") or "Unknown"),
            "last_price": _num(q.get("regularMarketPrice")),
            "market_cap": _num(q.get("marketCap")),
            "volume": _num(q.get("regularMarketVolume")),
            "country": str(q.get("region") or "").upper() == "US" and "United States" or "",
            "ipo_year": math.nan,
        })
    df = pd.DataFrame(recs, columns=["ticker", "raw_symbol"] + COLUMNS)
    return df.drop_duplicates("ticker").set_index("ticker")


def fetch_yahoo(min_price: float, max_price: float, min_market_cap: float,
                screen: Callable[..., dict] | None = None, max_rows: int = 6000) -> pd.DataFrame:
    """US equities in a price/market-cap band from Yahoo's screener (250 rows per page)."""
    if screen is None:
        import yfinance as yf
        screen = yf.screen
    from yfinance import EquityQuery as Q
    query = Q("and", [
        Q("eq", ["region", "us"]),
        Q("is-in", ["exchange", *YAHOO_EXCHANGES.keys()]),
        Q("gte", ["intradayprice", float(min_price)]),
        Q("lte", ["intradayprice", float(max_price)]),
        Q("gte", ["intradaymarketcap", float(min_market_cap)]),
    ])
    quotes: list[dict] = []
    offset = 0
    while offset < max_rows:
        res = screen(query, offset=offset, size=250, sortField="intradaymarketcap", sortAsc=False)
        page = (res or {}).get("quotes") or []
        quotes += page
        if len(page) < 250:
            break
        offset += 250
        time.sleep(0.5)
    df = parse_yahoo_quotes(quotes)
    if df.empty:
        raise RuntimeError("yahoo screener returned no rows")
    log.info("yahoo screener: %d listings", len(df))
    return df


def exclusion_reason(row: pd.Series, ticker: str, cfg: UniverseCfg, max_price: float,
                     name_re: re.Pattern | None = None, min_price: float | None = None,
                     min_market_cap: float | None = None) -> str | None:
    """Why a listing is not part of the universe (None = keep)."""
    min_price = cfg.min_price if min_price is None else min_price
    min_mcap = cfg.min_market_cap if min_market_cap is None else min_market_cap
    if not SYMBOL_RE.match(ticker):
        return "not a common-stock symbol"
    name = str(row.get("name") or "")
    name_re = name_re or re.compile("|".join(cfg.exclude_name_patterns), re.I)
    if name_re.search(name):
        return "warrant/unit/preferred/fund/SPAC"
    if row.get("industry") in cfg.exclude_industries:
        return f"excluded industry ({row.get('industry')})"
    if cfg.exchanges and row.get("exchange") not in cfg.exchanges:
        return "exchange not allowed"
    px = row.get("last_price")
    if px is None or not math.isfinite(px):
        return "no price"
    if px < min_price:
        return f"price < ${min_price:g}"
    if px > max_price:
        return f"price > ${max_price:g}"
    mc = row.get("market_cap")
    if mc is None or not math.isfinite(mc) or mc < min_mcap:
        return f"market cap < ${min_mcap / 1e6:.0f}M or unknown"
    return None


def filter_universe(df: pd.DataFrame, cfg: UniverseCfg, max_price: float | None = None,
                    min_price: float | None = None, min_market_cap: float | None = None
                    ) -> tuple[pd.DataFrame, dict[str, int]]:
    """Apply listing-level filters. Returns (kept rows, {reason: count})."""
    max_price = cfg.max_price if max_price is None else max_price
    name_re = re.compile("|".join(cfg.exclude_name_patterns), re.I)
    reasons: dict[str, int] = {}
    keep = []
    for ticker, row in df.iterrows():
        why = exclusion_reason(row, str(ticker), cfg, max_price, name_re, min_price, min_market_cap)
        if why is None:
            keep.append(ticker)
        else:
            reasons[why] = reasons.get(why, 0) + 1
    out = df.loc[keep].copy()
    return out, dict(sorted(reasons.items(), key=lambda kv: -kv[1]))


def load_universe(cfg: UniverseCfg, cache_path: Path, sources: list[str] | None = None,
                  fetchers: dict[str, Callable[[], pd.DataFrame]] | None = None
                  ) -> tuple[pd.DataFrame, str]:
    """Full listing table (pre-filter) and the name of the source that produced it."""
    sources = sources or ["nasdaq", "yahoo", "cache"]
    fetchers = fetchers or {
        "nasdaq": fetch_nasdaq,
        "yahoo": lambda: fetch_yahoo(min(cfg.min_price, cfg.validation_min_price),
                                     max(cfg.max_price, cfg.validation_max_price),
                                     min(cfg.min_market_cap, cfg.validation_min_market_cap)),
    }
    errors = []
    for src in sources:
        try:
            if src == "cache":
                if not cache_path.exists():
                    raise FileNotFoundError(cache_path)
                df = pd.read_csv(cache_path, index_col="ticker", keep_default_na=False,
                                 na_values=[""])
                log.warning("universe: using cached listings from %s", cache_path)
            else:
                df = fetchers[src]()
            if len(df) < 50:
                raise RuntimeError(f"only {len(df)} rows")
            return df, src
        except Exception as e:
            log.warning("universe source %s failed: %s", src, e)
            errors.append(f"{src}: {e}")
    raise RuntimeError("could not load the stock universe -> " + "; ".join(errors))


def save_universe(df: pd.DataFrame, cache_path: Path, max_price: float) -> None:
    """Persist the in-range listings so a future scan can fall back to them."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    keep = df[(df["last_price"] <= max_price) | df["last_price"].isna()]
    keep.sort_index().to_csv(cache_path, index_label="ticker", float_format="%.6g")
