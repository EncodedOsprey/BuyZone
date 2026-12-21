"""docs/index.html — one self-contained, phone-first dashboard page (inline CSS + vanilla JS).

The watchlist, paper-trading summary and recent alerts are embedded as JSON in
``<script type="application/json" id="buyzone-data">`` and rendered client-side, so the same file
works from GitHub Pages, a downloaded copy, or the Scriptable app's WebView (which calls
``window.BuyZone.applyQuotes(...)`` with live prices). No external scripts, fonts or images.
"""
from __future__ import annotations

import html
import json
import math
import os
import re
from functools import lru_cache
from pathlib import Path
from string import Template
from typing import Any

from tradebot.report.common import (
    DISCLAIMER, REGIME_LABEL, STATUS_EMOJI, STATUS_LABEL, fmt_day, fmt_et, money, num, parse_ts,
    status_of,
)
from tradebot.report.markdown import render_dashboard_md

ASSETS = Path(__file__).resolve().parent / "assets"
APPROACH_PCT = 1.5          # same default as WatchCfg.approach_pct ("near" = within 1.5% above the zone)
MAX_ALERTS = 10
_REPO_RE = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

_TEMPLATE = Template("""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<meta name="theme-color" content="#f2f4f7" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#0b0f14" media="(prefers-color-scheme: dark)">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="BuyZone">
<meta name="format-detection" content="telephone=no">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline' 'unsafe-eval'; img-src data:; base-uri 'none'; form-action 'none'">
<title>$title</title>
<style>
$css</style>
</head>
<body>
<header class="top">
<div class="wrap bar">
<span class="brand">Buy<b>Zone</b></span>
<span class="regime r-$regime_cls" id="regime">$regime_label</span>
<span class="live" id="live" hidden></span>
<time class="updated" id="updated" datetime="$generated_iso">$updated</time>
</div>
</header>
<main class="wrap" id="app">
<div class="market" id="market">$market</div>
<div class="controls" id="controls"></div>
<section class="cards" id="cards" aria-label="Watchlist"></section>
<p class="empty" id="empty" hidden>No stocks match this filter.</p>
$noscript
<div class="panels">
<section id="scorecard"></section>
<section id="alerts"></section>
<section id="alternates"></section>
<section id="method"></section>
</div>
<footer>
<p class="disc">⚠️ $disclaimer</p>
<div class="btns" id="foot-links"></div>
<p>$generated_line</p>
</footer>
</main>
<script type="application/json" id="buyzone-data">$data</script>
<script>
$js</script>
</body>
</html>
""")


@lru_cache(maxsize=None)
def _asset(name: str) -> str:
    text = (ASSETS / name).read_text(encoding="utf-8")
    closing = "</style" if name.endswith(".css") else "</script"
    if closing in text.lower():
        raise ValueError(f"asset {name} must not contain {closing}")
    return text


def _jsonable(obj: Any, depth: int = 0) -> Any:
    """JSON-safe deep copy: NaN/inf -> None, numpy/pandas scalars -> Python, dates -> ISO strings."""
    if depth > 60:
        return None
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): _jsonable(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_jsonable(v, depth + 1) for v in obj]
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    if hasattr(obj, "item"):
        try:
            return _jsonable(obj.item(), depth + 1)
        except (TypeError, ValueError):
            pass
    if hasattr(obj, "tolist"):
        return _jsonable(obj.tolist(), depth + 1)
    if isinstance(obj, os.PathLike):
        return Path(obj).as_posix()
    return str(obj)


def script_json(payload: Any) -> str:
    """Serialise for embedding inside <script type="application/json">: '<', '>', '&' and the JS line
    separators are \\u-escaped, so the data can never close the script element or start a comment."""
    text = json.dumps(_jsonable(payload), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return (text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def safe_repo_url(url: Any) -> str | None:
    """'https://github.com/Owner/Repo' (trailing '/' or '.git' stripped) — anything else -> None."""
    if not isinstance(url, str):
        return None
    u = url.strip().rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    return u if _REPO_RE.match(u) else None


def _env_repo_url() -> str | None:
    """Repository URL inside GitHub Actions (GITHUB_SERVER_URL + GITHUB_REPOSITORY)."""
    repo = os.environ.get("GITHUB_REPOSITORY")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    return safe_repo_url(f"{server}/{repo}") if repo else None


def _recent_alerts(alerts: list[dict] | None) -> list[dict]:
    items = [a for a in alerts or [] if isinstance(a, dict)]

    def key(a: dict) -> float:
        d = parse_ts(a.get("ts"))
        return d.timestamp() if d else 0.0

    return sorted(items, key=key, reverse=True)[:MAX_ALERTS]


def _noscript(stocks: list[dict]) -> str:
    """Plain list for browsers with JavaScript disabled."""
    esc = html.escape
    rows = []
    for s in stocks:
        setup = s.get("setup") or {}
        st = status_of(s)
        levels = []
        if num(setup.get("zone_low")) is not None and num(setup.get("zone_high")) is not None:
            levels.append(f"zone {money(setup['zone_low'])}–{money(setup['zone_high'])}")
        for key, label in (("entry", "entry"), ("stop", "stop"), ("target1", "target")):
            if num(setup.get(key)) is not None:
                levels.append(f"{label} {money(setup[key])}")
        rows.append(f"<li><b>{esc(str(s.get('ticker', '')))}</b> {esc(money(s.get('last_close')))} "
                    f"{STATUS_EMOJI.get(st, '⚪')} {esc(STATUS_LABEL.get(st, st))}"
                    + (f"<br>{esc(' · '.join(levels))}" if levels else "") + "</li>")
    body = "".join(rows) or "<li>No stocks in the watchlist.</li>"
    return f'<noscript><div class="nojs panel"><p>JavaScript is off — basic view.</p><ol>{body}</ol></div></noscript>'


def render_dashboard_html(watchlist: dict, ledger_summary: dict | None = None,
                          alerts: list[dict] | None = None, repo_url: str | None = None,
                          approach_pct: float | None = None) -> str:
    """Return docs/index.html as a string (self-contained; safe to open from anywhere).

    `repo_url` (https://github.com/OWNER/REPO) only adds plain links back to GitHub (charts, alerts,
    settings); `approach_pct` is the "near the zone" threshold used for live statuses (default 1.5).
    """
    wl = watchlist if isinstance(watchlist, dict) else {}
    stocks = sorted([s for s in wl.get("stocks") or [] if isinstance(s, dict)],
                    key=lambda s: num(s.get("rank")) or 999)
    market = wl.get("market") if isinstance(wl.get("market"), dict) else {}
    regime = str(market.get("regime") or "unknown")
    approach = num(approach_pct)
    payload = {
        "schema": 1,
        "watchlist": wl,
        "ledger": ledger_summary if isinstance(ledger_summary, dict) else None,
        "alerts": _recent_alerts(alerts),
        "repo_url": safe_repo_url(repo_url),
        "approach_pct": approach if approach is not None and approach >= 0 else APPROACH_PCT,
    }
    gen = parse_ts(wl.get("generated_at"))
    in_zone = sum(1 for s in stocks if status_of(s) == "in_zone")
    title = "BuyZone"
    if stocks:
        title += f" · {in_zone} in zone"
    if wl.get("asof"):
        title += f" · {fmt_day(wl.get('asof'))}"
    source = wl.get("data_source")
    gen_line = f"Generated {fmt_et(wl.get('generated_at'))} · prices through {fmt_day(wl.get('asof'))}"
    if source:
        gen_line += f" · data: {source}"
    summary = market.get("summary")
    return _TEMPLATE.substitute(
        title=html.escape(title),
        css=_asset("dashboard.css"),
        js=_asset("dashboard.js"),
        regime_cls=html.escape(re.sub(r"[^a-z_]", "", regime.lower()) or "unknown"),
        regime_label=html.escape(str(market.get("label") or REGIME_LABEL.get(regime, "Market"))),
        generated_iso=html.escape(gen.strftime("%Y-%m-%dT%H:%M:%SZ") if gen else ""),
        updated=html.escape(f"Updated {fmt_et(wl.get('generated_at'))}" if gen else "Not updated yet"),
        market=f'<p class="sum-line">{html.escape(str(summary))}</p>' if summary else "",
        noscript=_noscript(stocks),
        disclaimer=html.escape(DISCLAIMER),
        generated_line=html.escape(gen_line),
        data=script_json(payload),
    )


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def write_dashboards(watchlist: dict, ledger_summary: dict | None, alerts: list[dict] | None,
                     root: str | Path, repo_url: str | None = None) -> list[Path]:
    """Write DASHBOARD.md (repo root) and docs/index.html; returns both paths.

    Without `repo_url`, the GitHub Actions environment (GITHUB_REPOSITORY) is used when available.
    """
    root = Path(root)
    repo = safe_repo_url(repo_url) if repo_url else _env_repo_url()
    md_path = root / "DASHBOARD.md"
    html_path = root / "docs" / "index.html"
    _write_text(md_path, render_dashboard_md(watchlist, ledger_summary, alerts, repo_url=repo))
    _write_text(html_path, render_dashboard_html(watchlist, ledger_summary, alerts, repo_url=repo))
    return [md_path, html_path]


__all__ = ["render_dashboard_html", "write_dashboards", "script_json", "safe_repo_url"]
