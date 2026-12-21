"""Phone-facing outputs: PNG charts, DASHBOARD.md (GitHub iOS app) and docs/index.html (Scriptable /
Safari). Submodules are imported lazily so e.g. Markdown rendering never loads matplotlib."""
from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "render_chart": "charts",
    "render_all_charts": "charts",
    "render_dashboard_md": "markdown",
    "render_dashboard_html": "html",
    "write_dashboards": "html",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        return getattr(import_module(f"{__name__}.{_EXPORTS[name]}"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
