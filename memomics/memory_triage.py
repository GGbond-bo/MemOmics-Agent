#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""记忆分流：把 MEMORY.md / USER.md 里堆积的混合内容拆成「常驻卡片 + 长期知识库」。

事实依据（2026-11-22 实测）：
  MEMORY.md 58,273 / 60,000 字符（97.1%），日志里 61 次 "would exceed the limit" 写记忆被拒；
  USER.md   28,836 / 60,000 字符（48.1%）。
  也就是说：新经验写不进去，不是因为没提炼，而是因为记忆满了。

分流原则（见 docs/self-evolution.md）：
  · 变更记录（某次提交/新增）→ 属于 git log，不是记忆 → 归档，不进常驻
  · 已删功能（DCS 面板等）→ 归档，留着会误导
  · 长条目 → 全文进 knowledge/，常驻区只留一行指针
  · 常驻区只保留「短 + 高频 + 有约束力」的卡片，目标 ≤ 20,000 字符（≈33%）
  · 内容一字不删：搬走 + 归档，全程整档备份

用法：
  python -m memomics.memory_triage dry     # 只算不改
  python -m memomics.memory_triage apply   # 落盘（先自动备份）
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SEP = "\n§\n"
CARD_MAX = 300          # 常驻卡片单条上限（字符）
# 目标必须 ≤ memory_tool._CURATE_CAP（memory 6000 / user 4000）：
# 那才是进 system prompt 的硬上限，超过就只取前 N 条 —— 文件明明写了、模型却看不到。
MEMORY_TARGET = 5800    # 留 200 字符余量，保证「文件即快照」
USER_TARGET = 3800

# 已删功能（2026-11-22 本次会话移除的 DCS 云面板相关内容）
_STALE = re.compile(
    r"DCS 云面板|DCS 云」|dcs 云|DCS 面板|dcsSetView|DCS 投递|投递视图|"
    r"DCS 下载队列|dcsMarkTabs|cc-box|徽章口径|默认视图（用户 2026-10-07 定）", re.I)
# 变更记录：一次性的提交/新增记录，属于 git log
_CHANGELOG = re.compile(
    r"新增|提交|commit|已改|已加|同步|发布|重建|cfc3573c|eece2bab|6082b9e9|"
    r"eb757c5|5a7c7e92|d0050983|361e9dfa|088c20a3|155a4b70", re.I)
_RULE = re.compile(r"必须|禁止|不要|不得|口径|约定|硬约束|一律|永远|铁律|务必")
_HOW = re.compile(r"技巧|方法|用法|排查法|流程|步骤|怎么做|做法|命令")
_INCIDENT = re.compile(r"事故|根因|已修|修复|踩坑|坑：|教训|曾经|原因")
_FACT = re.compile(r"路径|目录|版本|端口|安装|位于|文件|库|config|yaml|\.py|\.db|\.json")
_IMP = re.compile(r"\[imp:\s*([0-9.]+)\]", re.I)


def _parse(text: str) -> List[str]:
    parts = [p.strip() for p in (text or "").split(SEP)]
    return [p for p in parts if p and not p.lstrip().startswith("# ")]


def _imp(entry: str) -> float:
    m = _IMP.search(entry)
    try:
        return float(m.group(1))
    except Exception:
        return 0.0


def _title(entry: str, n: int = 46) -> str:
    first = " ".join(entry.split())
    first = _IMP.sub("", first).strip()
    return first[:n]


def classify(entry: str) -> str:
    """返回 pointer / changelog / stale / rule / playbook / incident / fact。

    pointer：[L2→外置]/[L3→外置] 占位符。memory_score.parse_entries 会跳过它们
    （所以 agent 与面板都看不见），可它们仍然占用字符预算 —— 实测原始 290 段里
    有 143 段（49%）是这种占位符。内容早已在 memories/archive/ 里，只需保留一份指针。
    """
    head = entry.lstrip()
    if head.startswith("[L2→外置]") or head.startswith("[L3→外置]"):
        return "pointer"
    if _STALE.search(entry):
        return "stale"
    if _IMP.search(entry) and _CHANGELOG.search(entry) and not _RULE.search(entry):
        return "changelog"
    if _CHANGELOG.search(entry) and not _RULE.search(entry) and not _INCIDENT.search(entry):
        return "changelog"
    if _RULE.search(entry):
        return "rule"
    if _INCIDENT.search(entry):
        return "incident"
    if _HOW.search(entry):
        return "playbook"
    return "fact"


# 与 memory_tool.MemoryStore._CURATE_SPECIAL 保持一致：这些词条在快照里优先保留。
# 分流时先按它排序，才能保证「文件里留下的」== 「system prompt 里出现的」。
_CURATE_SPECIAL = ("特别", "重要", "务必", "一定", "千万", "重中之重",
                   "必须记住", "很重要", "用户要求", "用户指定", "用户偏好",
                   "用户纠正", "纠正过", "用户强调", "偏好")


def _score(entry: str, kind: str) -> float:
    """常驻优先级：与快照精选一致（special 词优先）+ 有 imp + 是规则 + 短。"""
    s = _imp(entry) * 10
    if any(w in entry for w in _CURATE_SPECIAL):
        s += 25   # 快照必然优先保留，分流不优先就会「留了但进不去」
    if kind == "rule":
        s += 6
    elif kind == "fact":
        s += 3
    elif kind == "playbook":
        s += 2
    elif kind == "incident":
        s += 1
    if len(entry) <= 200:
        s += 3
    elif len(entry) <= CARD_MAX:
        s += 1
    else:
        s -= 3
    return s


def _eid(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def plan(mem_dir: Path) -> Dict:
    """只读规划：返回每个文件的分流计划（不写任何东西）。"""
    out: Dict[str, dict] = {}
    for name, target in (("MEMORY.md", MEMORY_TARGET), ("USER.md", USER_TARGET)):
        p = mem_dir / name
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        entries = _parse(text)
        buckets: Dict[str, List[dict]] = {}
        for e in entries:
            k = classify(e)
            buckets.setdefault(k, []).append(
                {"id": _eid(k + e[:80]), "kind": k, "chars": len(e),
                 "imp": _imp(e), "title": _title(e), "text": e,
                 "score": _score(e, k)})
        # 常驻：按分数排，短卡片优先。
        # 预算必须含每条的 § 分隔符（3 字符）与头卡片的预留，
        # 否则「keep_chars=3983」落盘后是 4007，仍会顶破 _CURATE_CAP。
        HEAD_RESERVE = 300
        keep: List[dict] = []
        used = HEAD_RESERVE
        cand = sorted(
            [x for k in buckets for x in buckets[k]
             if k not in ("changelog", "stale", "pointer")],
            key=lambda x: -x["score"])
        for x in cand:
            if x["chars"] > CARD_MAX:
                continue
            if used + x["chars"] + len(SEP) > target:
                continue
            keep.append(x)
            used += x["chars"] + len(SEP)
        keep_ids = {x["id"] for x in keep}
        moved = {k: [x for x in v if x["id"] not in keep_ids] for k, v in buckets.items()}
        out[name] = {
            "orig_chars": len(text), "orig_entries": len(entries),
            "keep": keep, "keep_chars": used, "keep_count": len(keep),
            "moved": moved,
            "moved_count": {k: len(v) for k, v in moved.items()},
            "moved_chars": {k: sum(x["chars"] for x in v) for k, v in moved.items()},
            "target": target,
        }
    return out


def _write_knowledge(kdir: Path, moved: Dict[str, List[dict]]) -> Dict[str, int]:
    """把搬走的条目写进 knowledge/*.md（追加，带 id 头）。"""
    mapping = {"pointer": "archive/pointers.md",
               "rule": "rules.md", "fact": "facts.md",
               "playbook": "playbooks.md", "incident": "incidents.md",
               "changelog": "archive/changelog.md", "stale": "archive/stale-features.md"}
    counts: Dict[str, int] = {}
    for kind, items in moved.items():
        if not items:
            continue
        fn = mapping.get(kind, "archive/other.md")
        path = kdir / fn
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        # 已存在的 id 不重复追加（幂等）
        add = [x for x in items if f"### {x['id']} " not in existing]
        if not add:
            counts[fn] = 0
            continue
        # 占位符也逐条留原文：它们只是从「占用记忆预算」搬到「知识库」，
        # 一字不删（实证：压缩成汇总会丢掉 149 段的正文，不可接受）。
        blocks = []
        for x in add:
            blocks.append("### %s · %s · %d字%s\n\n%s\n" % (
                x["id"], datetime.now().strftime("%Y-%m-%d"), x["chars"],
                f" · imp={x['imp']}" if x["imp"] else "", x["text"]))
        header = "" if existing.strip() else (
            f"# {path.stem} —— 从记忆分流出来的长期知识\n\n"
            "> 由 `memomics/memory_triage.py` 自动分流，内容与原文一致。\n"
            "> 常驻提示在 `memories/MEMORY.md`；本文件按需读取（grep / read_file）。\n\n")
        path.write_text(existing.rstrip() + "\n\n" + header + "\n".join(blocks), encoding="utf-8")
        counts[fn] = len(add)
    return counts


def _rebuild_memory(p: Path, plan_one: dict, kdir: Path) -> str:
    """重写 MEMORY.md：常驻卡片 + 一行知识库指针。保持 § 分隔与 [imp:x] 前缀。"""
    counts = plan_one["moved_count"]
    head = ("[常驻] 长期知识已分流到 memomics_home/knowledge/ —— "
            f"rules {counts.get('rule', 0)} 条 / facts {counts.get('fact', 0)} 条 / "
            f"playbooks {counts.get('playbook', 0)} 条 / incidents {counts.get('incident', 0)} 条。"
            "需要细节时按需 read_file，本文件只留高频短条目。")
    cards = [head] + [x["text"] for x in plan_one["keep"]]
    return SEP.join(cards) + "\n"


def apply(mem_dir: Optional[str] = None, kdir: Optional[str] = None,
          dry_run: bool = True) -> Dict:
    home = Path(mem_dir) if mem_dir else Path(__file__).resolve().parent.parent / "memomics_home" / "memories"
    knowledge = Path(kdir) if kdir else home.parent / "knowledge"
    p = plan(home)
    if not p:
        return {"ok": False, "reason": "no memory files"}

    rep = {"ok": True, "dry_run": dry_run, "files": {}}
    for name, one in p.items():
        rep["files"][name] = {
            "orig_chars": one["orig_chars"], "orig_entries": one["orig_entries"],
            "keep_count": one["keep_count"], "keep_chars": one["keep_chars"],
            "target": one["target"],
            "moved_count": one["moved_count"], "moved_chars": one["moved_chars"],
        }
    rep["knowledge_dir"] = str(knowledge)

    if dry_run:
        return rep

    # 整档备份
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = home / ".backup" / ts
    bak.mkdir(parents=True, exist_ok=True)
    for f in home.glob("*.md"):
        shutil.copy2(f, bak / f.name)
    rep["backup"] = str(bak)

    written = {}
    for name, one in p.items():
        written.update(_write_knowledge(knowledge, one["moved"]))
        new_text = _rebuild_memory(home / name, one, knowledge)
        (home / name).write_text(new_text, encoding="utf-8")
        rep["files"][name]["new_chars"] = len(new_text)
        rep["files"][name]["new_entries"] = len(_parse(new_text))
    rep["knowledge_written"] = written

    # 索引：给人/AI 一张地图
    idx_lines = ["# knowledge 索引（自动生成）", "",
                 "从 `memories/MEMORY.md` / `USER.md` 分流出来的长期知识。按需 read_file。", ""]
    for fn in ("rules.md", "facts.md", "playbooks.md", "incidents.md",
               "archive/changelog.md", "archive/stale-features.md",
               "archive/pointers.md"):
        fp = knowledge / fn
        if fp.is_file():
            n = len(re.findall(r"^### ", fp.read_text(encoding="utf-8", errors="replace"), re.M))
            idx_lines.append(f"- `{fn}` — {n} 条")
    (knowledge / "index.md").write_text("\n".join(idx_lines) + "\n", encoding="utf-8")
    return rep


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="记忆分流")
    ap.add_argument("action", choices=["dry", "apply"], nargs="?", default="dry")
    a = ap.parse_args()
    print(json.dumps(apply(dry_run=(a.action == "dry")), ensure_ascii=False, indent=2))
