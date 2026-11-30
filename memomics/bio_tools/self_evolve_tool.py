#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""self_evolve：沉淀、按原因复验、会话扫描、提升提案的统一入口。"""
from __future__ import annotations

import json
from typing import Optional

from memomics import self_evolve as _se


def self_evolve(action: str = "status", text: str = "", skill: str = "",
                has_fix: bool = False, script_path: str = "", hint: str = "",
                dry_run: bool = False, source: str = "agent", session: str = "",
                evidence: str = "", signature: str = "", verdict: str = "",
                gate: Optional[dict] = None, maintenance: Optional[dict] = None,
                validation_result: str = "", messages: Optional[list] = None,
                proposal_id: str = "", target: str = "knowledge",
                confirmed: bool = False) -> str:
    if action == "route":
        d = _se.classify(text, skill=skill, has_fix=has_fix,
                         script_path=script_path, hint=hint)
        return json.dumps({"decision": d, "next": _NEXT.get(d["kind"], "")},
                          ensure_ascii=False, indent=1)
    if action == "sediment":
        return json.dumps(_se.sediment(
            text, skill=skill, has_fix=has_fix, script_path=script_path,
            hint=hint, dry_run=dry_run, source=source, session=session,
            evidence=evidence, maintenance=maintenance), ensure_ascii=False, indent=1)
    if action == "review":
        return json.dumps(_se.review_experience(
            skill=skill, signature=signature or text, verdict=verdict,
            evidence=evidence, gate=gate, source=source, session=session,
            maintenance=maintenance, validation_result=validation_result),
            ensure_ascii=False, indent=1)
    if action == "sweep":
        return json.dumps(_se.sweep_session(messages or [], session=session,
                                            source=source), ensure_ascii=False, indent=1)
    if action == "propose":
        return json.dumps(_se.propose_promotion(
            text, source_id=signature or source, evidence=evidence,
            target=target, skill=skill, maintenance=maintenance),
            ensure_ascii=False, indent=1)
    if action == "apply_proposal":
        return json.dumps(_se.apply_promotion(proposal_id, confirmed=confirmed),
                          ensure_ascii=False, indent=1)
    if action == "sync":
        return json.dumps(_se.sync(), ensure_ascii=False, indent=1)
    if action == "distill":
        return json.dumps(_se.distill(), ensure_ascii=False, indent=1)
    if action == "run":
        return json.dumps(_se.run_all(), ensure_ascii=False, indent=1)
    return _se.render_report()


_NEXT = {
    "issue": "留证后修代码；不要把绕过方法当长期经验。",
    "preflight": "先记候选预检；明确 scope/authority 后按 dependency 复验。",
    "fix": "候选修法需四步闸门；复验结论只覆盖已测版本/配置。",
    "user": "全文外置，USER.md 只写短卡片；不因长期未用删除偏好。",
    "rule": "先明确 claim/scope/authority，再生成提升提案。",
    "fact": "易变事实优先外置为查询方法，不永久冻结具体值。",
    "script": "仅 proven_script 指向的版本标 verified=true。",
    "none": "会话上下文不沉淀，避免污染后续判断。",
}


def _register():
    try:
        from tools.registry import registry
    except Exception:
        return
    registry.register(
        name="self_evolve", toolset="memomics",
        schema={
            "name": "self_evolve",
            "description": (
                "MemOmics 自进化入口：沉淀、按原因复验、会话有界扫描和提升提案。\n"
                "route/sediment 管理候选；review 管理验证、失效和 Maintenance；"
                "sweep 只扫描当前会话生成候选；propose/apply_proposal 管理可审计提升；"
                "sync/distill/run 重生成派生产物。未知保持 unknown；复发不等于验证。"
            ),
            "parameters": {"type": "object", "properties": {
                "action": {"type": "string", "enum": [
                    "route", "sediment", "review", "sweep", "propose", "apply_proposal",
                    "status", "sync", "distill", "run"]},
                "text": {"type": "string", "description": "经验原文或提案 claim"},
                "skill": {"type": "string"}, "has_fix": {"type": "boolean"},
                "script_path": {"type": "string"},
                "hint": {"type": "string", "enum": ["", "issue", "preflight", "fix", "user",
                                                   "rule", "fact", "script", "none"]},
                "dry_run": {"type": "boolean"}, "source": {"type": "string"},
                "session": {"type": "string"}, "evidence": {"type": "string"},
                "signature": {"type": "string"},
                "verdict": {"type": "string", "enum": ["", "candidate", "verified", "stale", "rejected"]},
                "gate": {"type": "object", "properties": {
                    "before": {"type": "string"}, "negative": {"type": "string"},
                    "fixed": {"type": "string"}, "control": {"type": "string"},
                    "fingerprint": {"type": "string"}, "negative_fingerprint": {"type": "string"}}},
                "maintenance": {"type": "object", "description": (
                    "claim/scope/authority/decay_type/review_rate/revalidate_trigger/"
                    "validation/disposition；类型与节奏未知时保持 unknown")},
                "validation_result": {"type": "string", "enum": ["", "verified", "unresolved", "contradicted"]},
                "messages": {"type": "array", "description": "sweep 的当前会话消息；最多扫描 2000 条/8MiB"},
                "proposal_id": {"type": "string"},
                "target": {"type": "string", "enum": ["knowledge", "skill_sidecar", "user_card"]},
                "confirmed": {"type": "boolean", "description": "应用提案时显式确认"},
            }, "required": ["action"]},
        },
        handler=lambda args, **kw: self_evolve(
            action=args.get("action", "status"), text=args.get("text", ""),
            skill=args.get("skill", ""), has_fix=bool(args.get("has_fix", False)),
            script_path=args.get("script_path", ""), hint=args.get("hint", ""),
            dry_run=bool(args.get("dry_run", False)), source=args.get("source", "agent"),
            session=args.get("session", ""), evidence=args.get("evidence", ""),
            signature=args.get("signature", ""), verdict=args.get("verdict", ""),
            gate=args.get("gate"), maintenance=args.get("maintenance"),
            validation_result=args.get("validation_result", ""),
            messages=args.get("messages"), proposal_id=args.get("proposal_id", ""),
            target=args.get("target", "knowledge"), confirmed=bool(args.get("confirmed", False)),
        ), emoji="🧬", max_result_size_chars=30_000,
    )


_register()
