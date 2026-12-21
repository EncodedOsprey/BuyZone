import numpy as np
import pandas as pd
import pytest

from tradebot import validation as val
from tradebot.config import Config
from tradebot.data.prices import parse_chart
from tradebot.data.synthetic import make_archetype, make_benchmark, make_ohlcv, make_universe
from tradebot.levels import LevelEngine
from tradebot.validation import (eligible_factors, rebalance_positions, split_factor,
                                 walk_forward)


def test_split_factor_converts_adjusted_to_traded_price():
    ev = {"splits": {pd.Timestamp("2024-01-02"): 2.0, pd.Timestamp("2025-06-02"): 0.1}}
    assert split_factor(ev, pd.Timestamp("2023-12-01")) == pytest.approx(0.2)
    assert split_factor(ev, pd.Timestamp("2024-06-01")) == pytest.approx(0.1)
    assert split_factor(ev, pd.Timestamp("2025-07-01")) == 1.0
    assert split_factor(None, pd.Timestamp("2025-07-01")) == 1.0


def test_rebalance_positions_are_month_ends_with_a_full_horizon():
    idx = pd.bdate_range("2023-01-02", "2025-12-15")
    pos = rebalance_positions(idx, months=12, horizon=21)
    assert len(pos) == 12 and pos == sorted(pos)
    for p in pos:
        assert p + 21 <= len(idx) - 1
        assert idx[p + 1].month != idx[p].month  # last session of its month
    assert idx[pos[-1]] < idx[-22]


def test_future_reverse_splitter_is_not_eligible_before_the_split():
    """A stock that later reverse-split 1:10 traded at a tenth of its adjusted price."""
    cfg = Config()
    df, _ = make_archetype("leader", n=500, seed=5)
    df = df.copy()
    df.iloc[:, :4] = df.iloc[:, :4] / df["close"].iloc[300] * 5.0  # ~$5 adjusted at bar 300
    d = df.index[300]
    meta = pd.DataFrame({"market_cap": [1e9]}, index=["XYZ"])
    ok, _ = eligible_factors({"XYZ": df}, {"XYZ": {"splits": {}}}, meta, cfg, d, None)
    split_later = {"XYZ": {"splits": {df.index[450]: 0.1}}}
    bad, reasons = eligible_factors({"XYZ": df}, split_later, meta, cfg, d, None)
    assert "XYZ" in ok.index
    assert bad.empty and reasons == {"price outside range": 1}


def _dividend_chart(n=300, ex=281, amount=0.30):
    """Yahoo chart payload of a ~$1.20 stock (2M shares/day) with a $0.30 dividend going ex on
    bar `ex`: Yahoo multiplies earlier prices by 1 - 0.30 / 1.20 = 0.75."""
    days = pd.bdate_range("2024-01-02", periods=n)
    ts = [int((d + pd.Timedelta(hours=19)).timestamp()) for d in days]  # 14:00 New York
    close = [1.2 * (1 + 0.04 * (0, 1, 0, -1)[i % 4]) for i in range(n)]
    f = 1 - amount / close[ex - 1]
    adj = [c * f if i < ex else c for i, c in enumerate(close)]
    return {"chart": {"result": [{
        "meta": {"gmtoffset": -18000}, "timestamp": ts,
        "indicators": {"quote": [{"open": close, "high": [c * 1.01 for c in close],
                                  "low": [c * 0.99 for c in close], "close": close,
                                  "volume": [2_000_000] * n}],
                       "adjclose": [{"adjclose": adj}]},
        "events": {"dividends": {str(ts[ex]): {"date": ts[ex], "amount": amount}}},
    }], "error": None}}


def test_a_later_dividend_does_not_push_a_stock_below_a_dollar():
    cfg = Config()
    df, ev = parse_chart(_dividend_chart())
    d = df.index[260]
    assert df["close"].iat[260] == pytest.approx(0.90)  # $1.20 traded, $0.90 adjusted
    meta = pd.DataFrame({"market_cap": [1e9]}, index=["DIV"])
    fac, reasons = eligible_factors({"DIV": df}, {"DIV": ev}, meta, cfg, d, None)
    assert "DIV" in fac.index, reasons
    assert fac.loc["DIV", "dollar_vol_med"] == pytest.approx(2.4e6, rel=0.05)  # $1.20 x 2M
    # without the dividend reconstruction it would look like a $0.90 stock
    _, reasons = eligible_factors({"DIV": df}, {"DIV": {"splits": {}}}, meta, cfg, d, None)
    assert reasons == {"price outside range": 1}


def test_walk_forward_drops_downtrends_before_cutting_the_shortlist(monkeypatch):
    """60 top-ranked names below their 200-day average must not crowd out 40 that qualify."""
    cfg = Config()
    tickers = [f"T{i:03d}" for i in range(100)]
    prices = {t: make_ohlcv(600, seed=i) for i, t in enumerate(tickers)}
    ranked = pd.DataFrame({"technical_score": np.linspace(99, 1, 100),
                           "above_sma200": [0] * 60 + [1] * 40,
                           "sector": [f"S{i}" for i in range(100)],
                           "industry": [f"I{i}" for i in range(100)]}, index=tickers)
    monkeypatch.setattr(val, "eligible_factors", lambda *a: (ranked[["above_sma200"]], {}))
    monkeypatch.setattr(val, "_rank_by_score", lambda fac, meta, cfg: ranked)
    out = walk_forward(prices, {}, pd.DataFrame(index=tickers), make_benchmark(n=600), cfg,
                       months=1, signals=False)
    picks = out["rows"][0]["picks"]
    assert len(picks) == cfg.scan.top_n and set(picks) <= set(tickers[60:])


def test_windows_follow_benchmark_dates_when_a_stock_misses_a_session(monkeypatch):
    cfg = Config()
    prices, meta, events = make_universe(n_per_kind=8, n=600, seed=4)
    bench = make_benchmark(n=600)
    i = rebalance_positions(bench.index, 1, 21, min_bars=cfg.universe.min_history_days)[0]
    d, d_end = bench.index[i], bench.index[i + 21]
    prices = {t: df.drop(bench.index[i + 5]) for t, df in prices.items()}  # a missed session
    df = next(iter(prices.values()))
    k, j = val._window(df.index, d, d_end)
    assert (df.index[k], df.index[j], j - k) == (d, d_end, 20)
    eng = LevelEngine(df, cfg.signals)
    assert val.patience_trial(df, eng, k, j, cfg)["exit_date"] == d_end.date().isoformat()
    # no bar on the end date: its last bar before; no bar after `d` inside the window: skipped
    gap = df.drop(d_end)
    assert gap.index[val._window(gap.index, d, d_end)[1]] == bench.index[i + 20]
    assert val._window(df.index[:k + 1], d, d_end) is None

    seen = []
    simulate = val.simulate

    def spy(df, cfg, start, **kw):
        seen.append(df.index[kw["last_entry"] + 1])  # entries fill by this bar
        return simulate(df, cfg, start, **kw)

    monkeypatch.setattr(val, "simulate", spy)
    out = walk_forward(prices, events, meta, bench, cfg, months=1)
    row = out["rows"][0]
    assert row["date"] == d.date().isoformat() and seen and set(seen) == {d_end}
    fwd = np.mean([prices[t]["close"][d_end] / prices[t]["close"][d] - 1 for t in row["picks"]])
    assert row["picks_fwd_pct"] == pytest.approx(100 * fwd, abs=0.01)


def test_walk_forward_picks_use_only_past_data():
    cfg = Config()
    prices, meta, events = make_universe(n_per_kind=6, n=600, seed=4)
    bench = make_benchmark(n=600)
    base = walk_forward(prices, events, meta, bench, cfg, months=4, signals=False)
    first = pd.Timestamp(base["rows"][0]["date"])
    k = bench.index.searchsorted(first) + 1
    # scramble everything after the first rebalance (but keep the last bar, used for market cap)
    alt = {}
    for t, df in prices.items():
        df = df.copy()
        j = df.index.searchsorted(bench.index[k])
        df.iloc[j:-1, :4] = df.iloc[j:-1, :4].to_numpy()[::-1]
        alt[t] = df
    other = walk_forward(alt, events, meta, bench, cfg, months=4, signals=False)
    assert base["rows"][0]["picks"] == other["rows"][0]["picks"]
    assert base["rows"][0]["n_eligible"] == other["rows"][0]["n_eligible"]
    assert base["rows"][0]["picks_fwd_pct"] != other["rows"][0]["picks_fwd_pct"]
    assert base["periods"] == len(base["rows"]) >= 1
    assert isinstance(base["verdict"], str) and base["verdict"]
