"""GitHub Issues channel: one issue per alert (GitHub app push), a single rolling digest issue."""
from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

from tradebot.notify.base import Message, Notifier, env_value, http_request, log

DIGEST_TITLE = "📋 Daily digest"
SCAN_TITLE_PREFIX = "🔎 Weekly scan"
LABELS: dict[str, tuple[str, str]] = {
    "alert": ("d93f0b", "BuyZone price alert"),
    "buy_zone": ("2ea44f", "Price reached the buy zone"),
    "filled": ("2ea44f", "Paper limit order filled"),
    "breakout": ("fb8c00", "Breakout above resistance on volume"),
    "approaching": ("fbca04", "Price approaching the buy zone"),
    "invalidated": ("b60205", "Setup invalidated (stop broken)"),
    "target": ("0e8a16", "Paper trade hit its target"),
    "stop": ("5319e7", "Paper trade hit its stop"),
    "unusual": ("e99695", "Possible split or extreme move; alerts paused"),
    "digest": ("1d76db", "Daily after-close digest"),
    "orders": ("1d76db", "Pre-market list of the day's limit orders"),
    "scan": ("0052cc", "Weekly scan results"),
    "test": ("c5def5", "Notification test"),
    "info": ("bfd4f2", "BuyZone information"),
}


class GitHubIssueNotifier(Notifier):
    """Creates issues via the REST API. Env: GITHUB_TOKEN, GITHUB_REPOSITORY [, GITHUB_API_URL].

    Alerts -> one issue each (labels `alert` + kind); `digest` and the pre-market `orders` list ->
    comments on the open "📋 Daily digest" issue (created once); `scan` -> "🔎 Weekly scan <date>:
    <scan title>" issue, closing the previous week's so only the current picks stay open.
    """

    name = "github"
    env_vars = ("GITHUB_TOKEN", "GITHUB_REPOSITORY")
    auto_enable = False  # GITHUB_* are always present in Actions: only used when listed in notify.channels

    def __init__(self, token: str, repo: str, mention: str = "", api_url: str = "https://api.github.com",
                 session: Any = None, today: dt.date | None = None) -> None:
        self.token = token
        self.repo = repo.strip("/")
        self.mention = (mention or "").strip().lstrip("@")
        self.api_url = (api_url or "https://api.github.com").rstrip("/")
        self.session = session
        self.today = today
        self._labels_done: set[str] = set()
        self._digest_number: int | None = None

    # -- REST helpers -------------------------------------------------------------------------
    def _api(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28"}
        return http_request(method, f"{self.api_url}/repos/{self.repo}{path}", headers=headers,
                            session=self.session, **kwargs)

    def _ensure_labels(self, labels: list[str]) -> None:
        """Create missing labels (422 = already exists). Failures are tolerated."""
        for name in labels:
            if name in self._labels_done:
                continue
            self._labels_done.add(name)
            color, desc = LABELS.get(name, ("ededed", "BuyZone"))
            try:
                resp = self._api("POST", "/labels", json={"name": name, "color": color, "description": desc})
                if resp.status_code not in (201, 422):
                    log.debug("notify[github]: label %s -> HTTP %s", name, resp.status_code)
            except Exception as exc:  # noqa: BLE001 - labels are cosmetic
                log.debug("notify[github]: label %s failed: %s", name, self._redact(str(exc)))

    def _create_issue(self, title: str, body: str, labels: list[str]) -> int | None:
        self._ensure_labels(labels)
        resp = self._api("POST", "/issues", json={"title": title[:256], "body": body, "labels": labels})
        if resp.status_code in (403, 422) and labels:
            # Labels can be refused (e.g. restricted token): the notification matters more.
            resp = self._api("POST", "/issues", json={"title": title[:256], "body": body})
        if resp.status_code != 201:
            if resp.status_code in (403, 404, 410):
                log.warning("notify[github]: cannot create issues in %s (are Issues enabled and does the "
                            "workflow have `issues: write`?)", self.repo)
            self._fail(resp)
            return None
        try:
            return int(resp.json().get("number"))
        except (ValueError, TypeError, AttributeError):
            return 0

    def _find_digest_issue(self) -> int | None:
        if self._digest_number:
            return self._digest_number
        for params in ({"state": "open", "labels": "digest", "per_page": 100},
                       {"state": "open", "per_page": 100}):
            resp = self._api("GET", "/issues", params=params)
            if resp.status_code != 200:
                continue
            for issue in resp.json() or []:
                if issue.get("title") == DIGEST_TITLE and "pull_request" not in issue:
                    self._digest_number = int(issue["number"])
                    return self._digest_number
        return None

    # -- formatting -----------------------------------------------------------------------------
    def _body(self, msg: Message, mention: bool = True, heading: bool = True) -> str:
        lines = [f"### {msg.title}", ""] if heading else []
        lines += msg.body.splitlines()
        lines.append("")
        if msg.url:
            lines.append(f"[📈 Open the dashboard]({msg.url})")
        if mention and self.mention:
            lines.append(f"cc @{self.mention}")
        lines.append("<sub>BuyZone automated alert · not financial advice</sub>")
        return "\n".join(lines).strip() + "\n"

    def _date(self) -> str:
        if self.today:
            return self.today.isoformat()
        from tradebot.marketcal import now_et
        return now_et().date().isoformat()

    # -- send ---------------------------------------------------------------------------------
    def _send(self, msg: Message) -> bool:
        if msg.kind in ("digest", "orders"):
            return self._send_digest(msg)
        if msg.kind == "scan":  # "🔎 Weekly scan 2026-12-21: New top 8 picked" (8 when the pool is thin)
            what = (msg.title or "").removeprefix("🔎").strip() or "new picks"
            title = f"{SCAN_TITLE_PREFIX} {self._date()}: {what}"
            number = self._create_issue(title, self._body(msg), ["scan"])
            if number:
                self._close_older_scans(number)
            return number is not None
        labels = ["alert", msg.kind] if msg.kind in LABELS and msg.kind != "alert" else ["alert"]
        return self._create_issue(msg.title, self._body(msg), labels) is not None

    def _close_older_scans(self, keep: int) -> None:
        """Close earlier weekly-scan issues so only the current picks stay open. Cosmetic: failures
        are only logged."""
        try:
            resp = self._api("GET", "/issues", params={"state": "open", "labels": "scan", "per_page": 100})
            if resp.status_code != 200:
                return
            for issue in resp.json() or []:
                n = int(issue.get("number") or 0)
                if (n and n != keep and "pull_request" not in issue
                        and str(issue.get("title") or "").startswith(SCAN_TITLE_PREFIX)):
                    self._api("PATCH", f"/issues/{n}", json={"state": "closed", "state_reason": "completed"})
        except Exception as exc:  # noqa: BLE001 - tidying old issues must never fail a scan
            log.debug("notify[github]: closing old scan issues failed: %s", self._redact(str(exc)))

    def _send_digest(self, msg: Message) -> bool:
        number = self._find_digest_issue()
        if number is None:
            intro = ("BuyZone posts here every trading day: the after-close digest (where each pick "
                     "stands, the next session's limit orders, the paper-trading scorecard) and a "
                     "pre-market list of the day's orders.\n\n"
                     "Subscribe to this issue to get each post as a GitHub notification.")
            if self.mention:
                intro += f"\n\ncc @{self.mention}"
            number = self._create_issue(DIGEST_TITLE, intro + "\n", ["digest"])
            if not number:
                return False
            self._digest_number = number
        resp = self._api("POST", f"/issues/{number}/comments", json={"body": self._body(msg, mention=False)})
        return True if resp.status_code == 201 else self._fail(resp)

    def _secrets(self) -> list[str]:
        return [self.token]

    @classmethod
    def from_env(cls, env: Mapping[str, str], cfg: Any = None) -> GitHubIssueNotifier | None:
        token, repo = env_value(env, "GITHUB_TOKEN"), env_value(env, "GITHUB_REPOSITORY")
        if not token or "/" not in repo:
            return None
        mention = str(getattr(getattr(cfg, "notify", None), "mention", "") or "")
        return cls(token, repo, mention=mention,
                   api_url=env_value(env, "GITHUB_API_URL") or "https://api.github.com")
