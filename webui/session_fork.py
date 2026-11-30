"""MemOmics 会话分叉：只复制已落盘上下文，不复制运行态。

父会话的 Agent、工具、集群作业继续执行；子会话从指定持久消息前缀创建。
本模块不依赖 server.py 的全局状态，便于离线测试与后续迁移。
"""
from __future__ import annotations

import copy
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional


class SessionForkError(Exception):
    """可安全返回给 WebUI 客户端的分叉错误。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = int(status_code)


def _meta_for(store: Any, session_ids: list[str]) -> dict[str, dict]:
    if store is None:
        return {}
    reader = getattr(store, "metadata_for_sessions", None)
    if callable(reader):
        rows = reader(session_ids)
        return rows if isinstance(rows, dict) else {}
    single = getattr(store, "get_session_metadata", None)
    if not callable(single):
        return {}
    result: dict[str, dict] = {}
    for sid in session_ids:
        row = single(sid)
        if isinstance(row, dict):
            result[sid] = row
    return result


def _title_for_fork(db: Any, parent: dict, parent_row: dict, requested: Optional[str]) -> tuple[str, str]:
    custom = str(requested or "").strip()
    if custom:
        return custom, "manual"
    current = str(parent.get("title") or parent_row.get("title") or "branch").strip() or "branch"
    try:
        return db.get_next_title_in_lineage(current), "auto"
    except Exception:
        return f"{current} ⑂", "auto"


def _first_last_preview(messages: list[dict]) -> tuple[str, str]:
    visible = [
        str(m.get("content") or "")
        for m in messages
        if m.get("role") in {"user", "assistant"} and str(m.get("content") or "").strip()
    ]
    if not visible:
        return "", ""
    return visible[0][:120], visible[-1][:160]


def _tool_call_ids(message: dict) -> set[str]:
    calls = message.get("tool_calls") or []
    ids = set()
    for call in calls if isinstance(calls, list) else []:
        if isinstance(call, dict) and call.get("id"):
            ids.add(str(call["id"]))
    return ids


def _complete_message_prefix(messages: list[dict]) -> list[dict]:
    """截去未完成的工具调用尾部，保证子会话可以直接继续。"""
    for index, message in enumerate(messages):
        if message.get("role") != "assistant":
            continue
        expected = _tool_call_ids(message)
        if not expected:
            continue
        answered = {
            str(row.get("tool_call_id"))
            for row in messages[index + 1:]
            if row.get("role") == "tool" and row.get("tool_call_id")
        }
        if not expected.issubset(answered):
            return list(messages[:index])
    return list(messages)


def _write_provenance(results_dir: str, payload: dict) -> None:
    os.makedirs(results_dir, exist_ok=True)
    path = os.path.join(results_dir, "fork_provenance.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def create_session_fork(
    parent: dict,
    *,
    db: Any,
    results_root: str,
    metadata_store: Any = None,
    pinned_get: Optional[Callable[[str], list]] = None,
    pinned_set: Optional[Callable[[str, list], Any]] = None,
    kv_get: Optional[Callable[..., Any]] = None,
    kv_set: Optional[Callable[[str, str], Any]] = None,
    title: Optional[str] = None,
    through_message_id: Optional[int] = None,
    idempotency_key: Optional[str] = None,
) -> dict:
    """创建持久分叉并返回 child、项目元数据与 fork 审计信息。

    快照来源始终是 SessionDB 的 active 消息。through_message_id 省略时使用
    读取瞬间的最大消息 ID；父会话之后追加的内容不会进入 child。
    """
    if db is None:
        raise SessionForkError("SessionDB unavailable", 503)
    parent_sid = str((parent or {}).get("id") or "")
    if not parent_sid.startswith("memomics-"):
        raise SessionForkError("invalid parent session id", 400)
    parent_row = db.get_session(parent_sid)
    if parent_row is None:
        raise SessionForkError("parent session not found", 404)

    idem = str(idempotency_key or "").strip()
    if len(idem) > 200 or any(ch in idem for ch in "\r\n\x00"):
        raise SessionForkError("invalid idempotency_key", 400)
    idem_key = f"session_fork:{parent_sid}:{idem}" if idem else ""
    if idem and callable(kv_get):
        saved = kv_get(idem_key)
        if saved:
            try:
                receipt = json.loads(saved) if isinstance(saved, str) else dict(saved)
                child_id = str(receipt.get("id") or "")
                if through_message_id is not None and int(through_message_id) != int(receipt.get("requested_through_message_id") or receipt.get("through_message_id") or 0):
                    raise SessionForkError("idempotency_key is already bound to a different fork point", 409)
                if child_id and db.get_session(child_id) is not None:
                    return {
                        "id": child_id,
                        "reused": True,
                        "parent_id": parent_sid,
                        "through_message_id": int(receipt.get("through_message_id") or 0),
                        "requested_through_message_id": int(receipt.get("requested_through_message_id") or receipt.get("through_message_id") or 0),
                        "copied_messages": int(receipt.get("copied_messages") or 0),
                        "metadata": _meta_for(metadata_store, [child_id]).get(child_id, {}),
                    }
            except SessionForkError:
                raise
            except Exception:
                # 陈旧/损坏的幂等记录不阻断重新创建；成功后会覆盖它。
                pass

    all_messages = db.get_messages(parent_sid)
    if not all_messages:
        raise SessionForkError("nothing to fork — send a message first", 409)
    numeric_ids = [int(m["id"]) for m in all_messages if isinstance(m.get("id"), int)]
    if not numeric_ids:
        raise SessionForkError("parent has no durable message boundary", 409)
    requested_fork_point = max(numeric_ids) if through_message_id is None else through_message_id
    fork_point = requested_fork_point
    if type(fork_point) is not int or fork_point <= 0 or fork_point not in numeric_ids:
        raise SessionForkError("through_message_id is not in the parent's active transcript", 400)
    messages = [m for m in all_messages if int(m["id"]) <= fork_point]
    messages = _complete_message_prefix(messages)
    if not messages:
        raise SessionForkError("nothing durable to fork before the unfinished tool call", 409)
    # 父任务可能正在工具调用中；实际子上下文只包含最近的完整边界。
    fork_point = int(messages[-1]["id"])

    if idem:
        child_sid = f"memomics-{uuid.uuid5(uuid.NAMESPACE_URL, f'memomics-fork:{parent_sid}:{idem}').hex[:8]}"
    else:
        child_sid = f"memomics-{uuid.uuid4().hex[:8]}"
        while db.get_session(child_sid) is not None:
            child_sid = f"memomics-{uuid.uuid4().hex[:8]}"
    child_title, title_source = _title_for_fork(db, parent, parent_row, title)
    if title_source != "manual" and str(parent.get("title_source") or "") == "manual":
        # Match the in-memory inheritance contract below, but persist it too.
        title_source = "manual"
    root = os.path.abspath(results_root)
    child_results = os.path.abspath(os.path.join(root, child_sid))
    if os.path.commonpath([root, child_results]) != root:
        raise SessionForkError("invalid fork results directory", 400)

    model_config = copy.deepcopy(parent.get("model_config") or {})
    if not model_config and parent_row.get("model_config"):
        try:
            model_config = json.loads(parent_row["model_config"])
        except (TypeError, json.JSONDecodeError):
            model_config = {}
    if not isinstance(model_config, dict):
        model_config = {}
    model_config["_branched_from"] = parent_sid
    model_config["_fork"] = {
        "through_message_id": fork_point,
        "idempotency_key": idem,
        "schema_version": 1,
    }

    parent_meta = _meta_for(metadata_store, [parent_sid]).get(parent_sid, {})
    project_id = parent_meta.get("project_id")
    first_msg, last_msg = _first_last_preview(messages)
    created = False
    metadata_written = False
    results_created = False
    try:
        receipt = {
            "id": child_sid,
            "parent_id": parent_sid,
            "through_message_id": fork_point,
            "requested_through_message_id": requested_fork_point,
            "copied_messages": len(messages),
        }
        atomic = db.create_session_fork(
            child_sid,
            parent_session_id=parent_sid,
            source="memomics",
            model=(parent.get("model_config") or {}).get("model") or parent_row.get("model") or "",
            model_config=model_config,
            system_prompt=parent_row.get("system_prompt"),
            cwd=child_results,
            title=child_title,
            title_source=title_source,
            messages=messages,
            idempotency_key=idem,
            receipt=receipt,
        )
        if atomic.get("reused"):
            return {
                "id": child_sid,
                "reused": True,
                "parent_id": parent_sid,
                "through_message_id": fork_point,
                "requested_through_message_id": requested_fork_point,
                "copied_messages": int(atomic.get("copied_messages") or len(messages)),
                "metadata": _meta_for(metadata_store, [child_sid]).get(child_sid, {}),
            }
        created = True
        child_title = str(atomic.get("title") or child_title)
        if metadata_store is not None:
            metadata_store.set_session_project(child_sid, project_id)
            metadata_written = True

        pinned = list(pinned_get(parent_sid) or []) if callable(pinned_get) else []
        if callable(pinned_set) and pinned:
            pinned_set(child_sid, pinned)

        provenance = {
            "schema_version": 1,
            "parent_session_id": parent_sid,
            "child_session_id": child_sid,
            "forked_from_message_id": fork_point,
            "copied_messages": len(messages),
            "parent_results_dir": parent.get("results_dir") or parent_row.get("cwd") or "",
            "child_results_dir": child_results,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        results_created = not os.path.exists(child_results)
        _write_provenance(child_results, provenance)

        session = {
            "id": child_sid,
            "title": child_title,
            "title_source": "manual" if title_source == "manual" else str(parent.get("title_source") or title_source),
            "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "last_active": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "messages": [],
            "model_config": copy.deepcopy(parent.get("model_config") or model_config),
            "model_locked": bool(parent.get("model_locked", False)),
            "results_dir": child_results,
            "todos": [],
            "bg_running": False,
            "running_agent": None,
            "running_task": None,
            "restored": False,
            "source": "",
            "lang": parent.get("lang", "zh"),
            "progress_log": [],
            "reasoning_log": [],
            "ws_attached": False,
            "ws_ref": None,
            "loop_ref": None,
            "pinned_skills": pinned,
            "parent_session_id": parent_sid,
            "forked_from_message_id": fork_point,
            "_messages_loaded": False,
            "_msg_count": len(messages),
            "_first_msg": first_msg,
            "_last_msg": last_msg,
        }
        return {
            "session": session,
            "reused": False,
            "parent_id": parent_sid,
            "through_message_id": fork_point,
            "requested_through_message_id": requested_fork_point,
            "copied_messages": len(messages),
            "metadata": _meta_for(metadata_store, [child_sid]).get(child_sid, {}),
        }
    except Exception as exc:
        # 只补偿本次新建的 child；父会话与父结果目录保持原样。
        if callable(pinned_set):
            try:
                pinned_set(child_sid, [])
            except Exception:
                pass
        if metadata_written and metadata_store is not None:
            try:
                metadata_store.delete_session_metadata(child_sid)
            except Exception:
                pass
        if created:
            try:
                db.delete_session(child_sid)
            except Exception:
                pass
        if results_created:
            try:
                import shutil

                shutil.rmtree(child_results, ignore_errors=True)
            except Exception:
                pass
        if isinstance(exc, SessionForkError):
            raise
        raise SessionForkError(f"fork failed: {exc}", 500) from exc
