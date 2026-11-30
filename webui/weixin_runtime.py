# -*- coding: utf-8 -*-
"""微信会话执行互斥、工具隔离与显式调查授权。

- 微信任务运行/排队期间，其他会话不得并行启动 Agent 回合；
- 其他会话已有回合在跑时，微信等待真实执行 Future 收尾；
- 多条微信回合严格串行；普通会话在无微信任务时仍可并行；
- 活动状态使用引用计数，外层取消不等于 executor 线程已结束。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Awaitable, Callable


def is_weixin_session(session: dict) -> bool:
    if not isinstance(session, dict):
        return False
    source = str(session.get("source") or "").strip().lower()
    # 显式非微信来源与残留 wx_sender_id 同时出现时，按非微信处理。
    return source == "weixin" or (not source and bool(session.get("wx_sender_id")))


def is_investigation_request(text: str) -> bool:
    """Only an explicit current request for OTHER sessions grants investigation."""
    value = str(text or "").strip().lower()
    if not value:
        return False
    negations = (
        "不要查看", "不用查看", "无需查看", "禁止查看", "别查看",
        "不要查", "不用查", "无需查", "禁止查", "别查",
        "不要调查", "不用调查", "无需调查", "禁止调查", "别调查",
        "不要读取其他", "禁止读取其他", "别读取其他",
    )
    if any(token in value for token in negations):
        return False
    other = ("其他", "其它", "别的", "所有会话", "全部会话", "所有项目", "全部项目", "各个项目")
    action = ("查看", "看看", "看", "查询", "查", "调查", "状态", "进度", "正在运行", "在跑")
    return any(token in value for token in other) and any(token in value for token in action)


def weixin_tool_isolation_guard(session: dict, tool_name: str, args: dict, sessions=None):
    """Hard block generic tools from reading/controlling another session.

    The dedicated investigation tool has its own current-turn/day checks.
    Delegation is disabled on WeChat because a child agent would otherwise need
    to inherit every isolation and execution constraint explicitly.
    """
    if not is_weixin_session(session):
        return None
    name = str(tool_name or "")
    if name == "weixin_session_investigate":
        return None
    if name in {"delegate_task", "delegate", "subagent"}:
        return {"blocked": True, "message": "⛔ 微信独立任务暂不允许委派子 Agent，防止子任务绕过会话隔离；请在当前会话直接执行。"}
    if name in {"session_search", "session_read", "session_history", "session_list", "session_outline"}:
        return {"blocked": True, "message": "⛔ 微信会话默认强制隔离：通用会话检索已禁用；仅可在用户明确要求时使用当日只读调查工具。"}
    args = args if isinstance(args, dict) else {}
    values = []
    path_keys = {"path", "file_path", "image_path", "script", "cwd", "workdir", "root", "dir", "directory", "session_id"}
    for key, value in args.items():
        if key in path_keys and isinstance(value, str) and value.strip():
            values.append(value.strip())
    if name in {"terminal", "execute_python", "execute_r", "execute_code"}:
        for key in ("command", "code", "script"):
            value = args.get(key)
            if isinstance(value, str):
                values.append(value)
    current_sid = str((session or {}).get("id") or "")
    for other_sid, other in (sessions or {}).items():
        other_sid = str(other_sid or "")
        if not other_sid or other_sid == current_sid:
            continue
        other_root = str((other or {}).get("results_dir") or "") if isinstance(other, dict) else ""
        for value in values:
            normalized = value.replace("/", os.sep).replace("\\", os.sep)
            if other_root:
                # 命令/代码中的路径是子串，不是整条值做 abspath；自定义目录也必须可识别。
                root_text = os.path.normcase(other_root.replace("/", os.sep)).rstrip(os.sep)
                if len(root_text) >= 5 and root_text in os.path.normcase(normalized):
                    return {"blocked": True, "message": f"⛔ 禁止访问其他会话 {other_sid} 的结果目录；跨会话仅允许当日只读状态调查。"}
                try:
                    value_abs = os.path.abspath(value)
                    root_abs = os.path.abspath(other_root)
                    if os.path.normcase(value_abs) == os.path.normcase(root_abs) or os.path.normcase(value_abs).startswith(os.path.normcase(root_abs.rstrip(os.sep) + os.sep)):
                        return {"blocked": True, "message": f"⛔ 禁止访问其他会话 {other_sid} 的结果目录；跨会话仅允许当日只读状态调查。"}
                except (OSError, ValueError):
                    pass
            if other_sid in value:
                return {"blocked": True, "message": f"⛔ 禁止访问其他会话 {other_sid} 的内容；跨会话仅允许当日只读状态调查。"}
    return None


class WeixinExecutionCoordinator:
    def __init__(self):
        self._condition = None
        self._weixin_lock = None
        self._active_sids = {}  # sid -> active execution reference count
        self._weixin_sid = ""
        self._weixin_waiting = 0

    def _ensure(self):
        if self._condition is None:
            self._condition = asyncio.Condition()
        if self._weixin_lock is None:
            self._weixin_lock = asyncio.Lock()

    @property
    def active_sessions(self):
        return set(self._active_sids)

    @property
    def active_weixin_session(self):
        return self._weixin_sid

    def _add_active(self, sid: str) -> None:
        self._active_sids[sid] = int(self._active_sids.get(sid, 0)) + 1

    def _remove_active(self, sid: str) -> None:
        remaining = int(self._active_sids.get(sid, 0)) - 1
        if remaining > 0:
            self._active_sids[sid] = remaining
        else:
            self._active_sids.pop(sid, None)

    @staticmethod
    async def _await_real_completion(runner: Callable[[], Awaitable[Any]]):
        """Outer cancellation waits for the real executor Future before release.

        ``await`` is attempted only once so lightweight test runners that return
        a plain value do not acquire a misleading cancellation branch.
        """
        awaitable = runner()
        if not hasattr(awaitable, "__await__"):
            return awaitable
        future = asyncio.ensure_future(awaitable)
        cancelled = False
        while True:
            try:
                result = await asyncio.shield(future)
                if cancelled:
                    raise asyncio.CancelledError()
                return result
            except asyncio.CancelledError:
                cancelled = True
                if future.done():
                    raise
                # The executor thread is still alive: keep the lease and wait.
                continue

    async def run(self, session: dict, runner: Callable[[], Awaitable[Any]]):
        self._ensure()
        sid = str((session or {}).get("id") or "")
        if not sid:
            raise ValueError("execution session id is required")

        if is_weixin_session(session):
            # 排队也占优先级，堵住上一条结束/下一条接力之间普通会话插入。
            self._weixin_waiting += 1
            try:
                async with self._weixin_lock:
                    async with self._condition:
                        await self._condition.wait_for(lambda: not self._active_sids)
                        self._add_active(sid)
                        self._weixin_sid = sid
                    try:
                        return await self._await_real_completion(runner)
                    finally:
                        async with self._condition:
                            self._remove_active(sid)
                            if self._weixin_sid == sid:
                                self._weixin_sid = ""
                            self._condition.notify_all()
            finally:
                async with self._condition:
                    self._weixin_waiting -= 1
                    self._condition.notify_all()
            return None

        async with self._condition:
            await self._condition.wait_for(lambda: not self._weixin_sid and not self._weixin_waiting)
            self._add_active(sid)
        try:
            return await self._await_real_completion(runner)
        finally:
            async with self._condition:
                self._remove_active(sid)
                self._condition.notify_all()
