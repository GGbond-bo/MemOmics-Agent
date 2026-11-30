"""Patsnap patent search over Streamable HTTP MCP.

Authentication is the service-specific ``apikey`` header. The tool list is read at
runtime because hosted and upstream bridges have exposed different tool names.
"""
from __future__ import annotations

import json
import logging
import threading
from typing import Any

import requests

from agent.web_search_provider import WebSearchProvider, get_provider_env

logger = logging.getLogger(__name__)

KEY_ENV = "PATSNAP_API_KEY"
DEFAULT_MCP_URL = "https://connect.patsnap.com/2b0355/logic-mcp"
_KNOWN_SEARCH_TOOLS = ("search_patent", "patsnap_search")


class PatsnapError(Exception):
    pass


def _url() -> str:
    return get_provider_env("PATSNAP_MCP_URL") or DEFAULT_MCP_URL


def _headers() -> dict[str, str]:
    key = get_provider_env(KEY_ENV)
    if not key:
        raise PatsnapError(f"{KEY_ENV} is required. Create one at https://open.patsnap.com/marketplace/mcp-servers/patsnap-search")
    return {
        "apikey": key,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": "memomics-agent",
    }


def _decode_response(response: requests.Response) -> dict[str, Any]:
    if response.status_code >= 400:
        raise PatsnapError(f"Patsnap MCP returned HTTP {response.status_code}: {response.text[:300]}")
    text = response.text.strip()
    if not text:
        return {}
    try:
        body = response.json()
    except ValueError:
        body = None
    if body is None:
        frames = []
        for line in text.splitlines():
            if line.startswith("data:"):
                candidate = line[5:].strip()
                try:
                    frames.append(json.loads(candidate))
                except json.JSONDecodeError:
                    continue
        if not frames:
            raise PatsnapError("Patsnap MCP returned an unrecognized response shape")
        body = frames[-1]
    if isinstance(body, list):
        body = body[-1] if body else {}
    if not isinstance(body, dict):
        raise PatsnapError("Patsnap MCP returned an invalid response")
    if body.get("error"):
        error = body["error"]
        raise PatsnapError(str(error.get("message") if isinstance(error, dict) else error))
    return body


def _text_content(result: dict[str, Any]) -> str:
    content = result.get("content") or []
    if isinstance(content, str):
        return content
    return "\n".join(
        str(item.get("text") or "")
        for item in content
        if isinstance(item, dict) and item.get("text")
    )


def _normalise_hit(row: dict[str, Any], position: int) -> dict[str, Any]:
    title = (
        row.get("title") or row.get("invention_title") or row.get("name")
        or row.get("publication_number") or row.get("patent_number") or row.get("id") or "Patsnap result"
    )
    url = (
        row.get("url") or row.get("link") or row.get("patent_url") or row.get("document_url")
        or row.get("publication_url") or row.get("source_url") or _url()
    )
    description = row.get("abstract") or row.get("summary") or row.get("snippet") or row.get("description") or ""
    return {"title": str(title), "url": str(url), "description": str(description), "position": position, "raw": row}


def _normalise_result(result: dict[str, Any]) -> list[dict[str, Any]]:
    structured = result.get("structuredContent")
    candidates = structured if isinstance(structured, dict) else {}
    for key in ("results", "patents", "items", "records", "data"):
        rows = candidates.get(key)
        if isinstance(rows, list):
            return [_normalise_hit(row, i + 1) for i, row in enumerate(rows) if isinstance(row, dict)]
    text = _text_content(result)
    if text.strip().startswith(("{", "[")):
        try:
            decoded = json.loads(text)
            if isinstance(decoded, dict):
                for key in ("results", "patents", "items", "records", "data"):
                    rows = decoded.get(key)
                    if isinstance(rows, list):
                        return [_normalise_hit(row, i + 1) for i, row in enumerate(rows) if isinstance(row, dict)]
            if isinstance(decoded, list):
                return [_normalise_hit(row, i + 1) for i, row in enumerate(decoded) if isinstance(row, dict)]
        except json.JSONDecodeError:
            pass
    if structured and not text:
        return [{"title": "Patsnap structured result", "url": _url(), "description": json.dumps(structured, ensure_ascii=False), "position": 1, "raw": structured}]
    return [{"title": "Patsnap patent search", "url": _url(), "description": text or json.dumps(structured or result, ensure_ascii=False), "position": 1}]


class PatsnapWebSearchProvider(WebSearchProvider):
    def __init__(self):
        self._lock = threading.Lock()
        self._search_tool = None
        self._request_id = 0

    @property
    def name(self) -> str:
        return "patsnap"

    @property
    def display_name(self) -> str:
        return "Patsnap Patent Search"

    def is_available(self) -> bool:
        return bool(get_provider_env(KEY_ENV))

    def supports_search(self) -> bool:
        return True

    def supports_extract(self) -> bool:
        return False

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": "Patsnap Patent Search",
            "badge": "paid",
            "tag": "Patent and literature search through Patsnap's Streamable HTTP MCP.",
            "env_vars": [{"key": KEY_ENV, "prompt": "Patsnap API key", "url": "https://open.patsnap.com/marketplace/mcp-servers/patsnap-search"}],
        }

    def _rpc(self, method: str, params: dict[str, Any] | None = None, *, notification: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not notification:
            self._request_id += 1
            payload["id"] = self._request_id
        if params is not None:
            payload["params"] = params
        response = requests.post(_url(), json=payload, headers=_headers(), timeout=60)
        if notification and 200 <= response.status_code < 300 and not response.text.strip():
            return {}
        return _decode_response(response)

    def _ensure_search_tool(self) -> str:
        if self._search_tool:
            return self._search_tool
        with self._lock:
            if self._search_tool:
                return self._search_tool
            self._rpc("initialize", {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "memomics-agent", "version": "1.0"},
            })
            self._rpc("notifications/initialized", notification=True)
            result = self._rpc("tools/list").get("result") or {}
            tools = result.get("tools") or []
            names = [str(tool.get("name") or "") for tool in tools if isinstance(tool, dict)]
            override = get_provider_env("PATSNAP_SEARCH_TOOL")
            if override and override not in names:
                raise PatsnapError(f"PATSNAP_SEARCH_TOOL={override} is not advertised; available={names}")
            selected = override or next((name for name in _KNOWN_SEARCH_TOOLS if name in names), "")
            if not selected:
                raise PatsnapError(f"No known patent-search tool advertised; available={names}")
            self._search_tool = selected
            return selected

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        try:
            limit = max(1, min(int(limit or 5), 100))
            tool = self._ensure_search_tool()
            arguments: dict[str, Any] = {
                "search_strategy": ["semantic"],
                "semantic_query": query,
                "limit": limit,
            }
            if tool == "patsnap_search":
                arguments["source"] = "patent"
            result = (self._rpc("tools/call", {"name": tool, "arguments": arguments}).get("result") or {})
            if result.get("isError"):
                return {"success": False, "error": _text_content(result) or "Patsnap tool call failed"}
            hits = _normalise_result(result)
            return {"success": True, "data": {"web": hits}}
        except Exception as exc:
            logger.info("Patsnap search failed: %s", exc)
            return {"success": False, "error": str(exc)}
