"""Notification channels: console, ntfy (iPhone push), Pushover, Telegram, Discord, Slack, e-mail."""
from __future__ import annotations

import smtplib
import ssl
import sys
import time
from collections.abc import Mapping
from email.message import EmailMessage
from typing import Any, TextIO

from tradebot.notify.base import Message, Notifier, env_value, http_request, log
from tradebot.notify import base as _base


class ConsoleNotifier(Notifier):
    """Prints to stdout (GitHub Actions log / terminal)."""

    name = "console"
    auto_enable = False

    def __init__(self, stream: TextIO | None = None) -> None:
        self.stream = stream

    def _send(self, msg: Message) -> bool:
        lines = [f"[{msg.kind}] {msg.title}"] + [f"    {ln}" for ln in msg.body.splitlines()]
        if msg.url:
            lines.append(f"    {msg.url}")
        text = "\n".join(lines)
        out = self.stream or sys.stdout
        try:
            print(text, file=out, flush=True)
        except UnicodeEncodeError:
            enc = getattr(out, "encoding", None) or "ascii"
            print(text.encode(enc, "replace").decode(enc), file=out, flush=True)
        return True

    @classmethod
    def from_env(cls, env: Mapping[str, str], cfg: Any = None) -> ConsoleNotifier:
        return cls()


class NtfyNotifier(Notifier):
    """ntfy.sh JSON publishing (free iPhone push via the ntfy app). Env: NTFY_TOPIC [, NTFY_SERVER, NTFY_TOKEN]."""

    name = "ntfy"
    env_vars = ("NTFY_TOPIC",)

    def __init__(self, topic: str, server: str = "https://ntfy.sh", token: str | None = None,
                 session: Any = None) -> None:
        self.topic = topic
        self.server = (server or "https://ntfy.sh").rstrip("/")
        self.token = token or None
        self.session = session

    def payload(self, msg: Message) -> dict[str, Any]:
        data: dict[str, Any] = {"topic": self.topic, "title": msg.title, "message": msg.body or msg.title,
                                "priority": msg.priority, "tags": list(msg.tags)}
        if msg.url:
            data["click"] = msg.url
            data["actions"] = [{"action": "view", "label": "Dashboard", "url": msg.url}]
        return data

    def _send(self, msg: Message) -> bool:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        resp = http_request("POST", self.server + "/", json=self.payload(msg), headers=headers,
                            session=self.session)
        return True if resp.ok else self._fail(resp)

    def _secrets(self) -> list[str]:
        return [self.topic, self.token or ""]

    @classmethod
    def from_env(cls, env: Mapping[str, str], cfg: Any = None) -> NtfyNotifier | None:
        topic = env_value(env, "NTFY_TOPIC")
        if not topic:
            return None
        return cls(topic, env_value(env, "NTFY_SERVER") or "https://ntfy.sh",
                   env_value(env, "NTFY_TOKEN") or None)


class PushoverNotifier(Notifier):
    """Pushover. Env: PUSHOVER_TOKEN, PUSHOVER_USER."""

    name = "pushover"
    env_vars = ("PUSHOVER_TOKEN", "PUSHOVER_USER")
    URL = "https://api.pushover.net/1/messages.json"
    # ntfy 1..5 -> Pushover -2..2 (never 2 = emergency, which needs retry/expire params)
    PRIORITY = {1: -1, 2: -1, 3: 0, 4: 1, 5: 1}

    def __init__(self, token: str, user: str, session: Any = None) -> None:
        self.token, self.user, self.session = token, user, session

    def _send(self, msg: Message) -> bool:
        data = {"token": self.token, "user": self.user, "title": msg.title[:250],
                "message": (msg.body or msg.title)[:1024], "priority": self.PRIORITY[msg.priority]}
        if msg.url:
            data.update(url=msg.url, url_title="Dashboard")
        resp = http_request("POST", self.URL, data=data, session=self.session)
        if not resp.ok:
            return self._fail(resp)
        try:
            return resp.json().get("status") == 1
        except ValueError:
            return True

    def _secrets(self) -> list[str]:
        return [self.token, self.user]

    @classmethod
    def from_env(cls, env: Mapping[str, str], cfg: Any = None) -> PushoverNotifier | None:
        token, user = env_value(env, "PUSHOVER_TOKEN"), env_value(env, "PUSHOVER_USER")
        return cls(token, user) if token and user else None


class TelegramNotifier(Notifier):
    """Telegram bot message. Env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID."""

    name = "telegram"
    env_vars = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")

    def __init__(self, token: str, chat_id: str, session: Any = None) -> None:
        self.token, self.chat_id, self.session = token, chat_id, session

    def _send(self, msg: Message) -> bool:
        payload = {"chat_id": self.chat_id, "text": msg.text[:4096], "disable_web_page_preview": True,
                   "disable_notification": msg.priority <= 2}
        resp = http_request("POST", f"https://api.telegram.org/bot{self.token}/sendMessage",
                            json=payload, session=self.session)
        if not resp.ok:
            return self._fail(resp)
        try:
            return bool(resp.json().get("ok", True))
        except ValueError:
            return True

    def _secrets(self) -> list[str]:
        return [self.token]

    @classmethod
    def from_env(cls, env: Mapping[str, str], cfg: Any = None) -> TelegramNotifier | None:
        token, chat = env_value(env, "TELEGRAM_BOT_TOKEN"), env_value(env, "TELEGRAM_CHAT_ID")
        return cls(token, chat) if token and chat else None


class DiscordNotifier(Notifier):
    """Discord incoming webhook. Env: DISCORD_WEBHOOK_URL."""

    name = "discord"
    env_vars = ("DISCORD_WEBHOOK_URL",)

    def __init__(self, webhook_url: str, session: Any = None) -> None:
        self.webhook_url, self.session = webhook_url, session

    def _send(self, msg: Message) -> bool:
        content = f"**{msg.title}**"
        if msg.body:
            content += f"\n{msg.body}"
        if msg.url:
            content += f"\n<{msg.url}>"
        resp = http_request("POST", self.webhook_url,
                            json={"content": content[:2000], "allowed_mentions": {"parse": []}},
                            session=self.session)
        return True if resp.ok else self._fail(resp)

    def _secrets(self) -> list[str]:
        return [self.webhook_url]

    @classmethod
    def from_env(cls, env: Mapping[str, str], cfg: Any = None) -> DiscordNotifier | None:
        url = env_value(env, "DISCORD_WEBHOOK_URL")
        return cls(url) if url else None


def _slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class SlackNotifier(Notifier):
    """Slack incoming webhook. Env: SLACK_WEBHOOK_URL."""

    name = "slack"
    env_vars = ("SLACK_WEBHOOK_URL",)

    def __init__(self, webhook_url: str, session: Any = None) -> None:
        self.webhook_url, self.session = webhook_url, session

    def _send(self, msg: Message) -> bool:
        text = f"*{_slack_escape(msg.title)}*"
        if msg.body:
            text += "\n" + _slack_escape(msg.body)
        if msg.url:
            text += f"\n<{msg.url}|Open dashboard>"
        resp = http_request("POST", self.webhook_url, json={"text": text}, session=self.session)
        return True if resp.ok else self._fail(resp)

    def _secrets(self) -> list[str]:
        return [self.webhook_url]

    @classmethod
    def from_env(cls, env: Mapping[str, str], cfg: Any = None) -> SlackNotifier | None:
        url = env_value(env, "SLACK_WEBHOOK_URL")
        return cls(url) if url else None


class EmailNotifier(Notifier):
    """SMTP e-mail (STARTTLS; implicit TLS on port 465).

    Env: SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD, EMAIL_TO (comma-separated), EMAIL_FROM.
    """

    name = "email"
    env_vars = ("SMTP_HOST", "EMAIL_TO")
    _TRANSIENT = (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, ConnectionError, TimeoutError)

    def __init__(self, host: str, port: int, user: str, password: str, to: list[str], sender: str) -> None:
        self.host, self.port, self.user, self.password = host, port, user, password
        self.to, self.sender = to, sender

    def build(self, msg: Message) -> EmailMessage:
        em = EmailMessage()
        em["Subject"] = msg.title
        em["From"] = self.sender
        em["To"] = ", ".join(self.to)
        body = msg.body + (f"\n\n{msg.url}" if msg.url else "")
        em.set_content(body + "\n\n-- BuyZone (automated alert, not financial advice)\n")
        return em

    def _deliver(self, em: EmailMessage) -> None:
        ctx = ssl.create_default_context()
        if self.port == 465:
            server: smtplib.SMTP = smtplib.SMTP_SSL(self.host, self.port, timeout=_base.TIMEOUT_S, context=ctx)
        else:
            server = smtplib.SMTP(self.host, self.port, timeout=_base.TIMEOUT_S)
        with server as s:
            s.ehlo()
            if self.port != 465:
                s.starttls(context=ctx)
                s.ehlo()
            if self.user:
                s.login(self.user, self.password)
            s.send_message(em)

    def _send(self, msg: Message) -> bool:
        em = self.build(msg)
        try:
            self._deliver(em)
        except self._TRANSIENT as exc:
            log.info("notify[email]: %s; retrying once", type(exc).__name__)
            time.sleep(_base.RETRY_DELAY_S)
            self._deliver(em)
        return True

    def _secrets(self) -> list[str]:
        return [self.password]

    @classmethod
    def from_env(cls, env: Mapping[str, str], cfg: Any = None) -> EmailNotifier | None:
        host = env_value(env, "SMTP_HOST")
        to = [a.strip() for a in env_value(env, "EMAIL_TO").split(",") if a.strip()]
        user = env_value(env, "SMTP_USER")
        sender = env_value(env, "EMAIL_FROM") or user
        if not host or not to or not sender:
            return None
        try:
            port = int(env_value(env, "SMTP_PORT") or 587)
        except ValueError:
            port = 587
        return cls(host, port, user, env_value(env, "SMTP_PASSWORD"), to, sender)
