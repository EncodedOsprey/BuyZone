"""Live (intraday) quotes for the watcher.

`fetch_quotes(tickers)` -> {ticker: {price, day_open, day_high, day_low, volume, prev_close, ts,
source, market_state}}. Tickers that fail are omitted. Uses Yahoo's v8 chart endpoint (one small
request per ticker, run in parallel); `offline=True` returns deterministic synthetic quotes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import math
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import numpy as np

log = logging.getLogger(__name__)

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def _iso(epoch: float | int | None) -> str | None:
    if not epoch:
        return None
    return dt.datetime.fromtimestamp(int(epoch), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def market_state(meta: dict, now: float) -> str | None:
    ctp = meta.get("currentTradingPeriod") or {}
    try:
        for state, key in (("PRE", "pre"), ("REGULAR", "regular"), ("POST", "post")):
            p = ctp.get(key) or {}
            if p and int(p["start"]) <= now < int(p["end"]):
                return state
        return "CLOSED" if ctp else None
    except (KeyError, TypeError, ValueError):
        return None


def parse_chart_quote(payload: dict, now: float | None = None) -> dict[str, Any]:
    """Turn a 1-day intraday chart response into a quote dict."""
    res = ((payload or {}).get("chart") or {}).get("result") or []
    if not res:
        raise ValueError("no chart result")
    res = res[0]
    meta = res.get("meta") or {}
    now = now if now is not None else dt.datetime.now(dt.timezone.utc).timestamp()
    price = _f(meta.get("regularMarketPrice"))
    if price is None:
        raise ValueError("no price")
    ts = res.get("timestamp") or []
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    reg = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    start, end = reg.get("start"), reg.get("end")
    opens, highs, lows, vols = [], [], [], []
    for i, t in enumerate(ts):
        if start and end and not (int(start) <= int(t) < int(end)):
            continue
        o = _f((q.get("open") or [None] * len(ts))[i])
        h = _f((q.get("high") or [None] * len(ts))[i])
        lo = _f((q.get("low") or [None] * len(ts))[i])
        v = (q.get("volume") or [None] * len(ts))[i]
        if o is not None:
            opens.append(o)
        if h is not None:
            highs.append(h)
        if lo is not None:
            lows.append(lo)
        if v is not None:
            vols.append(float(v))
    day_high = _f(meta.get("regularMarketDayHigh")) or (max(highs) if highs else None)
    day_low = _f(meta.get("regularMarketDayLow")) or (min(lows) if lows else None)
    if day_high is not None:
        day_high = max(day_high, price)
    if day_low is not None:
        day_low = min(day_low, price)
    volume = meta.get("regularMarketVolume")
    volume = float(volume) if volume is not None else (sum(vols) if vols else None)
    return {
        "price": price,
        "day_open": opens[0] if opens else None,
        "day_high": day_high,
        "day_low": day_low,
        "volume": volume,
        "prev_close": _f(meta.get("previousClose")) or _f(meta.get("chartPreviousClose")),
        "ts": _iso(meta.get("regularMarketTime")),
        "source": "yahoo",
        "market_state": market_state(meta, now),
    }


def _http_chart(ticker: str) -> dict:
    params = {"range": "1d", "interval": "5m", "includePrePost": "false"}
    try:
        from curl_cffi import requests as creq
        r = creq.get(CHART_URL.format(ticker=ticker), params=params, impersonate="chrome", timeout=20)
    except ImportError:  # pragma: no cover
        import requests
        r = requests.get(CHART_URL.format(ticker=ticker), params=params, timeout=20,
                         headers={"User-Agent": "Mozilla/5.0"})
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.json()


def synthetic_quotes(tickers: list[str], base_prices: dict[str, float] | None = None,
                     now: dt.datetime | None = None) -> dict[str, dict]:
    """Deterministic fake quotes (vary every 15 minutes) for offline testing."""
    now = now or dt.datetime.now(dt.timezone.utc)
    bucket = int(now.timestamp() // 900)
    out = {}
    for t in tickers:
        seed = int(hashlib.sha256(f"{t}:{bucket}".encode()).hexdigest()[:8], 16)
        rng = np.random.default_rng(seed)
        base = float((base_prices or {}).get(t) or 5.0)
        prev = base
        price = prev * math.exp(rng.normal(0, 0.025))
        day_open = prev * math.exp(rng.normal(0, 0.01))
        hi = max(price, day_open) * (1 + abs(rng.normal(0, 0.01)))
        lo = min(price, day_open) * (1 - abs(rng.normal(0, 0.015)))
        out[t] = {"price": round(price, 4), "day_open": round(day_open, 4), "day_high": round(hi, 4),
                  "day_low": round(lo, 4), "volume": float(int(rng.uniform(2e5, 4e6))),
                  "prev_close": round(prev, 4), "ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "source": "synthetic", "market_state": "REGULAR"}
    return out


def _watchlist_closes() -> dict[str, float]:
    from tradebot.config import load_config
    from tradebot.schema import read_json
    cfg = load_config()
    wl = read_json(cfg.path("data_dir") / "watchlist.json", {}) or {}
    return {s["ticker"]: s.get("last_close") for s in wl.get("stocks", []) if s.get("last_close")}


def fetch_quotes(tickers: list[str], offline: bool = False,
                 base_prices: dict[str, float] | None = None,
                 fetch: Callable[[str], dict] | None = None, max_workers: int = 8,
                 retries: int = 2) -> dict[str, dict]:
    tickers = list(dict.fromkeys(tickers))
    if not tickers:
        return {}
    if offline:
        return synthetic_quotes(tickers, base_prices if base_prices is not None else _watchlist_closes())
    fetch = fetch or _http_chart

    def one(t: str) -> tuple[str, dict | None]:
        for attempt in range(retries + 1):
            try:
                return t, parse_chart_quote(fetch(t))
            except Exception as e:
                if attempt == retries:
                    log.warning("quote %s failed: %s", t, e)
        return t, None

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        results = dict(ex.map(one, tickers))
    return {t: q for t, q in results.items() if q is not None}
