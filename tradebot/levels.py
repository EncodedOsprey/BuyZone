"""Buy-zone engine: support confluence -> buy zone, limit entry, stop, targets, status, score.

The same engine drives the live watchlist (setup on the last bar) and every backtest (setup on
each historical bar). It is causal: `setup_at(t)` only reads bars <= t, and swing points are
only used once they are confirmed (k bars after the pivot).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from tradebot import indicators as ind
from tradebot.config import SignalCfg
from tradebot.schema import (BELOW_ZONE, DOWNTREND, EXTENDED, IN_ZONE, INVALIDATED, NEUTRAL,
                             NO_SETUP, RISK_NEUTRAL, RISK_OFF, RISK_ON, UPTREND, WAITING,
                             Breakout, Level, Setup)

PIVOT_K = 3              # bars on each side of a swing point
STRUCTURE_BARS = 120     # how far back swing points are considered
PROFILE_BARS = 126       # volume-profile window (~6 months)
INSTITUTIONAL = {"SMA50", "SMA200", "AVWAP_LOW", "BREAKOUT_RETEST"}
LABELS = {
    "EMA20": "20-day EMA", "SMA50": "50-day average", "SMA200": "200-day average",
    "AVWAP_LOW": "VWAP from the 6-month low", "AVWAP_SWING": "VWAP from the last swing low",
    "SWING_LOW": "swing low", "BREAKOUT_RETEST": "old resistance (breakout retest)",
    "POC": "heaviest-volume price (POC)", "HVN": "high-volume node",
}


def _fmt(x: float) -> str:
    return f"${x:,.2f}" if x >= 1 else f"${x:,.4f}"


def tick_size(price: float) -> float:
    """US stocks quote in $0.01 steps from $1.00 up and $0.0001 below (Reg NMS Rule 612)."""
    return 0.01 if price >= 1.0 else 0.0001


def to_tick(price: float) -> float:
    """Nearest valid order price, so the levels shown are exactly the ones sized and traded."""
    step = tick_size(price)
    return round(round(price / step) * step, 4)


def _ticked_risk(entry: float, risk: float) -> tuple[float, float, float]:
    """(entry, stop, risk) on valid prices, keeping the stop at least one tick under the entry."""
    entry = to_tick(entry)
    stop = to_tick(entry - risk)
    if stop >= entry:
        stop = to_tick(entry - tick_size(entry - risk))
    return entry, stop, entry - stop


class LevelEngine:
    def __init__(self, df: pd.DataFrame, cfg: SignalCfg, bench_close: pd.Series | None = None):
        self.df = df
        self.cfg = cfg
        self.idx = df.index
        self._dates: list[str] | None = None
        self._memo: dict[tuple[int, str], Setup] = {}
        self.o = df["open"].to_numpy(float)
        self.h = df["high"].to_numpy(float)
        self.l = df["low"].to_numpy(float)
        self.c = df["close"].to_numpy(float)
        self.v = df["volume"].to_numpy(float)
        close = df["close"]
        self.atr = ind.atr(df, 14).to_numpy()
        self.ema20 = ind.ema(close, 20).to_numpy()
        self.sma50 = ind.sma(close, 50).to_numpy()
        self.sma200 = ind.sma(close, 200).to_numpy()
        self.rsi2 = ind.rsi(close, 2).to_numpy()
        self.rsi14 = ind.rsi(close, 14).to_numpy()
        self.avgvol50 = ind.sma(df["volume"], 50).to_numpy()
        self.vol5 = ind.sma(df["volume"], 5).to_numpy()
        self.updown = ind.up_down_volume_ratio(df, 50).to_numpy()
        self.hi55 = df["high"].rolling(cfg.breakout_lookback, min_periods=cfg.breakout_lookback).max().to_numpy()
        self.hi252 = df["high"].rolling(252, min_periods=120).max().to_numpy()
        tp = (self.h + self.l + self.c) / 3.0
        self.cum_pv = np.cumsum(tp * self.v)
        self.cum_v = np.cumsum(self.v)
        ph, pl = ind.pivots(self.h, self.l, PIVOT_K, PIVOT_K)
        self.ph_idx = np.where(ph)[0]
        self.pl_idx = np.where(pl)[0]
        self.bench = None
        if bench_close is not None and len(bench_close):
            self.bench = bench_close.reindex(self.idx).ffill().to_numpy(float)

    # ------------------------------------------------------------ helpers
    @property
    def dates(self) -> list[str]:
        if self._dates is None:
            self._dates = [d.date().isoformat() for d in self.idx]
        return self._dates

    def _date(self, i: int) -> str:
        return self.idx[i].strftime("%b %d")

    def _supports(self, t: int, ref: float, atr: float) -> list[Level]:
        c, h, l, v = self.c, self.h, self.l, self.v
        out: list[Level] = []

        def add(kind: str, price: float, weight: float, note: str = "") -> None:
            if price is not None and math.isfinite(price) and 0 < price < ref:
                out.append(Level(float(price), kind, float(weight), note or LABELS.get(kind, kind)))

        add("EMA20", self.ema20[t], 1.0)
        add("SMA50", self.sma50[t], 1.5)
        add("SMA200", self.sma200[t], 1.25)
        w0 = max(0, t - PROFILE_BARS + 1)
        a = w0 + int(np.argmin(l[w0:t + 1]))
        if a < t - 5:
            add("AVWAP_LOW", ind.anchored_vwap_at(self.cum_pv, self.cum_v, a, t), 1.5,
                f"VWAP from the {self._date(a)} low")
        lo_win = self.pl_idx[(self.pl_idx >= t - STRUCTURE_BARS) & (self.pl_idx <= t - PIVOT_K)]
        for i in lo_win:
            p = l[i]
            if np.min(c[i + 1:t + 1]) < p - 0.1 * atr:
                continue  # undercut on a closing basis -> no longer support
            touches = int(np.sum(np.abs(l[i + PIVOT_K + 1:t + 1] - p) <= 0.25 * atr))
            add("SWING_LOW", p, 1.0 + 0.25 * min(touches, 2), f"swing low {self._date(i)}")
        if len(lo_win):
            a = int(lo_win[-1])
            if a < t - 2:
                add("AVWAP_SWING", ind.anchored_vwap_at(self.cum_pv, self.cum_v, a, t), 1.0,
                    f"VWAP from the {self._date(a)} swing low")
        hi_win = self.ph_idx[(self.ph_idx >= t - STRUCTURE_BARS) & (self.ph_idx <= t - PIVOT_K)]
        for i in hi_win:
            p = h[i]
            after = c[i + 1:t + 1]
            if c[t] > p and np.max(after) > p + 0.5 * atr:
                add("BREAKOUT_RETEST", p, 1.25, f"old high {self._date(i)} (now support)")
        centers, vols = ind.volume_profile(h[w0:t + 1], l[w0:t + 1], v[w0:t + 1], bins=40)
        for k, (price, share) in enumerate(ind.profile_peaks(centers, vols, max_peaks=3)):
            add("POC" if k == 0 else "HVN", price, min(0.75 + 3 * share, 1.5))
        return out

    def _resistance(self, t: int, above: float, atr: float, broken: list[float]) -> list[Level]:
        c, h = self.c, self.h
        out: list[Level] = []
        hi_win = self.ph_idx[(self.ph_idx >= t - 250) & (self.ph_idx <= t - PIVOT_K)]
        for i in hi_win:
            p = h[i]
            if p > above and np.max(c[i + 1:t + 1]) < p:
                out.append(Level(float(p), "SWING_HIGH", 1.0, f"swing high {self._date(i)}"))
        if math.isfinite(self.hi252[t]) and self.hi252[t] > above:
            out.append(Level(float(self.hi252[t]), "HIGH_52W", 1.5, "52-week high"))
        for p in broken:
            if p > above:
                out.append(Level(float(p), "BROKEN_SUPPORT", 1.0, "broken support"))
        for kind, arr in (("SMA50", self.sma50), ("SMA200", self.sma200)):
            if math.isfinite(arr[t]) and arr[t] > max(above, c[t]):
                out.append(Level(float(arr[t]), kind, 1.0, LABELS[kind] + " overhead"))
        out.sort(key=lambda lv: lv.price)
        merged: list[Level] = []
        for lv in out:  # collapse near-duplicates
            if merged and lv.price - merged[-1].price < 0.25 * atr:
                if lv.weight > merged[-1].weight:
                    merged[-1] = lv
                continue
            merged.append(lv)
        return merged[:4]

    @staticmethod
    def _cluster(levels: list[Level], tol: float, max_span: float) -> list[list[Level]]:
        clusters: list[list[Level]] = []
        for lv in sorted(levels, key=lambda x: x.price):
            if clusters and lv.price - clusters[-1][-1].price <= tol and \
                    lv.price - clusters[-1][0].price <= max_span:
                clusters[-1].append(lv)
            else:
                clusters.append([lv])
        return clusters

    @staticmethod
    def _weight(cluster: list[Level]) -> float:
        """Confluence strength: distinct kinds count fully, repeats of a kind add a little."""
        by_kind: dict[str, list[float]] = {}
        for lv in cluster:
            by_kind.setdefault(lv.kind, []).append(lv.weight)
        return sum(max(ws) + 0.25 * min(len(ws) - 1, 2) for ws in by_kind.values())

    # ------------------------------------------------------------ main
    def setup_at(self, t: int, market_regime: str = RISK_NEUTRAL) -> Setup:
        """Setup as of the close of bar t (uses bars <= t only). Cached; treat as read-only."""
        key = (t, market_regime)
        if key not in self._memo:
            self._memo[key] = self._setup_at(t, market_regime)
        return self._memo[key]

    def _setup_at(self, t: int, market_regime: str) -> Setup:
        cfg = self.cfg
        c = float(self.c[t])
        atr = float(self.atr[t]) if math.isfinite(self.atr[t]) else math.nan
        asof = self.idx[t].date().isoformat()
        if t < 210 or not math.isfinite(atr) or atr <= 0 or not math.isfinite(self.sma200[t]):
            return Setup(asof=asof, close=c, atr=atr if math.isfinite(atr) else 0.0, regime=NEUTRAL,
                         trend_strength=0.0, status=NO_SETUP, signal_score=0.0,
                         reasons=["Not enough history to map support levels yet"])
        ema20, sma50, sma200 = self.ema20[t], self.sma50[t], self.sma200[t]
        slope50 = sma50 - self.sma50[t - 10]
        slope200 = sma200 - self.sma200[t - 20]
        conds = [c > ema20, ema20 > sma50, sma50 > sma200, slope50 > 0, slope200 > 0, c > sma200]
        strength = float(np.mean(conds))
        if c > sma50 and slope50 > 0 and c > sma200:
            regime = UPTREND
        elif c < sma50 and slope50 < 0 and c < sma200:
            regime = DOWNTREND
        else:
            regime = NEUTRAL

        rs63 = None
        if self.bench is not None and t >= 63 and math.isfinite(self.bench[t - 63]) and self.bench[t - 63] > 0:
            rs63 = (c / self.c[t - 63] - 1) - (self.bench[t] / self.bench[t - 63] - 1)
        vol_ratio5 = self.vol5[t] / self.avgvol50[t] if self.avgvol50[t] > 0 else math.nan
        indicators = {
            "rsi2": self.rsi2[t], "rsi14": self.rsi14[t], "ema20": ema20, "sma50": sma50,
            "sma200": sma200, "atr_pct": atr / c * 100, "avg_vol50": self.avgvol50[t],
            "vol_ratio5": vol_ratio5, "rs_63d": rs63, "high_55d": self.hi55[t],
            "high_52w": self.hi252[t], "updown_vol": self.updown[t],
        }
        setup = Setup(asof=asof, close=c, atr=atr, regime=regime, trend_strength=strength,
                      status=NO_SETUP, signal_score=0.0, indicators=indicators)
        setup.breakout = self._breakout(t, atr, regime) if cfg.breakout else None

        ref = float(np.max(self.c[max(0, t - 4):t + 1]))
        hw = cfg.zone_half_width_atr * atr
        supports = self._supports(t, ref, atr)
        clusters = self._cluster(supports, tol=0.5 * atr, max_span=1.0 * atr)
        best, best_score, broken = None, -1.0, []
        for cl in clusters:
            w = self._weight(cl)
            center = sum(lv.price * lv.weight for lv in cl) / sum(lv.weight for lv in cl)
            depth = (ref - center) / atr
            if not (cfg.min_zone_depth_atr <= depth <= cfg.max_zone_depth_atr):
                continue
            zl = min(center - hw, min(lv.price for lv in cl) - 0.1 * atr)
            if c < zl - cfg.stop_buffer_atr * atr:
                broken.append(center)
                continue
            score = w / (1 + 0.15 * depth)
            if score > best_score:
                best, best_score = (cl, w, center), score

        if regime == DOWNTREND:
            setup.reasons.append("Downtrend: price is below a falling 50-day and the 200-day average. "
                                 "No buy zone until the trend repairs.")
            setup.resistance = self._resistance(t, c, atr, broken)
            setup.breakout = None
            return setup
        if best is None:
            if broken:
                setup.status = INVALIDATED
                setup.reasons.append("Price closed below its support zone; waiting for a new base.")
            else:
                setup.reasons.append("No support confluence within reach; no buy zone right now.")
            setup.resistance = self._resistance(t, c, atr, broken)
            return setup

        cl, weight, center = best
        zl = min(center - hw, min(lv.price for lv in cl) - 0.1 * atr)
        zh = max(center + hw, max(lv.price for lv in cl) + 0.1 * atr)
        if zh - zl > 1.2 * atr:
            zl, zh = center - 0.6 * atr, center + 0.6 * atr
        entry = zl + 0.6 * (zh - zl)
        stop = zl - cfg.stop_buffer_atr * atr
        below = [self.l[i] for i in self.pl_idx[(self.pl_idx >= t - STRUCTURE_BARS) & (self.pl_idx <= t - PIVOT_K)]
                 if self.l[i] < zl]
        if below:
            swing_stop = max(below) - 0.2 * atr
            if entry - swing_stop <= cfg.max_stop_atr * atr:
                stop = min(stop, swing_stop)
        risk = float(np.clip(entry - stop, cfg.min_stop_atr * atr, cfg.max_stop_atr * atr))
        zl, zh = to_tick(zl), to_tick(zh)
        entry, stop, risk = _ticked_risk(entry, risk)
        t1 = to_tick(entry + cfg.target_r[0] * risk)
        t2 = to_tick(entry + (cfg.target_r[1] if len(cfg.target_r) > 1 else cfg.target_r[0] + 1) * risk)
        resistance = self._resistance(t, entry + 0.1 * risk, atr, broken)
        rr_res = (resistance[0].price - entry) / risk if resistance else None

        if c > zh:
            status = EXTENDED if c > ema20 + cfg.extended_atr * atr else WAITING
        elif c >= zl:
            status = IN_ZONE
        else:
            status = BELOW_ZONE
        dist = (c - zh) / c * 100 if c > zh else (0.0 if c >= zl else (c - zl) / c * 100)

        pts = 25 * strength + 20 * min(weight / 4.0, 1.0)
        if math.isfinite(vol_ratio5):
            pts += 10 if vol_ratio5 < 0.8 else 5 if vol_ratio5 < 1.0 else 0
        rr_eff = 3.0 if rr_res is None else rr_res
        pts += 15 if rr_eff >= 3 else 10 if rr_eff >= 2 else 5 if rr_eff >= 1.5 else 0
        pts += {RISK_ON: 10, RISK_NEUTRAL: 5, RISK_OFF: 0}.get(market_regime, 5)
        if rs63 is not None:
            pts += 10 if rs63 > 0.10 else 6 if rs63 > 0 else 0
        else:
            pts += 4
        if any(lv.kind in INSTITUTIONAL for lv in cl):
            pts += 5
        ud = self.updown[t]
        if math.isfinite(ud) and ud > 1.2:
            pts += 5

        setup.status = status
        setup.zone_low, setup.zone_high, setup.entry = zl, zh, entry
        setup.stop, setup.target1, setup.target2 = stop, t1, t2
        setup.risk_per_share = risk
        setup.reward_risk = (t1 - entry) / risk
        setup.rr_to_resistance = rr_res
        setup.distance_to_zone_pct = dist
        setup.confluence = sorted(cl, key=lambda lv: -lv.weight)
        setup.resistance = resistance
        setup.signal_score = float(min(pts, 100.0))

        names = ", ".join(f"{lv.note} {_fmt(lv.price)}" for lv in setup.confluence[:4])
        setup.reasons.append(f"Buy zone {_fmt(zl)}–{_fmt(zh)} where {len(cl)} supports line up: {names}.")
        setup.reasons.append(f"{regime.title()} (trend strength {strength:.0%}). Limit entry {_fmt(entry)}, "
                             f"stop {_fmt(stop)} ({risk / entry:.1%} risk), targets {_fmt(t1)} / {_fmt(t2)}.")
        if rr_res is not None:
            setup.reasons.append(f"Nearest resistance {_fmt(resistance[0].price)} "
                                 f"({resistance[0].note}) = {rr_res:.1f}R of upside.")
        else:
            setup.reasons.append("No overhead resistance (at 52-week highs).")
        if math.isfinite(vol_ratio5) and vol_ratio5 < 0.8:
            setup.reasons.append("Volume is drying up on the pullback (healthy).")
        if status == EXTENDED:
            setup.warnings.append(f"Extended {((c - ema20) / atr):.1f} ATR above the 20-day EMA: don't chase.")
        if status == BELOW_ZONE:
            setup.warnings.append(f"Closed below the zone: wait for a close back above {_fmt(zl)}.")
        if risk / entry > 0.12:
            setup.warnings.append(f"Wide stop ({risk / entry:.0%} of price): size the position down.")
        if market_regime == RISK_OFF:
            setup.warnings.append("Market is risk-off: new buys paused.")
        if rr_res is not None and rr_res < 1.0:
            setup.warnings.append("Resistance is close overhead: limited upside from the zone.")
        setup.tradeable = bool(
            status in (WAITING, IN_ZONE, EXTENDED) and regime != DOWNTREND
            and setup.signal_score >= cfg.min_signal_score and market_regime != RISK_OFF
            and (rr_res is None or rr_res >= 1.0) and cfg.pullback)
        return setup

    def _breakout(self, t: int, atr: float, regime: str) -> Breakout | None:
        cfg = self.cfg
        hi = self.hi55[t]
        if regime == DOWNTREND or not math.isfinite(hi) or hi <= 0:
            return None
        c = self.c[t]
        if c < hi * (1 - cfg.breakout_near_pct / 100):
            return None
        trigger = hi + 0.1 * atr
        stop = max(float(np.min(self.l[max(0, t - 4):t + 1])) - 0.1 * atr, trigger - 1.5 * atr)
        risk = float(np.clip(trigger - stop, 1.0 * atr, 2.5 * atr))
        trigger, stop, risk = _ticked_risk(trigger, risk)
        return Breakout(trigger=trigger, stop=stop, target1=to_tick(trigger + cfg.target_r[0] * risk),
                        target2=to_tick(trigger + (cfg.target_r[1] if len(cfg.target_r) > 1 else 3.0) * risk),
                        reference_high=float(hi), distance_pct=(trigger - c) / c * 100,
                        volume_mult=cfg.breakout_volume_mult)


def compute_setup(df: pd.DataFrame, cfg: SignalCfg, market_regime: str = RISK_NEUTRAL,
                  bench_close: pd.Series | None = None) -> Setup:
    return LevelEngine(df, cfg, bench_close)._setup_at(len(df) - 1, market_regime)
