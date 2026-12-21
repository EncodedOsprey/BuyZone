import numpy as np
import pandas as pd
import pytest

from tradebot import scoring as sc
from tradebot import selection as se
from tradebot.config import Config
from tradebot.data.synthetic import make_archetype, make_benchmark, make_ohlcv, make_universe
from tradebot.schema import RISK_OFF, RISK_ON


def _wide_cfg():
    cfg = Config()
    cfg.universe.min_price, cfg.universe.max_price = 0.01, 1e9
    return cfg


@pytest.mark.parametrize("kind,needle", [
    ("pinned", "pinned"), ("pump", "spike"), ("reverse_split", "reverse split"),
    ("illiquid", "illiquid"),
])
def test_hard_filter_catches_traps(kind, needle):
    df, ev = make_archetype(kind, seed=3)
    why = sc.hard_filter(df, _wide_cfg(), ev)
    assert why is not None and needle in why


def test_hard_filter_passes_clean_stock_and_rejects_short_history():
    cfg = _wide_cfg()
    df, ev = make_archetype("steady", seed=1)
    assert sc.hard_filter(df, cfg, ev) is None
    assert "history" in sc.hard_filter(df.iloc[-200:], cfg, ev)
    assert "stale" in sc.hard_filter(df, cfg, ev, asof=df.index[-1] + pd.Timedelta(days=30))


def test_technical_score_prefers_steady_uptrends():
    cfg = _wide_cfg()
    prices, meta, events = make_universe(n_per_kind=5, seed=4,
                                         kinds=("leader", "steady", "choppy", "faller", "lottery"))
    bench = make_benchmark()["close"]
    f = pd.DataFrame({t: sc.compute_factors(df, bench) for t, df in prices.items()}).T
    s = sc.score_technical(f, cfg.scan.weights)
    kind = meta["archetype"].astype(str)
    good = s.loc[kind.isin(["leader", "steady"]).to_numpy(), "technical_score"].mean()
    bad = s.loc[kind.isin(["choppy", "faller", "lottery"]).to_numpy(), "technical_score"].mean()
    assert good > bad + 15
    assert s["technical_score"].between(0, 100).all()


def test_residual_momentum_sign_tracks_alpha():
    bench = make_benchmark(n=400)
    rng = np.random.default_rng(0)
    br = np.log(bench["close"]).diff().fillna(0).to_numpy()

    def stock(alpha):
        lr = 1.2 * br + alpha + rng.normal(0, 0.01, len(br))
        c = 5 * np.exp(np.cumsum(lr))
        return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                             "volume": 1e6}, index=bench.index)
    assert sc.compute_factors(stock(0.002), bench["close"])["resid_mom"] > 1
    assert sc.compute_factors(stock(-0.002), bench["close"])["resid_mom"] < -1


def test_select_top_enforces_caps_correlation_and_hysteresis():
    cfg = Config()
    cfg.scan.top_n, cfg.scan.max_per_sector, cfg.scan.max_per_industry = 3, 2, 2
    idx = ["A", "B", "C", "D", "E", "F"]
    ranked = pd.DataFrame({
        "sector": ["Tech", "Tech", "Tech", "Energy", "Health", "Health"],
        "industry": ["Soft", "Semi", "Soft", "Oil", "Bio", "Bio"],
        "above_sma200": [1, 1, 1, 0, 1, 1],
        "exclude_reason": [None] * 6,
    }, index=idx)
    rng = np.random.default_rng(1)
    rets = pd.DataFrame({t: rng.normal(0, 0.02, 126) for t in idx})
    rets["E"] = rets["A"] + rng.normal(0, 0.002, 126)  # E is a clone of A
    picks, skipped = se.select_top(ranked, rets, cfg)
    assert picks == ["A", "B", "F"]
    assert "sector cap" in skipped["C"] and "200-day" in skipped["D"] and "correlation" in skipped["E"]
    # hysteresis: F currently held & ranked within keep_rank keeps its slot over a better new name
    cfg.scan.top_n = 2
    picks2, _ = se.select_top(ranked, rets, cfg, current=["F"])
    assert picks2 == ["A", "F"]


def test_shortlist_drops_downtrends_before_cutting_and_keeps_current_picks():
    cfg = Config()
    cfg.scan.shortlist_size, cfg.scan.keep_rank = 3, 4
    ranked = pd.DataFrame({"above_sma200": [0, 0, 1, 1, 1, 1, 0, 1]}, index=list("ABCDEFGH"))
    assert se.shortlist(ranked, cfg) == ["C", "D", "E"]
    # current picks still within keep_rank of the eligible pool stay (G is in a downtrend)
    assert se.shortlist(ranked, cfg, current=["F", "G", "H"]) == ["C", "D", "E", "F"]


def test_fundamental_flags_and_scores():
    cfg = Config()
    diluter = {"share_change_1y_pct": 80.0, "totalCash": 5e7, "operatingCashflow": -1e7}
    burner = {"share_change_1y_pct": 5.0, "totalCash": 2e6, "operatingCashflow": -2e7}
    quality = {"share_change_1y_pct": -3.0, "totalCash": 9e7, "totalDebt": 1e7, "operatingCashflow": 2e7,
               "operatingMargins": 0.18, "revenueGrowth": 0.3, "returnOnAssets": 0.08,
               "heldPercentInstitutions": 0.7, "shortPercentOfFloat": 0.02}
    assert "dilution" in sc.fundamental_flags(diluter, cfg)[2]
    assert "runway" in sc.fundamental_flags(burner, cfg)[2]
    assert "fund (closed-end" in sc.fundamental_flags({**diluter, "is_fund": True}, cfg)[2], "the fund reason wins"
    assert sc.fundamental_flags({"industry": "Shell Companies"}, cfg)[2] == "excluded industry (Shell Companies)"
    hi, fl, excl = sc.fundamental_flags(quality, cfg)
    assert excl is None and any("Profitable" in h for h in hi) and not fl
    s = sc.score_fundamentals({"D": diluter, "B": burner, "Q": quality, "N": {}}, ["D", "B", "Q", "N"])
    assert s.loc["Q", "fundamental_score"] > s.loc["D", "fundamental_score"]
    assert np.isnan(s.loc["N", "fundamental_score"])


def test_market_regime_and_breadth():
    up = make_ohlcv(300, seed=1, drift=0.002, vol=0.008, regimes=False)
    down = make_ohlcv(300, seed=1, drift=-0.002, vol=0.008, regimes=False)
    assert se.market_regime(up, 65.0)["regime"] == RISK_ON
    off = se.market_regime(down, 30.0)
    assert off["regime"] == RISK_OFF and "paused" in off["summary"]
    assert se.market_regime(None, None)["regime"] == "neutral"
    assert se.breadth_above_sma50({"U": up, "D": down}, ["U", "D"]) == 50.0
