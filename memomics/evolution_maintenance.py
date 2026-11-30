#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""经验的 Maintenance 元数据与按原因复验。

参考 pskoett/self-improving-agent 的 cause-aware maintenance 思想，但落在
MemOmics 的结构化记录/评审中：不复用其 Markdown 存储，也不自动改写技能教材。

核心区分：
  · Status/verdict：候选、已验证、失效、驳回。
  · Validation：本次复验是否有证据支持；检查失败/冲突是 unresolved/contradicted。
  · Disposition：保留候选、保留有效、修订、外置、退出。

decay_type 和 review_rate 默认 unknown，绝不从错误正则、年龄或复发次数推断。
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, Optional

DECAY_TYPES = ("reality", "decision", "dependency", "relevance", "unknown")
REVIEW_RATES = ("fast", "medium", "slow", "durable", "unknown")
VALIDATIONS = ("pending", "verified", "unresolved", "contradicted")
DISPOSITIONS = (
    "retain_provisional", "retain", "revise", "externalize", "retire", "unknown"
)


def default_maintenance(claim: str = "", scope: str = "", authority: str = "",
                        decay_type: str = "unknown", review_rate: str = "unknown",
                        revalidate_trigger: str = "", guidance: str = "") -> Dict:
    """创建保守的元数据；不知道就明确 unknown，不制造确定性。"""
    dt = decay_type if decay_type in DECAY_TYPES else "unknown"
    rate = review_rate if review_rate in REVIEW_RATES else "unknown"
    return {
        "claim": str(claim or "").strip()[:500] or "unknown",
        "scope": str(scope or "").strip()[:240] or "unknown",
        "authority": str(authority or "").strip()[:240] or "unknown",
        "decay_type": dt,
        "review_rate": rate,
        "revalidate_trigger": str(revalidate_trigger or "").strip()[:300]
                              or "在依赖该结论前明确其适用范围并选择复验方式",
        "validation": "pending",
        "disposition": "retain_provisional",
        "last_checked": "",
        "check_result": "not_run",
        "guidance": str(guidance or "").strip()[:240],
    }


def normalize_maintenance(value: Optional[Dict], fallback: Optional[Dict] = None) -> Dict:
    """合并显式元数据；只接受受控枚举，保留已有 check 结果。"""
    base = default_maintenance()
    if isinstance(fallback, dict):
        base.update({k: v for k, v in fallback.items() if k in base})
    if isinstance(value, dict):
        base.update({k: v for k, v in value.items() if k in base})
    if base.get("decay_type") not in DECAY_TYPES:
        base["decay_type"] = "unknown"
    if base.get("review_rate") not in REVIEW_RATES:
        base["review_rate"] = "unknown"
    if base.get("validation") not in VALIDATIONS:
        base["validation"] = "pending"
    if base.get("disposition") not in DISPOSITIONS:
        base["disposition"] = "retain_provisional"
    return base


def review_method(decay_type: str) -> Dict:
    """按失效原因给出复验方法；unknown 必须先 triage，不能套默认脚本。"""
    methods = {
        "reality": {
            "action": "read_current_authority",
            "instruction": "读取当前权威配置/环境，记录实际来源与值；不可访问或来源冲突时保持 unresolved。",
        },
        "decision": {
            "action": "check_applicable_supersession",
            "instruction": "只接受适用范围内、已生效的明确替代决策；无关项目或草案不能推翻原结论。",
        },
        "dependency": {
            "action": "representative_reproduction",
            "instruction": "固定版本/配置/环境重跑代表性复现；单路径 smoke 不足，结论只覆盖已测范围。",
        },
        "relevance": {
            "action": "assess_current_applicability",
            "instruction": "判断当前任务/项目的适用性；暂时未使用不等于历史结论为假。",
        },
        "unknown": {
            "action": "triage_first",
            "instruction": "先明确 claim/scope/authority，再选择原因与检查；不能从错误关键词或年龄推断。",
        },
    }
    return {"decay_type": decay_type if decay_type in methods else "unknown",
            **methods.get(decay_type, methods["unknown"])}


def apply_check(maintenance: Dict, *, result: str, evidence: str,
                source: str = "", checked_at: Optional[str] = None) -> Dict:
    """把实际复验结果写进元数据；尝试检查不等于验证成功。"""
    m = normalize_maintenance(maintenance)
    result = str(result or "").lower()
    if result not in ("verified", "unresolved", "contradicted"):
        raise ValueError("result 必须是 verified / unresolved / contradicted")
    m["validation"] = result
    m["last_checked"] = checked_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    m["check_result"] = evidence[:1000] or "（未提供结果说明）"
    if source:
        m["authority"] = source[:240]
    if result == "verified":
        if m["disposition"] in ("retain_provisional", "unknown"):
            m["disposition"] = "retain"
    elif result == "contradicted":
        # 只退出当前适用域，不抹掉历史观察；域本身由调用方明确更新。
        m["disposition"] = "retire"
    else:
        # 不可访问/来源冲突时不能借检查之名通过验证，也不删除仍然有效的保护规则。
        m["disposition"] = "retain_provisional"
    return m


def promotion_candidate(maintenance: Dict, recurrence_count: int = 0,
                        distinct_tasks: int = 0, within_days: Optional[int] = None) -> Dict:
    """复发只生成评审信号；真正的提升仍需 Validation/Disposition 支持。"""
    signal = recurrence_count >= 3 and distinct_tasks >= 2 and (
        within_days is None or within_days <= 30)
    m = normalize_maintenance(maintenance)
    supported = m["validation"] == "verified" and m["disposition"] in ("retain", "revise", "externalize")
    return {
        "recurrence_signal": signal,
        "supported": supported,
        "eligible_for_proposal": signal and supported,
        "reason": ("复发信号与验证均满足，可生成提案" if signal and supported else
                   "复发不是正确性证明；仍需适用的验证证据" if signal else
                   "未达到复发提示阈值；单次有效经验也可单独提案"),
    }
