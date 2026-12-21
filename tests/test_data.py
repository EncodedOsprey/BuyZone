import datetime as dt
import threading
import time

import numpy as np
import pandas as pd
import pytest

from tradebot.config import UniverseCfg
from tradebot.data import fundamentals as fu
from tradebot.data import prices as pr
from tradebot.data import quotes as qu
from tradebot.data import universe as un

NASDAQ_ROWS = [
    {"symbol": "GOOD", "name": "Good Co. Common Stock", "lastsale": "$5.25", "marketCap": "500,000,000.00",
     "volume": "1000000", "sector": "Technology", "industry": "Software", "country": "United States",
     "ipoyear": "2015"},
    {"symbol": "GOODW", "name": "Good Co. Warrant", "lastsale": "$0.25", "marketCap": "",
     "volume": "1000", "sector": "", "industry": "", "country": "", "ipoyear": ""},
    {"symbol": "SPAQ", "name": "Spaq Acquisition Corp. Class A Ordinary Shares", "lastsale": "$10.05",
     "marketCap": "200,000,000", "volume": "5", "sector": "Finance", "industry": "Blank Checks"},
    {"symbol": "BLNK", "name": "Blank Holdings Common Stock", "lastsale": "$4.00", "marketCap": "300000000",
     "volume": "100", "sector": "Finance", "industry": "Blank Checks"},
    {"symbol": "PENY", "name": "Penny Inc. Common Stock", "lastsale": "$0.55", "marketCap": "150,000,000"},
    {"symbol": "TINY", "name": "Tiny Inc. Common Stock", "lastsale": "$3.10", "marketCap": "20,000,000"},
    {"symbol": "BIG", "name": "Big Inc. Common Stock", "lastsale": "$25.00", "marketCap": "2,000,000,000"},
    {"symbol": "ABC^A", "name": "ABC 6.5% Series A", "lastsale": "$20.00", "marketCap": "0"},
    {"symbol": "BRK/B", "name": "Bee Inc. Class B Common Stock", "lastsale": "$7.00", "marketCap": "900,000,000",
     "sector": "Industrials", "industry": "Machinery"},
]


def test_parse_and_filter_nasdaq_universe():
    df = un.parse_nasdaq_rows(NASDAQ_ROWS, "NASDAQ")
    assert "BRK-B" in df.index and df.loc["GOOD", "last_price"] == 5.25
    assert df.loc["GOOD", "market_cap"] == 5e8
    kept, reasons = un.filter_universe(df, UniverseCfg())
    assert sorted(kept.index) == ["BRK-B", "GOOD"]
    assert sum(reasons.values()) == len(df) - 2
    assert any("Blank" in r for r in reasons)
    wide, _ = un.filter_universe(df, UniverseCfg(), max_price=40)
    assert "BIG" in wide.index


def test_fetch_nasdaq_handles_both_payload_shapes():
    def fake(url, params):
        rows = [dict(NASDAQ_ROWS[0], symbol=f"{params['exchange'][:2].upper()}X")]
        if params["exchange"] == "nyse":
            return {"data": {"table": {"rows": rows}}}
        return {"data": {"rows": rows}}
    df = un.fetch_nasdaq(get_json=fake)
    assert set(df.index) == {"NAX", "NYX", "AMX"}
    assert set(df["exchange"]) == {"NASDAQ", "NYSE", "AMEX"}


def test_fetch_nasdaq_gives_up_at_once_on_a_timeout_but_retries_other_errors(monkeypatch):
    import requests
    sleeps: list[float] = []
    monkeypatch.setattr(un.time, "sleep", sleeps.append)
    calls: list[str] = []

    def hangs(url, params):
        calls.append(params["exchange"])
        raise requests.exceptions.ReadTimeout("read timed out")
    with pytest.raises(RuntimeError, match="nasdaq screener failed for nasdaq"):
        un.fetch_nasdaq(get_json=hangs)
    assert calls == ["nasdaq"] and sleeps == []

    def flaky(url, params):
        calls.append(params["exchange"])
        if len(calls) == 1:
            raise ValueError("bad JSON")
        return {"data": {"rows": [dict(NASDAQ_ROWS[0], symbol=params["exchange"][:3].upper())]}}
    calls.clear()
    assert len(un.fetch_nasdaq(get_json=flaky)) == 3
    assert calls == ["nasdaq", "nasdaq", "nyse", "amex"] and sleeps == [2]


def test_load_universe_falls_back_to_cache(tmp_path):
    df = un.parse_nasdaq_rows([dict(NASDAQ_ROWS[0], symbol=f"T{i}") for i in range(60)], "NASDAQ")
    cache = tmp_path / "universe.csv"
    un.save_universe(df, cache, max_price=40)

    def boom():
        raise RuntimeError("blocked")
    got, src = un.load_universe(UniverseCfg(), cache, fetchers={"nasdaq": boom, "yahoo": boom})
    assert src == "cache" and len(got) == 60
    assert got.loc["T1", "sector"] == "Technology"
    with pytest.raises(RuntimeError):
        un.load_universe(UniverseCfg(), tmp_path / "nope.csv", fetchers={"nasdaq": boom, "yahoo": boom})


def test_parse_yahoo_quotes_maps_exchanges():
    quotes = [
        {"symbol": "AAA", "longName": "Aaa Inc", "exchange": "NMS", "quoteType": "EQUITY",
         "regularMarketPrice": 4.2, "marketCap": 3e8, "regularMarketVolume": 1e6},
        {"symbol": "OTC", "exchange": "PNK", "quoteType": "EQUITY", "regularMarketPrice": 1.0},
        {"symbol": "ETF", "exchange": "PCX", "quoteType": "ETF", "regularMarketPrice": 9.0},
    ]
    df = un.parse_yahoo_quotes(quotes)
    assert list(df.index) == ["AAA"] and df.loc["AAA", "exchange"] == "NASDAQ"


def _yf_frame(tickers, n=30, field_first=True, tz="America/New_York"):
    idx = pd.date_range("2026-01-02", periods=n, freq="B", tz=tz)
    cols, data = [], {}
    for t in tickers:
        base = np.linspace(5, 6, n)
        vals = {"Open": base, "High": base * 1.02, "Low": base * 0.98, "Close": base,
                "Volume": np.full(n, 1e6), "Dividends": np.zeros(n), "Stock Splits": np.zeros(n)}
        vals["Stock Splits"][10] = 0.1
        for f, v in vals.items():
            key = (f, t) if field_first else (t, f)
            data[key] = v
    df = pd.DataFrame(data, index=idx)
    df.columns = pd.MultiIndex.from_tuples(df.columns)
    return df


@pytest.mark.parametrize("field_first", [True, False])
def test_split_download_and_clean(field_first):
    raw = _yf_frame(["AAA", "BBB"], field_first=field_first)
    raw.loc[raw.index[3], ("Close", "BBB") if field_first else ("BBB", "Close")] = np.nan
    got = pr.split_download(raw, ["AAA", "BBB"])
    assert set(got) == {"AAA", "BBB"}
    df, ev = pr.clean_frame(got["BBB"])
    assert list(df.columns) == pr.OHLCV and df.index.tz is None and len(df) == 29
    assert (df["high"] >= df[["open", "close"]].max(axis=1)).all()
    assert list(ev["splits"].values()) == [0.1]


def test_drop_partial_bar():
    df = pd.DataFrame({"close": [1.0, 2.0]}, index=pd.to_datetime(["2026-03-02", "2026-03-03"]))
    during = dt.datetime(2026, 3, 3, 15, 0, tzinfo=dt.timezone.utc)  # 10:00 ET
    after = dt.datetime(2026, 3, 3, 22, 0, tzinfo=dt.timezone.utc)   # 17:00 ET
    assert len(pr.drop_partial_bar(df, during)) == 1
    assert len(pr.drop_partial_bar(df, after)) == 2


def _chart_payload(n=30):
    start = int(pd.Timestamp("2026-01-05 14:30", tz="UTC").timestamp())
    ts = [start + 86400 * i for i in range(n)]
    close = list(np.linspace(10, 12, n))
    return {"chart": {"result": [{
        "meta": {"gmtoffset": -18000},
        "timestamp": ts,
        "indicators": {"quote": [{"open": close, "high": [c * 1.01 for c in close],
                                  "low": [c * 0.99 for c in close], "close": close,
                                  "volume": [1000] * n}],
                       "adjclose": [{"adjclose": [c * 0.5 for c in close]}]},
        "events": {"splits": {str(ts[5]): {"date": ts[5], "numerator": 1, "denominator": 8}}},
    }], "error": None}}


def test_parse_chart_adjusts_and_reads_splits():
    df, ev = pr.parse_chart(_chart_payload())
    assert df["close"].iloc[0] == pytest.approx(5.0)
    assert df["high"].iloc[0] == pytest.approx(5.05)
    (d, ratio), = ev["splits"].items()
    assert ratio == pytest.approx(0.125) and d == pd.Timestamp("2026-01-10")
    assert pr.reverse_splits(ev, pd.Timestamp("2026-06-01"), 365) == [("2026-01-10", 0.125)]
    assert pr.reverse_splits(ev, pd.Timestamp("2027-06-01"), 365) == []


def test_fetch_history_retries_and_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(pr.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def downloader(chunk, period):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("rate limited")
        return _yf_frame([t for t in chunk if t != "MISS"])

    def chart(t, period):
        return pr.parse_chart(_chart_payload())

    prices, events, failed = pr.fetch_history(["AAA", "BBB", "MISS"], chunk_size=2,
                                              downloader=downloader, chart_fetcher=chart,
                                              cache_dir=tmp_path, now=dt.datetime(2027, 1, 1, tzinfo=dt.timezone.utc))
    assert set(prices) == {"AAA", "BBB", "MISS"} and failed == []
    assert prices["MISS"]["close"].iloc[0] == pytest.approx(5.0)
    # second call is served from cache: downloader not called again
    n = calls["n"]
    prices2, _, _ = pr.fetch_history(["AAA"], downloader=downloader, chart_fetcher=chart, cache_dir=tmp_path)
    assert calls["n"] == n and len(prices2["AAA"]) == len(prices["AAA"])


def test_fetch_history_stops_at_the_deadline_in_priority_order():
    tickers = [f"T{i:02d}" for i in range(40)]

    def slow_chart(t, period):
        threading.Event().wait(0.3)  # a slow chart-API request (not time.sleep)
        return pr.parse_chart(_chart_payload())

    t0 = time.monotonic()
    prices, _, failed = pr.fetch_history(
        tickers, retries=1, downloader=lambda chunk, period: pd.DataFrame(),
        chart_fetcher=slow_chart, deadline_s=1.0, fallback_workers=4, fallback_pause=0,
        now=dt.datetime(2027, 1, 1, tzinfo=dt.timezone.utc))
    assert time.monotonic() - t0 < 2.0  # serially this would take 12 s
    assert 4 <= len(prices) < 40
    assert list(prices) == tickers[:len(prices)]  # first tickers first
    assert failed == tickers[len(prices):]


def test_dividend_factor_undoes_later_dividends():
    idx = pd.bdate_range("2025-01-06", periods=10)
    raw = pd.Series(10.0, index=idx)
    # Yahoo: $1 ex on bar 4 -> bars 0-3 x 0.9; $0.50 ex on bar 7 -> bars 0-6 x 0.95
    adj = raw * np.where(np.arange(10) < 4, 0.9, 1.0) * np.where(np.arange(10) < 7, 0.95, 1.0)
    divs = {idx[4]: 1.0, idx[7]: 0.5, pd.Timestamp("2024-06-03"): 0.2}  # last one: before the data
    f = pr.dividend_factor(adj, divs)
    assert f.to_numpy() == pytest.approx([0.855] * 4 + [0.95] * 3 + [1.0] * 3)
    assert (adj / f).to_numpy() == pytest.approx(raw.to_numpy())
    assert pr.nominal_close(pd.DataFrame({"close": adj}), {"dividends": divs}).to_numpy() == \
        pytest.approx(raw.to_numpy())
    assert (pr.dividend_factor(adj, {}) == 1.0).all()


def test_share_change_pct_ignores_glitches():
    idx = pd.date_range("2025-12-01", periods=13, freq="30D")
    s = pd.Series(np.linspace(100e6, 120e6, 13), index=idx)
    s.iloc[6] = 5e3  # Yahoo glitch
    assert fu.share_change_pct(s) == pytest.approx(20.0, abs=2.5)
    assert fu.share_change_pct(pd.Series(dtype=float)) is None


class FakeTicker:
    def __init__(self, sym):
        self.sym = sym
        self.info = {"marketCap": 4e8, "profitMargins": 0.1, "sector": "Technology", "longName": "Fake"}
        self.calendar = {"Earnings Date": [dt.date(2026, 2, 1), dt.date(2027, 2, 1)]}

    def get_shares_full(self, start=None):
        return pd.Series([1e8, 1.1e8], index=pd.to_datetime(["2026-01-01", "2026-12-01"]))


def test_fetch_fundamentals_with_fake_ticker():
    out = fu.fetch_fundamentals(["X"], today=dt.date(2026, 12, 20), factory=FakeTicker)
    assert out["X"]["marketCap"] == 4e8 and out["X"]["sector"] == "Technology"
    assert out["X"]["earnings_date"] == "2027-02-01"
    assert out["X"]["share_change_1y_pct"] == pytest.approx(10.0)
    assert out["X"]["is_fund"] is False and "longBusinessSummary" not in out["X"]


@pytest.mark.parametrize("info,fund", [
    ({"quoteType": "EQUITY", "longBusinessSummary": "BlackRock Enhanced Equity Dividend Trust is a closed "
      "ended equity mutual fund launched and managed by BlackRock Advisors, LLC."}, True),
    ({"longBusinessSummary": "The Gabelli Equity Trust is a closed-end, non-diversified fund."}, True),
    ({"quoteType": "ETF"}, True),
    ({"legalType": "Exchange Traded Fund"}, True),
    ({"longBusinessSummary": "Prospect Capital is a closed-end, non-diversified management investment "
      "company that has elected to be regulated as a business development company."}, False),
    ({"quoteType": "EQUITY", "longBusinessSummary": "Hafnia Limited owns and operates product tankers. "
      "The company was founded in 2010 and its pension fund clients include ..."}, False),
    ({}, False),
])
def test_looks_like_fund(info, fund):
    assert fu.looks_like_fund(info) is fund


def _quote_payload(now_epoch):
    start = now_epoch - 3600
    ts = [start + 300 * i for i in range(12)]
    return {"chart": {"result": [{
        "meta": {"regularMarketPrice": 4.5, "previousClose": 4.4, "regularMarketTime": now_epoch,
                 "regularMarketVolume": 123456,
                 "currentTradingPeriod": {"pre": {"start": start - 19800, "end": start},
                                          "regular": {"start": start, "end": start + 23400},
                                          "post": {"start": start + 23400, "end": start + 37800}}},
        "timestamp": ts,
        "indicators": {"quote": [{"open": [4.41] + [4.5] * 11, "high": [4.6] * 12, "low": [4.3] * 12,
                                  "close": [4.5] * 12, "volume": [100] * 12}]},
    }]}}


def test_parse_chart_quote_and_market_state():
    now = 1_790_000_000
    q = qu.parse_chart_quote(_quote_payload(now), now=now)
    assert q["price"] == 4.5 and q["day_open"] == 4.41 and q["day_high"] == 4.6 and q["day_low"] == 4.3
    assert q["prev_close"] == 4.4 and q["market_state"] == "REGULAR" and q["volume"] == 123456
    assert q["ts"].endswith("Z")
    later = qu.parse_chart_quote(_quote_payload(now), now=now + 23400)
    assert later["market_state"] == "POST"


def test_fetch_quotes_omits_failures_and_offline_is_deterministic():
    now = 1_790_000_000

    def fetch(t):
        if t == "BAD":
            raise RuntimeError("404")
        return _quote_payload(now)
    out = qu.fetch_quotes(["AAA", "BAD"], fetch=fetch, retries=0)
    assert set(out) == {"AAA"}
    t0 = dt.datetime(2026, 12, 21, 15, 0, tzinfo=dt.timezone.utc)
    a = qu.synthetic_quotes(["X"], {"X": 3.0}, now=t0)
    b = qu.synthetic_quotes(["X"], {"X": 3.0}, now=t0 + dt.timedelta(minutes=5))
    strip = lambda d: {k: v for k, v in d["X"].items() if k != "ts"}  # noqa: E731
    assert strip(a) == strip(b) and a["X"]["day_low"] <= a["X"]["price"] <= a["X"]["day_high"]
