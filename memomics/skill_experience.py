#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把技能自己的经验（skill.json 计数 + logs/error_log.md）提炼成可注入的侧车块。

为什么需要
----------
MemOmics 早就有沉淀机制：42 个技能目录里有 `logs/error_log.md`（日期/错误/类型/原因/修法
的表格），`skill.json` 里有 `success_count` / `error_count` / `proven_script` /
`proven_params`。但实测 `skill_view` **不返回这些**（内容里既没有 error_log 也没有
proven_script）——沉淀了，运行时看不见。

本模块把它们压成一个 ≤1200 字符的 `EVOLVED.md` 块（skill_view 会自动附加）：
  · error_log.md 的行按「归一化错误签名」去重计数（现成文件里有 *(recurrence)* 重复行）
  · skill.json 的计数与 proven 脚本/参数压成一两行

这样经验就跟着技能走，而不是躺在 logs/ 里没人读。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
SIDECAR = "EVOLVED.md"
BLOCK_BEGIN = "<!-- mm-evolved:begin skill_exp -->"
BLOCK_END = "<!-- mm-evolved:end skill_exp -->"

# error_log.md 的行：| 2026-07-12 21:23 | there is no package called 'MAST' | ... |
_ROW = re.compile(r"^\|\s*(\d{4}-\d{2}-\d{2})[^|]*\|(.+?)\|(.+?)\|(.+?)\|(.+?)\|(.*?)\|(.*?)\|(.*?)\|\s*$")


def _home(home: Optional[str] = None) -> Path:
    if home:
        return Path(home)
    env = os.environ.get("MEMOMICS_HOME")
    return Path(env) if env else REPO_ROOT / "memomics_home"


def _norm_error(text: str) -> str:
    """兼容旧调用：统一走 error_record 的签名规则。"""
    from memomics.error_record import normalize_signature
    return normalize_signature(text)


def _apply_review_states(skill_dir: Path, items: List[dict]) -> List[dict]:
    """附上最新评审状态。错误历史不变；是否注入由 build_block 决定。"""
    try:
        from memomics.evolution_review import latest_states
        states = latest_states(skill_dir)
    except Exception:
        states = {}
    for item in items:
        review = states.get(item.get("signature", ""), {})
        item["verification"] = review.get("verdict", "candidate")
        item["review_evidence"] = review.get("evidence", "")
        item["reviewed_at"] = review.get("ts", "")
        from memomics.evolution_maintenance import normalize_maintenance
        item["maintenance"] = normalize_maintenance(
            review.get("maintenance"), item.get("maintenance"))
        # 尚未 triage 的 claim 保持 unknown，不把原始报错当成可复用规则。
        item["claim_state"] = "unknown" if item["maintenance"].get("claim") == "unknown" else "scoped"
    return items


def parse_error_log(path: Path) -> List[dict]:
    """读一个技能的错误记录：errors.jsonl 优先，error_log.md 兜底（新旧表头都认）。

    返回按 signature 聚合的列表（count/first/last/代表条目），供经验块渲染。
    """
    from memomics.error_record import aggregate, read_jsonl, _parse_md_rows, normalize_signature

    skill_dir = Path(path).parent.parent if Path(path).name == "error_log.md" else Path(path)
    recs = read_jsonl(skill_dir)
    if recs:
        out = []
        for g in aggregate(recs):
            r = g["rep"]
            out.append({
                "signature": g["signature"], "error": r.get("error", ""),
                "type": r.get("type", ""), "cause": r.get("cause", ""),
                "fix": r.get("fix", ""), "first": g["first"], "last": g["last"],
                "count": g["count"],
                "species": [r["species"]] if r.get("species", "-") != "-" else [],
                "tissue": [r["tissue"]] if r.get("tissue", "-") != "-" else [],
                "lang": r.get("lang", "-"), "location": r.get("location", "-"),
                "env": r.get("env", "-"), "missing_pkg": r.get("missing_pkg", "-"),
                "resolution": r.get("resolution", "-"),
                "version_note": r.get("version_note", "-"),
                "maintenance": r.get("maintenance"),
            })
        return _apply_review_states(skill_dir, out)

    if not Path(path).is_file():
        return []
    rows = _parse_md_rows(Path(path).read_text(encoding="utf-8", errors="replace"))
    groups: Dict[str, dict] = {}
    for row in rows:
        rec = row["rec"]
        sig = rec.get("signature") or normalize_signature(rec.get("error", ""))
        g = groups.setdefault(sig, {
            "signature": sig, "error": rec.get("error", ""), "type": rec.get("type", ""),
            "cause": rec.get("cause", ""), "fix": rec.get("fix", ""),
            "first": row["first"], "last": row["last"], "count": 0,
            "species": [], "tissue": [],
            "lang": rec.get("lang", "-"), "location": rec.get("location", "-"),
            "env": rec.get("env", "-"), "missing_pkg": rec.get("missing_pkg", "-"),
            "resolution": rec.get("resolution", "-"),
            "version_note": rec.get("version_note", "-"),
            "maintenance": rec.get("maintenance"),
        })
        g["count"] += row["count"]
        if row["first"] and (not g["first"] or row["first"] < g["first"]):
            g["first"] = row["first"]
        if row["last"] and (not g["last"] or row["last"] > g["last"]):
            g["last"] = row["last"]
        if not (g["fix"] or "").strip("-") and (rec.get("fix") or "").strip("-"):
            g["fix"] = rec.get("fix", "")
    out = list(groups.values())
    out.sort(key=lambda x: -x["count"])
    return _apply_review_states(Path(path).parent.parent, out)


def _compact_params(params, limit: int = 3) -> List[str]:
    out = []
    for p in (params or [])[:limit]:
        if not isinstance(p, dict):
            continue
        bits = [str(p.get(k)) for k in ("species", "tissue", "direction") if p.get(k)]
        script = str(p.get("script") or "")
        # proven_params 里的 params 有时是 dict（结构化参数），统一压成单行文本
        _raw = p.get("params")
        if isinstance(_raw, dict):
            detail = json.dumps(_raw, ensure_ascii=False, separators=(",", ":"))
        else:
            detail = str(_raw or "").strip()
        head = " / ".join(bits) or "—"
        line = f"{head} → {script}" if script else head
        if detail:
            line += f"（{detail[:90]}）"
        out.append(line)
    return out


def build_block(skill_dir: Path, max_chars: int = 1200) -> str:
    """生成 skill_exp 块。

    优先级（决定预算不够时先丢谁）：
      1. 运行统计  2. 高频坑  3. 已验证脚本  4. 已验证参数
    —— 高频坑是「下次别再犯」的核心，绝不能先被参数细节挤掉。
    """
    sj = skill_dir / "skill.json"
    meta: dict = {}
    if sj.is_file():
        try:
            meta = json.loads(sj.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError:
            meta = {}
    all_errs = parse_error_log(skill_dir / "logs" / "error_log.md")
    # stale/rejected 只保留在日志与审计里，绝不进入技能提示词。
    errs = [e for e in all_errs if e.get("verification") not in ("stale", "rejected")]
    suppressed = len(all_errs) - len(errs)

    sections: List[List[str]] = []

    stats = []
    ok = int(meta.get("success_count") or 0)
    bad = int(meta.get("error_count") or 0)
    if ok or bad:
        stats.append(f"- 运行统计：成功 {ok} 次 / 报错 {bad} 次")
    if stats:
        sections.append(stats)

    # 环境维度摘要（用户 2026-11-22 要求：一眼看出集群/本地、语言、环境、处置）
    if errs:
        from collections import Counter as _C
        loc = _C(e.get("location", "-") for e in errs if e.get("location", "-") != "-")
        envs = _C(e.get("env", "-") for e in errs if e.get("env", "-") != "-")
        res = _C(e.get("resolution", "-") for e in errs if e.get("resolution", "-") != "-")
        vers = [(e.get("version_note", ""), e.get("count", 1)) for e in errs
                if e.get("version_note", "-") not in ("-", "")]
        env_line = []
        if loc:
            env_line.append(" / ".join(f"{k} {v}" for k, v in loc.most_common(3)))
        if envs:
            env_line.append("; ".join(f"{k}" for k, _ in envs.most_common(2)))
        if env_line:
            sections.append(["- 环境： " + "；".join(env_line)])
        if res:
            sections.append(["- 处置： " + " / ".join(f"{k} {v}" for k, v in res.most_common(4))])
        if vers:
            sections.append(["- 版本： " + "；".join(f"{v}×{c}" for v, c in vers[:2])])

    if suppressed:
        sections.append([f"- 已剔除 {suppressed} 条失效/驳回经验（仅保留在日志，不参与本次决策）"])

    if errs:
        sec = ["- 高频坑（按出现次数，完整见 logs/error_log.md）："]
        for e in errs[:5]:
            fix = (e["fix"] or e["cause"] or "").strip()
            span = e["first"] if e["first"] == e["last"] else f"{e['first']}~{e['last']}"
            tag = "/".join(x for x in (e.get("lang", ""), e.get("location", ""),
                                       e.get("env", "")) if x and x != "-")
            line = f"  - `{e['error'][:56]}` ×{e['count']}（{span}）"
            if tag:
                line += f" [{tag}]"
            if e.get("missing_pkg", "-") not in ("-", ""):
                line += f" 缺包:{e['missing_pkg']}"
            maint = e.get("maintenance") or {}
            if maint.get("decay_type", "unknown") != "unknown":
                line += f" [复验:{maint['decay_type']}/{maint.get('review_rate', 'unknown')}]"
            if fix:
                marker = "已验证" if e.get("verification") == "verified" else "候选修法"
                line += f" → [{marker}] {fix[:60]}"
            sec.append(line)
        sections.append(sec)

    ps = (meta.get("proven_script") or "").strip()
    if ps:
        sections.append([f"- 已验证脚本：`{ps}`（本技能 scripts/ 下可直接复用）"])

    params = _compact_params(meta.get("proven_params"), limit=3)
    if params:
        sections.append(["- 已验证参数：" + p for p in params])

    head = [BLOCK_BEGIN,
            f"## 经验摘要（skill.json + logs/error_log.md，{datetime.now():%Y-%m-%d} 生成）",
            ""]
    tail = [BLOCK_END]
    overhead = len("\n".join(head + tail)) + 2
    budget = max_chars - overhead

    kept: List[str] = []
    used = 0
    dropped = 0
    for sec in sections:
        for line in sec:
            n = len(line) + 1
            if used + n > budget:
                dropped += 1
                continue
            kept.append(line)
            used += n
    if not kept:
        return ""
    if dropped:
        kept.append(f"-（另有 {dropped} 行因长度预算未显示）")
    return "\n".join(head + kept + tail)


def sync_one_skill(skill_dir: Path, dry_run: bool = False) -> Dict:
    """只重生成一个技能的侧车，供 sediment/review 后立即生效。"""
    sdir = Path(skill_dir)
    block = build_block(sdir)
    if not block:
        return {"ok": True, "changed": False, "reason": "no experience"}
    p = sdir / SIDECAR
    old = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
    if BLOCK_BEGIN in old and BLOCK_END in old:
        head = old.split(BLOCK_BEGIN)[0]
        tail = old.split(BLOCK_END, 1)[1]
        new = head + block + tail
    else:
        header = "" if old.strip() else (
            "# EVOLVED.md — 机器维护的经验侧车\n\n"
            "> 由 MemOmics 提炼，随更新包不覆盖；教材仍以 `SKILL.md` 为准。\n"
            "> 人工改动会被下一次提炼覆盖，请改 `SKILL.md` 或 `logs/error_log.md`。\n")
        new = (old.rstrip() + ("\n\n" if old.strip() else "\n") + header
               + ("\n" if header else "") + block + "\n")
    changed = new != old
    if changed and not dry_run:
        p.write_text(new, encoding="utf-8")
    return {"ok": True, "changed": changed, "path": str(p)}


def sync_skill_experience(skills_root: Optional[str] = None,
                          dry_run: bool = False) -> Dict:
    """把所有技能的经验块写进各自的 EVOLVED.md（块级替换，幂等）。"""
    root = Path(skills_root) if skills_root else _home() / "skills"
    if not root.is_dir():
        return {"ok": False, "reason": "no skills dir", "written": 0}
    written, skipped, changed = [], [], []
    for skill_md in sorted(root.rglob("SKILL.md")):
        sdir = skill_md.parent
        result = sync_one_skill(sdir, dry_run=dry_run)
        if result.get("reason") == "no experience":
            skipped.append(sdir.name)
            continue
        if result.get("changed"):
            changed.append(sdir.name)
        written.append(sdir.name)
    return {"ok": True, "dry_run": dry_run, "written": len(written),
            "changed": len(changed), "skipped": len(skipped),
            "skills": sorted(set(written))}


def skill_experience_stats(skills_root: Optional[str] = None) -> Dict:
    root = Path(skills_root) if skills_root else _home() / "skills"
    if not root.is_dir():
        return {"count": 0, "with_logs": 0, "total_errors": 0}
    count = with_logs = total = 0
    for skill_md in root.rglob("SKILL.md"):
        sdir = skill_md.parent
        p = sdir / SIDECAR
        if p.is_file() and BLOCK_BEGIN in p.read_text(encoding="utf-8", errors="replace"):
            count += 1
        el = sdir / "logs" / "error_log.md"
        if el.is_file():
            with_logs += 1
            total += sum(e["count"] for e in parse_error_log(el))
    return {"count": count, "with_logs": with_logs, "total_errors": total}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="技能经验提炼")
    ap.add_argument("action", choices=["sync", "dry", "stats"], nargs="?", default="sync")
    a = ap.parse_args()
    if a.action == "stats":
        print(json.dumps(skill_experience_stats(), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(sync_skill_experience(dry_run=(a.action == "dry")),
                         ensure_ascii=False, indent=2))
