"""Phone-facing reports: PNG charts, DASHBOARD.md and the self-contained docs/index.html."""
from __future__ import annotations

import copy
import json
import re
import shutil
import struct
import uuid
from pathlib import Path

import pytest

from tradebot.data.synthetic import make_ohlcv
from tradebot.report import render_all_charts, render_chart, render_dashboard_html, render_dashboard_md, write_dashboards
from tradebot.report.common import DISCLAIMER
from tradebot.report.html import safe_repo_url

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"
EVIL = "</script><script>alert(1)</script>"


def _load(name: str):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


@pytest.fixture()
def watchlist() -> dict:
    return _load("watchlist_sample.json")


@pytest.fixture()
def ledger() -> dict:
    return _load("ledger_summary_sample.json")


@pytest.fixture()
def alerts() -> list:
    return _load("alerts_sample.json")


@pytest.fixture()
def workdir():
    """Scratch dir inside the repo's ignored .cache/ (kept out of the system temp dir)."""
    path = ROOT / ".cache" / "pytest-report" / uuid.uuid4().hex
    path.mkdir(parents=True)
    yield path
    shutil.rmtree(path, ignore_errors=True)
    try:
        path.parent.rmdir()  # only succeeds once the last scratch dir is gone
    except OSError:
        pass


def _prices_for(watchlist: dict, n: int = 300) -> dict:
    prices = {}
    for i, stock in enumerate(watchlist["stocks"]):
        df = make_ohlcv(n=n, seed=i + 1, start_price=stock["last_close"] * 0.7, drift=0.0012)
        scale = stock["last_close"] / float(df["close"].iloc[-1])
        for col in ("open", "high", "low", "close"):
            df[col] = df[col] * scale
        prices[stock["ticker"]] = df
    return prices


def _png_size(path: Path) -> tuple[int, int]:
    blob = path.read_bytes()
    assert blob[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", blob[16:24])


def _embedded_json(page: str) -> dict:
    m = re.search(r'<script type="application/json" id="buyzone-data">(.*?)</script>', page, re.S)
    assert m, "embedded data block missing"
    return json.loads(m.group(1))


# --------------------------------------------------------------------------------------------- charts
def test_render_all_charts_for_sample_watchlist(watchlist, workdir):
    prices = _prices_for(watchlist)
    prices.pop("AMCR")                      # no price history -> simply no chart
    paths = render_all_charts(watchlist, prices, workdir / "reports" / "charts", workdir)

    expected = [s["ticker"] for s in watchlist["stocks"] if s["ticker"] != "AMCR"]
    assert sorted(paths) == sorted(expected)
    for ticker, rel in paths.items():
        assert rel == f"reports/charts/{ticker}.png"
        png = workdir / rel
        assert _png_size(png) == (1000, 700)
        assert 8_000 < png.stat().st_size < 150_000


def test_render_chart_tolerates_missing_setup_and_short_history(watchlist, workdir):
    df = make_ohlcv(n=30, seed=7, start_price=4.0)          # too short for SMA50
    df["volume"] = 0.0
    stock = copy.deepcopy(watchlist["stocks"][0])
    stock["setup"] = {key: None for key in stock["setup"]}
    out = render_chart(df, stock, workdir / "a.png")
    assert _png_size(out) == (1000, 700)

    bare = {"ticker": "BARE", "setup": None, "last_close": None}
    assert render_chart(df, bare, workdir / "b.png").stat().st_size > 5_000


# ------------------------------------------------------------------------------------------- markdown
def test_markdown_dashboard_lists_every_pick_and_stays_narrow(watchlist, ledger, alerts):
    md = render_dashboard_md(watchlist, ledger, alerts, repo_url="https://github.com/EncodedOsprey/BuyZone")
    for stock in watchlist["stocks"]:
        assert f"### {stock['rank']}. {stock['ticker']} · " in md
        assert f"]({stock['chart']})" in md
    assert DISCLAIMER in md
    assert "🎯 Closest to a buy" in md
    for line in md.splitlines():
        if line.lstrip().startswith("|"):
            assert line.count("|") - 1 <= 4, f"table too wide for a phone: {line}"
    # in-zone picks lead the quick list
    quick = md.split("🎯 Closest to a buy", 1)[1].split("###", 1)[0]
    assert quick.index("RIGL") < quick.index("HL") < quick.index("SOFI")
    assert quick.index("AAL") < quick.index("HL")


def test_markdown_handles_empty_inputs():
    md = render_dashboard_md({"stocks": []})
    assert DISCLAIMER in md


def test_markdown_orders_for_the_next_session(watchlist, ledger):
    nu = next(s for s in watchlist["stocks"] if s["ticker"] == "NU")
    nu["setup"].update(earnings_blackout=True, tradeable=False)
    order = {"ticker": "AAL", "setup": "pullback", "kind": "limit", "entry": 3.48, "stop": 3.28, "target": 3.88,
             "session": "2026-12-21"}
    ledger["pending"] = [dict(order, ticker="HL"), order, dict(order, ticker="SOFI", session="2026-12-18")]
    md = render_dashboard_md(watchlist, ledger, [])
    assert md.index("## 📝 Orders for Mon Dec 21") < md.index("## 📋 Top 10 watchlist")
    orders = md.split("## 📝 Orders for Mon Dec 21", 1)[1].split("## ", 1)[0]
    assert "- **AAL** buy $3.48 · stop $3.28 · target $3.88 · 500 sh" in orders
    assert orders.index("**AAL**") < orders.index("**HL**")    # closest to its zone first, like the pushes
    assert "SOFI" not in orders and "⛔ Earnings soon, no buys: NU" in orders    # SOFI's order is stale
    assert "⛔ no buys until after earnings" in md.split("### 3. NU", 1)[1].split("###", 1)[0]
    assert "## 📝" not in render_dashboard_md(watchlist, None, [])


# ----------------------------------------------------------------------------------------------- html
def test_html_dashboard_is_self_contained_and_round_trips_data(watchlist, ledger, alerts):
    page = render_dashboard_html(watchlist, ledger, alerts, repo_url="https://github.com/EncodedOsprey/BuyZone")
    assert '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">' in page
    assert 'name="apple-mobile-web-app-capable"' in page
    assert "env(safe-area-inset-" in page and "prefers-color-scheme" in page
    for attr, url in re.findall(r'\b(src|href)\s*=\s*["\']?([^"\'\s>]+)', page, re.I):
        assert not url.lower().startswith(("http:", "//")), url
        if url.lower().startswith("https:"):
            assert attr.lower() == "href" and url.startswith("https://github.com/"), url
    assert not re.search(r"@import|url\(\s*['\"]?(https?:)?//", page, re.I)
    assert "window.BuyZone" in page and "applyQuotes" in page

    data = _embedded_json(page)
    assert data["watchlist"] == json.loads(json.dumps(watchlist))
    assert data["ledger"] == ledger
    assert data["alerts"] == alerts
    assert data["repo_url"] == "https://github.com/EncodedOsprey/BuyZone"
    assert data["approach_pct"] == 1.5
    assert DISCLAIMER in page


def test_html_escapes_hostile_text(watchlist):
    wl = copy.deepcopy(watchlist)
    wl["stocks"][0]["name"] = EVIL
    wl["stocks"][1]["ticker"] = "<img src=x onerror=alert(1)>"
    wl["market"]["summary"] = EVIL
    wl["stocks"][2]["setup"]["zone_low"] = float("nan")
    page = render_dashboard_html(wl, None, [{"ts": "2026-12-18T15:07:00Z", "title": EVIL}],
                                 repo_url="javascript:alert(1)//github.com/a/b")

    assert page.count("<script") == 2 and page.count("</script>") == 2
    assert "<img src=x" not in page and "<script>alert(1)" not in page
    data = _embedded_json(page)
    assert data["watchlist"]["stocks"][0]["name"] == EVIL
    assert data["alerts"][0]["title"] == EVIL
    assert data["watchlist"]["stocks"][2]["setup"]["zone_low"] is None
    assert data["repo_url"] is None
    assert "javascript:" not in page.split('id="buyzone-data">', 1)[0]


def test_safe_repo_url_only_accepts_github_repos():
    assert safe_repo_url("https://github.com/EncodedOsprey/BuyZone.git/") == "https://github.com/EncodedOsprey/BuyZone"
    for bad in ("http://github.com/a/b", "https://github.com.evil.io/a/b", "https://github.com/a/b/c",
                "https://github.com/a/b?x=<", None, 3):
        assert safe_repo_url(bad) is None


def test_write_dashboards_writes_markdown_and_html(watchlist, ledger, alerts, workdir, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "EncodedOsprey/BuyZone")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    paths = write_dashboards(watchlist, ledger, alerts, workdir)
    assert paths == [workdir / "DASHBOARD.md", workdir / "docs" / "index.html"]
    md, page = (p.read_text(encoding="utf-8") for p in paths)
    assert "SOFI" in md and DISCLAIMER in md
    assert _embedded_json(page)["repo_url"] == "https://github.com/EncodedOsprey/BuyZone"
    assert not list(workdir.rglob("*.tmp"))
