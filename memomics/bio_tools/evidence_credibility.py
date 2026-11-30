"""轻量证据强度分与来源标记。

分数只描述证据的可核查性、直接性和可复现性，不是结论为真的概率。
L0–L3 沿用 kb-evidence-v3，不与生信计算数据混为一谈：数据证据按
manifest/日志/环境/复核信息评分；方法/参数知识继续 source_only。
"""
from __future__ import annotations

import re
from typing import Any


_LEVEL_LABEL = {"L0": "线索", "L1": "文献", "L2": "实验", "L3": "临床"}
_LEVEL_BASE = {"L0": 0, "L1": 50, "L2": 75, "L3": 90}


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _verification(item: dict, source: dict) -> str:
    raw = item.get("verification") or item.get("evidence_status") or ""
    value = _text(raw).lower()
    if value in {"verified", "unverified", "missing"}:
        return value
    if value in {"supported", "contradicted", "unsupported"}:
        return "verified"
    if value in {"no_source"}:
        return "missing"
    if item.get("legacy"):
        return "unverified" if _source_id(item, source) or source.get("doi") else "missing"
    verified = item.get("source_verified")
    if verified is True:
        return "verified"
    if isinstance(verified, dict):
        required = [verified.get("doi_resolved"), verified.get("quote_matched"), verified.get("locator_ok")]
        if all(required):
            return "verified"
        return "unverified"
    if verified is False:
        return "unverified" if _source_id(item, source) or source.get("doi") else "missing"
    validation = item.get("validation")
    method = validation.get("method") if isinstance(validation, dict) else validation
    has_anchor = bool(_text(source.get("quote_or_value") or source.get("quote")))
    has_locator = bool(_text(source.get("locator") or source.get("location")))
    if _source_id(item, source) and has_anchor and has_locator and _text(method):
        return "verified"
    # kb-evidence-v3's direct experiment evidence normally carries validation.
    if _source_id(item, source) and has_anchor and has_locator and item.get("evidence_level") in {"L2", "L3"}:
        return "verified"
    return "unverified" if _source_id(item, source) else "missing"


def _source_only(item: dict) -> bool:
    if item.get("source_only") is True:
        return True
    kind = _text(item.get("kind") or item.get("category")).lower()
    return kind in {"method", "methods", "parameter", "parameters", "qc", "source_only"}


def _source_type(item: dict, source: dict) -> str:
    value = _text(source.get("type") or item.get("source_type")).lower()
    if value:
        return value
    sid = _text(_source_id(item, source)).lower()
    if "pmid" in sid or "doi" in sid or sid.startswith("10."):
        return "paper"
    if any(x in sid for x in ("数据", "data", "dataset", "result", "run", "file", ".csv", ".h5ad", ".rds", ".json")):
        return "data"
    if "推理" in sid or "reasoning" in sid:
        return "reasoning"
    if "kb" in sid or ".yaml" in sid or ".yml" in sid:
        return "kb"
    return "unknown"


def _source_id(item: dict, source: dict) -> str:
    return _text(source.get("id") or source.get("source_id") or source.get("doi") or item.get("source_id"))


def _source_label(item: dict, source: dict) -> str:
    sid = _source_id(item, source)
    locator = _text(source.get("locator") or source.get("location"))
    if sid and locator:
        return f"{sid} · {locator}"
    return sid or "无来源"


def score_evidence(item: dict, *, independent_sources: int = 1) -> dict:
    """Return an explainable evidence-strength badge for one evidence item."""
    item = item if isinstance(item, dict) else {}
    source = item.get("source") if isinstance(item.get("source"), dict) else {}
    stype = _source_type(item, source)
    sid = _source_id(item, source)
    verification = _verification(item, source)
    level = _text(item.get("evidence_level")).upper()
    if level not in _LEVEL_BASE:
        level = ""
    source_label = _source_label(item, source)
    status = item.get("evidence_status") or item.get("verification") or verification
    details = [f"来源：{source_label}"]
    if _source_only(item):
        details.append("方法/参数知识按 source_only 展示，不套用生物结论强度分")
        return {"score": None, "short_label": "来源", "kind": "来源",
                "source_label": source_label, "verification": verification,
                "explanation": "；".join(details)}

    if stype == "reasoning" or (not sid and stype != "data"):
        details.append("没有可核查来源，推理文本不能当作外部证据")
        return {"score": 0, "short_label": "非证据", "kind": "推理",
                "source_label": source_label, "verification": "missing",
                "explanation": "；".join(details)}

    if stype == "data":
        score = 35
        if _text(source.get("quote_or_value") or source.get("value")):
            score += 15
        if verification == "verified":
            score += 10
        elif verification == "missing":
            score = 0
        if item.get("analysis_manifest") or item.get("manifest") or item.get("provenance"):
            score += 15
        if item.get("reproducible") or item.get("logs") or item.get("script") or item.get("environment"):
            score += 10
        if item.get("reviewed") or item.get("review_passed"):
            score += 5
        score = min(90, max(0, score))
        if status == "unsupported":
            score = min(score, 35)
        details.append("数据分依据：数值锚点、manifest/溯源、日志/环境、复核状态")
        kind = "数据"
    else:
        if not level:
            level = "L0"
        score = _LEVEL_BASE[level]
        if verification == "missing":
            score = 0
        elif verification == "unverified":
            score = min(45, max(0, score - 25))
        else:
            score += 5
        if status == "unsupported":
            score = min(score, 35)
        # Secondary/preprint/database caps are orthogonal to claim-specific validation.
        source_class = _text(item.get("source_class") or item.get("publication_type") or item.get("evidence_type")).lower()
        if source_class in {"secondary", "review", "preprint", "meta_analysis", "meta-analysis", "综述", "二手"} or stype in {"secondary", "review", "preprint"}:
            score = min(score, 55)
        if source_class in {"database", "annotation", "数据库注释"} or stype == "database":
            score = min(score, 20)
        if independent_sources >= 2 and verification == "verified":
            score += 5
        score = max(0, min(95, score))
        kind = _LEVEL_LABEL[level]
        details.append(f"{level} {_LEVEL_LABEL[level]}证据；核实状态：{verification}")

    score = int(round(score))
    short = f"{kind}·{score}"
    details.append(f"{short}/100 是证据强度分，不是结论正确率")
    return {"score": score, "short_label": short, "kind": kind,
            "level": level or None, "source_label": source_label,
            "verification": verification, "independent_sources": int(independent_sources),
            "explanation": "；".join(details)}


def enrich_evidence_items(items: list[dict]) -> list[dict]:
    """Add credibility badges, including independent-source corroboration."""
    counts: dict[str, set] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        source = item.get("source") if isinstance(item.get("source"), dict) else {}
        if _verification(item, source) != "verified":
            continue
        sid = _source_id(item, source)
        claim_key = _text(item.get("claim") or item.get("text")).casefold()
        if sid and claim_key:
            counts.setdefault(claim_key, set()).add(sid.casefold())
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        new = dict(item)
        n = len(counts.get(_text(item.get("claim") or item.get("text")).casefold(), set()))
        new["credibility"] = score_evidence(item, independent_sources=max(1, n))
        out.append(new)
    return out
