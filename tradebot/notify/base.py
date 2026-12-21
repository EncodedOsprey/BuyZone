"""Message model, notifier base class and the small HTTP helper shared by all channels."""
from __future__ import annotations

import dataclasses as dc
import logging
import os
import time
from collections.abc import Mapping
from typing import Any

log = logging.getLogger("tradebot.notify")

KINDS = ("buy_zone", "filled", "breakout", "invalidated", "approaching", "target", "stop", "unusual",
         "digest", "orders", "scan", "info", "test")
TIMEOUT_S = 10.0
RETRY_DELAY_S = 1.0


@dc.dataclass
class Message:
    """One notification. `priority` uses ntfy semantics: 1 min, 2 low, 3 default, 4 high, 5 max."""
    title: str
    body: str = ""
    priority: int = 3
    tags: list[str] = dc.field(default_factory=list)
    url: str | None = None          # click-through (dashboard)
    kind: str = "info"              # one of KINDS
    ticker: str | None = None

    def __post_init__(self) -> None:
        try:
            p = int(self.priority)
        except (TypeError, ValueError):
            p = 3
        self.priority = min(5, max(1, p))
        self.tags = [str(t) for t in (self.tags or [])]
        self.url = self.url or None

    @property
    def text(self) -> str:
        """Plain-text rendering: title, body and link."""
        parts = [self.title, self.body]
        if self.url:
            parts.append(self.url)
        return "\n".join(p for p in parts if p)


def env_value(env: Mapping[str, str], name: str) -> str:
    """Stripped env value ('' when unset; GitHub passes unset secrets as empty strings)."""
    return (env.get(name) or "").strip()


def http_request(method: str, url: str, *, session: Any = None, retries: int = 1, **kwargs: Any) -> Any:
    """`requests` call with timeout=10s and one retry on 5xx / connection errors.

    Returns the final response (callers check `.ok`); raises only if the connection keeps failing.
    """
    import requests

    client = session if session is not None else requests
    kwargs.setdefault("timeout", TIMEOUT_S)
    attempt = 0
    while True:
        try:
            resp = client.request(method, url, **kwargs)
        except requests.ConnectionError:
            if attempt >= retries:
                raise
        else:
            if resp.status_code < 500 or attempt >= retries:
                return resp
        attempt += 1
        time.sleep(RETRY_DELAY_S)


class Notifier:
    """Base channel. Subclasses implement `_send`; `send` never raises."""

    name = "notifier"
    env_vars: tuple[str, ...] = ()   # environment variables that configure this channel
    auto_enable = True               # include when its env vars are present even if not listed

    def send(self, msg: Message) -> bool:
        try:
            ok = bool(self._send(msg))
        except Exception as exc:  # noqa: BLE001 - one broken channel must never stop the bot
            log.error("notify[%s]: %s", self.name, self._redact(f"{type(exc).__name__}: {exc}"))
            return False
        if not ok:
            log.warning("notify[%s]: not delivered: %s", self.name, self._redact(msg.title))
        return ok

    def _send(self, msg: Message) -> bool:
        raise NotImplementedError

    def _secrets(self) -> list[str]:
        return []

    def _redact(self, text: str) -> str:
        for secret in self._secrets():
            if secret and len(secret) >= 4:
                text = text.replace(secret, "***")
        return text

    def _fail(self, resp: Any) -> bool:
        body = (getattr(resp, "text", "") or "")[:300]
        log.warning("notify[%s]: HTTP %s %s", self.name, getattr(resp, "status_code", "?"),
                    self._redact(body))
        return False

    @classmethod
    def env_present(cls, env: Mapping[str, str]) -> bool:
        return bool(cls.env_vars) and any(env_value(env, k) for k in cls.env_vars)

    @classmethod
    def from_env(cls, env: Mapping[str, str], cfg: Any = None) -> Notifier | None:
        """Build from environment variables; None when the channel is not configured."""
        raise NotImplementedError

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.name}>"


def resolve_dashboard_url(cfg: Any = None, env: Mapping[str, str] | None = None) -> str | None:
    """cfg.notify.dashboard_url -> $DASHBOARD_URL -> $PAGES_URL -> GitHub DASHBOARD.md of
    $GITHUB_REPOSITORY -> None. The workflows set PAGES_URL when the GitHub Pages dashboard is live."""
    env = os.environ if env is None else env
    url = str(getattr(getattr(cfg, "notify", None), "dashboard_url", "") or "").strip()
    if url:
        return url
    for key in ("DASHBOARD_URL", "PAGES_URL"):
        url = env_value(env, key)
        if url:
            return url
    repo = env_value(env, "GITHUB_REPOSITORY")
    if repo:
        return f"https://github.com/{repo}/blob/main/DASHBOARD.md"
    return None
