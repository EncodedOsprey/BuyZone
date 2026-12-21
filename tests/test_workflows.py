"""GitHub Actions workflows: schedules, the shared state lock, permissions, commit hygiene, CLI flags."""
from __future__ import annotations

import datetime as dt
import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from tradebot import cli, marketcal

WF_DIR = Path(__file__).resolve().parents[1] / ".github" / "workflows"
STATEFUL = ("watch", "eod", "scan", "backtest")
ALL = ("ci", "watch", "eod", "scan", "backtest", "notify-test")
SECRETS = ("NTFY_TOPIC", "NTFY_SERVER", "NTFY_TOKEN", "PUSHOVER_TOKEN", "PUSHOVER_USER", "TELEGRAM_BOT_TOKEN",
           "TELEGRAM_CHAT_ID", "DISCORD_WEBHOOK_URL", "SLACK_WEBHOOK_URL", "SMTP_HOST", "SMTP_PORT", "SMTP_USER",
           "SMTP_PASSWORD", "EMAIL_TO", "EMAIL_FROM")
UTC = dt.timezone.utc


def load(name: str) -> dict[str, Any]:
    doc = yaml.safe_load((WF_DIR / f"{name}.yml").read_text(encoding="utf-8"))
    if True in doc:                      # YAML 1.1 parses the bare key `on` as boolean True
        doc["on"] = doc.pop(True)
    return doc


def job(doc: dict) -> dict:
    assert len(doc["jobs"]) == 1
    return next(iter(doc["jobs"].values()))


def steps(doc: dict) -> list[dict]:
    return job(doc)["steps"]


def run_text(doc: dict) -> str:
    return "\n".join(str(st.get("run", "")) for st in steps(doc))


def uses(doc: dict, action: str) -> list[dict]:
    return [st for st in steps(doc) if str(st.get("uses", "")).split("@")[0] == action]


def crons(doc: dict) -> list[str]:
    return [c["cron"] for c in doc["on"].get("schedule") or []]


def commit_step(doc: dict) -> dict:
    found = [st for st in steps(doc) if "git push" in str(st.get("run", ""))]
    assert len(found) == 1
    return found[0]


# --------------------------------------------------------------------------------------------- structure
def test_expected_workflows_exist_and_parse() -> None:
    assert sorted(p.stem for p in WF_DIR.glob("*.yml")) == sorted(ALL)
    for name in ALL:
        doc = load(name)
        assert doc["name"] and doc["on"] and doc["jobs"], name
        j = job(doc)
        assert j["runs-on"] == "ubuntu-latest" and isinstance(j["timeout-minutes"], int), name
        assert all(("uses" in st) != ("run" in st) for st in j["steps"]), name


@pytest.mark.parametrize("name", ALL)
def test_python_setup(name: str) -> None:
    doc = load(name)
    assert steps(doc)[0]["uses"] == "actions/checkout@v7"
    (setup,) = uses(doc, "actions/setup-python")
    assert setup["uses"] == "actions/setup-python@v7"
    assert setup["with"] == {"python-version": "3.12", "cache": "pip"}
    assert "pip install -q -r requirements.txt" in run_text(doc)


@pytest.mark.parametrize("name", STATEFUL)
def test_stateful_runs_check_out_the_latest_state(name: str) -> None:
    """A run queued behind the state lock must see what the previous run pushed, not its trigger commit."""
    assert steps(load(name))[0]["with"] == {"ref": "${{ github.ref_name }}"}


@pytest.mark.parametrize("name", STATEFUL)
def test_stateful_workflows_share_the_state_lock(name: str) -> None:
    doc = load(name)
    assert doc["concurrency"] == {"group": "buyzone-state", "cancel-in-progress": False}
    assert doc["permissions"] == {"contents": "write", "issues": "write"}


@pytest.mark.parametrize("name", STATEFUL)
def test_commit_step(name: str) -> None:
    st = commit_step(load(name))
    msg, script = st["env"]["COMMIT_MSG"], st["run"]
    assert "[skip ci]" in msg and msg.split(":")[0] == name
    assert "!cancelled()" in st["if"]
    assert 'git config user.name "github-actions[bot]"' in script
    assert 'git config user.email "41898282+github-actions[bot]@users.noreply.github.com"' in script
    assert "for p in data reports docs DASHBOARD.md; do" in script and '[ -e "$p" ]' in script
    assert "git diff --cached --quiet" in script and 'git commit -q -m "$COMMIT_MSG"' in script
    assert "git pull -q --rebase --autostash" in script and "for i in 1 2 3; do" in script
    assert script.index("git diff --cached --quiet") < script.index("git commit") < script.index("git push")


@pytest.mark.parametrize("name", ALL)
def test_only_stateful_workflows_push(name: str) -> None:
    doc = load(name)
    pushes = "git push" in run_text(doc)
    assert pushes == (name in STATEFUL)
    if not pushes:
        assert doc["permissions"]["contents"] == "read" and "concurrency" not in doc


@pytest.mark.parametrize("name", STATEFUL + ("notify-test",))
def test_notification_env(name: str) -> None:
    env = job(load(name))["env"]
    for key in SECRETS:
        assert env[key] == f"${{{{ secrets.{key} }}}}", key
    assert env["GITHUB_TOKEN"] == "${{ github.token }}"
    assert env["DASHBOARD_URL"] == "${{ vars.DASHBOARD_URL }}"  # empty unless overridden
    steps = job(load(name))["steps"]
    (link,) = [s for s in steps if s.get("name") == "Dashboard link"]
    install = next(s for s in steps if s.get("name") == "Install")
    assert steps.index(link) < steps.index(install) and link.get("if") == install.get("if")
    assert 'echo "PAGES_URL=$pages" >> "$GITHUB_ENV"' in link["run"] and "curl -fsSL" in link["run"]


@pytest.mark.parametrize("name", ("eod", "scan", "backtest"))
def test_data_cache_saved_every_run(name: str) -> None:
    (cache,) = uses(load(name), "actions/cache")
    assert cache["uses"] == "actions/cache@v6" and cache["with"]["path"] == ".cache"
    key, restore = cache["with"]["key"], cache["with"]["restore-keys"].strip()
    assert "${{ github.run_id }}" in key and key.startswith(restore) and restore.endswith("-")


# --------------------------------------------------------------------------------------------- triggers
def test_watch_triggers_and_gate() -> None:
    doc = load("watch")
    assert crons(doc) == ["7,22,37,52 13-20 * * 1-5", "7 21 * * 1-5"]
    force = doc["on"]["workflow_dispatch"]["inputs"]["force"]
    assert force["type"] == "boolean" and force["default"] is False
    assert job(doc)["timeout-minutes"] <= 10 and not uses(doc, "actions/cache")
    gate = next(st for st in steps(doc) if st.get("id") == "gate")
    assert "python3 -m tradebot.marketcal --grace 20 --pre 30" in gate["run"]
    after = steps(doc)[steps(doc).index(gate) + 1:]
    assert all("steps.gate.outputs.run == 'true'" in st["if"] for st in after)
    text = run_text(doc)
    assert "python -m tradebot watch --once --force" in text and "python -m tradebot watch --once\n" in text
    assert "steps.watch.outputs.alerts" in commit_step(doc)["env"]["COMMIT_MSG"]


def test_other_triggers() -> None:
    eod, scan, bt = load("eod"), load("scan"), load("backtest")
    assert crons(eod) == ["20 21 * * 1-5"] and "workflow_dispatch" in eod["on"]
    assert "python3 -m tradebot.marketcal --trading-day" in run_text(eod)
    assert "python -m tradebot eod" in run_text(eod)
    assert crons(scan) == ["30 22 * * 0"] and job(scan)["timeout-minutes"] == 60
    inputs = scan["on"]["workflow_dispatch"]["inputs"]
    assert inputs["max_tickers"]["type"] == "string" and inputs["max_tickers"].get("required") is False
    assert inputs["fresh"]["type"] == "boolean"
    assert crons(bt) == ["0 23 1 * *"] and "workflow_dispatch" in bt["on"]
    assert job(bt)["timeout-minutes"] == 90 and "python -m tradebot backtest" in run_text(bt)
    nt = load("notify-test")
    assert list(nt["on"]) == ["workflow_dispatch"] and "python -m tradebot notify-test" in run_text(nt)
    ci = load("ci")
    assert set(ci["on"]) == {"push", "pull_request"} and "python -m pytest" in run_text(ci)


def test_workflow_commands_parse_with_the_cli() -> None:
    parser = cli._parser()
    commands = []
    for name in ALL:
        for line in re.findall(r"python -m tradebot (.+)", run_text(load(name))):
            commands.append([a for a in shlex.split(line) if a != "${args[@]}"])
    commands.append(["scan", "--max-tickers", "50", "--fresh"])       # what scan.yml builds from its inputs
    assert {c[0] for c in commands} == {"watch", "eod", "scan", "backtest", "notify-test"}
    for argv in commands:
        parser.parse_args(argv)                                          # SystemExit on unknown flags
    scan_text = run_text(load("scan"))
    assert "args+=(--max-tickers \"$MAX_TICKERS\")" in scan_text and "args+=(--fresh)" in scan_text


# --------------------------------------------------------------------------------------------- schedule vs NYSE hours
def _field(spec: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        if part == "*":
            out |= set(range(lo, hi + 1))
        elif "-" in part:
            a, b = map(int, part.split("-"))
            out |= set(range(a, b + 1))
        else:
            out.add(int(part))
    return out


def cron_times(day: dt.date, specs: list[str]) -> list[dt.datetime]:
    """UTC run times on `day` for simple cron specs (lists/ranges; day-of-month and month must be `*`)."""
    times = set()
    for spec in specs:
        minute, hour, dom, month, dow = spec.split()
        assert dom == "*" and month == "*"
        if (day.weekday() + 1) % 7 not in _field(dow, 0, 6):
            continue
        times |= {dt.datetime(day.year, day.month, day.day, h, m, tzinfo=UTC)
                  for h in _field(hour, 0, 23) for m in _field(minute, 0, 59)}
    return sorted(times)


def test_watch_schedule_covers_every_session_2025_2027() -> None:
    """Through DST changes, holidays and 1 pm early closes: first check within 10 min of the open,
    one at least every 15 min, and a final pass within 20 min after the close."""
    specs = crons(load("watch"))
    start, end = dt.date(2025, 1, 1), dt.date(2027, 12, 31)
    sessions = set(marketcal.trading_days(start, end))
    day = start
    while day <= end:
        runs = [t for t in cron_times(day, specs) if marketcal.is_market_open(t, grace_minutes=20)]
        if day not in sessions:
            assert runs == [], day
        else:
            open_, close = marketcal.session_bounds(day)
            assert runs and runs[0] - open_ <= dt.timedelta(minutes=10), day
            assert all(b - a <= dt.timedelta(minutes=15) for a, b in zip(runs, runs[1:])), day
            assert close <= runs[-1] < close + dt.timedelta(minutes=20), day
        day += dt.timedelta(days=1)


def test_orders_push_runs_twice_before_every_open_2025_2027() -> None:
    """Two gated runs between 9:00 ET and the open (the orders push and one retry), EST and EDT."""
    specs = crons(load("watch"))
    for day in marketcal.trading_days(dt.date(2025, 1, 1), dt.date(2027, 12, 31)):
        open_ = marketcal.session_bounds(day)[0]
        pre = [t for t in cron_times(day, specs)
               if t < open_ and marketcal.is_market_open(t, grace_minutes=20, pre_minutes=30)]
        assert [(t.astimezone(marketcal.ET).hour, t.minute) for t in pre] == [(9, 7), (9, 22)], day


def test_eod_runs_after_the_final_watch_pass() -> None:
    eod_specs, watch_specs = crons(load("eod")), crons(load("watch"))
    for day in (dt.date(2026, 1, 14), dt.date(2026, 7, 15), dt.date(2026, 11, 27)):   # EST, EDT, early close
        (eod_t,) = cron_times(day, eod_specs)
        close = marketcal.session_bounds(day)[1]
        assert eod_t >= close + dt.timedelta(minutes=15)
        assert eod_t > max(cron_times(day, watch_specs))
        assert marketcal.session_date(eod_t) == day                      # --trading-day gate sees the same day
