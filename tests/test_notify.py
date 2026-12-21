"""Notification channels (all HTTP mocked), build/broadcast/send_test and message formatting."""
from __future__ import annotations

import copy
import datetime as dt
import io
import json
from pathlib import Path
from typing import Any

import pytest
import requests

import tradebot.notify as notify
from tradebot.config import Config
from tradebot.ledger import Ledger
from tradebot.notify import base, format as fmt
from tradebot.notify import (ConsoleNotifier, DiscordNotifier, EmailNotifier, GitHubIssueNotifier, Message,
                             NtfyNotifier, PushoverNotifier, SlackNotifier, TelegramNotifier)

FIX = Path(__file__).parent / "fixtures"
NOTIFY_ENV = ("NTFY_TOPIC", "NTFY_SERVER", "NTFY_TOKEN", "GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_API_URL",
              "DASHBOARD_URL", "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "PUSHOVER_TOKEN", "PUSHOVER_USER",
              "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "DISCORD_WEBHOOK_URL", "SLACK_WEBHOOK_URL", "SMTP_HOST",
              "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_TO", "EMAIL_FROM")


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in NOTIFY_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(base, "RETRY_DELAY_S", 0.0)

    def no_network(*a: Any, **k: Any) -> None:
        raise AssertionError("real network access attempted in a test")

    monkeypatch.setattr(requests, "request", no_network)
    monkeypatch.setattr(requests.Session, "request", no_network)


class FakeResp:
    def __init__(self, status: int = 200, data: Any = None, text: str = "") -> None:
        self.status_code, self._data = status, data
        self.text = text or (json.dumps(data) if data is not None else "")

    @property
    def ok(self) -> bool:
        return self.status_code < 400

    def json(self) -> Any:
        if self._data is None:
            raise ValueError("no JSON")
        return self._data


class FakeSession:
    """Records calls; replies from a queue (Exception instances are raised) or a handler."""

    def __init__(self, replies: list | None = None, handler: Any = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.replies, self.handler = list(replies or []), handler

    def request(self, method: str, url: str, **kw: Any) -> FakeResp:
        self.calls.append({"method": method, "url": url, **kw})
        if self.handler:
            return self.handler(method, url, kw)
        reply = self.replies.pop(0) if self.replies else FakeResp(200, {})
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def wl() -> dict:
    return json.loads((FIX / "watchlist_sample.json").read_text())


@pytest.fixture
def ledger_summary() -> dict:
    return json.loads((FIX / "ledger_summary_sample.json").read_text())


def stock(wl: dict, ticker: str) -> dict:
    return copy.deepcopy(next(s for s in wl["stocks"] if s["ticker"] == ticker))


def buy_alert(s: dict, price: float, subtype: str = "in_zone", **extra: Any) -> dict:
    su = s["setup"]
    a = {"ts": "2026-12-21T15:07:00Z", "ticker": s["ticker"], "type": "buy_zone", "subtype": subtype,
         "price": price, "zone_low": su["zone_low"], "zone_high": su["zone_high"], "entry": su["entry"],
         "stop": su["stop"], "target1": su["target1"], "target2": su["target2"], "day_low": price * 0.99,
         "day_high": price * 1.01}
    a.update(extra)
    return a


# --------------------------------------------------------------------------------------------- format
def test_price_formatting() -> None:
    assert fmt.fmt_price(0.4321) == "$0.4321"
    assert fmt.fmt_price(0.98765) == "$0.9877"
    assert fmt.fmt_price(7.4) == "$7.40"
    assert fmt.fmt_price(1234.5) == "$1,234.50"
    assert fmt.fmt_price(None) == "–"
    assert fmt.fmt_money(1579.2) == "$1,579"
    assert fmt.fmt_money(12345.678) == "$12,346"


def test_format_in_zone_alert(wl: dict) -> None:
    s = stock(wl, "SOFI")
    msg = fmt.format_alert(buy_alert(s, 3.725), s, wl["market"], dashboard_url="https://x.test/d")
    assert msg.title == "🟢 SOFI $3.73 in buy zone" or msg.title == "🟢 SOFI $3.72 in buy zone"
    assert msg.body.splitlines() == [
        "Zone $3.67–$3.78 · limit $3.74",
        "Stop $3.51 · targets $4.20 / $4.43",
        "Size 434 sh ≈ $1,623 · risk $100",
        "Score 90 · uptrend · market risk-on",
    ]
    assert (msg.kind, msg.ticker, msg.priority, msg.url) == ("buy_zone", "SOFI", 4, "https://x.test/d")


def test_format_earnings_warning_line(wl: dict) -> None:
    s = stock(wl, "NU")
    msg = fmt.format_alert(buy_alert(s, 6.15), s, wl["market"], dashboard_url="")
    lines = msg.body.splitlines()
    assert len(lines) == 5 and lines[-1] == "⚠️ Earnings 12/24"
    assert msg.url is None
    s2 = stock(wl, "SOFI")
    assert "⚠️" not in fmt.format_alert(buy_alert(s2, 3.72), s2, dashboard_url="").body
    s2.update(flags=["earnings_soon"], earnings_date="2027-01-05")
    s2["setup"]["warnings"] = ["Wide stop (14% of price): size the position down."]
    last = fmt.format_alert(buy_alert(s2, 3.72), s2, dashboard_url="").body.splitlines()[-1]
    assert last == "⚠️ Earnings 1/5 · Wide stop (14% of price)"
    s2["setup"]["warnings"] = ["Thin trading most days this month so fills may slip far past any limit"]
    last = fmt.format_alert(buy_alert(s2, 3.72), s2, dashboard_url="").body.splitlines()[-1]
    assert last == "⚠️ Earnings 1/5 · Thin trading most days this month so…"


def test_format_below_zone_and_sub_dollar(wl: dict) -> None:
    s = stock(wl, "GRAB")
    msg = fmt.format_alert(buy_alert(s, 2.41, "below_zone", priority=3), s, dashboard_url="")
    assert "below buy zone" in msg.title and msg.title.startswith("🟡 GRAB $2.41")
    assert "reclaim of $2.47" in msg.body and msg.priority == 3
    s["setup"].update(zone_low=0.81, zone_high=0.8432, entry=0.83, stop=0.7712, target1=0.95, target2=1.02)
    msg = fmt.format_alert(buy_alert(s, 0.8215), s, dashboard_url="")
    assert "$0.8215" in msg.title
    assert "Zone $0.8100–$0.8432" in msg.body and "$1.02" in msg.body


def test_format_breakout_uses_breakout_levels(wl: dict) -> None:
    s = stock(wl, "PLUG")
    bo = s["setup"]["breakout"]
    a = {"ticker": "PLUG", "type": "breakout", "subtype": None, "price": 8.88, "trigger": bo["trigger"],
         "stop": bo["stop"], "target1": bo["target1"], "target2": bo["target2"], "volume_pace": 2.25,
         "shares": 116, "cost": 1030.08, "risk_dollars": 99.6, "priority": 4}
    msg = fmt.format_alert(a, s, wl["market"], dashboard_url="")
    assert msg.title == "🚀 PLUG breaking out above $8.79"
    assert msg.body.splitlines()[:3] == ["Now $8.88 · volume pace 2.2× avg",
                                         "Stop $8.02 · targets $10.31 / $11.08",
                                         "Size 116 sh ≈ $1,030 · risk $100"]
    assert "Zone" not in msg.body
    s["setup"]["warnings"] = ["Extended 3.0 ATR above the 20-day EMA: don't chase.",
                              "Wide stop (14% of price): size the position down."]
    assert "⚠️" not in fmt.format_alert(a, s, wl["market"], dashboard_url="").body, \
        "pullback-plan warnings would contradict the breakout buy"
    s.update(flags=["earnings_soon"], earnings_date="2027-01-05")
    assert fmt.format_alert(a, s, wl["market"], dashboard_url="").body.splitlines()[-1] == "⚠️ Earnings 1/5"
    near = fmt.format_alert(buy_alert(s, 8.4, type="approaching"), s, dashboard_url="")
    assert near.body.splitlines()[-1] == "⚠️ Earnings 1/5 · Extended 3.0 ATR above the 20-day EMA"

@pytest.mark.parametrize("typ,subtype", [("buy_zone", "in_zone"), ("buy_zone", "below_zone"),
                                         ("buy_zone", "deeper"), ("buy_zone", "touched"),
                                         ("approaching", None), ("breakout", None), ("invalidated", None),
                                         ("target", "target"), ("stop", "stop_gap"), ("filled", "pullback"),
                                         ("unusual", "split?")])
def test_titles_fit_lock_screen(wl: dict, typ: str, subtype: str | None) -> None:
    for s in wl["stocks"]:
        for price in (0.4567, 7.42, 1234.56):
            su = s["setup"]
            a = buy_alert(s, price, subtype, type=typ, trigger=(su.get("breakout") or {}).get("trigger"),
                          exit_price=su["stop"], r=-1.02, pct_above=1.2, fill_price=su["entry"],
                          last_close=s["last_close"], held=True)
            msg = fmt.format_alert(a, s, wl["market"], dashboard_url="")
            assert len(msg.title) <= fmt.TITLE_MAX, msg.title
            assert 1 <= len(msg.body.splitlines()) <= 5
            assert all(len(line) <= 60 for line in msg.body.splitlines()), msg.body


def test_format_other_alert_types(wl: dict) -> None:
    s = stock(wl, "SOFI")
    inv = fmt.format_alert(buy_alert(s, 3.45, None, type="invalidated"), s, dashboard_url="")
    assert inv.title == "🔴 SOFI broke stop $3.51 — setup invalidated" and inv.priority == 4
    app = fmt.format_alert(buy_alert(s, 3.83, None, type="approaching", pct_above=1.32, priority=2), s,
                           dashboard_url="")
    assert app.title == "👀 SOFI 1.3% above buy zone" and app.priority == 2
    tch = fmt.format_alert(buy_alert(s, 3.85, "touched", day_low=3.76, priority=3), s, dashboard_url="")
    assert tch.title == "🟢 SOFI touched zone (low $3.76), now $3.85"
    tgt = fmt.format_alert({"ticker": "SOFI", "type": "target", "subtype": "target", "price": 4.25,
                            "exit_price": 4.2, "entry": 3.73, "r": 2.04, "day_high": 4.26}, s, dashboard_url="")
    assert tgt.title == "🎯 SOFI hit target $4.20" and "+2.0R" in tgt.body
    stp = fmt.format_alert({"ticker": "SOFI", "type": "stop", "subtype": "stop", "price": 3.49,
                            "exit_price": 3.51, "entry": 3.73, "r": -1.0}, s, dashboard_url="")
    assert stp.title == "🛑 SOFI hit stop $3.51" and "-1.0R" in stp.body


def test_format_paper_fill_and_split_alerts(wl: dict) -> None:
    s = stock(wl, "SOFI")
    filled = fmt.format_alert(buy_alert(s, 3.73, "pullback", type="filled", fill_price=3.74, priority=3), s,
                              dashboard_url="")
    assert filled.title == "✅ SOFI limit filled at $3.74 (paper)" and filled.priority == 3
    assert filled.body.splitlines()[0] == "Now $3.73 · zone $3.67–$3.78 · limit $3.74"
    merged = fmt.format_alert(buy_alert(s, 3.73, paper="opened", fill_price=3.73), s, dashboard_url="")
    assert "📝 Paper limit filled at $3.73" in merged.body.splitlines()
    stopped = fmt.format_alert({"ticker": "SOFI", "type": "stop", "subtype": "stop", "price": 3.49,
                                "exit_price": 3.51, "entry": 3.75, "r": -1.0, "fill_price": 3.74}, s,
                               dashboard_url="")
    assert stopped.body.splitlines()[0] == "📝 Limit filled at $3.74, then the stop hit"
    odd = fmt.format_alert({"ticker": "SOFI", "type": "unusual", "subtype": "split?", "price": 39.6,
                            "last_close": 3.96, "held": False}, s, dashboard_url="")
    assert odd.title == "⚠️ SOFI $39.60 vs $3.96 close — split?" and odd.priority == 3
    assert len(odd.body.splitlines()) == 2


def test_format_digest(wl: dict, ledger_summary: dict) -> None:
    msg = fmt.format_digest(wl, ledger_summary, dashboard_url="https://x.test/d")
    assert msg.title == "📋 BuyZone: 2 in zone · 1 near · 1 below"
    lines = msg.body.splitlines()
    assert len(lines) == 12 and msg.kind == "digest"
    assert lines[0] == "📝 No limit buys for Mon 12/21"
    assert lines[1] == "GRAB 🟡 below zone $2.47–$2.53"
    assert lines[2] == "AAL 🟢 in zone $3.42–$3.51"
    assert "HL ⏳ 2.4% above zone $9.04–$9.22" in lines
    assert any(line.startswith("PLUG 🔥 extended") for line in lines)
    assert lines[-3:] == ["AMCR ⚪ no setup", "RXRX 🔴 invalidated",          # inactive picks sort last
                          "📒 Paper: 7 trades · 57% win · +2.4R · 1 open"]
    more = copy.deepcopy(wl)
    more["stocks"] += [dict(stock(wl, "AMCR"), ticker=t) for t in ("AAA", "BBB")]
    lines = fmt.format_digest(more, ledger_summary, dashboard_url="").body.splitlines()
    assert len(lines) == fmt.DIGEST_MAX_LINES and lines[-2] == "+3 more: AAA, BBB, RXRX"
    plain = fmt.format_digest({"stocks": wl["stocks"][:4]}, None, dashboard_url="")
    assert [ln.split()[0] for ln in plain.body.splitlines()] == ["RIGL", "NU", "SOFI", "PLUG"]
    assert "⚠️" in plain.body.splitlines()[1]


def blackout_nu_orders(wl: dict) -> list[dict]:
    """The fixture with NU inside its earnings blackout, and the next session's paper limit buys
    (RIGL is held in the ledger summary fixture, so it gets none)."""
    stock_nu = next(s for s in wl["stocks"] if s["ticker"] == "NU")
    stock_nu["setup"].update(earnings_blackout=True, tradeable=False)
    return [o for o in Ledger().pending_from(wl) if o["ticker"] != "RIGL"]


def test_format_digest_lists_the_next_sessions_orders(wl: dict, ledger_summary: dict) -> None:
    pending = blackout_nu_orders(wl)
    assert [o["ticker"] for o in pending] == ["SOFI", "KOS", "HL", "AAL"]     # NU is blacked out
    lines = fmt.format_digest(wl, dict(ledger_summary, pending=pending), dashboard_url="").body.splitlines()
    assert lines[:5] == ["📝 4 limit buys for Mon 12/21 (day orders)",
                         "AAL 🟢 in zone · buy $3.48 · stop $3.28 · tgt $3.88 · 500 sh",
                         "HL ⏳ 2.4% above · buy $9.16 · stop $8.78 · tgt $9.92 · 218 sh",
                         "SOFI ⏳ 4.5% above · buy $3.74 · stop $3.51 · tgt $4.20 · 434 sh",
                         "KOS ⏳ 7.7% above · buy $6.28 · stop $5.74 · tgt $7.36 · 185 sh"]
    assert "NU ⏳ 4.2% above zone $6.08–$6.20 · ⛔ earnings 12/24, no buys" in lines
    assert "RIGL 🟢 in zone $4.11–$4.23" in lines
    one = fmt.format_digest(wl, dict(ledger_summary, pending=pending[-1:]), dashboard_url="")
    assert one.body.splitlines()[0] == "📝 1 limit buy for Mon 12/21 (day orders)"
    stale = [dict(o, session="2026-12-18") for o in pending]                  # not for the next session
    assert fmt.format_digest(wl, dict(ledger_summary, pending=stale),
                             dashboard_url="").body.splitlines()[0] == "📝 No limit buys for Mon 12/21"
    risk_off = dict(wl, market=dict(wl["market"], regime="risk_off"))
    assert fmt.format_digest(risk_off, ledger_summary, dashboard_url="").body.splitlines()[0] == \
        "📝 No limit buys for Mon 12/21 · market risk-off, buys paused"


def test_format_orders(wl: dict, ledger_summary: dict) -> None:
    pending = blackout_nu_orders(wl)
    summary = dict(ledger_summary, pending=pending)
    msg = fmt.format_orders(wl, summary, "2026-12-21", dashboard_url="https://x.test/d")
    assert msg is not None and msg.title == "📝 Today's orders (Mon 12/21): 4 limit buys"
    assert len(msg.title) <= 45 and (msg.kind, msg.priority, msg.url) == ("orders", 3, "https://x.test/d")
    assert msg.body.splitlines() == ["AAL buy $3.48 · stop $3.28 · tgt $3.88 · 500 sh",
                                     "HL buy $9.16 · stop $8.78 · tgt $9.92 · 218 sh",
                                     "SOFI buy $3.74 · stop $3.51 · tgt $4.20 · 434 sh",
                                     "KOS buy $6.28 · stop $5.74 · tgt $7.36 · 185 sh",
                                     "📒 RIGL held · stop $3.92 · tgt $4.73",
                                     "⛔ Earnings soon, no buys: NU",
                                     "Day orders: cancel any unfilled at the close"]
    assert fmt.format_orders(wl, summary, None, dashboard_url="").title == msg.title   # next_session default
    held = fmt.format_orders(wl, dict(ledger_summary, pending=[]), "2026-12-21", dashboard_url="")
    assert held is not None and held.title == "📝 No new buys today · 1 held"
    assert held.body.splitlines() == ["📒 RIGL held · stop $3.92 · tgt $4.73", "⛔ Earnings soon, no buys: NU"]
    assert fmt.format_orders(wl, dict(ledger_summary, pending=[], open=[]), "2026-12-21", dashboard_url="") is None
    many = [dict(pending[0], ticker=f"T{i}") for i in range(15)]
    lines = fmt.format_orders(wl, dict(ledger_summary, pending=many), "2026-12-21",
                              dashboard_url="").body.splitlines()
    assert len(lines) == fmt.ORDERS_MAX_LINES and lines[-4:] == [
        "+7 more buys on the dashboard", "📒 RIGL held · stop $3.92 · tgt $4.73",
        "⛔ Earnings soon, no buys: NU", "Day orders: cancel any unfilled at the close"]


def test_format_digest_handles_none_distance(wl: dict) -> None:
    stocks = [stock(wl, "HL"), stock(wl, "AMCR"), stock(wl, "RIGL")]
    stocks[0]["setup"]["distance_to_zone_pct"] = None
    stocks[1]["setup"]["status"] = "waiting"
    msg = fmt.format_digest({"stocks": stocks}, None, dashboard_url="")
    assert [ln.split()[0] for ln in msg.body.splitlines()] == ["AMCR", "RIGL", "HL"]
    assert fmt.format_digest({"stocks": [stock(wl, "HL")] * 3}, None, dashboard_url="").body.count("\n") == 2
    assert "No watchlist" in fmt.format_digest({}, None, dashboard_url="").body


def test_format_scan_summary(wl: dict) -> None:
    msg = fmt.format_scan_summary(wl, ["SOFI", "RIGL", "XYZ"], dashboard_url="")
    assert msg.title == "🔎 New top 10: +8 / −1" and msg.kind == "scan"
    body = msg.body
    assert body.splitlines()[0].startswith("Top 10: SOFI, RIGL, NU")
    assert "➕ In: NU, PLUG" in body and "➖ Out: XYZ" in body and "Market: Risk-on" in body
    assert len(body.splitlines()) <= 5
    same = fmt.format_scan_summary(wl, [s["ticker"] for s in wl["stocks"]], dashboard_url="")
    assert same.title == "🔎 Top 10 unchanged"
    assert fmt.format_scan_summary(wl, None, dashboard_url="").title == "🔎 New top 10 picked"


# --------------------------------------------------------------------------------------------- channels
def test_message_defaults_and_priority_clamp() -> None:
    assert Message("t", priority=9).priority == 5
    assert Message("t", priority=0).priority == 1
    m = Message("t", "b", url="https://x.test")
    assert m.text == "t\nb\nhttps://x.test" and m.kind == "info" and m.tags == []


def test_ntfy_json_payload() -> None:
    s = FakeSession([FakeResp(200, {"id": "x"})])
    n = NtfyNotifier("buyzone-abc", "https://ntfy.example.com/", token="tk_secret", session=s)
    msg = Message("🟢 SOFI $3.72 in buy zone", "Zone $3.67–$3.78", priority=4, tags=["SOFI", "buy_zone"],
                  url="https://x.test/dash", kind="buy_zone", ticker="SOFI")
    assert n.send(msg) is True
    call = s.calls[0]
    assert call["method"] == "POST" and call["url"] == "https://ntfy.example.com/"
    assert call["json"] == {"topic": "buyzone-abc", "title": "🟢 SOFI $3.72 in buy zone",
                            "message": "Zone $3.67–$3.78", "priority": 4, "tags": ["SOFI", "buy_zone"],
                            "click": "https://x.test/dash",
                            "actions": [{"action": "view", "label": "Dashboard", "url": "https://x.test/dash"}]}
    assert call["headers"] == {"Authorization": "Bearer tk_secret"} and call["timeout"] == 10
    s2 = FakeSession()
    NtfyNotifier("t", session=s2).send(Message("x"))
    assert s2.calls[0]["url"] == "https://ntfy.sh/" and "click" not in s2.calls[0]["json"]
    assert s2.calls[0]["headers"] == {}


def test_http_retry_once_and_never_raise() -> None:
    s = FakeSession([FakeResp(502), FakeResp(200)])
    assert NtfyNotifier("t", session=s).send(Message("x")) is True and len(s.calls) == 2
    s = FakeSession([requests.ConnectionError("down"), FakeResp(200)])
    assert NtfyNotifier("t", session=s).send(Message("x")) is True and len(s.calls) == 2
    s = FakeSession([FakeResp(503), FakeResp(503), FakeResp(200)])
    assert NtfyNotifier("t", session=s).send(Message("x")) is False and len(s.calls) == 2
    s = FakeSession([requests.ConnectionError("down"), requests.ConnectionError("down")])
    assert NtfyNotifier("t", session=s).send(Message("x")) is False
    s = FakeSession([FakeResp(400, text="bad topic")])
    assert NtfyNotifier("t", session=s).send(Message("x")) is False and len(s.calls) == 1
    s = FakeSession([RuntimeError("weird")])
    assert NtfyNotifier("t", session=s).send(Message("x")) is False


def test_other_http_channels_payloads() -> None:
    msg = Message("🟢 A $1.00 in zone", "line <1> & 2", priority=2, url="https://x.test/d", kind="buy_zone")
    s = FakeSession([FakeResp(200, {"status": 1})])
    assert PushoverNotifier("tok", "usr", session=s).send(msg)
    data = s.calls[0]["data"]
    assert data["priority"] == -1 and data["url"] == "https://x.test/d" and data["user"] == "usr"
    s = FakeSession([FakeResp(200, {"ok": True})])
    assert TelegramNotifier("123:abc", "42", session=s).send(msg)
    assert s.calls[0]["url"] == "https://api.telegram.org/bot123:abc/sendMessage"
    assert s.calls[0]["json"]["chat_id"] == "42" and s.calls[0]["json"]["disable_notification"] is True
    s = FakeSession([FakeResp(204)])
    assert DiscordNotifier("https://discord.test/wh", session=s).send(msg)
    assert s.calls[0]["json"]["content"].startswith("**🟢 A $1.00 in zone**")
    s = FakeSession([FakeResp(200)])
    assert SlackNotifier("https://hooks.slack.test/x", session=s).send(msg)
    assert "line &lt;1&gt; &amp; 2" in s.calls[0]["json"]["text"]
    assert "<https://x.test/d|Open dashboard>" in s.calls[0]["json"]["text"]
    s = FakeSession([FakeResp(200, {"status": 0, "errors": ["bad user"]})])
    assert PushoverNotifier("tok", "usr", session=s).send(msg) is False


def test_email_starttls(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[Any] = []

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float = 0) -> None:
            events.append(("connect", host, port))

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *a: Any) -> None:
            events.append(("quit",))

        def ehlo(self) -> None:
            pass

        def starttls(self, context: Any = None) -> None:
            events.append(("starttls",))

        def login(self, user: str, pw: str) -> None:
            events.append(("login", user))

        def send_message(self, em: Any) -> None:
            events.append(("send", em["Subject"], em["To"]))

    monkeypatch.setattr("smtplib.SMTP", FakeSMTP)
    n = EmailNotifier.from_env({"SMTP_HOST": "smtp.test", "SMTP_USER": "me@test", "SMTP_PASSWORD": "pw",
                                "EMAIL_TO": "a@test, b@test"})
    assert n is not None and n.port == 587 and n.sender == "me@test"
    assert n.send(Message("Subject!", "body")) is True
    assert events == [("connect", "smtp.test", 587), ("starttls",), ("login", "me@test"),
                      ("send", "Subject!", "a@test, b@test"), ("quit",)]


def test_console_notifier_output() -> None:
    buf = io.StringIO()
    assert ConsoleNotifier(stream=buf).send(Message("Title", "l1\nl2", url="https://x.test", kind="digest"))
    assert buf.getvalue() == "[digest] Title\n    l1\n    l2\n    https://x.test\n"


# --------------------------------------------------------------------------------------------- GitHub
class FakeGitHub:
    """Minimal REST fake for labels / issues / comments."""

    def __init__(self, existing: list[dict] | None = None, label_status: int = 201,
                 issue_label_status: int | None = None) -> None:
        self.issues = list(existing or [])
        self.label_status, self.issue_label_status = label_status, issue_label_status
        self.session = FakeSession(handler=self.handle)

    def handle(self, method: str, url: str, kw: dict) -> FakeResp:
        path = url.split("/repos/owner/repo", 1)[1]
        if method == "POST" and path == "/labels":
            return FakeResp(self.label_status, {})
        if method == "GET" and path == "/issues":
            want = (kw.get("params") or {}).get("labels")
            return FakeResp(200, [i for i in self.issues if i.get("state", "open") == "open"
                                  and (not want or want in i.get("labels", []))])
        if method == "POST" and path == "/issues":
            if self.issue_label_status and kw["json"].get("labels"):
                return FakeResp(self.issue_label_status, {"message": "label error"})
            number = 100 + len(self.issues)
            self.issues.append({"number": number, "title": kw["json"]["title"], "state": "open",
                                "labels": kw["json"].get("labels", [])})
            return FakeResp(201, {"number": number})
        if method == "PATCH" and path.startswith("/issues/"):
            issue = next(i for i in self.issues if i["number"] == int(path.rsplit("/", 1)[1]))
            issue.update(kw["json"])
            return FakeResp(200, issue)
        if method == "POST" and path.endswith("/comments"):
            return FakeResp(201, {"id": 1})
        return FakeResp(404, {"message": "Not Found"})

    def calls(self, method: str | None = None) -> list[tuple[str, str]]:
        return [(c["method"], c["url"].split("/repos/owner/repo", 1)[1]) for c in self.session.calls
                if method is None or c["method"] == method]


def gh_notifier(fake: FakeGitHub, mention: str = "") -> GitHubIssueNotifier:
    return GitHubIssueNotifier("ghs_token123", "owner/repo", mention=mention, session=fake.session,
                               today=dt.date(2026, 12, 21))


def test_github_alert_issue_shape() -> None:
    fake = FakeGitHub()
    n = gh_notifier(fake, mention="@EncodedOsprey")
    msg = Message("🟢 SOFI $3.72 in buy zone", "Zone $3.67–$3.78\nStop $3.51", priority=4,
                  url="https://x.test/d", kind="buy_zone", ticker="SOFI")
    assert n.send(msg) is True
    assert fake.calls() == [("POST", "/labels"), ("POST", "/labels"), ("POST", "/issues")]
    first = fake.session.calls[0]
    assert first["url"] == "https://api.github.com/repos/owner/repo/labels"
    assert first["headers"]["Authorization"] == "Bearer ghs_token123"
    assert first["headers"]["Accept"] == "application/vnd.github+json"
    created = fake.session.calls[-1]["json"]
    assert created["title"] == "🟢 SOFI $3.72 in buy zone" and created["labels"] == ["alert", "buy_zone"]
    assert "Zone $3.67–$3.78" in created["body"] and "cc @EncodedOsprey" in created["body"]
    assert "[📈 Open the dashboard](https://x.test/d)" in created["body"]
    assert n.send(msg) is True
    assert fake.calls()[-1] == ("POST", "/issues") and len(fake.calls("POST")) == 4   # labels cached


def test_github_tolerates_label_failures() -> None:
    fake = FakeGitHub(label_status=403, issue_label_status=422)
    assert gh_notifier(fake).send(Message("x", kind="stop")) is True
    posts = [c["json"] for c in fake.session.calls if c["url"].endswith("/issues")]
    assert posts[0]["labels"] == ["alert", "stop"] and "labels" not in posts[1]
    broken = FakeSession([FakeResp(201), FakeResp(201), FakeResp(410, {"message": "Issues are disabled"})])
    assert GitHubIssueNotifier("t", "owner/repo", session=broken).send(Message("x", kind="buy_zone")) is False


def test_github_digest_comments_on_single_issue() -> None:
    fake = FakeGitHub()
    n = gh_notifier(fake, mention="me")
    assert n.send(Message("📋 BuyZone: 1 in zone · 0 near", "RIGL 🟢 in zone", kind="digest"))
    assert n.send(Message("📋 BuyZone: 0 in zone · 2 near", "SOFI ⏳", kind="digest"))
    issues = [c for c in fake.session.calls if c["method"] == "POST" and c["url"].endswith("/issues")]
    assert len(issues) == 1 and issues[0]["json"]["title"] == "📋 Daily digest"
    assert "cc @me" in issues[0]["json"]["body"] and issues[0]["json"]["labels"] == ["digest"]
    comments = [c for c in fake.session.calls if c["url"].endswith("/issues/100/comments")]
    assert len(comments) == 2 and "SOFI ⏳" in comments[1]["json"]["body"]
    # A new run finds the existing open digest issue instead of creating another one
    fake2 = FakeGitHub(existing=[{"number": 7, "title": "📋 Daily digest", "state": "open"}])
    assert gh_notifier(fake2).send(Message("📋 digest", "x", kind="digest"))
    assert fake2.calls("POST") == [("POST", "/issues/7/comments")]
    get = fake2.session.calls[0]
    assert get["method"] == "GET" and get["params"]["state"] == "open"
    # The pre-market orders reminder goes to the same issue (one thread instead of an issue a day)
    assert gh_notifier(fake2).send(Message("📝 Today's orders (Mon 12/21): 4 limit buys", "AAL buy $3.48",
                                           kind="orders"))
    assert fake2.calls("POST")[-1] == ("POST", "/issues/7/comments")
    assert "📝 Today's orders" in fake2.session.calls[-1]["json"]["body"]


def test_github_scan_issue_title_and_closes_the_previous_scan() -> None:
    old_alert = {"number": 7, "title": "🟢 NAT in the buy zone", "state": "open", "labels": ["alert", "scan"]}
    fake = FakeGitHub(existing=[old_alert])
    assert gh_notifier(fake).send(Message("🔎 New top 10: +2 / −2", "Top 10: A, B", kind="scan"))
    created = next(c["json"] for c in fake.session.calls if c["method"] == "POST" and c["url"].endswith("/issues"))
    assert created["title"] == "🔎 Weekly scan 2026-12-21: New top 10: +2 / −2" and created["labels"] == ["scan"]
    assert gh_notifier(fake).send(Message("🔎 New top 8 picked", "Top 8: A, B", kind="scan"))
    first, second = fake.issues[1], fake.issues[2]
    assert second["title"] == "🔎 Weekly scan 2026-12-21: New top 8 picked" and second["state"] == "open"
    assert first["state"] == "closed" and first["state_reason"] == "completed"
    assert old_alert["state"] == "open", "only weekly-scan issues are closed"


# --------------------------------------------------------------------------------------------- wiring
def cfg_with(channels: list[str], **notify_kw: Any) -> Config:
    cfg = Config()
    cfg.notify.channels = channels
    for k, v in notify_kw.items():
        setattr(cfg.notify, k, v)
    return cfg


def test_build_notifiers_selection() -> None:
    names = lambda ns: [n.name for n in ns]  # noqa: E731
    assert names(notify.build_notifiers(cfg_with(["console", "ntfy", "github"]), env={})) == ["console"]
    env = {"NTFY_TOPIC": "t", "GITHUB_TOKEN": "x", "GITHUB_REPOSITORY": "o/r", "PUSHOVER_TOKEN": "p",
           "PUSHOVER_USER": "u", "DISCORD_WEBHOOK_URL": "https://d.test", "TELEGRAM_BOT_TOKEN": "only-half"}
    assert names(notify.build_notifiers(cfg_with([]), env=env)) == ["ntfy", "pushover", "discord"]
    assert names(notify.build_notifiers(cfg_with(["ntfy", "github", "email", "bogus"]), env=env)) == [
        "ntfy", "github", "pushover", "discord"]
    gh = next(n for n in notify.build_notifiers(cfg_with(["github"], mention="@me"), env=env) if n.name == "github")
    assert isinstance(gh, GitHubIssueNotifier) and gh.mention == "me" and gh.repo == "o/r"
    assert names(notify.build_notifiers(cfg_with(["email"]), env={"SMTP_HOST": "h", "EMAIL_TO": "a@b"})) == []


def test_broadcast_isolates_failures() -> None:
    class Boom(base.Notifier):
        name = "boom"

        def send(self, msg: Message) -> bool:
            raise RuntimeError("bug")

    class Ok(base.Notifier):
        name = "ok"

        def _send(self, msg: Message) -> bool:
            return True

    assert notify.broadcast(Message("x"), [Boom(), Ok()]) == {"boom": False, "ok": True}


def test_send_test_exit_codes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[dict] = []
    status = {"code": 200}

    def fake_request(method: str, url: str, **kw: Any) -> FakeResp:
        calls.append({"method": method, "url": url, **kw})
        return FakeResp(status["code"], {})

    monkeypatch.setattr(requests, "request", fake_request)
    assert notify.send_test(cfg_with(["console", "ntfy"])) == 0          # nothing but console configured
    assert "not configured" in capsys.readouterr().out and calls == []
    monkeypatch.setenv("NTFY_TOPIC", "buyzone-test")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    assert notify.send_test(cfg_with(["console", "ntfy"])) == 0
    out = capsys.readouterr().out
    assert "ntfy" in out and "sent" in out
    payload = calls[-1]["json"]
    assert payload["topic"] == "buyzone-test" and payload["title"] == "✅ BuyZone test notification"
    assert payload["click"] == "https://github.com/owner/repo/blob/main/DASHBOARD.md"
    status["code"] = 500
    assert notify.send_test(cfg_with(["console", "ntfy"])) == 1
    assert "FAILED" in capsys.readouterr().out


def test_resolve_dashboard_url_order() -> None:
    env = {"DASHBOARD_URL": "https://env.test", "GITHUB_REPOSITORY": "o/r"}
    assert base.resolve_dashboard_url(cfg_with([], dashboard_url="https://cfg.test"), env) == "https://cfg.test"
    assert base.resolve_dashboard_url(cfg_with([]), env) == "https://env.test"
    assert base.resolve_dashboard_url(None, {"GITHUB_REPOSITORY": "o/r"}) == \
        "https://github.com/o/r/blob/main/DASHBOARD.md"
    pages = {"DASHBOARD_URL": "", "PAGES_URL": "https://o.github.io/r/", "GITHUB_REPOSITORY": "o/r"}
    assert base.resolve_dashboard_url(None, pages) == "https://o.github.io/r/"
    assert base.resolve_dashboard_url(None, dict(pages, DASHBOARD_URL="https://env.test")) == "https://env.test"
    assert base.resolve_dashboard_url(None, {}) is None
