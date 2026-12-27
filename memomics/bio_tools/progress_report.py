# -*- coding: utf-8 -*-
"""report_progress — 旧流程保留的可选兜底过程通道。

2026-12-22 起，阶段小结的主通道回归「带工具调用的中间回合正文」：模型每到一个
有意义的节点，直接用 1–3 句自然语言向用户简报进度（做了什么/为什么/结果/下一步，
失败时怎么处理），就像 DSH 的边做边报。常规流程不再要求调用本工具，也不再把它
的标题/摘要/下一步硬截成固定格式；这里保留给正文通道不可用的渠道与旧历史回放。

本工具发出的 ``process_summary`` 事件仍由前端过程折叠块兼容展示；最终结论依旧由
正常正文和 final_answer 交付闸负责。
"""
from __future__ import annotations

from datetime import datetime
import json
import logging
import re
import threading
import time
import uuid

from memomics.bio_tools.ask_user import _live_server, _session_context

logger = logging.getLogger("memomics.progress_report")

_LOCK = threading.Lock()
# 仅用于返回 style 标识（与 server 的风格选择兼容）；不再按这些数字截断模型原话。
_STYLE_LIMITS = {"plain": 100, "concise": 50, "professional": 180}
_STATUS_LABELS = {"done": "", "failed": "失败", "blocked": "阻塞"}
_MAX_SUMMARY_CHARS = 1600     # 只做极端输入防护，不切断正常的一至三句阶段小结
_MAX_NEXT_CHARS = 400


def _one_line(value) -> str:
    """压缩成一行，并剥掉旧正文协议和内部触发清单。"""
    lines = []
    for raw in str(value or "").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        if line.startswith(("🏷INTENT:", "🔍 触发检查", "🔍触发检查")):
            continue
        lines.append(line)
    text = re.sub(r"\s+", " ", " ".join(lines)).strip()
    text = re.sub(
        r"^(?:\*\*)?阶段小结(?::\*\*|：\*\*|\*\*[：:]|[：:])?\s*",
        "", text, flags=re.IGNORECASE,
    ).strip()
    return text


def _clip(value, limit: int) -> str:
    text = _one_line(value)
    if len(text) <= limit:
        return text
    cut = text[:limit]
    # 优先在完整句子边界收住；找不到句号时硬截，避免为凑句数继续扩写。
    positions = [cut.rfind(mark) for mark in ("。", "！", "？", "；", ".", "!", "?", ";")]
    boundary = max(positions)
    if boundary >= max(12, int(limit * 0.6)):
        cut = cut[:boundary + 1]
    return cut.rstrip(" ，,；;。.") + "…"


def _style_for_session(sess, srv) -> str:
    try:
        getter = getattr(srv, "_progress_style_get", None)
        if callable(getter):
            value = getter(str((sess or {}).get("id") or ""))
            if value in _STYLE_LIMITS:
                return value
    except Exception:
        pass
    value = str((sess or {}).get("progress_style") or "plain")
    return value if value in _STYLE_LIMITS else "plain"


def emit_progress_for_session(sess, title: str, summary: str, status: str = "done",
                              next_step: str = "", summary_id: str = "") -> dict:
    """持久化并广播一条过程小结；供工具入口和服务端测试/兜底共用。"""
    title_text = _clip(re.sub(r"[*_`\[\]#]", "", str(title or "")), 24)
    summary_text = _one_line(summary)
    state = str(status or "done").strip().lower()
    if not title_text:
        return {"ok": False, "error": "title 不能为空"}
    if not summary_text:
        return {"ok": False, "error": "summary 不能为空"}
    if state not in _STATUS_LABELS:
        return {"ok": False, "error": "status 必须是 done / failed / blocked"}

    sid = str((sess or {}).get("id") or "")
    srv = _live_server(sid) if sid else None
    if not sid or srv is None or sid not in getattr(srv, "_sessions", {}):
        return {"ok": False, "error": "会话不可用，进度未送达；继续任务即可"}

    style = _style_for_session(sess, srv)
    # 2026-12-22：不再按 plain/concise/professional 的字数上限硬切（那会把“三条纠正”
    # 切掉两条、把异常原因切掉）。去掉所有做题式省略号，只在极端长度时做安全上限。
    summary_text = _clip(summary, _MAX_SUMMARY_CHARS)
    next_text = _clip(next_step, _MAX_NEXT_CHARS)
    suffix = _STATUS_LABELS[state]
    shown_title = title_text + ("（" + suffix + "）" if suffix else "")
    content = "**" + shown_title + "**：" + summary_text
    if next_text:
        content += "\n下一步：" + next_text
    summary_id = str(summary_id or ("progress_" + uuid.uuid4().hex[:16]))
    now = datetime.now().strftime("%H:%M:%S")
    result = {"ok": True, "summary_id": summary_id, "duplicate": False,
              "content": content, "style": style,
              "title": title_text, "status": state, "next": next_text}
    with _LOCK:
        seen = sess.setdefault("_progress_summary_ids", [])
        if summary_id in seen:
            return {"ok": True, "summary_id": summary_id, "duplicate": True,
                    "content": content, "style": style,
                    "title": title_text, "status": state, "next": next_text}
        seen.append(summary_id)
        if len(seen) > 500:
            del seen[:len(seen) - 500]
        # WebUI 显示列表同步同一 tool result（仅展示，不再写 DB）。这样即使
        # 跨回合后 _turn_start_ts 已变化，/messages 仍能读到它；若框架也向
        # 该列表写入正式 tool result，历史接口会按 summary_id 去重。
        sess.setdefault("messages", []).append({
            "role": "tool", "tool_name": "report_progress",
            "content": json.dumps(result, ensure_ascii=False),
            "summary_id": summary_id, "timestamp": time.time(),
            "time": now, "_display_only": True,
        })
        sess["_progress_summary_count"] = int(sess.get("_progress_summary_count") or 0) + 1
        # 新小结已经落地：旧“正文为空”提醒的计数从零开始，不再催模型补正文。
        narration = sess.get("_narration")
        if isinstance(narration, dict):
            narration["tools"] = 0
            narration["seen_summaries"] = sess["_progress_summary_count"]

    srv._session_emit(sess, {
        "type": "process_summary",
        "phase": "process",
        "summary_id": summary_id,
        "title": title_text,
        "status": state,
        "style": style,
        "content": content,
        "next": next_text,
        "ts": now,
        "session_id": sid,
    })
    return result


def report_progress(title: str = "", summary: str = "", status: str = "done",
                    next_step: str = "") -> str:
    """工具入口：只汇报已完成的真实阶段，不产生最终结论。"""
    sid, _ = _session_context()
    srv = _live_server(sid) if sid else None
    sess = getattr(srv, "_sessions", {}).get(sid) if srv is not None else None
    if sess is None:
        return json.dumps({"ok": False, "error": "会话不可用，进度未送达；继续任务即可"},
                          ensure_ascii=False)
    out = emit_progress_for_session(sess, title, summary, status, next_step)
    if out.get("ok"):
        out["instruction"] = (
            "进度已记录。常规阶段小结请直接写在调用工具前的中间回合正文里，"
            "不需要反复调用本工具；继续执行后续步骤，最终结论仍写在正式正文里。"
        )
    return json.dumps(out, ensure_ascii=False)


SCHEMA = {
    "name": "report_progress",
    "description": (
        "兼容旧流程的可选进度记录工具：仅在正文通道不可见时才用。"
        "常规执行时不要调用本工具——阶段小结直接写在带工具调用的中间回合正文里"
        "（1–3 句：正在做什么/为什么或怎么做/真实结果/下一步或异常处理）。"
        "本工具不用于最终结论。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "maxLength": 24,
                      "description": "用户能看懂的阶段名，不写内部工具名"},
            "status": {"type": "string", "enum": ["done", "failed", "blocked"],
                       "default": "done"},
            "summary": {"type": "string", "maxLength": 800,
                        "description": "本阶段的真实现状/结果；可自然写“接下来…”，不按字数硬截"},
            "next": {"type": "string", "maxLength": 240,
                     "description": "可选：确实存在的下一步"},
        },
        "required": ["title", "summary"],
    },
}


def _register():
    try:
        from tools.registry import registry
        registry.register(
            name="report_progress",
            toolset="memomics",
            schema=SCHEMA,
            handler=lambda args, **kw: report_progress(
                args.get("title", ""),
                args.get("summary", ""),
                status=args.get("status", "done"),
                next_step=args.get("next", ""),
            ),
            emoji="🧭",
            max_result_size_chars=1_200,
        )
    except Exception as exc:
        logger.warning("report_progress register failed: %s", exc)


_register()
