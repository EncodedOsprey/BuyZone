"""Daily OHLCV history (split + dividend adjusted) with corporate-action events.

Primary: yfinance batch download (chunked, retried). Fallback: Yahoo's v8 chart API per ticker.
Every frame is cleaned to columns [open, high, low, close, volume] on a tz-naive daily index.
"""
from __future__ import annotations

import datetime as dt
import functools
import logging
import math
import pickle
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

NY = ZoneInfo("America/New_York")
OHLCV = ["open", "high", "low", "close", "volume"]
FIELD_MAP = {"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume",
             "Dividends": "dividends", "Stock Splits": "splits", "Adj Close": "adj_close"}
CHART_URL = "https://query2.finance.yahoo.com/v8/finance/chart/{ticker}"

Prices = dict[str, pd.DataFrame]
Events = dict[str, dict[str, Any]]


# ---------------------------------------------------------------- cleaning
def clean_frame(raw: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Normalise a yfinance-style frame -> (ohlcv frame, events)."""
    df = raw.rename(columns=lambda c: FIELD_MAP.get(str(c), str(c).lower()))
    events: dict[str, Any] = {"splits": {}, "dividends": {}}
    if df.empty or "close" not in df:
        return pd.DataFrame(columns=OHLCV), events
    idx = pd.DatetimeIndex(pd.to_datetime(df.index))
    if idx.tz is not None:
        idx = idx.tz_convert(NY).tz_localize(None)
    df = df.set_axis(idx.normalize().rename("date"), axis=0)
    for name in ("splits", "dividends"):
        if name in df:
            s = pd.to_numeric(df[name], errors="coerce").fillna(0.0)
            events[name] = {ts: float(v) for ts, v in s[s != 0].items()}
    df = df[[c for c in OHLCV if c in df]].apply(pd.to_numeric, errors="coerce")
    df = df[df["close"].notna() & (df["close"] > 0)]
    for c in ("open", "high", "low"):
        if c not in df:
            df[c] = df["close"]
        df[c] = df[c].where(df[c] > 0, df["close"])
    df["volume"] = df["volume"].fillna(0.0).clip(lower=0) if "volume" in df else 0.0
    df["high"] = df[["high", "open", "close"]].max(axis=1)
    df["low"] = df[["low", "open", "close"]].min(axis=1)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df[OHLCV].astype(float), events


def drop_partial_bar(df: pd.DataFrame, now: dt.datetime | None = None,
                     settle_minutes: int = 20) -> pd.DataFrame:
    """Remove today's bar while the session is still running (or just closed)."""
    if df.empty:
        return df
    now_ny = (now or dt.datetime.now(dt.timezone.utc)).astimezone(NY)
    last = df.index[-1]
    close_cut = now_ny.replace(hour=16, minute=0, second=0, microsecond=0) + dt.timedelta(
        minutes=settle_minutes)
    if last.date() == now_ny.date() and now_ny < close_cut:
        return df.iloc[:-1]
    return df


def split_download(raw: pd.DataFrame | None, tickers: list[str]) -> dict[str, pd.DataFrame]:
    """Split a yfinance multi-ticker download into per-ticker raw frames."""
    if raw is None or raw.empty:
        return {}
    if not isinstance(raw.columns, pd.MultiIndex):
        return {tickers[0]: raw} if len(tickers) == 1 else {}
    lv0 = set(map(str, raw.columns.get_level_values(0)))
    field_level = 0 if lv0 & set(FIELD_MAP) else 1
    tick_level = 1 - field_level
    out = {}
    for t in pd.unique(raw.columns.get_level_values(tick_level)):
        sub = raw.xs(t, axis=1, level=tick_level)
        if "Close" in sub and sub["Close"].notna().any():
            out[str(t)] = sub
    return out


# ---------------------------------------------------------------- chart API fallback
def parse_chart(payload: dict) -> tuple[pd.DataFrame, dict[str, Any]]:
    res = ((payload or {}).get("chart") or {}).get("result") or []
    if not res:
        err = ((payload or {}).get("chart") or {}).get("error")
        raise ValueError(f"chart: no result ({err})")
    res = res[0]
    ts = res.get("timestamp") or []
    if not ts:
        raise ValueError("chart: no timestamps")
    q = (res.get("indicators") or {}).get("quote", [{}])[0]
    offset = int((res.get("meta") or {}).get("gmtoffset") or 0)
    idx = pd.to_datetime(np.asarray(ts, dtype="int64") + offset, unit="s").normalize()
    df = pd.DataFrame({c: pd.to_numeric(pd.Series(q.get(c, [None] * len(ts))), errors="coerce").to_numpy()
                       for c in OHLCV}, index=idx)
    adj = ((res.get("indicators") or {}).get("adjclose") or [{}])[0].get("adjclose")
    if adj is not None and len(adj) == len(df):
        factor = pd.to_numeric(pd.Series(adj, index=df.index), errors="coerce") / df["close"]
        factor = factor.where(np.isfinite(factor) & (factor > 0)).ffill().bfill().fillna(1.0)
        for c in ("open", "high", "low", "close"):
            df[c] = df[c] * factor
    raw_ev = res.get("events") or {}
    splits = {}
    for v in (raw_ev.get("splits") or {}).values():
        num, den = float(v.get("numerator") or 0), float(v.get("denominator") or 0)
        if num > 0 and den > 0:
            splits[pd.Timestamp(int(v["date"]) + offset, unit="s").normalize()] = num / den
    divs = {pd.Timestamp(int(v["date"]) + offset, unit="s").normalize(): float(v.get("amount") or 0)
            for v in (raw_ev.get("dividends") or {}).values()}
    out, _ = clean_frame(df)
    return out, {"splits": splits, "dividends": divs}


def fetch_chart(ticker: str, period: str = "2y", timeout: int = 30) -> tuple[pd.DataFrame, dict]:
    params = {"range": period, "interval": "1d", "events": "div,splits",
              "includeAdjustedClose": "true"}
    try:
        from curl_cffi import requests as creq
        r = creq.get(CHART_URL.format(ticker=ticker), params=params, impersonate="chrome",
                     timeout=timeout)
    except ImportError:  # pragma: no cover - curl_cffi ships with yfinance
        import requests
        r = requests.get(CHART_URL.format(ticker=ticker), params=params, timeout=timeout,
                         headers={"User-Agent": "Mozilla/5.0"})
    if r.status_code != 200:
        raise RuntimeError(f"chart HTTP {r.status_code}")
    return parse_chart(r.json())


# ---------------------------------------------------------------- cache
def _cache_path(cache_dir: Path, period: str, ticker: str) -> Path:
    return Path(cache_dir) / "prices" / period / f"{ticker}.pkl"


def _cache_get(cache_dir: Path | None, period: str, ticker: str, max_age_h: float):
    if cache_dir is None or max_age_h <= 0:
        return None
    p = _cache_path(cache_dir, period, ticker)
    if not p.exists() or (time.time() - p.stat().st_mtime) > max_age_h * 3600:
        return None
    try:
        with open(p, "rb") as fh:
            return pickle.load(fh)
    except Exception:
        return None


def _cache_put(cache_dir: Path | None, period: str, ticker: str, value) -> None:
    if cache_dir is None:
        return
    p = _cache_path(cache_dir, period, ticker)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "wb") as fh:
        pickle.dump(value, fh)


# ---------------------------------------------------------------- main entry
def _yf_download(tickers: list[str], period: str) -> pd.DataFrame:
    import yfinance as yf
    return yf.download(tickers, period=period, interval="1d", auto_adjust=True, actions=True,
                       group_by="column", threads=True, progress=False, timeout=30)


def _chunks(seq: list[str], n: int) -> Iterable[list[str]]:
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _throttled(fetcher: Callable[[str, str], tuple[pd.DataFrame, dict]], ticker: str,
               period: str, pause: float) -> tuple[pd.DataFrame, dict]:
    try:
        return fetcher(ticker, period)
    finally:
        if pause > 0:
            time.sleep(pause)


def fetch_history(tickers: list[str], period: str = "2y", chunk_size: int = 100,
                  retries: int = 3, cache_dir: Path | None = None, cache_hours: float = 6.0,
                  downloader: Callable[[list[str], str], pd.DataFrame] | None = None,
                  chart_fetcher: Callable[[str, str], tuple[pd.DataFrame, dict]] | None = None,
                  max_fallback: int = 300, now: dt.datetime | None = None,
                  min_bars: int = 20, deadline_s: float | None = 1200.0,
                  fallback_workers: int = 4, fallback_timeout: float = 15.0,
                  fallback_pause: float = 0.2) -> tuple[Prices, Events, list[str]]:
    """Download daily history for `tickers` -> (prices, events, failed tickers).

    Tickers are fetched in the order given (put the important ones first). Once `deadline_s`
    seconds have passed no new request is started and whatever arrived is returned; tickers
    without data are reported as failed. The chart-API fallback runs `fallback_workers`
    requests at a time.
    """
    downloader = downloader or _yf_download
    chart_fetcher = chart_fetcher or functools.partial(fetch_chart, timeout=fallback_timeout)
    t_end = time.monotonic() + deadline_s if deadline_s is not None else math.inf

    def left() -> float:
        return t_end - time.monotonic()

    prices: Prices = {}
    events: Events = {}
    todo = []
    for t in dict.fromkeys(tickers):
        hit = _cache_get(cache_dir, period, t, cache_hours)
        if hit is not None:
            prices[t], events[t] = hit
        else:
            todo.append(t)

    for i, chunk in enumerate(_chunks(todo, chunk_size)):
        if left() <= 0:
            log.warning("download deadline reached: %d tickers not requested",
                        len(todo) - i * chunk_size)
            break
        for attempt in range(retries):
            if attempt and left() <= 0:
                break
            try:
                raw = downloader(chunk, period)
                got = split_download(raw, chunk)
                for t, sub in got.items():
                    df, ev = clean_frame(sub)
                    df = drop_partial_bar(df, now)
                    if len(df) >= min_bars:
                        prices[t], events[t] = df, ev
                        _cache_put(cache_dir, period, t, (df, ev))
                if got or attempt == retries - 1:
                    break
                raise RuntimeError("empty download")
            except Exception as e:
                if attempt == retries - 1:
                    log.warning("download chunk %d failed after %d attempts: %s", i, retries, e)
                    break
                wait_s = min(5 * 3 ** attempt, max(left(), 0.0))
                log.warning("download chunk %d attempt %d failed (%s); retry in %.0fs", i,
                            attempt + 1, e, wait_s)
                if wait_s > 0:
                    time.sleep(wait_s)
        if i % 5 == 4:
            log.info("downloaded %d/%d tickers", min((i + 1) * chunk_size, len(todo)), len(todo))

    missing = [t for t in todo if t not in prices][:max_fallback]
    if missing and left() > 0:
        log.info("chart-API fallback for %d tickers", len(missing))
        workers = max(1, int(fallback_workers))
        queue = iter(missing)
        running: dict[Future, str] = {}
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="chart")
        try:
            while True:
                while len(running) < workers and left() > 0:
                    t = next(queue, None)
                    if t is None:
                        break
                    running[pool.submit(_throttled, chart_fetcher, t, period, fallback_pause)] = t
                if not running:
                    break
                done, _ = wait(running, timeout=None if math.isinf(t_end) else max(left(), 0.0),
                               return_when=FIRST_COMPLETED)
                if not done:  # deadline passed with requests still in flight
                    break
                for fut in done:
                    t = running.pop(fut)
                    try:
                        df, ev = fut.result()
                        df = drop_partial_bar(df, now)
                        if len(df) >= min_bars:
                            prices[t], events[t] = df, ev
                            _cache_put(cache_dir, period, t, (df, ev))
                    except Exception as e:
                        log.debug("chart fallback %s failed: %s", t, e)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    order = list(dict.fromkeys(tickers))
    # requested order, independent of which thread finished first
    prices = {t: prices[t] for t in order if t in prices}
    events = {t: events[t] for t in order if t in events}
    failed = [t for t in order if t not in prices]
    if failed and left() <= 0:
        log.warning("download deadline (%.0fs) reached; returning partial data", deadline_s)
    if failed:
        log.warning("no price history for %d tickers (e.g. %s)", len(failed), failed[:8])
    return prices, events, failed


def reverse_splits(ev: dict[str, Any] | None, asof: pd.Timestamp, days: int) -> list[tuple[str, float]]:
    """Reverse splits (ratio < 1) within `days` calendar days before `asof`."""
    out = []
    for d, ratio in ((ev or {}).get("splits") or {}).items():
        d = pd.Timestamp(d)
        if 0 < ratio < 1 and asof - pd.Timedelta(days=days) <= d <= asof:
            out.append((d.date().isoformat(), ratio))
    return out


# ---------------------------------------------------------------- point-in-time (nominal) prices
def _event_items(ev: dict | None) -> list[tuple[pd.Timestamp, float]]:
    """Sorted (date, positive finite value) pairs from a splits/dividends dict."""
    out = []
    for k, v in (ev or {}).items():
        try:
            ts, x = pd.Timestamp(k), float(v)
        except (TypeError, ValueError):
            continue
        if ts.tzinfo is not None:
            ts = ts.tz_convert(NY).tz_localize(None)
        if math.isfinite(x) and x > 0:
            out.append((ts.normalize(), x))
    return sorted(out)


def split_factors(index: pd.DatetimeIndex, splits: dict | None) -> np.ndarray:
    """Per-bar multiplier that turns split-adjusted prices into the prices that traded: the
    product of the ratios of all splits after that bar (yfinance: 0.1 = 1:10 reverse split)."""
    f = np.ones(len(index))
    for ts, ratio in _event_items(splits):
        f[:int(index.searchsorted(ts, side="left"))] *= ratio
    return f


def dividend_factor(close: pd.Series, dividends: dict | None) -> pd.Series:
    """Yahoo's cumulative dividend adjustment F(d) <= 1 for every bar d.

    With auto_adjust=True every price before an ex-date e is multiplied by
    f_e = 1 - D_e / C_{e-1}, C_{e-1} being the close *before* dividend adjustment on the session
    before e; F(d) is the product of f_e over ex-dates after d. Only adjusted closes are stored,
    so walk back from the latest ex-date: with G = product of the later factors,
    C_{e-1} = AdjClose_{e-1} / G + D_e. adjusted price / F(d) = price before dividend adjustment.
    """
    f = np.ones(len(close))
    c = close.to_numpy(dtype=float)
    g = 1.0
    for ts, amount in reversed(_event_items(dividends)):
        pos = int(close.index.searchsorted(ts, side="left")) - 1
        if pos < 0:
            continue
        before = c[pos] / g + amount
        if not math.isfinite(before) or before <= amount:
            continue
        fe = min(max(1.0 - amount / before, 0.5), 1.0)
        f[:pos + 1] *= fe
        g *= fe
    return pd.Series(f, index=close.index)


def nominal_close(df: pd.DataFrame, events: dict | None) -> pd.Series:
    """Close that actually traded each day: undo the adjustments for later splits and dividends."""
    ev = events or {}
    close = df["close"]
    if not ev.get("splits") and not ev.get("dividends"):
        return close
    factor = split_factors(df.index, ev.get("splits"))
    if ev.get("dividends"):
        factor = factor / dividend_factor(close, ev["dividends"]).to_numpy()
    return close * factor
