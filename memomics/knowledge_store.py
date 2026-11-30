#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""长文本落盘：记忆闸门拒收超长条目时，把全文写进 knowledge/。

为什么要这一步
--------------
后台评审 fork 的工具白名单只有 memory + skills（`agent/background_review.py`），
它**没有文件写入工具**。如果闸门只回一句"请写到 knowledge/rules.md"，那个 fork
根本做不到 —— 经验要么丢，要么它反复重试空转（816 次空转的同类坑）。

所以拒收时由本模块**替它把全文落盘**，fork 只需再做它唯一能做的事：
在记忆里留一张 ≤300 字符的指路卡片。

写入格式与 `memory_triage` 一致（`### <id> · <date> · <n>字`），
`knowledge_search` 能直接检索到；按内容哈希去重，重复落盘不会产生副本。
"""
from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent

_KINDS = {
    "rules": ("rules.md", "约束与口径"),
    "facts": ("facts.md", "项目事实"),
    "playbooks": ("playbooks.md", "流程与做法"),
    "incidents": ("incidents.md", "事故与修复"),
}

# 判定优先级：先认"事故"，再认"规则"，再认"流程"，其余归事实
_PATTERNS = (
    ("incidents", re.compile(
        r"事故|根因|已修|修复|踩坑|坑：|教训|报错|失败|崩溃|traceback|error|exception|"
        r"fail|crash|regression|bug", re.I)),
    ("rules", re.compile(r"必须|禁止|不要|不得|一律|永远|铁律|口径|约定|硬约束|务必")),
    ("playbooks", re.compile(r"步骤|流程|做法|怎么|排查法|先.*再.*|用法|命令")),
)


def classify_kind(text: str) -> str:
    """内容 → knowledge 文件名（不含扩展名）。默认 facts。"""
    for kind, pat in _PATTERNS:
        if pat.search(text or ""):
            return kind
    return "facts"


def _home(home: Optional[str] = None) -> Path:
    if home:
        return Path(home)
    env = os.environ.get("MEMOMICS_HOME")
    return Path(env) if env else REPO_ROOT / "memomics_home"


def file_long_entry(content: str, kind: Optional[str] = None,
                    home: Optional[str] = None,
                    metadata: Optional[Dict] = None) -> Dict:
    """把长文本追加进 knowledge/<kind>.md。幂等（按内容哈希去重）。

    返回 {"ok", "kind", "file", "id", "created"}；失败时 ok=False 并带 error。
    """
    text = (content or "").strip()
    if not text:
        return {"ok": False, "error": "empty content"}
    k = kind if kind in _KINDS else classify_kind(text)
    fname, _label = _KINDS[k]
    eid = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]

    path = _home(home) / "knowledge" / fname
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        if f"### {eid} " in existing:
            return {"ok": True, "kind": k, "file": str(path), "id": eid, "created": False}

        header = "" if existing.strip() else (
            f"# {k} —— 由记忆闸门自动落盘的长文本\n\n"
            "> 来源：MEMORY.md/USER.md 的单条长度闸门（超过卡片上限的正文写到这里）。\n"
            "> 常驻区留一张 ≤300 字符的指路卡片；本文件用 knowledge_search 检索。\n\n")
        # 可选溯源信息独立成行，不改写正文；缺省调用保持旧格式。
        meta_lines = []
        if isinstance(metadata, dict):
            for key, label in (("source", "来源"), ("session", "会话"),
                               ("evidence", "证据"), ("verification", "验证")):
                value = str(metadata.get(key) or "").strip()
                if value:
                    meta_lines.append(f"> {label}：{value[:120]}")
        meta_text = ("\n".join(meta_lines) + "\n\n") if meta_lines else ""
        block = "### %s · %s · %d字 · auto\n\n%s%s\n" % (
            eid, datetime.now().strftime("%Y-%m-%d"), len(text), meta_text, text)
        path.write_text(existing.rstrip() + "\n\n" + header + block, encoding="utf-8")
        return {"ok": True, "kind": k, "file": str(path), "id": eid, "created": True}
    except Exception as e:  # 落盘失败不能影响闸门本身
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "kind": k, "id": eid}


def pointer_card(content: str, filed: Dict, limit: int = 300) -> str:
    """生成一张可以放进记忆的指路卡片（≤limit 字符）。"""
    _flat = " ".join((content or "").split())
    title = (_flat[:57] + "…") if len(_flat) > 58 else _flat
    kind = filed.get("kind", "facts")
    eid = filed.get("id", "")
    card = f"{title} → knowledge/{kind}.md#{eid}"
    return card[:max(0, limit)]
