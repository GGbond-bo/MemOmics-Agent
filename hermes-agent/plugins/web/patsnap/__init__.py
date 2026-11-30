"""Patsnap patent search MCP plugin — bundled, auto-loaded."""
from __future__ import annotations

from plugins.web.patsnap.provider import PatsnapWebSearchProvider


def register(ctx) -> None:
    ctx.register_web_search_provider(PatsnapWebSearchProvider())
