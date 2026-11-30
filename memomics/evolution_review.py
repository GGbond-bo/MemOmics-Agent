#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""经验评审与按原因复验：candidate → verified / stale / rejected。

原始观察与当前有效性分离，历史只追加。decay_type/review_rate 默认 unknown，
不从错误关键词、年龄或复发次数推断。verified 仍需四步闸门证据。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from memomics.error_record import normalize_signature
from memomics.evolution_maintenance import (
    apply_check, normalize_maintenance, promotion_candidate, review_method,
)

REVIEWS = "reviews.jsonl"
VERDICTS = ("candidate", "verified", "stale", "rejected")
GATE_KEYS = ("before", "negative", "fixed", "control")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def validate_gate(gate: Optional[Dict]) -> Dict:
    g = gate if isinstance(gate, dict) else {}
    errors: List[str] = []
    normalized = {k: str(g.get(k, "")).upper() for k in GATE_KEYS}
    expected = {"before": "FAIL", "negative": "FAIL", "fixed": "PASS", "control": "PASS"}
    for key, want in expected.items():
        if normalized[key] != want:
            errors.append(f"{key} 必须为 {want}，实际为 {normalized[key] or '（缺失）'}")
    fp = str(g.get("fingerprint", "")).strip()
    negative_fp = str(g.get("negative_fingerprint", "")).strip()
    if not fp:
        errors.append("缺少 before 的错误指纹 fingerprint")
    if not negative_fp:
        errors.append("缺少 negative_fingerprint")
    if fp and negative_fp and fp != negative_fp:
        errors.append("negative 与 before 的错误指纹不一致")
    normalized["fingerprint"] = fp
    normalized["negative_fingerprint"] = negative_fp
    return {"ok": not errors, "errors": errors, "normalized": normalized}


def _review_path(skill_dir: Path) -> Path:
    return Path(skill_dir) / "logs" / REVIEWS


def read_reviews(skill_dir: Path) -> List[dict]:
    p = _review_path(skill_dir)
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and item.get("signature") and item.get("verdict") in VERDICTS:
            out.append(item)
    return out


def latest_states(skill_dir: Path) -> Dict[str, dict]:
    states: Dict[str, dict] = {}
    for item in read_reviews(skill_dir):
        states[item["signature"]] = item
    return states


def _existing_maintenance(skill_dir: Path, signature: str) -> Dict:
    from memomics.error_record import read_jsonl
    for rec in reversed(read_jsonl(skill_dir)):
        if rec.get("signature") == signature:
            return normalize_maintenance(rec.get("maintenance"))
    return normalize_maintenance({})


def review(skill_dir: Path, signature_or_error: str, verdict: str,
           evidence: str = "", gate: Optional[Dict] = None,
           source: str = "agent", session: str = "",
           maintenance: Optional[Dict] = None,
           validation_result: str = "") -> Dict:
    """追加评审。

    validation_result=verified/unresolved/contradicted 描述本次复验，不直接替代
    verdict。verified 仍要求四步闸门；检查不可访问或冲突不会被误判为通过。
    """
    sig = normalize_signature(signature_or_error)
    if not sig:
        return {"ok": False, "error": "缺少可识别的错误签名"}
    verdict = str(verdict or "").strip().lower()
    if verdict not in VERDICTS:
        return {"ok": False, "error": f"verdict 必须是 {'/'.join(VERDICTS)}"}
    evidence = str(evidence or "").strip()
    gate_result = validate_gate(gate) if verdict == "verified" else None
    if verdict == "verified":
        if not evidence:
            return {"ok": False, "error": "verified 必须带 evidence（复现与验证记录位置/摘要）"}
        if not gate_result["ok"]:
            return {"ok": False, "error": "四步闸门未通过", "gate_errors": gate_result["errors"]}
        if validation_result and validation_result != "verified":
            return {"ok": False, "error": "复验结果不是 verified，不能升级为已验证"}
    elif verdict in ("stale", "rejected") and not evidence:
        return {"ok": False, "error": f"{verdict} 必须带 evidence，说明新观测或驳回理由"}

    maint = normalize_maintenance(maintenance, _existing_maintenance(skill_dir, sig))
    if validation_result:
        try:
            maint = apply_check(maint, result=validation_result, evidence=evidence,
                                source=source, checked_at=_now())
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
    if verdict == "verified":
        maint["validation"] = "verified"
        if maint["disposition"] in ("retain_provisional", "unknown"):
            maint["disposition"] = "retain"
    elif verdict in ("stale", "rejected"):
        maint["disposition"] = "retire"
    item = {
        "ts": _now(), "signature": sig, "verdict": verdict,
        "evidence": evidence[:1000], "source": source[:40] or "agent",
        "session": session[:60], "maintenance": maint,
        "review_method": review_method(maint["decay_type"]),
    }
    if gate_result:
        item["gate"] = gate_result["normalized"]
        item["gate_mode"] = "attested"
    p = _review_path(skill_dir)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    except OSError as exc:
        return {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}
    return {"ok": True, "signature": sig, "state": verdict, "review": item,
            "path": str(p)}


def queue(home: Path, limit: int = 30) -> Dict:
    from memomics.error_record import aggregate, read_jsonl

    root = Path(home) / "skills"
    candidates: List[dict] = []
    verified = stale = rejected = 0
    if not root.is_dir():
        return {"candidates": [], "verified": 0, "stale": 0, "rejected": 0,
                "candidate_total": 0}
    for log in root.rglob("logs/errors.jsonl"):
        skill_dir = log.parent.parent
        states = latest_states(skill_dir)
        for group in aggregate(read_jsonl(skill_dir)):
            sig = group["signature"]
            if sig == "(empty)":
                continue
            rep = group["rep"]
            state = states.get(sig, {}).get("verdict", "candidate")
            if state == "verified":
                verified += 1
                continue
            if state == "stale":
                stale += 1
                continue
            if state == "rejected":
                rejected += 1
                continue
            fix = str(rep.get("fix") or "").strip("-")
            if fix:
                maint = normalize_maintenance(
                    states.get(sig, {}).get("maintenance"), rep.get("maintenance"))
                candidates.append({
                    "skill": skill_dir.name, "signature": sig,
                    "error": rep.get("error", "")[:120], "count": group["count"],
                    "candidate_fix": fix[:160], "env": rep.get("env", "-"),
                    "location": rep.get("location", "-"),
                    "maintenance": maint,
                    "review_method": review_method(maint["decay_type"]),
                    "promotion": promotion_candidate(maint, group["count"], 1),
                    "needs": "明确 claim/scope/authority；按原因复验 + 四步闸门",
                })
    candidates.sort(key=lambda x: (-x["count"], x["skill"]))
    return {"candidates": candidates[:max(1, limit)],
            "candidate_total": len(candidates), "verified": verified,
            "stale": stale, "rejected": rejected}
