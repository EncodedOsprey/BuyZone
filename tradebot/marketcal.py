"""NYSE trading calendar with no third-party dependencies (stdlib `zoneinfo` only).

Full-day holidays and 1:00 pm ET early closes follow the current NYSE rules (valid from 2013);
one-off closures (national days of mourning, storms) are deliberately ignored. Times returned are
UTC-aware datetimes; naive datetimes passed in are treated as UTC.

`python -m tradebot.marketcal [--grace MIN | --trading-day]` prints ``run=true|false`` for a
GitHub Actions gate.
"""
from __future__ import annotations

import datetime as dt
import sys
from functools import lru_cache
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
UTC = dt.timezone.utc
OPEN_ET = dt.time(9, 30)
CLOSE_ET = dt.time(16, 0)
EARLY_CLOSE_ET = dt.time(13, 0)
MON, TUE, WED, THU, FRI, SAT, SUN = range(7)
_DAY = dt.timedelta(days=1)

DateLike = dt.date | dt.datetime | str


def _easter(year: int) -> dt.date:
    """Gregorian Easter Sunday (anonymous Gregorian / Meeus algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month, day = divmod(h + l_ - 7 * m + 114, 31)
    return dt.date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    first = dt.date(year, month, 1)
    return first + dt.timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
    last = dt.date(year + month // 12, month % 12 + 1, 1) - _DAY
    return last - dt.timedelta(days=(last.weekday() - weekday) % 7)


def _observed(d: dt.date) -> dt.date:
    """Saturday holidays move to Friday, Sunday holidays to Monday."""
    if d.weekday() == SAT:
        return d - _DAY
    if d.weekday() == SUN:
        return d + _DAY
    return d


@lru_cache(maxsize=512)
def holidays(year: int) -> dict[dt.date, str]:
    """Full-day NYSE holidays (observed dates) in `year`."""
    h: dict[dt.date, str] = {}
    new_year = dt.date(year, 1, 1)
    if new_year.weekday() == SUN:
        new_year += _DAY
    if new_year.weekday() != SAT:  # NYSE does not observe a Saturday New Year's Day on Friday
        h[new_year] = "New Year's Day"
    h[_nth_weekday(year, 1, MON, 3)] = "Martin Luther King Jr. Day"
    h[_nth_weekday(year, 2, MON, 3)] = "Washington's Birthday"
    h[_easter(year) - 2 * _DAY] = "Good Friday"
    h[_last_weekday(year, 5, MON)] = "Memorial Day"
    if year >= 2022:
        h[_observed(dt.date(year, 6, 19))] = "Juneteenth"
    h[_observed(dt.date(year, 7, 4))] = "Independence Day"
    h[_nth_weekday(year, 9, MON, 1)] = "Labor Day"
    h[_nth_weekday(year, 11, THU, 4)] = "Thanksgiving Day"
    h[_observed(dt.date(year, 12, 25))] = "Christmas Day"
    return h


@lru_cache(maxsize=512)
def early_closes(year: int) -> dict[dt.date, str]:
    """1:00 pm ET early closes in `year`."""
    e: dict[dt.date, str] = {}
    jul3 = dt.date(year, 7, 3)
    if jul3.weekday() <= THU:  # Friday Jul 3 is itself the observed holiday
        e[jul3] = "Independence Day eve"
    e[_nth_weekday(year, 11, THU, 4) + _DAY] = "Day after Thanksgiving"
    xmas_eve = dt.date(year, 12, 24)
    if xmas_eve.weekday() <= THU:  # Friday Dec 24 is the observed Christmas holiday
        e[xmas_eve] = "Christmas Eve"
    return e


def _as_date(d: DateLike) -> dt.date:
    if isinstance(d, dt.datetime):
        return d.astimezone(ET).date() if d.tzinfo is not None else d.date()
    if isinstance(d, dt.date):
        return d
    return dt.date.fromisoformat(str(d)[:10])


def _utc(now_utc: dt.datetime | None) -> dt.datetime:
    if now_utc is None:
        return dt.datetime.now(UTC)
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=UTC)
    return now_utc.astimezone(UTC)


def now_et() -> dt.datetime:
    """Current time in New York."""
    return dt.datetime.now(ET)


def session_date(now_utc: dt.datetime | None = None) -> dt.date:
    """The New York calendar date of `now_utc` (the session a run belongs to)."""
    return _utc(now_utc).astimezone(ET).date()


def is_holiday(d: DateLike) -> bool:
    d = _as_date(d)
    return d in holidays(d.year)


def is_early_close(d: DateLike) -> bool:
    d = _as_date(d)
    return is_trading_day(d) and d in early_closes(d.year)


def is_trading_day(d: DateLike) -> bool:
    d = _as_date(d)
    return d.weekday() < SAT and d not in holidays(d.year)


def session_bounds(d: DateLike) -> tuple[dt.datetime, dt.datetime] | None:
    """(open, close) of the regular session on `d` as UTC datetimes, or None if closed."""
    d = _as_date(d)
    if not is_trading_day(d):
        return None
    close_t = EARLY_CLOSE_ET if d in early_closes(d.year) else CLOSE_ET
    return (dt.datetime.combine(d, OPEN_ET, tzinfo=ET).astimezone(UTC),
            dt.datetime.combine(d, close_t, tzinfo=ET).astimezone(UTC))


def is_market_open(now_utc: dt.datetime | None = None, grace_minutes: float = 0.0,
                   pre_minutes: float = 0.0) -> bool:
    """True during the regular session; `grace_minutes` extends it past the close and
    `pre_minutes` starts it that much before the open."""
    now = _utc(now_utc)
    bounds = session_bounds(now.astimezone(ET).date())
    if bounds is None:
        return False
    return (bounds[0] - dt.timedelta(minutes=max(0.0, pre_minutes)) <= now
            < bounds[1] + dt.timedelta(minutes=max(0.0, grace_minutes)))


def next_trading_day(d: DateLike) -> dt.date:
    """First trading day strictly after `d`."""
    d = _as_date(d) + _DAY
    while not is_trading_day(d):
        d += _DAY
    return d


def previous_trading_day(d: DateLike) -> dt.date:
    """Last trading day strictly before `d`."""
    d = _as_date(d) - _DAY
    while not is_trading_day(d):
        d -= _DAY
    return d


def last_completed_session(now_utc: dt.datetime | None = None) -> dt.date:
    """Most recent session whose close is at or before `now_utc`."""
    now = _utc(now_utc)
    today = now.astimezone(ET).date()
    bounds = session_bounds(today)
    if bounds is not None and now >= bounds[1]:
        return today
    return previous_trading_day(today)


def session_fraction_elapsed(now_utc: dt.datetime | None = None) -> float:
    """Share of today's session elapsed: 0 before the open, 1 after the close or on closed days."""
    now = _utc(now_utc)
    bounds = session_bounds(now.astimezone(ET).date())
    if bounds is None:
        return 1.0
    start, end = bounds
    if now <= start:
        return 0.0
    if now >= end:
        return 1.0
    return (now - start) / (end - start)


def trading_days(start: DateLike, end: DateLike) -> list[dt.date]:
    """Trading days in [start, end] (inclusive)."""
    d, end_d = _as_date(start), _as_date(end)
    out = []
    while d <= end_d:
        if is_trading_day(d):
            out.append(d)
        d += _DAY
    return out


def main(argv: list[str] | None = None) -> int:
    """Print `run=true|false` (for $GITHUB_OUTPUT) and a human status line on stderr."""
    import argparse

    ap = argparse.ArgumentParser(prog="python -m tradebot.marketcal",
                                 description="Is the NYSE regular session open right now?")
    ap.add_argument("--grace", type=float, default=0.0,
                    help="also report open for this many minutes after the close (final pass)")
    ap.add_argument("--pre", type=float, default=0.0,
                    help="also report open this many minutes before the open (pre-market orders push)")
    ap.add_argument("--trading-day", action="store_true",
                    help="run=true if today (ET) is a trading day, whatever the time")
    args = ap.parse_args(argv)
    now = dt.datetime.now(UTC)
    today = session_date(now)
    is_open = (is_trading_day(today) if args.trading_day
               else is_market_open(now, grace_minutes=args.grace, pre_minutes=args.pre))
    bounds = session_bounds(today)
    if bounds:
        sess = f"session {bounds[0].astimezone(ET):%H:%M}-{bounds[1].astimezone(ET):%H:%M} ET"
    else:
        sess = f"no session today (next {next_trading_day(today)})"
    print(f"run={'true' if is_open else 'false'}")
    state = "trading day" if args.trading_day and is_open else "open" if is_open else "closed"
    print(f"market {state}: {now.astimezone(ET):%a %Y-%m-%d %H:%M} ET, {sess}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
