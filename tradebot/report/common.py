"""Formatting helpers shared by the chart, Markdown and HTML renderers."""
from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any

try:
    from zoneinfo import ZoneInfo

    _ET: dt.tzinfo | None = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover - no tz database (e.g. bare Windows)
    _ET = None

DISCLAIMER = ("Not financial advice. Educational tool — markets are risky and past performance "
              "does not guarantee future results.")

STATUS_EMOJI = {
    "in_zone": "🟢", "below_zone": "🟡", "waiting": "⏳", "extended": "🔥",
    "invalidated": "🔴", "no_setup": "⚪",
    # live-only statuses (watcher / phone)
    "near": "👀", "breakout": "🚀",
}
STATUS_LABEL = {
    "in_zone": "In zone", "below_zone": "Below zone", "waiting": "Waiting", "extended": "Extended",
    "invalidated": "Invalidated", "no_setup": "No setup", "near": "Near", "breakout": "Breakout",
}
REGIME_EMOJI = {"risk_on": "🟢", "neutral": "🟡", "risk_off": "🔴"}
REGIME_LABEL = {"risk_on": "Risk-on", "neutral": "Neutral", "risk_off": "Risk-off"}

MINUS = "\u2212"
_LEGAL_SUFFIX = re.compile(
    r"(,?\s+(inc\.?|incorporated|corp\.?|corporation|co\.?|company|ltd\.?|limited|plc|llc|l\.?p\.?|"
    r"n\.?v\.?|s\.?a\.?|se|ag|s\.?p\.?a\.?|class [a-c]|common stock|ordinary shares|ads|adr))+\s*$",
    re.IGNORECASE)


def num(x: Any) -> float | None:
    """float(x) if it is a finite number, else None."""
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def money(x: Any, nd: int | None = None) -> str:
    """$3.96 / $0.8125 / $1,623 — "—" when missing."""
    v = num(x)
    if v is None:
        return "—"
    if nd is None:
        nd = 2 if abs(v) >= 1 else 4
    s = f"{abs(v):,.{nd}f}"
    return f"{MINUS if v < 0 else ''}${s}"


def pct(x: Any, nd: int = 1, sign: bool = True) -> str:
    v = num(x)
    if v is None:
        return "—"
    s = f"{abs(v):.{nd}f}%"
    if v < 0 and s.strip("0.%"):
        return MINUS + s
    return ("+" if sign and v > 0 else "") + s


def signed(x: Any, nd: int = 2, suffix: str = "") -> str:
    v = num(x)
    if v is None:
        return "—"
    s = f"{abs(v):.{nd}f}{suffix}"
    return (MINUS if v < 0 else "+" if v > 0 else "") + s


def compact(x: Any, prefix: str = "") -> str:
    """16051787361 -> 16.1B, 187873022 -> 188M."""
    v = num(x)
    if v is None:
        return "—"
    for div, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(v) >= div:
            q = v / div
            return f"{prefix}{q:.1f}{unit}" if abs(q) < 100 else f"{prefix}{q:.0f}{unit}"
    return f"{prefix}{v:.0f}"


def parse_ts(value: Any) -> dt.datetime | None:
    """Parse an ISO-8601 timestamp (trailing Z ok) into an aware UTC datetime."""
    if not value:
        return None
    if isinstance(value, dt.datetime):
        d = value
    else:
        try:
            d = dt.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc)


def _us_eastern_offset(d: dt.datetime) -> dt.timedelta:
    """Fallback US/Eastern offset (DST: 2nd Sun of March 07:00Z .. 1st Sun of Nov 06:00Z)."""
    y = d.year

    def nth_sunday(month: int, nth: int) -> dt.datetime:
        first = dt.datetime(y, month, 1, tzinfo=dt.timezone.utc)
        return first + dt.timedelta(days=(6 - first.weekday()) % 7 + 7 * (nth - 1))

    start = nth_sunday(3, 2) + dt.timedelta(hours=7)
    end = nth_sunday(11, 1) + dt.timedelta(hours=6)
    return dt.timedelta(hours=-4 if start <= d < end else -5)


def to_eastern(d: dt.datetime) -> dt.datetime:
    d = d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    if _ET is not None:
        return d.astimezone(_ET)
    off = _us_eastern_offset(d.astimezone(dt.timezone.utc))
    return d.astimezone(dt.timezone(off, "ET"))


def fmt_et(value: Any, with_day: bool = True) -> str:
    """'Fri Dec 18, 4:40 PM ET' (or '—')."""
    d = parse_ts(value)
    if d is None:
        return "—"
    e = to_eastern(d)
    hour = e.strftime("%I").lstrip("0") or "12"
    time = f"{hour}:{e.strftime('%M %p')} ET"
    return f"{e.strftime('%a %b')} {e.day}, {time}" if with_day else time


def fmt_day(value: Any) -> str:
    """'2026-12-21' -> 'Mon Dec 21' (passes through anything unparseable)."""
    if not value:
        return "—"
    try:
        d = dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value)
    return f"{d.strftime('%a %b')} {d.day}"


def short_name(name: Any, max_len: int = 32) -> str:
    """'SoFi Technologies, Inc.' -> 'SoFi Technologies'."""
    s = re.sub(r"\s+", " ", str(name or "")).strip()
    short = _LEGAL_SUFFIX.sub("", s).strip(" ,") or s
    if len(short) > max_len:
        short = short[:max_len - 1].rstrip(" ,.-") + "…"
    return short


def status_of(stock: dict[str, Any]) -> str:
    return str((stock.get("setup") or {}).get("status") or "no_setup")


def closeness_key(stock: dict[str, Any]) -> tuple[int, float, int]:
    """Sort key for "closest to a buy": in-zone first, then by distance to the zone (ascending),
    no-setup / invalidated after that and missing distances last."""
    status = status_of(stock)
    d = num((stock.get("setup") or {}).get("distance_to_zone_pct"))
    rank = int(num(stock.get("rank")) or 999)
    if status == "in_zone":
        group = 0
    elif d is None:
        group = 3
    elif status in ("invalidated", "no_setup"):
        group = 2
    else:
        group = 1
    return group, d if d is not None else math.inf, rank


def distance_text(stock: dict[str, Any]) -> str:
    """Plain-English position of the last close relative to the buy zone."""
    setup = stock.get("setup") or {}
    status = status_of(stock)
    d = num(setup.get("distance_to_zone_pct"))
    if status == "in_zone":
        return "in the buy zone now"
    if status == "invalidated":
        return "closed below the stop — setup invalid"
    if status == "no_setup":
        return "no valid setup right now"
    if status == "below_zone":
        return f"below the zone — wait for a reclaim of {money(setup.get('zone_low'))}"
    if d is None:
        return "distance unknown"
    if d <= 0:
        return "at the buy zone"
    tail = " (extended — don't chase)" if status == "extended" else ""
    return f"needs a {d:.1f}% dip to reach the zone{tail}"
