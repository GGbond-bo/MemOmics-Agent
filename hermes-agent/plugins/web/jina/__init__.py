"""Jina Reader web search + extract plugin — bundled, auto-loaded."""
from __future__ import annotations

from plugins.web.jina.provider import JinaWebSearchProvider


def register(ctx) -> None:
    ctx.register_web_search_provider(JinaWebSearchProvider())
