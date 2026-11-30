#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""skill.json 的「产品字段 vs 经验字段」划分，供更新器做字段级合并。

为什么需要（2026-11-22）
------------------------
更新包只覆盖**包里存在的文件**，所以不进包的用户文件（logs/、EVOLVED.md、
knowledge/）天然安全。但 `skill.json` 是产品内容——门禁要求它必须入 git，
更新包一定带着它。而它同时装着学到的经验：

    success_count / error_count / errors[] / proven_script / proven_params
    auto_score / approved ...

于是「更新一次 = 经验清零」。这是用户明确要求避免的：「更新之后不能覆盖之前的经验」。

解法不是保留旧文件（那样新版本新增的触发词、说明就进不来），而是**字段级合并**：
产品字段用包里的，经验字段用本机已有的。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Iterable, Tuple

# 这些字段是「本机学到的经验」，更新时必须保留本机值
EXPERIENCE_FIELDS = (
    "success_count",
    "error_count",
    "errors",
    "proven_script",
    "proven_params",
    "proven_scripts",
    "run_history",
    "last_run",
    "last_success",
    "last_error",
    "failure_count",
    "avg_score",
    "auto_score",
    "approved",
    "notes",
)

# 这些路径段下的内容一律不许被更新包覆盖（技能目录内部）
PROTECTED_DIR_SEGMENTS = ("logs",)
PROTECTED_NAMES = ("EVOLVED.md", "errors.jsonl", "error_log.md", "env_profile.md")


def is_protected_relpath(rel: str) -> bool:
    """技能目录里的用户经验文件：logs/ 下全部 + EVOLVED.md 等。"""
    p = rel.replace("\\", "/").lstrip("./")
    parts = [x for x in p.split("/") if x]
    if not parts:
        return False
    # 只在 skills 之下生效，避免误伤代码目录里同名的 logs
    if "skills" not in parts:
        return False
    if any(seg in PROTECTED_DIR_SEGMENTS for seg in parts):
        return True
    return parts[-1] in PROTECTED_NAMES


def _has_value(v) -> bool:
    """0 / 空容器 / None 都算「没有学到经验」，不要当成要保留的值。"""
    if isinstance(v, bool):
        return v
    return v not in (None, "", [], {}, 0, 0.0)


def merge_skill_json(pack: Dict, existing: Dict) -> Tuple[Dict, list]:
    """包里的产品字段 + 本机已有的经验字段。返回 (合并结果, 保留了哪些字段)。"""
    merged = dict(pack if isinstance(pack, dict) else {})
    kept = []
    if not isinstance(existing, dict):
        return merged, kept
    for field in EXPERIENCE_FIELDS:
        if field in existing and _has_value(existing[field]):
            merged[field] = existing[field]
            kept.append(field)
    return merged, kept


def merge_skill_json_file(pack_path: Path, existing_path: Path) -> Tuple[bool, list]:
    """就地合并 skill.json。返回 (是否写回, 保留字段)。解析失败则不动。"""
    try:
        pack = json.loads(Path(pack_path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return False, []
    if not Path(existing_path).is_file():
        return False, []
    try:
        existing = json.loads(Path(existing_path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return False, []
    merged, kept = merge_skill_json(pack, existing)
    if not kept:
        return False, []
    Path(existing_path).write_text(
        json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return True, kept


def summarize(experience: Iterable[str]) -> str:
    return ", ".join(experience) if experience else "（无）"
