"""Notifications: iPhone push via ntfy (and optional Pushover/Telegram/Discord/Slack/e-mail),
GitHub issues, console. Channels never raise; `broadcast` reports per-channel success."""
from __future__ import annotations

import datetime as dt
import logging
import os
from collections.abc import Iterable, Mapping
from typing import Any

from tradebot.notify.base import KINDS, Message, Notifier, http_request, resolve_dashboard_url
from tradebot.notify.channels import (ConsoleNotifier, DiscordNotifier, EmailNotifier, NtfyNotifier,
                                      PushoverNotifier, SlackNotifier, TelegramNotifier)
from tradebot.notify.format import (fmt_money, fmt_price, format_alert, format_digest, format_orders,
                                    format_scan_summary)
from tradebot.notify.github import GitHubIssueNotifier

log = logging.getLogger("tradebot.notify")

CHANNELS: dict[str, type[Notifier]] = {
    "console": ConsoleNotifier,
    "ntfy": NtfyNotifier,
    "github": GitHubIssueNotifier,
    "pushover": PushoverNotifier,
    "telegram": TelegramNotifier,
    "discord": DiscordNotifier,
    "slack": SlackNotifier,
    "email": EmailNotifier,
}

__all__ = [
    "KINDS", "Message", "Notifier", "CHANNELS", "ConsoleNotifier", "NtfyNotifier", "GitHubIssueNotifier",
    "PushoverNotifier", "TelegramNotifier", "DiscordNotifier", "SlackNotifier", "EmailNotifier",
    "build_notifiers", "broadcast", "send_test", "resolve_dashboard_url", "format_alert", "format_digest",
    "format_orders", "format_scan_summary", "fmt_price", "fmt_money", "http_request",
]


def _listed(cfg: Any) -> list[str]:
    channels = getattr(getattr(cfg, "notify", None), "channels", None) or []
    if isinstance(channels, str):
        channels = channels.split(",")
    return [str(c).strip().lower() for c in channels if str(c).strip()]


def build_notifiers(cfg: Any, env: Mapping[str, str] | None = None) -> list[Notifier]:
    """Configured channels: those listed in cfg.notify.channels or whose env vars are present.

    Unconfigured channels are skipped silently; console only when listed; GitHub only when listed
    (its env vars are always present inside Actions).
    """
    env = os.environ if env is None else env
    listed = _listed(cfg)
    for name in listed:
        if name not in CHANNELS:
            log.warning("notify: unknown channel %r in notify.channels (known: %s)", name, ", ".join(CHANNELS))
    out: list[Notifier] = []
    for name, cls in CHANNELS.items():
        if name not in listed and not (cls.auto_enable and cls.env_present(env)):
            continue
        notifier = cls.from_env(env, cfg)
        if notifier is None:
            log.debug("notify: %s not configured (skipped)", name)
            continue
        out.append(notifier)
    return out


def broadcast(msg: Message, notifiers: Iterable[Notifier]) -> dict[str, bool]:
    """Send `msg` on every channel; returns {channel name: delivered}."""
    results: dict[str, bool] = {}
    for n in notifiers:
        try:
            results[n.name] = bool(n.send(msg))
        except Exception as exc:  # noqa: BLE001 - defensive: custom notifiers must not break the loop
            log.error("notify[%s]: %s", getattr(n, "name", n), type(exc).__name__)
            results[getattr(n, "name", repr(n))] = False
    return results


_SETUP_HINT = {
    "ntfy": "install the ntfy iPhone app, subscribe to a hard-to-guess topic, add it as the NTFY_TOPIC secret",
    "github": "runs inside GitHub Actions (needs GITHUB_TOKEN + GITHUB_REPOSITORY)",
}


def send_test(cfg: Any) -> int:
    """Send a test message on every configured channel; 0 if all non-console channels succeeded."""
    notifiers = build_notifiers(cfg)
    stamp = dt.datetime.now(dt.timezone.utc).astimezone(_et()).strftime("%a %b %d %H:%M ET")
    msg = Message(title="✅ BuyZone test notification",
                  body=f"Alerts will reach you here.\nSent {stamp}.",
                  priority=3, tags=["test"], url=resolve_dashboard_url(cfg), kind="test")
    results = broadcast(msg, notifiers)
    print("BuyZone notification test")
    for name, ok in results.items():
        print(f"  {name:<9} {'✅ sent' if ok else '❌ FAILED (see the log above)'}")
    active = {n.name for n in notifiers}
    for name in _listed(cfg):
        if name in CHANNELS and name not in active:
            needs = _SETUP_HINT.get(name) or "set " + " + ".join(CHANNELS[name].env_vars)
            print(f"  {name:<9} ⚪ not configured: {needs}")
    pushes = {k: v for k, v in results.items() if k != "console"}
    if not pushes:
        print("No push channel configured yet: only the console received the test.")
    return 0 if all(pushes.values()) else 1


def _et() -> dt.tzinfo:
    from tradebot.marketcal import ET
    return ET
