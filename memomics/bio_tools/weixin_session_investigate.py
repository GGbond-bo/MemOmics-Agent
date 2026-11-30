# -*- coding: utf-8 -*-
"""微信会话的当日跨会话只读调查工具。

只允许返回其他会话的运行状态、项目标题、结构化待办状态；不读取消息、
不注入历史、不提供控制/写入能力。调用必须来自当前微信用户明确要求调查
其他项目/会话的回合，该授权在回合结束时由 server 清除。
"""
from __future__ import annotations

from datetime import datetime
import contextvars
import json
from typing import Any

from tools.registry import registry

_INVESTIGATION_CONTEXT = contextvars.ContextVar("weixin_investigation_permission", default=None)


def set_investigation_permission(allowed: bool, request_day: str):
    """Bind an explicit investigation grant to one execution context and request day."""
    value = {"allowed": bool(allowed), "request_day": str(request_day or "")} if allowed else None
    return _INVESTIGATION_CONTEXT.set(value)


def reset_investigation_permission(token) -> None:
    _INVESTIGATION_CONTEXT.reset(token)


def current_investigation_permission():
    value = _INVESTIGATION_CONTEXT.get()
    return value if isinstance(value, dict) and value.get("allowed") else None


def _day_of(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            return ""
    text = str(value or "").strip()
    if len(text) >= 10:
        try:
            datetime.strptime(text[:10], "%Y-%m-%d")
            return text[:10]
        except ValueError:
            return ""
    return ""


def session_active_on(session: dict, day: str) -> bool:
    """按 last_active 优先、created 兜底判断会话是否属于当日活跃范围。"""
    values = [session.get("last_active"), session.get("created"), session.get("wx_day")]
    for value in values:
        parsed = _day_of(value)
        if parsed:
            return parsed == day
    return False


def _active_tasks(session: dict) -> list:
    out = []
    for item in session.get("todos") or []:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "pending")
        if status in ("completed", "cancelled"):
            continue
        out.append({
            "id": str(item.get("id") or ""),
            "title": str(item.get("title") or item.get("content") or "")[:240],
            "status": status,
        })
    return out


def _summary(server, session: dict) -> dict:
    return {
        "session_id": str(session.get("id") or ""),
        "title": str(session.get("title") or "")[:160],
        "created": str(session.get("created") or ""),
        "last_active": str(session.get("last_active") or ""),
        "is_running": bool(server._session_run_flags(session)),
        "active_tasks": _active_tasks(session),
        "source": str(session.get("source") or "webui"),
    }


def _result(items: list, day: str) -> str:
    return json.dumps({
        "ok": True,
        "scope": {
            "day": day,
            "read_only": True,
            "context_attached": False,
            "history_included": False,
            "control_allowed": False,
        },
        "count": len(items),
        "items": items,
        "note": "仅返回当日其他会话的项目/任务状态元数据；未读取或接入其对话历史，也不能据此控制或续跑这些项目。",
    }, ensure_ascii=False)


def weixin_session_investigate(action: str = "list", session_id: str = "", query: str = "") -> str:
    from memomics.bio_tools.ask_user import _live_server
    from memomics.bio_tools.debate_analysis import get_session_sid

    sid = get_session_sid()
    server = _live_server(sid)
    sessions = getattr(server, "_sessions", {}) if server is not None else {}
    current = sessions.get(sid) or {}
    source = str(current.get("source") or "").strip().lower()
    if not (source == "weixin" or (not source and current.get("wx_sender_id"))):
        return json.dumps({"ok": False, "error": "该调查能力仅微信会话可用"}, ensure_ascii=False)
    permission = current_investigation_permission()
    if not permission:
        return json.dumps({
            "ok": False,
            "error": "需要用户当前这条微信消息明确要求查看其他会话/项目；后台任务与旧授权不得使用此能力",
        }, ensure_ascii=False)

    action = str(action or "list").strip().lower()
    if action not in ("list", "status"):
        return json.dumps({"ok": False, "error": "action 只能是 list/status"}, ensure_ascii=False)
    day = str(permission.get("request_day") or datetime.now().strftime("%Y-%m-%d"))
    query = str(query or "").strip().lower()
    target_id = str(session_id or "").strip()
    candidates = []
    for other_id, other in sessions.items():
        if other_id == sid or not isinstance(other, dict):
            continue
        if not session_active_on(other, day):
            continue
        if query and query not in str(other.get("title") or "").lower():
            continue
        candidates.append(other)
    candidates.sort(key=lambda s: str(s.get("last_active") or ""), reverse=True)
    candidates.sort(key=lambda s: bool(server._session_run_flags(s)), reverse=True)

    if action == "status":
        target = None
        if target_id:
            target = sessions.get(target_id)
            if target_id == sid:
                return json.dumps({"ok": False, "error": "这是当前微信会话，无需跨会话调查"}, ensure_ascii=False)
            if target is not None and not session_active_on(target, day):
                return json.dumps({"ok": False, "error": "目标会话不在当日活跃范围内"}, ensure_ascii=False)
        elif candidates:
            target = candidates[0]
        if target is None:
            return json.dumps({"ok": False, "error": "当日范围内没有找到目标会话"}, ensure_ascii=False)
        return _result([_summary(server, target)], day)
    return _result([_summary(server, s) for s in candidates[:20]], day)


SCHEMA = {
    "name": "weixin_session_investigate",
    "description": (
        "仅限微信会话：当用户当前消息明确要求查看其他项目/会话的当日运行状态时使用。"
        "只读返回项目标题、运行状态和结构化待办，不读取消息、不接入上下文、不控制或续跑其他项目。"
        "list=列出当日其他会话；status=按 session_id 或 query 查看一项。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "status"], "default": "list"},
            "session_id": {"type": "string", "description": "可选目标会话 ID，仅限当日活跃"},
            "query": {"type": "string", "description": "可选项目标题过滤词"},
        },
        "required": [],
    },
}

registry.register(
    name="weixin_session_investigate",
    toolset="memomics",
    schema=SCHEMA,
    handler=lambda args, **kw: weixin_session_investigate(
        args.get("action", "list"), args.get("session_id", ""), args.get("query", ""),
    ),
    emoji="🔎",
)
