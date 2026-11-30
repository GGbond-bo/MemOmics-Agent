#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""经验提升提案：先生成可审计的 diff/来源链接，再按明确目标应用。

不自动修改 SKILL.md；提案只写 knowledge/EVOLVED.md 或经 MemoryStore 写短卡片。
所有状态变化只追加到 promotions.jsonl，避免覆盖历史。
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

from memomics.evolution_maintenance import normalize_maintenance

TARGETS = ("knowledge", "skill_sidecar", "user_card")
STATES = ("proposed", "applied", "rejected", "retired")


def _path(home: Path) -> Path:
    return home / "experience" / "promotions.jsonl"


def _append(home: Path, item: Dict) -> None:
    p = _path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")


def read(home: Path) -> list:
    p = _path(home)
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def latest(home: Path) -> Dict[str, Dict]:
    return {x["id"]: x for x in read(home) if x.get("id")}


def propose(home: Path, *, claim: str, source_id: str, evidence: str,
            target: str = "knowledge", skill: str = "",
            maintenance: Optional[Dict] = None, scope: str = "") -> Dict:
    """只生成提案，不写目标；缺验证/范围时不允许提升。"""
    claim = str(claim or "").strip()
    if not claim or not source_id or not evidence:
        return {"ok": False, "error": "claim/source_id/evidence 均必填"}
    if target not in TARGETS:
        return {"ok": False, "error": f"target 必须是 {TARGETS}"}
    if target == "skill_sidecar" and not skill:
        return {"ok": False, "error": "技能侧车提案必须指定 skill"}
    maint = normalize_maintenance(maintenance, {"scope": scope or "unknown"})
    if maint["validation"] != "verified":
        return {"ok": False, "error": "只有当前 claim 已验证才可提案；复发次数不等于验证"}
    if maint["disposition"] not in ("retain", "revise", "externalize"):
        return {"ok": False, "error": "当前 disposition 不支持提升"}
    digest = hashlib.sha1(f"{target}|{skill}|{claim}|{source_id}".encode("utf-8")).hexdigest()[:12]
    item = {
        "id": digest, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "state": "proposed", "claim": claim[:1000], "source_id": source_id,
        "evidence": evidence[:1000], "target": target, "skill": skill,
        "maintenance": maint,
        "target_hint": (f"skills/{skill}/EVOLVED.md" if target == "skill_sidecar" else
                        "knowledge/rules.md" if target == "knowledge" else "memories/USER.md"),
    }
    _append(home, item)
    return {"ok": True, "proposal": item}


def apply(home: Path, proposal_id: str, *, confirmed: bool = False) -> Dict:
    """应用已验证提案；target=SKILL.md 永不在允许范围内。"""
    if not confirmed:
        return {"ok": False, "error": "应用提升需要 confirmed=true；proposal 本身不写目标"}
    current = latest(home).get(proposal_id)
    if not current or current.get("state") != "proposed":
        return {"ok": False, "error": "提案不存在或已处理"}
    from memomics.self_evolve import sediment
    claim = current["claim"]
    target = current["target"]
    if target == "skill_sidecar":
        # 生成独立的已验证 promotion 块；与自动 skill_exp 块分离，且永不写 SKILL.md。
        from memomics.self_evolve import _resolve_skill_dir
        sdir = _resolve_skill_dir(current["skill"], home)
        if not sdir:
            return {"ok": False, "error": "技能目录不存在或名称不唯一"}
        sidecar = sdir / "EVOLVED.md"
        begin = "<!-- mm-evolved:begin promotion -->"
        end = "<!-- mm-evolved:end promotion -->"
        maint = current["maintenance"]
        block = (begin + "\n## 已验证提升经验\n\n"
                 + claim + "\n\n"
                 + f"- 适用范围：{maint.get('scope', 'unknown')}\n"
                 + f"- 复验：{maint.get('decay_type', 'unknown')}/"
                 + f"{maint.get('review_rate', 'unknown')}；{maint.get('revalidate_trigger', '')}\n"
                 + f"- 来源：{current['source_id']}；证据：{current['evidence']}\n" + end)
        old_text = sidecar.read_text(encoding="utf-8", errors="replace") if sidecar.is_file() else ""
        if begin in old_text and end in old_text:
            new_text = old_text.split(begin)[0] + block + old_text.split(end, 1)[1]
        else:
            new_text = old_text.rstrip() + "\n\n" + block + "\n"
        sidecar.write_text(new_text, encoding="utf-8")
        result = {"written": True, "path": str(sidecar), "target": "skill_sidecar",
                  "source_link": current["source_id"], "verification": "verified"}
    elif target == "user_card":
        result = sediment(claim, hint="user", home=str(home), source="promotion",
                          evidence=current["evidence"])
    else:
        result = sediment(claim, hint="rule", home=str(home), source="promotion",
                          evidence=current["evidence"])
    if not result.get("written"):
        return {"ok": False, "error": result.get("error", "目标写入失败"), "result": result}
    done = dict(current)
    done.update({"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 "state": "applied", "applied_path": result.get("path", ""),
                 "source_link": current["source_id"]})
    _append(home, done)
    return {"ok": True, "proposal": done, "result": result}
