"""NYSE calendar: holidays, early closes, DST, session helpers (checked against exchange_calendars)."""
from __future__ import annotations

import datetime as dt

import pytest

from tradebot import marketcal as mc

D = dt.date
UTC = dt.timezone.utc


def utc(*args: int) -> dt.datetime:
    return dt.datetime(*args, tzinfo=UTC)


@pytest.mark.parametrize("day", [
    D(2025, 1, 1), D(2025, 1, 20), D(2025, 2, 17), D(2025, 4, 18), D(2025, 5, 26), D(2025, 6, 19),
    D(2025, 7, 4), D(2025, 9, 1), D(2025, 11, 27), D(2025, 12, 25),
    D(2026, 4, 3), D(2026, 7, 3),            # Good Friday; Sat Jul 4 observed on Friday
    D(2023, 1, 2), D(2022, 6, 20),           # Sunday New Year / Juneteenth -> Monday
    D(2021, 12, 24), D(2022, 12, 26),        # Saturday / Sunday Christmas
])
def test_known_holidays(day: dt.date) -> None:
    assert mc.is_holiday(day)
    assert not mc.is_trading_day(day)
    assert mc.session_bounds(day) is None


@pytest.mark.parametrize("day", [
    D(2021, 12, 31),   # Saturday New Year's Day 2022 is NOT observed on the prior Friday
    D(2021, 6, 18),    # Juneteenth only from 2022
    D(2026, 7, 2),     # day before an observed Friday Jul 3 holiday: full session
    D(2026, 12, 21),
])
def test_regular_trading_days(day: dt.date) -> None:
    assert mc.is_trading_day(day)
    open_, close = mc.session_bounds(day)
    assert open_.astimezone(mc.ET).time() == dt.time(9, 30)
    assert close.astimezone(mc.ET).time() == dt.time(16, 0)


@pytest.mark.parametrize("day", [D(2025, 7, 3), D(2025, 11, 28), D(2025, 12, 24), D(2026, 11, 27),
                                 D(2026, 12, 24), D(2024, 7, 3)])
def test_early_closes(day: dt.date) -> None:
    assert mc.is_early_close(day)
    assert mc.session_bounds(day)[1].astimezone(mc.ET).time() == dt.time(13, 0)


def test_weekend_is_closed() -> None:
    assert not mc.is_trading_day(D(2026, 12, 19))
    assert not mc.is_trading_day("2026-12-20")


def test_matches_exchange_calendars_2015_2030() -> None:
    xc = pytest.importorskip("exchange_calendars")
    cal = xc.get_calendar("XNYS", start="2015-01-01", end="2030-12-31")
    sched = cal.schedule
    theirs = {ts.date() for ts in sched.index}
    ours = set(mc.trading_days(D(2015, 1, 1), D(2030, 12, 31)))
    adhoc = {ts.date() for ts in cal.adhoc_holidays if 2015 <= ts.year <= 2030}
    assert ours - theirs == adhoc            # one-off closures (days of mourning) are ignored
    assert theirs - ours == set()
    early_theirs = {ts.date() for ts in cal.early_closes}
    early_ours = {d for d in ours if mc.is_early_close(d)}
    assert early_ours == early_theirs
    for ts, row in sched.iterrows():
        o, c = mc.session_bounds(ts.date())
        assert o == row["open"].to_pydatetime() and c == row["close"].to_pydatetime(), ts


@pytest.mark.parametrize("now,expected", [
    (utc(2026, 3, 6, 14, 29), False),   # Fri before DST: open 14:30 UTC (9:30 EST)
    (utc(2026, 3, 6, 14, 30), True),
    (utc(2026, 3, 6, 20, 59), True),
    (utc(2026, 3, 6, 21, 0), False),
    (utc(2026, 3, 9, 13, 30), True),    # Mon after DST starts: open 13:30 UTC (9:30 EDT)
    (utc(2026, 3, 9, 13, 29), False),
    (utc(2026, 3, 9, 20, 0), False),    # 16:00 EDT
    (utc(2026, 3, 9, 19, 59), True),
    (utc(2026, 10, 30, 20, 30), False),  # Fri before DST ends: closes 20:00 UTC
    (utc(2026, 11, 2, 20, 30), True),   # Mon after: closes 21:00 UTC
    (utc(2026, 11, 2, 14, 0), False),   # 9:00 EST
    (utc(2026, 11, 27, 17, 59), True),  # day after Thanksgiving closes 13:00 EST
    (utc(2026, 11, 27, 18, 0), False),
    (utc(2026, 11, 26, 16, 0), False),  # Thanksgiving
    (utc(2026, 12, 19, 16, 0), False),  # Saturday
])
def test_is_market_open_dst(now: dt.datetime, expected: bool) -> None:
    assert mc.is_market_open(now) is expected


def test_grace_and_naive_datetimes() -> None:
    assert mc.is_market_open(utc(2026, 11, 27, 18, 10), grace_minutes=20)
    assert not mc.is_market_open(utc(2026, 11, 27, 18, 25), grace_minutes=20)
    assert mc.is_market_open(dt.datetime(2026, 12, 21, 15, 0))          # naive = UTC
    assert not mc.is_market_open(utc(2026, 12, 19, 16, 0), grace_minutes=20)


def test_pre_open_window_for_the_orders_push() -> None:
    assert mc.is_market_open(utc(2026, 12, 21, 14, 0), pre_minutes=30)       # 9:00 EST
    assert mc.is_market_open(utc(2026, 7, 15, 13, 7), pre_minutes=30)        # 9:07 EDT
    assert not mc.is_market_open(utc(2026, 12, 21, 13, 59), pre_minutes=30)  # 8:59
    assert not mc.is_market_open(utc(2026, 12, 21, 14, 7))                   # no pre window by default
    assert not mc.is_market_open(utc(2026, 12, 25, 14, 7), pre_minutes=30)   # Christmas


def test_next_previous_trading_day() -> None:
    assert mc.next_trading_day(D(2026, 7, 2)) == D(2026, 7, 6)
    assert mc.next_trading_day(D(2026, 12, 18)) == D(2026, 12, 21)
    assert mc.next_trading_day(D(2026, 12, 24)) == D(2026, 12, 28)
    assert mc.previous_trading_day(D(2026, 1, 20)) == D(2026, 1, 16)
    assert mc.previous_trading_day(D(2026, 12, 21)) == D(2026, 12, 18)


def test_last_completed_session() -> None:
    assert mc.last_completed_session(utc(2026, 12, 21, 15, 0)) == D(2026, 12, 18)   # mid-session
    assert mc.last_completed_session(utc(2026, 12, 21, 21, 0)) == D(2026, 12, 21)   # at the close
    assert mc.last_completed_session(utc(2026, 12, 20, 12, 0)) == D(2026, 12, 18)   # Sunday
    assert mc.last_completed_session(utc(2026, 11, 27, 18, 5)) == D(2026, 11, 27)   # early close


def test_session_fraction_elapsed() -> None:
    assert mc.session_fraction_elapsed(utc(2026, 12, 21, 14, 0)) == 0.0
    assert mc.session_fraction_elapsed(utc(2026, 12, 21, 17, 45)) == pytest.approx(0.5)   # 12:45 ET
    assert mc.session_fraction_elapsed(utc(2026, 12, 21, 21, 30)) == 1.0
    assert mc.session_fraction_elapsed(utc(2026, 11, 27, 16, 15)) == pytest.approx(0.5)   # short day
    assert mc.session_fraction_elapsed(utc(2026, 12, 19, 16, 0)) == 1.0                   # Saturday


def test_session_date_and_now_et() -> None:
    assert mc.session_date(utc(2026, 12, 22, 2, 0)) == D(2026, 12, 21)   # 9 pm ET the day before
    assert mc.now_et().utcoffset() in (dt.timedelta(hours=-5), dt.timedelta(hours=-4))


def test_cli_gate_prints_run_flag(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    assert mc.main(["--grace", "20"]) == 0
    assert capsys.readouterr().out.strip() in ("run=true", "run=false")
    seen: dict = {}
    with monkeypatch.context() as m:
        m.setattr(mc, "is_market_open", lambda now, **k: seen.update(k) or True)
        assert mc.main(["--grace", "20", "--pre", "30"]) == 0
    assert capsys.readouterr().out.strip() == "run=true"
    assert seen == {"grace_minutes": 20.0, "pre_minutes": 30.0}
    assert mc.main(["--trading-day"]) == 0
    expected = "run=true" if mc.is_trading_day(mc.session_date()) else "run=false"
    assert capsys.readouterr().out.strip() == expected
