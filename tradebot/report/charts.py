"""Phone-legible daily charts: candles, EMA20/SMA50, the buy zone, trade levels and volume.

Rendered headless with matplotlib's Agg canvas (no pyplot state). Output is ~1000x700 px, sized so
labels stay readable when the PNG is shown 373 px wide in the GitHub iOS app.
"""
from __future__ import annotations

import io
import logging
import os
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter, MaxNLocator, NullLocator

from tradebot.report.common import STATUS_LABEL, num

log = logging.getLogger(__name__)

FIGSIZE = (5.0, 3.5)
DPI = 200
MAX_BYTES = 150_000

BG = "#0d1117"
GRID = "#21262d"
TEXT = "#e6edf3"
MUTED = "#8b949e"
UP = "#26a69a"
DOWN = "#ef5350"
EMA_C = "#f2cc60"
SMA_C = "#a371f7"
ZONE_C = "#2ea043"
ENTRY_C = "#58a6ff"
STOP_C = "#ff5c57"
TARGET_C = "#3fb950"
BREAKOUT_C = "#ff9e3d"
STATUS_C = {
    "in_zone": "#3fb950", "below_zone": "#d29922", "waiting": "#8b949e", "extended": "#ff9e3d",
    "invalidated": "#ff5c57", "no_setup": "#8b949e",
}


def _prepare(df: pd.DataFrame) -> pd.DataFrame:
    data = df.rename(columns=lambda c: str(c).strip().lower().replace(" ", "_")).copy()
    if "close" not in data.columns and "adj_close" in data.columns:
        data["close"] = data["adj_close"]
    if "close" not in data.columns:
        raise ValueError("price frame needs a 'close' column")
    for col in ("open", "high", "low", "volume"):
        if col not in data.columns:
            data[col] = data["close"] if col != "volume" else 0.0
    data = data[["open", "high", "low", "close", "volume"]].apply(pd.to_numeric, errors="coerce")
    data = data[np.isfinite(data["close"])]
    try:
        data = data.sort_index()
    except TypeError:
        pass
    for col in ("open", "high", "low"):
        data[col] = data[col].fillna(data["close"])
    data["high"] = data[["open", "high", "close"]].max(axis=1)
    data["low"] = data[["open", "low", "close"]].min(axis=1)
    data["volume"] = data["volume"].fillna(0.0).clip(lower=0)
    return data


def _spread(targets: list[float], gap: float, lo: float, hi: float,
            tiebreak: list[float] | None = None) -> list[float]:
    """Move label y-positions apart (>= gap) while staying close to their targets, within [lo, hi]."""
    if not targets:
        return []
    tb = tiebreak or targets
    order = sorted(range(len(targets)), key=lambda i: (targets[i], tb[i]))
    groups: list[list[int]] = [[i] for i in order]

    def place(group: list[int]) -> float:
        mean = sum(targets[i] for i in group) / len(group)
        start = mean - gap * (len(group) - 1) / 2
        span = gap * (len(group) - 1)
        return min(max(start, lo), max(lo, hi - span))

    starts = [place(g) for g in groups]
    merged = True
    while merged:
        merged = False
        for k in range(len(groups) - 1):
            top_of_lower = starts[k] + gap * (len(groups[k]) - 1)
            if starts[k + 1] - top_of_lower < gap - 1e-12:
                groups[k] = groups[k] + groups.pop(k + 1)
                starts.pop(k + 1)
                starts[k] = place(groups[k])
                merged = True
                break
    out = [0.0] * len(targets)
    for g, s in zip(groups, starts):
        for j, i in enumerate(g):
            out[i] = s + j * gap
    return out


def _price_fmt(v: float) -> str:
    return f"{v:,.2f}" if abs(v) >= 1 else f"{v:.3f}"


def _date_ticks(index: pd.Index) -> tuple[list[int], list[str]]:
    """Month-start ticks ('Jul', "Jan '27"); short windows get a few 'Dec 7' style day ticks."""
    if not isinstance(index, pd.DatetimeIndex) or len(index) < 2:
        return [], []
    ticks, labels = [], []
    prev = None
    for i, ts in enumerate(index):
        key = (ts.year, ts.month)
        if prev is not None and key != prev:
            ticks.append(i)
            labels.append(ts.strftime("%b '%y") if ts.month == 1 else ts.strftime("%b"))
        prev = key
    if len(ticks) > 7:  # long windows: every other month
        ticks, labels = ticks[::2], labels[::2]
    if len(ticks) < 2:
        step = max(1, len(index) // 4)
        ticks = list(range(0, len(index), step))[:5]
        labels = [f"{index[i].strftime('%b')} {index[i].day}" for i in ticks]
    return ticks, labels


def _levels(setup: dict[str, Any]) -> list[dict[str, Any]]:
    """Horizontal trade levels to draw (skips anything missing)."""
    out = []

    def add(key: str, label: str, value: Any, color: str, style: str, width: float) -> None:
        v = num(value)
        if v is not None and v > 0:
            out.append({"key": key, "label": label, "y": v, "color": color, "ls": style, "lw": width})

    add("target2", "T2", setup.get("target2"), TARGET_C, ":", 1.0)
    add("target1", "T1", setup.get("target1"), TARGET_C, ":", 1.1)
    bo = setup.get("breakout") or {}
    if isinstance(bo, dict):
        add("breakout", "BO", bo.get("trigger"), BREAKOUT_C, "-.", 0.9)
    add("entry", "Buy", setup.get("entry"), ENTRY_C, "-", 0.9)
    add("stop", "Stop", setup.get("stop"), STOP_C, "--", 1.1)
    return out


def render_chart(df: pd.DataFrame, stock: dict, path: str | Path, days: int = 130) -> Path:
    """Render a dark, phone-friendly PNG for one watchlist stock and return its path."""
    path = Path(path)
    data = _prepare(df)
    if data.empty:
        raise ValueError(f"{stock.get('ticker', '?')}: no price data to chart")
    close_all = data["close"]
    ema20 = close_all.ewm(span=20, adjust=False).mean()
    sma50 = close_all.rolling(50, min_periods=50).mean()
    days = max(int(days), 2)
    view = data.iloc[-days:]
    e20 = ema20.iloc[-days:].to_numpy(dtype=float)
    s50 = sma50.iloc[-days:].to_numpy(dtype=float)
    n = len(view)
    x = np.arange(n, dtype=float)
    o, h, lo_, c, vol = (view[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume"))

    setup = stock.get("setup") or {}
    ticker = str(stock.get("ticker") or "?")
    status = str(setup.get("status") or "no_setup")
    last = num(stock.get("last_close")) or float(c[-1])

    fig = Figure(figsize=FIGSIZE, dpi=DPI, facecolor=BG)
    FigureCanvasAgg(fig)
    gs = fig.add_gridspec(2, 1, height_ratios=[78, 22], hspace=0.06,
                          left=0.085, right=0.80, top=0.885, bottom=0.075)
    ax = fig.add_subplot(gs[0])
    axv = fig.add_subplot(gs[1], sharex=ax)
    for a in (ax, axv):
        a.set_facecolor(BG)
        for side, spine in a.spines.items():
            spine.set_visible(side == "bottom" and a is axv)
            spine.set_color(GRID)
        a.tick_params(colors=MUTED, labelsize=7.5, length=0, pad=2)
        a.grid(True, color=GRID, linewidth=0.5, alpha=0.9)
        a.set_axisbelow(True)

    # --- y range: candles + levels (far-away levels are pinned to the edge instead) ---------------
    lv = _levels(setup)
    zl, zh = num(setup.get("zone_low")), num(setup.get("zone_high"))
    has_zone = zl is not None and zh is not None and zh >= zl > 0
    c_lo, c_hi = float(np.nanmin(lo_)), float(np.nanmax(h))
    c_rng = max(c_hi - c_lo, abs(c_hi) * 0.02, 1e-6)
    lim_lo, lim_hi = c_lo - 0.6 * c_rng, c_hi + 0.6 * c_rng
    want = [y for y in [*(L["y"] for L in lv), *( [zl, zh] if has_zone else [])] if lim_lo <= y <= lim_hi]
    y_lo, y_hi = min([c_lo, *want]), max([c_hi, *want])
    pad = (y_hi - y_lo) * 0.06 or c_rng * 0.06
    y_lo, y_hi = y_lo - pad, y_hi + pad

    right_pad = max(4.0, n * 0.07)
    x_max = n - 1 + right_pad
    ax.set_xlim(-0.8, x_max)
    ax.set_ylim(y_lo, y_hi)

    # --- buy zone: faint band across history, solid from the last bar to the right edge -----------
    if has_zone and zh >= y_lo and zl <= y_hi:
        ax.axhspan(zl, zh, color=ZONE_C, alpha=0.10, lw=0, zorder=0.5)
        ax.fill_between([max(n - 1 - n * 0.12, 0), x_max], zl, zh, color=ZONE_C, alpha=0.32, lw=0,
                        zorder=0.6, label="Buy zone")

    # --- candles --------------------------------------------------------------------------------
    up = c >= o
    colors = np.where(up, UP, DOWN)
    ax.vlines(x, lo_, h, colors=colors, linewidth=0.6, zorder=2)
    body_lo = np.minimum(o, c)
    body_h = np.maximum(np.abs(c - o), (y_hi - y_lo) * 0.002)
    ax.bar(x, body_h, bottom=body_lo, width=0.62, color=colors, linewidth=0, zorder=3)

    # --- moving averages ------------------------------------------------------------------------
    ax.plot(x, e20, color=EMA_C, linewidth=1.0, label="EMA20", zorder=4)
    if np.isfinite(s50).any():
        ax.plot(x, s50, color=SMA_C, linewidth=1.0, label="SMA50", zorder=4)

    # --- trade levels (drawn over the recent part of the chart, through the right edge) ----------
    x_from = max(n - 1 - n * 0.35, 0) / (x_max + 0.8)
    for L in lv:
        if y_lo <= L["y"] <= y_hi:
            ax.axhline(L["y"], xmin=x_from, xmax=1, color=L["color"], linestyle=L["ls"],
                       linewidth=L["lw"], zorder=5, alpha=0.95)

    # --- right-edge price tags (de-overlapped, with leader ticks) --------------------------------
    tags = [dict(L) for L in lv]
    tags.append({"key": "last", "label": "", "y": last, "color": TEXT, "text_color": BG})
    gap = (y_hi - y_lo) * 0.075
    inside = [t for t in tags if y_lo <= t["y"] <= y_hi]
    pinned_hi = [t for t in tags if t["y"] > y_hi]
    pinned_lo = [t for t in tags if t["y"] < y_lo]
    for t in pinned_hi:
        t["label"] = f"{t['label']}↑"
    for t in pinned_lo:
        t["label"] = f"{t['label']}↓"
    edge = gap * 0.5
    all_t = inside + pinned_hi + pinned_lo
    targets = [min(max(t["y"], y_lo + edge), y_hi - edge) for t in all_t]
    placed = _spread(targets, gap, y_lo + edge, y_hi - edge, tiebreak=[t["y"] for t in all_t])
    ytrans = ax.get_yaxis_transform()  # x in axes fraction, y in data units
    n_inside = len(inside)
    for k, (t, y_tag, y_true) in enumerate(zip(all_t, placed, targets)):
        if k < n_inside:  # leader tick from the level to its (possibly nudged) tag
            ax.plot([1.0, 1.03], [y_true, y_tag], transform=ytrans, color=t["color"], lw=0.8,
                    clip_on=False, zorder=9, solid_capstyle="butt")
        ax.text(1.035, y_tag, f"{t['label']} {_price_fmt(t['y'])}".strip(), transform=ytrans,
                fontsize=7.5, fontweight="bold", color=t.get("text_color", "#0d1117"), ha="left",
                va="center", clip_on=False, zorder=10,
                bbox={"boxstyle": "round,pad=0.22", "fc": t["color"], "ec": "none"})

    # --- volume -----------------------------------------------------------------------------------
    axv.bar(x, vol, width=0.62, color=colors, alpha=0.55, linewidth=0)
    vmax = float(np.nanmax(vol)) if np.isfinite(vol).any() else 0.0
    axv.set_ylim(0, vmax * 1.08 if vmax > 0 else 1)
    axv.yaxis.set_major_locator(NullLocator())
    axv.text(0.005, 0.93, "Vol", transform=axv.transAxes, color=MUTED, fontsize=7, va="top", ha="left")
    if vmax <= 0:
        axv.text(0.5, 0.5, "no volume data", transform=axv.transAxes, color=MUTED, fontsize=7,
                 ha="center", va="center")
    ticks, labels = _date_ticks(view.index)
    axv.set_xticks(ticks)
    axv.set_xticklabels(labels)
    ax.tick_params(labelbottom=False)
    ax.yaxis.set_major_locator(MaxNLocator(5))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: _price_fmt(v)))

    # --- title + legend -------------------------------------------------------------------------
    label = STATUS_LABEL.get(status, status.replace("_", " ").title())
    head = fig.text(0.02, 0.955, f"{ticker}  ${_price_fmt(last)} · ", color=TEXT, fontsize=12,
                    fontweight="bold", ha="left", va="center")
    bbox = head.get_window_extent(renderer=fig.canvas.get_renderer())
    x_status = fig.transFigure.inverted().transform((bbox.x1, bbox.y0))[0]
    fig.text(x_status, 0.955, label, color=STATUS_C.get(status, TEXT), fontsize=12,
             fontweight="bold", ha="left", va="center")
    chg = num(stock.get("chg_1d_pct"))
    if chg is not None:
        fig.text(0.98, 0.955, f"{'+' if chg > 0 else ''}{chg:.2f}%", color=UP if chg >= 0 else DOWN,
                 fontsize=10, fontweight="bold", ha="right", va="center")
    leg = ax.legend(loc="upper left", fontsize=6.5, frameon=True, ncol=3, handlelength=1.2,
                    borderpad=0.3, columnspacing=0.8, handletextpad=0.4)
    leg.get_frame().set_facecolor(BG)
    leg.get_frame().set_edgecolor("none")
    leg.get_frame().set_alpha(0.7)
    for txt in leg.get_texts():
        txt.set_color(MUTED)

    path.parent.mkdir(parents=True, exist_ok=True)
    _save_png(fig, path)
    return path


def _save_png(fig: Figure, path: Path) -> None:
    """Write the PNG atomically; palette-quantize if the truecolor file would be too large."""
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor(), dpi=DPI,
                pil_kwargs={"optimize": True})
    blob = buf.getvalue()
    if len(blob) > MAX_BYTES:
        try:
            from PIL import Image

            img = Image.open(io.BytesIO(blob)).convert("RGB")
            out = io.BytesIO()
            img.quantize(colors=128, method=Image.Quantize.MEDIANCUT).save(out, format="PNG", optimize=True)
            blob = out.getvalue()
        except Exception as exc:  # pragma: no cover - Pillow always ships with matplotlib
            log.debug("png quantize failed: %s", exc)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, path)


def render_all_charts(watchlist: dict, prices: dict[str, pd.DataFrame], out_dir: str | Path,
                      root: str | Path) -> dict[str, str]:
    """Chart every watchlist stock that has prices. Returns {ticker: path relative to root (POSIX)}."""
    out_dir, root = Path(out_dir), Path(root)
    result: dict[str, str] = {}
    for stock in (watchlist or {}).get("stocks") or []:
        ticker = str(stock.get("ticker") or "")
        df = prices.get(ticker) if ticker else None
        if df is None or len(df) == 0:
            continue
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in ticker)
        target = out_dir / f"{safe}.png"
        try:
            render_chart(df, stock, target)
        except Exception as exc:  # one bad frame must not kill the report
            log.warning("chart for %s failed: %s", ticker, exc)
            continue
        try:
            rel = target.resolve().relative_to(root.resolve())
        except ValueError:
            rel = Path(os.path.relpath(target.resolve(), root.resolve()))
        result[ticker] = rel.as_posix()
    return result


__all__ = ["render_chart", "render_all_charts"]
