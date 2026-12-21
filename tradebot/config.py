"""Typed configuration with sane defaults; `config.yaml` overrides any subset."""
from __future__ import annotations

import dataclasses as dc
import logging
import os
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent


@dc.dataclass
class AccountCfg:
    size: float = 10_000.0             # paper account size (USD) used for position sizing
    risk_per_trade_pct: float = 1.0    # % of account lost if the stop is hit
    max_position_pct: float = 20.0     # cap on a single position's cost as % of account


@dc.dataclass
class UniverseCfg:
    min_price: float = 1.00            # sub-$1 names face delisting rules and are easy to manipulate
    max_price: float = 10.00
    min_market_cap: float = 100e6
    min_dollar_volume: float = 2e6     # median daily $ volume over the last 60 sessions
    min_history_days: int = 240        # trading days required inside the 1-year window
    max_zero_volume_days: int = 3      # in the last 60 sessions (halts / illiquidity)
    exchanges: list[str] = dc.field(default_factory=lambda: ["NASDAQ", "NYSE", "AMEX"])
    # "Blank Checks" is Nasdaq's name for SPACs, "Shell Companies" is Yahoo's.
    exclude_industries: list[str] = dc.field(default_factory=lambda: ["Blank Checks", "Shell Companies"])
    exclude_name_patterns: list[str] = dc.field(default_factory=lambda: [
        r"\bwarrants?\b", r"\brights?\b", r"\bunits?\b", r"\bpreferred\b", r"\bpfd\b",
        r"\bnotes? due\b", r"\bdebentures?\b", r"\betf\b", r"\betn\b", r"\bfund\b",
        r"\bacquisition corp", r"\bacquisition co\b", r"\bspac\b", r"% ",
        r"\bdepositary shares? representing\b.*\bpreferred\b", r"\bclosed[- ]end\b",
        r"\btrust units?\b", r"\bsubordinated\b", r"\bperpetual\b",
    ])
    # Walk-forward tests use a wider net of *today's* listings so that stocks which were $1-$10
    # in the past but have since run up or collapsed are still tested (reduces survivorship bias).
    validation_max_price: float = 40.0
    validation_min_price: float = 0.05
    validation_min_market_cap: float = 20e6
    max_tickers: int | None = None      # debug: cap universe size


@dc.dataclass
class ScanCfg:
    lookback_days: int = 252            # the "last 1 year" evaluation window
    history_period: str = "3y"          # years 2-3 are only for indicator warm-up + walk-forward
    shortlist_size: int = 60            # technical shortlist that gets a fundamentals check
    top_n: int = 10
    require_above_sma200: bool = True   # never pick names in long-term downtrends
    max_per_sector: int = 3
    max_per_industry: int = 2
    max_correlation: float = 0.75       # 6-month daily-return correlation cap between picks
    weights: dict[str, float] = dc.field(default_factory=lambda: {
        "momentum": 0.30, "trend": 0.20, "risk_adjusted": 0.20, "risk": 0.15, "liquidity": 0.15,
    })
    fundamental_weight: float = 0.25    # final = (1-w)*technical + w*fundamental
    keep_rank: int = 20                 # hysteresis: current picks stay while ranked within this
    reverse_split_lookback_days: int = 365
    max_single_day_gain: float = 1.0    # exclude names with a >100% one-day pop in last 6 months
    pinned_max_vol: float = 0.12        # merger-arb "pinned" detector: 20d ann. vol below this...
    pinned_max_range: float = 0.05      # ...and 20d high/low range below this
    max_dilution_pct: float = 50.0      # drop picks whose share count grew more than this in 1 year
    min_cash_runway_years: float = 0.5  # drop cash-burning picks with less runway than this


@dc.dataclass
class SignalCfg:
    pullback: bool = True
    breakout: bool = True
    min_signal_score: float = 50.0
    zone_half_width_atr: float = 0.35
    min_zone_depth_atr: float = 0.25    # zone must sit at least this far below the reference high
    max_zone_depth_atr: float = 3.5
    stop_buffer_atr: float = 0.75
    min_stop_atr: float = 1.0
    max_stop_atr: float = 3.0
    target_r: list[float] = dc.field(default_factory=lambda: [2.0, 3.0])
    breakeven_at_r: float | None = 1.0
    max_hold_days: int = 15
    breakout_lookback: int = 55
    breakout_near_pct: float = 3.0      # arm a breakout trigger when within this % of the high
    breakout_volume_mult: float = 1.5
    extended_atr: float = 2.5           # price > EMA20 + k*ATR is "extended" (don't chase)
    earnings_blackout_days: int = 5     # no new buys when earnings are this many sessions away (0 = off)


@dc.dataclass
class WatchCfg:
    approach_pct: float = 1.5           # heads-up when price is within this % above the zone
    realert_atr: float = 0.5            # re-alert same day only if price moves this much deeper
    send_approaching: bool = True
    send_breakouts: bool = True
    send_invalidations: bool = True


@dc.dataclass
class NotifyCfg:
    channels: list[str] = dc.field(default_factory=lambda: ["console", "ntfy", "github"])
    daily_digest: bool = True
    premarket_orders: bool = True       # ~9:10 am ET push with the day's limit orders
    mention: str = ""                   # GitHub @username to ping in alert issues
    dashboard_url: str = ""             # tap-through link for notifications


@dc.dataclass
class BacktestCfg:
    slippage_bps: float = 15.0          # per side; sub-$10 spreads are wider than large caps
    commission_per_trade: float = 0.0
    random_trials: int = 300
    seed: int = 7
    walkforward_months: int = 12


@dc.dataclass
class Config:
    account: AccountCfg = dc.field(default_factory=AccountCfg)
    universe: UniverseCfg = dc.field(default_factory=UniverseCfg)
    scan: ScanCfg = dc.field(default_factory=ScanCfg)
    signals: SignalCfg = dc.field(default_factory=SignalCfg)
    watch: WatchCfg = dc.field(default_factory=WatchCfg)
    notify: NotifyCfg = dc.field(default_factory=NotifyCfg)
    backtest: BacktestCfg = dc.field(default_factory=BacktestCfg)
    data_dir: str = "data"
    reports_dir: str = "reports"
    docs_dir: str = "docs"
    cache_dir: str = ".cache"

    def path(self, attr: str) -> Path:
        p = Path(getattr(self, attr))
        return p if p.is_absolute() else ROOT / p

    def to_dict(self) -> dict[str, Any]:
        return dc.asdict(self)


def _merge(obj: Any, overrides: dict[str, Any], prefix: str = "") -> None:
    fields = {f.name: f for f in dc.fields(obj)}
    for key, value in (overrides or {}).items():
        if key not in fields:
            log.warning("config: unknown key %s%s (ignored)", prefix, key)
            continue
        current = getattr(obj, key)
        if dc.is_dataclass(current) and isinstance(value, dict):
            _merge(current, value, f"{prefix}{key}.")
        elif isinstance(current, dict) and isinstance(value, dict):
            merged = dict(current)
            merged.update(value)
            setattr(obj, key, merged)
        else:
            setattr(obj, key, value)


def load_config(path: str | os.PathLike | None = None) -> Config:
    cfg = Config()
    p = Path(path) if path else ROOT / "config.yaml"
    if p.exists():
        with open(p, encoding="utf-8") as fh:
            _merge(cfg, yaml.safe_load(fh) or {})
    elif path:
        raise FileNotFoundError(p)
    return cfg
