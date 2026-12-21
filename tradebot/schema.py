"""Data contract shared by the engine, watcher, dashboards and the iPhone widget.

`data/watchlist.json` (written by `scan`/`eod`, read by everything else)::

    {
      "schema_version": 1,
      "generated_at": "2026-12-21T21:40:00Z",      # UTC ISO-8601
      "asof": "2026-12-21",                        # last daily bar used
      "next_session": "2026-12-22",                # session the levels are meant for
      "data_source": "yfinance",
      "account": {"size": 10000, "risk_per_trade_pct": 1.0, "max_position_pct": 20.0},
      "market": {"regime": "risk_on|neutral|risk_off", "label": str, "summary": str,
                 "breadth_above_sma50_pct": float|None,
                 "benchmarks": {"IWM": {"close", "sma50", "sma200", "ret_1m_pct", "ret_3m_pct"}, ...}},
      "scan": {"run_at", "asof", "universe_total", "eligible", "shortlisted", "lookback_days",
               "method": str, "filters": {...}, "excluded_examples": [{"ticker", "reason"}]},
      "validation": {...} | null,                  # walk-forward summary (see validation.py)
      "stocks": [StockEntry, ...],                 # the top-N watchlist, sorted by rank
      "alternates": [{"ticker", "name", "rank", "score", "sector", "last_close"}, ...]
    }

StockEntry::

    {
      "ticker", "name", "sector", "industry", "exchange", "market_cap",
      "rank": int, "score": 0-100, "technical_score": 0-100, "fundamental_score": 0-100|None,
      "score_breakdown": {"momentum", "trend", "risk_adjusted", "risk", "liquidity", "fundamentals"},
      "metrics": {"ret_1y_pct", "ret_6m_pct", "ret_3m_pct", "ret_1m_pct", "vol_ann_pct",
                  "max_dd_pct", "sharpe", "dollar_vol_med", "pct_from_52w_high", "beta"},
      "fundamentals": {...} | {},
      "highlights": [str], "flags": [str],
      "last_close", "prev_close", "chg_1d_pct", "asof",
      "setup": Setup.to_dict(),
      "position": {"shares", "cost", "risk_dollars", "pct_of_account"} | null,
      "backtest": {...} | null,
      "earnings_date": "YYYY-MM-DD" | null,
      "chart": "reports/charts/TICKER.png" | null,
      "spark": [last 60 closes]
    }
"""
from __future__ import annotations

import dataclasses as dc
import json
import math
import os
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

# Per-stock trend regime
UPTREND, NEUTRAL, DOWNTREND = "uptrend", "neutral", "downtrend"
# Setup status relative to the buy zone (as of the last close)
WAITING = "waiting"          # above the zone; wait for a pullback
IN_ZONE = "in_zone"          # inside the buy zone now
BELOW_ZONE = "below_zone"    # under the zone but above the stop (riskier, wait for reclaim)
EXTENDED = "extended"        # far above support; chasing risk
INVALIDATED = "invalidated"  # closed below the stop
NO_SETUP = "no_setup"        # downtrend or no valid support structure
STATUSES = (WAITING, IN_ZONE, BELOW_ZONE, EXTENDED, INVALIDATED, NO_SETUP)
# Market regime
RISK_ON, RISK_NEUTRAL, RISK_OFF = "risk_on", "neutral", "risk_off"


@dc.dataclass
class Level:
    price: float
    kind: str           # EMA20, SMA50, SMA200, AVWAP_LOW, AVWAP_SWING, SWING_LOW, BREAKOUT_RETEST,
    weight: float = 1.0  # POC, HVN, SWING_HIGH, HIGH_52W
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"price": _r(self.price), "kind": self.kind, "weight": _r(self.weight, 2), "note": self.note}


@dc.dataclass
class Breakout:
    trigger: float          # buy-stop level (just above resistance)
    stop: float
    target1: float
    target2: float
    reference_high: float   # the resistance being broken
    distance_pct: float     # % the price must rise to hit the trigger (from last close)
    volume_mult: float      # required volume vs 50-day average

    def to_dict(self) -> dict[str, Any]:
        return {k: _r(v) for k, v in dc.asdict(self).items()}


@dc.dataclass
class Setup:
    asof: str
    close: float
    atr: float
    regime: str
    trend_strength: float
    status: str
    signal_score: float
    tradeable: bool = False               # passes regime + score + R:R gates -> alerts allowed
    earnings_blackout: bool = False       # earnings within a few sessions: no new buys at all
    zone_low: float | None = None
    zone_high: float | None = None
    entry: float | None = None            # suggested limit price
    stop: float | None = None
    target1: float | None = None
    target2: float | None = None
    risk_per_share: float | None = None
    reward_risk: float | None = None      # to target1
    rr_to_resistance: float | None = None  # to the nearest overhead resistance
    distance_to_zone_pct: float | None = None  # +ve: % drop needed to reach zone top; <=0: in/below
    confluence: list[Level] = dc.field(default_factory=list)
    resistance: list[Level] = dc.field(default_factory=list)
    breakout: Breakout | None = None
    reasons: list[str] = dc.field(default_factory=list)
    warnings: list[str] = dc.field(default_factory=list)
    indicators: dict[str, float | None] = dc.field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = {k: getattr(self, k) for k in (
            "asof", "regime", "status", "tradeable", "earnings_blackout", "reasons", "warnings")}
        for k in ("close", "atr", "zone_low", "zone_high", "entry", "stop", "target1", "target2",
                  "risk_per_share"):
            d[k] = _r(getattr(self, k))
        for k in ("trend_strength", "reward_risk", "rr_to_resistance", "distance_to_zone_pct"):
            d[k] = _r(getattr(self, k), 2)
        d["signal_score"] = _r(self.signal_score, 1)
        d["confluence"] = [lv.to_dict() for lv in self.confluence]
        d["resistance"] = [lv.to_dict() for lv in self.resistance]
        d["breakout"] = self.breakout.to_dict() if self.breakout else None
        d["indicators"] = {k: _r(v) for k, v in self.indicators.items()}
        return d


def position_size(entry: float | None, stop: float | None, size: float, risk_pct: float,
                  max_position_pct: float) -> dict[str, float] | None:
    """Fixed-fractional sizing: lose `risk_pct` of the account if the stop is hit."""
    if not entry or not stop or entry <= stop or entry <= 0:
        return None
    risk_dollars = size * risk_pct / 100.0
    shares = math.floor(risk_dollars / (entry - stop) + 1e-9)          # 100 / (3.48 - 3.28) is 499.99...
    max_shares = math.floor(size * max_position_pct / 100.0 / entry + 1e-9)
    shares = max(0, min(shares, max_shares))
    if shares == 0:
        return None
    return {
        "shares": shares,
        "cost": round(shares * entry, 2),
        "risk_dollars": round(shares * (entry - stop), 2),
        "pct_of_account": round(100.0 * shares * entry / size, 1),
    }


def size_for_account(entry: Any, stop: Any, account: Any) -> dict[str, float] | None:
    """`position_size` with a watchlist's `account` block (size, risk_per_trade_pct, max_position_pct)."""
    a = account if isinstance(account, dict) else {}
    try:
        e, s = float(entry), float(stop)
        size, risk, cap = (float(a[k]) for k in ("size", "risk_per_trade_pct", "max_position_pct"))
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (e, s, size, risk, cap)) or size <= 0:
        return None
    return position_size(e, s, size, risk, cap)


def _r(x: Any, nd: int = 4) -> Any:
    """Round floats for compact, stable JSON; NaN/inf become None."""
    if x is None:
        return None
    try:
        xf = float(x)
    except (TypeError, ValueError):
        return x
    if not math.isfinite(xf):
        return None
    return round(xf, nd)


def clean(obj: Any, nd: int = 4) -> Any:
    """Recursively convert numpy/pandas scalars & round floats so json.dump works and diffs stay small."""
    if isinstance(obj, dict):
        return {str(k): clean(v, nd) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v, nd) for v in obj]
    if dc.is_dataclass(obj) and not isinstance(obj, type):
        return clean(obj.to_dict() if hasattr(obj, "to_dict") else dc.asdict(obj), nd)
    if isinstance(obj, bool) or obj is None or isinstance(obj, str):
        return obj
    if hasattr(obj, "item") and not isinstance(obj, (list, dict)):
        try:
            obj = obj.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        return _r(obj, nd)
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    return obj


def write_json(path: str | os.PathLike, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(clean(obj), fh, indent=1, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def read_json(path: str | os.PathLike, default: Any = None) -> Any:
    path = Path(path)
    if not path.exists():
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


REQUIRED_TOP = ("schema_version", "generated_at", "asof", "market", "stocks")
REQUIRED_STOCK = ("ticker", "name", "rank", "score", "last_close", "setup")
REQUIRED_SETUP = ("status", "regime", "zone_low", "zone_high", "entry", "stop", "target1",
                  "signal_score", "tradeable")


def validate_watchlist(d: dict[str, Any]) -> list[str]:
    """Return a list of problems (empty = valid)."""
    problems = [f"missing top-level key: {k}" for k in REQUIRED_TOP if k not in d]
    for i, s in enumerate(d.get("stocks", [])):
        problems += [f"stocks[{i}] missing {k}" for k in REQUIRED_STOCK if k not in s]
        setup = s.get("setup") or {}
        problems += [f"stocks[{i}].setup missing {k}" for k in REQUIRED_SETUP if k not in setup]
        if setup.get("status") not in STATUSES:
            problems.append(f"stocks[{i}].setup.status invalid: {setup.get('status')}")
    return problems
