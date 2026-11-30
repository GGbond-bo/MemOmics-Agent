"""Keenable search + page fetch, with keyed and public free-tier routes.

Keyed: /v1/search and /v1/fetch with Authorization: Bearer.
Public: /v1/search/public and /v1/fetch/public without a key.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from agent.web_search_provider import WebSearchProvider, get_provider_env

logger = logging.getLogger(__name__)

KEY_ENV = "KEENABLE_API_KEY"
DEFAULT_API_URL = "https://api.keenable.ai"
TIMEOUT = 30.0
SEARCH_LIMIT_MAX = 20


def _api_url() -> str:
    return (get_provider_env("KEENABLE_BASE_URL") or DEFAULT_API_URL).rstrip("/")


def _use_public() -> bool:
    key = get_provider_env(KEY_ENV)
    if not key:
        return True
    try:
        from hermes_cli.config import load_config

        tier = str((((load_config() or {}).get("web") or {}).get("provider_tier") or {}).get("keenable") or "").lower()
        return tier == "free"
    except Exception:
        return False


def _headers() -> dict[str, str]:
    headers = {"X-Keenable-Title": "memomics-agent", "Accept": "application/json"}
    key = get_provider_env(KEY_ENV)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _error(response: httpx.Response, capability: str) -> str:
    detail = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            detail = str(body.get("message") or body.get("error") or body.get("detail") or "")[:300]
    except ValueError:
        detail = response.text[:300]
    return f"Keenable {capability} failed: HTTP {response.status_code}. {detail}".strip()


def _results(response: httpx.Response, capability: str) -> Any:
    if response.status_code >= 400:
        raise ValueError(_error(response, capability))
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError(f"Keenable {capability} returned an invalid response.")
    if body.get("error"):
        raise ValueError(f"Keenable {capability} failed: {body['error']}")
    return body


class KeenableWebSearchProvider(WebSearchProvider):
    @property
    def name(self) -> str:
        return "keenable"

    @property
    def display_name(self) -> str:
        return "Keenable"

    def is_available(self) -> bool:
        # Keyless is explicit opt-in only; preserve the existing no-credentials error path
        # and never auto-select a public endpoint in the background.
        return bool(get_provider_env(KEY_ENV))

    def supports_search(self) -> bool:
        return True

    def supports_extract(self) -> bool:
        return True

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": "Keenable",
            "badge": "free · key optional",
            "tag": "Independent web index. Public search/fetch works without a key; keyed access has higher limits.",
            "env_vars": [{"key": KEY_ENV, "prompt": "Keenable API key (optional)", "url": "https://keenable.ai"}],
        }

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        limit = max(1, min(int(limit or 5), SEARCH_LIMIT_MAX))
        public = _use_public()
        path = "/v1/search/public" if public else "/v1/search"
        try:
            with httpx.Client(timeout=TIMEOUT) as client:
                response = client.post(
                    _api_url() + path,
                    json={"query": query, "max_results": limit},
                    headers=_headers(),
                )
            body = _results(response, "search")
            rows = body.get("results") or []
            hits = []
            for i, row in enumerate(rows[:limit]):
                if not isinstance(row, dict) or not row.get("url"):
                    continue
                hits.append({
                    "title": row.get("title") or "",
                    "url": row["url"],
                    "description": row.get("snippet") or row.get("description") or "",
                    "position": i + 1,
                })
            return {"success": True, "data": {"web": hits}}
        except Exception as exc:
            logger.info("Keenable search failed: %s", exc)
            return {"success": False, "error": str(exc)}

    def extract(self, urls: list[str], **kwargs: Any) -> list[dict[str, Any]]:
        public = _use_public()
        path = "/v1/fetch/public" if public else "/v1/fetch"
        results: list[dict[str, Any]] = []
        with httpx.Client(timeout=TIMEOUT) as client:
            for url in urls:
                try:
                    response = client.get(_api_url() + path, params={"url": url}, headers=_headers())
                    body = _results(response, "extract")
                    final_url = body.get("url") or url
                    content = body.get("content") or body.get("markdown") or ""
                    if not isinstance(content, str) or not content.strip():
                        raise ValueError("Keenable returned no content for this page.")
                    results.append({
                        "url": final_url,
                        "title": body.get("title") or "",
                        "content": content,
                        "raw_content": content,
                        "metadata": {"sourceURL": final_url, "title": body.get("title") or ""},
                    })
                except Exception as exc:
                    results.append({"url": url, "title": "", "content": "", "raw_content": "", "error": str(exc), "metadata": {"sourceURL": url}})
        return results
