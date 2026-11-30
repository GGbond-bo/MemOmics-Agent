#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""会话/回合结束的有界错误扫描：只生成候选，不伪造复发与验证。

设计取自参考项目的 hook 思路，改成 MemOmics 本地 JSONL 实现：
  · 只处理传入的当前会话消息，不跨会话扩大范围；
  · 字节数/消息数/候选数/摘录长度都有上限；
  · 先脱敏，再截取；不保存完整对话；
  · 同一原文在同一会话只捕获一次；重复运行通过 ledger 幂等；
  · 读取、复验、再次扫描不增加 recurrence；真实新出现才增加；
  · 不在这里分类 Maintenance 类型，未知就保持 unknown。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional

MAX_MESSAGES = 2000
MAX_BYTES = 8 * 1024 * 1024
MAX_CANDIDATES = 5
MAX_EXCERPT = 200

_ERROR_PATTERNS = (
    re.compile(r"Traceback \(most recent call last\)|ModuleNotFoundError|ImportError|"
               r"NameError|TypeError|KeyError|IndexError|ValueError|SyntaxError", re.I),
    re.compile(r"there is no package called|could not find function|"
               r"subscript out of bounds|unused argument|non-numeric argument", re.I),
    re.compile(r"command not found|No such file or directory|Permission denied|"
               r"timeout|timed out|exit_code\s*[=:]?\s*[1-9]|"
               r"\b(?:npm|pip|Rscript)\s+(?:ERR!\s*)?\d{3}\b", re.I),
    re.compile(r"错误于|错误:|无法分配大小|量度数目不正确|参数没有用|选择了未定义的列"),
)
_SECRET_PATTERNS = (
    (re.compile(r"(?i)(api[_-]?key|token|password|secret|authorization)\s*[:=]\s*[^\s,;]+"), r"\1=<redacted>"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer <redacted>"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "sk-<redacted>"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "<redacted-private-key>"),
)


def redact(text: str) -> str:
    value = str(text or "").replace("```", "'''")
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    value = re.sub(r"\s+", " ", value).strip()
    return value[:MAX_EXCERPT] + ("…" if len(value) > MAX_EXCERPT else "")


def _message_text(message: Dict) -> str:
    if not isinstance(message, dict):
        return ""
    role = str(message.get("role") or "")
    if role not in ("assistant", "tool", "error", "system"):
        return ""
    content = message.get("content", "")
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(str(part.get("text") or part.get("content") or ""))
            elif isinstance(part, str):
                parts.append(part)
        content = "\n".join(parts)
    return str(content or "")


def _candidate_id(session_id: str, signature: str) -> str:
    return hashlib.sha1(f"{session_id}|{signature}".encode("utf-8")).hexdigest()[:16]


def _ledger_path(home: Path) -> Path:
    return Path(home) / "experience" / "session_sweeps.json"


def _read_ledger(home: Path) -> Dict:
    p = _ledger_path(home)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_ledger(home: Path, ledger: Dict) -> None:
    p = _ledger_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def sweep_messages(messages: Iterable[Dict], *, session_id: str, home: Path,
                   source: str = "turn_end", max_messages: int = MAX_MESSAGES,
                   max_bytes: int = MAX_BYTES) -> Dict:
    """扫描并写候选。即使最终超过上限，也保留明确的 truncated 标记。"""
    messages = list(messages or [])[:max(1, max_messages)]
    ledger = _read_ledger(home)
    # 每个 session 独立状态；过期状态仅限制体积，不删除经验本身。
    seen = set(ledger.get(session_id, []))
    new_seen = list(seen)
    candidates: List[Dict] = []
    bytes_used = 0
    local_ids = set()
    truncated = len(messages) >= max_messages
    from memomics.error_record import normalize_signature
    for message in messages:
        text = _message_text(message)
        bytes_used += len(text.encode("utf-8"))
        if bytes_used > max_bytes:
            truncated = True
            break
        if not any(p.search(text) for p in _ERROR_PATTERNS):
            continue
        # 每个错误相关行单独保留，避免把 npm/ssh 等无关问题合成一条规则。
        for line in text.splitlines():
            if not any(p.search(line) for p in _ERROR_PATTERNS):
                continue
            excerpt = redact(line)
            if not excerpt:
                continue
            signature = normalize_signature(excerpt)
            cid = _candidate_id(session_id, signature)
            if cid in seen or cid in local_ids:
                continue
            local_ids.add(cid)
            candidates.append({
                "id": cid, "session": session_id, "signature": signature,
                "excerpt": excerpt, "source": source,
                "verification": "candidate", "recurrence_delta": 1,
                "maintenance": {"claim": "unknown", "scope": "unknown",
                                "decay_type": "unknown", "review_rate": "unknown"},
            })
            if len(candidates) >= MAX_CANDIDATES:
                truncated = True
                break
        if len(candidates) >= MAX_CANDIDATES:
            break
    if candidates:
        from memomics.self_evolve import sediment
        for candidate in candidates:
            result = sediment(
                candidate["excerpt"], hint="issue", home=str(home),
                source=source, session=session_id,
                evidence=f"session_sweep:{candidate['id']}",
            )
            candidate["stored"] = bool(result.get("written"))
            candidate["path"] = result.get("path", "")
        new_seen.extend(c["id"] for c in candidates)
        ledger[session_id] = sorted(set(new_seen))[-500:]
        _write_ledger(home, ledger)
    return {"ok": True, "session": session_id, "messages_scanned": len(messages),
            "bytes_scanned": min(bytes_used, max_bytes), "candidates": candidates,
            "candidate_count": len(candidates), "truncated": truncated,
            "verified": 0, "note": "自动扫描仅生成候选；不增加重复扫描的复发计数"}
