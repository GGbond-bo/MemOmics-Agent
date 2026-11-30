#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""技能错误记录的结构化层（2026-11-22 第二版：补齐环境维度）。

用户要求：错误日志要一眼看出
  · 集群还是本地   · R / Python / 其他   · 来自哪个环境
  · 缺哪个包       · 上次怎么处置（放弃 / 在某环境重装）  · 版本差异单独收纳

落三个地方：
  1. `logs/errors.jsonl` —— 唯一真相源，append-only，一行一条 JSON
  2. `logs/error_log.md`  —— 人读表：**一个签名一行**，含 Lang/Location/Env/Missing/Resolution，
                             下方另有一张「版本相关」小表
  3. `logs/env_profile.md` —— 首次记录时创建的环境档案模板（**不自动覆盖**，供人补全）
  4. `skill.json.errors`  —— 兼容字段，带 signature + count

复发不新增行，只把既有行 Count +1、Last 前移。
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from memomics import env_context as _ec

JSONL = "errors.jsonl"
MD = "error_log.md"
ENV_PROFILE = "env_profile.md"

HEADER_NEW = ("| First | Last | Count | Error | Type | Lang | Location | Env | "
              "Missing | Resolution | Version | Context | Severity |")
SEP_NEW = ("|-------|------|-------|-------|------|------|----------|-----|"
           "---------|------------|---------|---------|----------|")
HEADER_OLD = "| Date | Error | Type | Cause | Fix | Species | Tissue | Severity |"

RESOLUTIONS = _ec.RESOLUTIONS

_PIPE = re.compile(r"\|")
_WS = re.compile(r"\s+")


def _clean(value: str, limit: int = 300) -> str:
    """表格安全：去换行、转义竖线、按词边界截断。"""
    s = str(value or "").replace("\r", " ").replace("\n", " ")
    s = _WS.sub(" ", s).strip()
    s = _PIPE.sub("/", s)
    if len(s) > limit:
        cut = s[:limit]
        m = max(cut.rfind(" "), cut.rfind("("), cut.rfind("，"), cut.rfind(", "))
        if m > limit * 0.6:
            cut = cut[:m]
        s = cut.rstrip() + "…"
    return s


_IDENT = re.compile(r"^[A-Za-z0-9_.\-/]{1,40}$")


def normalize_signature(message: str) -> str:
    """错误签名：去重与复发计数的依据。

      · **标识符型引号内容要保留**（否则 MAST 与 pheatmap 会并成一条）
      · 长文本/含空格的引号内容 → ''；绝对路径 → <path>；独立数字 → N
    """
    s = str(message or "").strip().rstrip(".。…")

    def _quote(m: "re.Match") -> str:
        inner = m.group(1)
        return f"'{inner}'" if _IDENT.match(inner or "") else "''"

    s = re.sub(r"['\"]([^'\"]{0,80})['\"]", _quote, s)
    s = re.sub(r"[A-Za-z]:[\\/]\S+", "<path>", s)
    s = re.sub(r"(?<![\w.])[0-9]{2,}(?![\w.])", "N", s)
    s = _WS.sub(" ", s)
    return s[:120]


def make_record(skill: str, message: str, error_type: str = "",
                root_cause: str = "", fix_applied: str = "",
                species: str = "", tissue: str = "", direction: str = "",
                script_name: str = "", severity: str = "medium",
                session: str = "", lang: str = "", location: str = "",
                env: str = "", missing_pkg: str = "", resolution: str = "",
                version_note: str = "", params_used: str = "",
                source: str = "", evidence: str = "",
                verification: str = "candidate",
                maintenance: Optional[Dict] = None) -> Dict:
    """构造一条规范记录；环境维度缺省时由 env_context 推断（显式优先）。"""
    det = _ec.detect(error_text=message, script_path=script_name,
                     params_used=params_used, lang=lang, location=location,
                     env=env, missing_pkg=missing_pkg, version_note=version_note)
    res = (resolution or "").strip().lower()
    if res not in RESOLUTIONS:
        # 从处置文本猜一个（"装了 / 换环境 / 绕过 / 放弃"）
        blob = f"{fix_applied} {root_cause}"
        if re.search(r"放弃|不再尝试|gave up|abandon", blob, re.I):
            res = "gave_up"
        elif re.search(r"换(到|用).*环境|另一个环境|switch.*env", blob, re.I):
            res = "switched_env"
        elif re.search(r"install|装上|安装|BiocManager|pip install", blob, re.I):
            res = "installed"
        elif re.search(r"绕|改写法|换(包|方法)|workaround|替(换|代)", blob, re.I):
            res = "workaround"
        else:
            res = "unfixed"
    ctx = "/".join(x for x in (_clean(species, 20), _clean(tissue, 20)) if x and x != "-")
    from memomics.evolution_maintenance import normalize_maintenance
    maint = normalize_maintenance(maintenance, {
        "scope": "/".join(x for x in (det["location"], det["env"]) if x and x != "-") or "unknown",
        "claim": "unknown",
    })
    return {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "skill": skill,
        "signature": normalize_signature(message),
        "error": _clean(message, 240),
        "type": _clean(error_type, 60),
        "cause": _clean(root_cause, 160) or "-",
        "fix": _clean(fix_applied, 200) or "-",
        "species": _clean(species, 40) or "-",
        "tissue": _clean(tissue, 40) or "-",
        "direction": _clean(direction, 40) or "-",
        "script": _clean(script_name, 80) or "-",
        "severity": _clean(severity, 20) or "medium",
        "session": _clean(session, 60) or "-",
        # 来源与验证状态：发生过 ≠ 已验证；后者由 logs/reviews.jsonl 单独管理。
        "source": _clean(source, 80) or "unspecified",
        "evidence": _clean(evidence, 300) or "-",
        "verification": _clean(verification, 20) or "candidate",
        "maintenance": maint,
        # ── 环境维度（用户要求的重点）──
        "lang": _clean(det["lang"], 12),
        "location": _clean(det["location"], 40),
        "env": _clean(det["env"], 40),
        "missing_pkg": _clean(det["missing_pkg"], 40),
        "resolution": res,
        "version_note": _clean(det["version_note"], 80),
        "context": _clean(ctx, 45) or "-",
    }


# ── JSONL 真相源 ────────────────────────────────────────
def read_jsonl(skill_dir: Path) -> List[dict]:
    p = Path(skill_dir) / "logs" / JSONL
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        # 旧版 _record_error 会把空错误写成 "..."（error_message[:60] 的产物），
        # 这类记录签名是空的。**不能静默丢弃** —— 丢了以后「表里有 2 行、库里有 0 条」，
        # 复核时永远对不上账。统一标成 (empty) 显式暴露。
        if not rec.get("signature"):
            rec["signature"] = normalize_signature(rec.get("error", "")) or "(empty)"
        out.append(rec)
    return out


def append_jsonl(skill_dir: Path, rec: dict) -> None:
    p = Path(skill_dir) / "logs" / JSONL
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _env_score(rec: dict) -> int:
    """越"信息全"的记录越适合作代表（有 fix、有 env、有版本线索）。"""
    s = 0
    if (rec.get("fix") or "").strip("-"):
        s += 3
    for k in ("env", "missing_pkg", "version_note", "location"):
        if (rec.get(k) or "").strip("-"):
            s += 1
    if rec.get("resolution") in ("installed", "switched_env", "workaround"):
        s += 2
    return s


def aggregate(records: List[dict]) -> List[dict]:
    """按 signature 聚合：count、first、last，代表条目取信息最全的一条。"""
    groups: Dict[str, dict] = {}
    for r in records:
        sig = r.get("signature") or normalize_signature(r.get("error", ""))
        g = groups.setdefault(sig, {"signature": sig, "count": 0,
                                    "first": r.get("ts", ""), "last": r.get("ts", ""),
                                    "rep": r, "_score": _env_score(r)})
        g["count"] += 1
        ts = r.get("ts", "")
        if ts and (not g["first"] or ts < g["first"]):
            g["first"] = ts
        if ts and (not g["last"] or ts > g["last"]):
            g["last"] = ts
        sc = _env_score(r)
        if sc > g["_score"]:
            g["rep"], g["_score"] = r, sc
    out = list(groups.values())
    out.sort(key=lambda x: (x["signature"] == "(empty)", -x["count"]))
    return out


# ── Markdown（人读）────────────────────────────────────
def render_md(aggregated: List[dict]) -> str:
    lines = ["# Error Log", "",
             "> 结构化真相源是同目录的 `errors.jsonl`（本表由它渲染：一行一个签名，复发只加 Count）。",
             "> 环境档案见 `logs/env_profile.md`（首次记录时创建，人工补全）。",
             "", HEADER_NEW, SEP_NEW]
    versions = []
    for g in aggregated:
        r = g["rep"]
        res = r.get("resolution") or "unfixed"
        res_txt = f"{res}" if res not in RESOLUTIONS else f"{res}"
        lines.append("| %s | %s | %d | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            g["first"], g["last"], g["count"],
            _clean(r.get("error", ""), 120), _clean(r.get("type", ""), 30),
            _clean(r.get("lang", ""), 8), _clean(r.get("location", ""), 24),
            _clean(r.get("env", ""), 24), _clean(r.get("missing_pkg", ""), 24),
            _clean(res_txt, 14), _clean(r.get("version_note", ""), 40),
            _clean(r.get("context", ""), 24), _clean(r.get("severity", ""), 10),
        ))
        if (r.get("version_note") or "").strip("-"):
            versions.append((g["count"], r.get("version_note", ""),
                             _clean(r.get("error", ""), 80),
                             _clean(r.get("fix", ""), 80), res_txt))
    if versions:
        lines += ["", "## 版本相关（自动收纳）", "",
                  "| 计数 | 版本线索 | 症状 | 处置 |", "|-----|---------|------|------|"]
        for cnt, ver, sym, fix, res in versions:
            lines.append(f"| {cnt} | {ver} | {sym} | {res}：{fix} |")
    return "\n".join(lines) + "\n"


def sync_markdown(skill_dir: Path) -> int:
    recs = read_jsonl(skill_dir)
    if not recs:
        return 0
    agg = aggregate(recs)
    p = Path(skill_dir) / "logs" / MD
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(render_md(agg), encoding="utf-8")
    return len(agg)


# ── 写入入口 ────────────────────────────────────────────
def record(skill_dir: Path, rec: dict) -> Dict:
    """写入一条错误：jsonl 追加 + md 重渲染 + 首次记录时建环境档案模板。"""
    skill_dir = Path(skill_dir)
    before = read_jsonl(skill_dir)
    is_recurrence = any(r.get("signature") == rec.get("signature") for r in before)
    append_jsonl(skill_dir, rec)
    signatures = sync_markdown(skill_dir)
    created_profile = _ec.ensure_env_profile(skill_dir, rec.get("skill", ""))
    return {"is_recurrence": is_recurrence, "signatures": signatures,
            "total": len(before) + 1,
            "env_profile_created": bool(created_profile)}


# ── 迁移旧文件 ──────────────────────────────────────────
def _parse_md_rows(text: str) -> List[dict]:
    """兼容 8 列（旧）/ 13 列（新）/ 10 列（中间版本）。"""
    rows: List[dict] = []
    new_mode = "| First | Last | Count | Error | Type | Lang |" in text
    mid_mode = "| First | Last | Count | Error | Type | Cause |" in text
    old_mode = HEADER_OLD in text
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not cells or cells[0] in ("First", "Date"):
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        if new_mode and len(cells) >= 13:
            (first, last, cnt, err, etype, lang, loc, env, miss,
             res, ver, ctx, sev) = cells[:13]
            rec = make_record("", err, etype, "", "", "", "", "", "", sev,
                              lang=lang, location=loc, env=env, missing_pkg=miss,
                              resolution=res, version_note=ver)
        elif mid_mode and len(cells) >= 10:
            first, last, cnt, err, etype, cause, fix, sp, ti, sev = cells[:10]
            rec = make_record("", err, etype, cause, fix, sp, ti, "", "", sev)
        elif old_mode and len(cells) >= 8:
            first, last, cnt, err, etype, sev = cells[0], cells[0], "1", cells[1], cells[2], cells[7]
            cause, fix, sp, ti = cells[3], cells[4], cells[5], cells[6]
            if cause.strip() == "*(recurrence)*":
                cause = ""
            rec = make_record("", err.rstrip(".").rstrip("…"), etype, cause, fix, sp, ti, "", "", sev)
        else:
            continue
        try:
            count = int(re.sub(r"\D", "", cnt) or 1)
        except ValueError:
            count = 1
        rec["ts"] = last or first
        rec["signature"] = normalize_signature(rec["error"] or err)
        rows.append({"rec": rec, "count": count, "first": first, "last": last or first})
    return rows


def _skill_label(skill_dir: Path) -> str:
    """优先 skill.json 的 name，其次目录名。"""
    sj = Path(skill_dir) / "skill.json"
    if sj.is_file():
        try:
            d = json.loads(sj.read_text(encoding="utf-8", errors="replace"))
            if isinstance(d, dict) and d.get("name"):
                return str(d["name"])[:60]
        except json.JSONDecodeError:
            pass
    return Path(skill_dir).name


def migrate_skill_dir(skill_dir: Path, dry_run: bool = False) -> Dict:
    """旧表 → jsonl + 新表；已有 jsonl 则只补环境字段并重渲染（幂等）。"""
    skill_dir = Path(skill_dir)
    logs = skill_dir / "logs"
    md = logs / MD
    existing = read_jsonl(skill_dir)

    if existing:
        # 补齐环境维度（老记录没有这些键）：只推断，不覆盖已有非空值
        changed = 0
        enriched = []
        for r in existing:
            new = make_record(
                (r.get("skill") or skill_dir.name), r.get("error", ""),
                r.get("type", ""), r.get("cause", ""), r.get("fix", ""),
                r.get("species", ""), r.get("tissue", ""), r.get("direction", ""),
                r.get("script", "") if r.get("script") != "-" else "",
                r.get("severity", "medium"), r.get("session", ""),
                lang=r.get("lang", ""), location=r.get("location", ""),
                env=r.get("env", ""), missing_pkg=r.get("missing_pkg", ""),
                resolution=r.get("resolution", ""), version_note=r.get("version_note", ""),
            )
            new["ts"] = r.get("ts") or new["ts"]
            if any(new.get(k) != r.get(k) for k in ("lang", "location", "env",
                                                    "missing_pkg", "version_note")):
                changed += 1
            enriched.append(new)
        if dry_run:
            return {"skill": skill_dir.name, "jsonl": len(existing),
                    "enriched": changed, "from_md": 0, "dry_run": True}
        if changed:
            (logs / JSONL).write_text(
                "\n".join(json.dumps(x, ensure_ascii=False) for x in enriched) + "\n",
                encoding="utf-8")
        sigs = sync_markdown(skill_dir)
        _ec.ensure_env_profile(skill_dir, skill_dir.name)
        return {"skill": skill_dir.name, "jsonl": len(enriched),
                "enriched": changed, "signatures": sigs}

    rows: List[dict] = []
    if md.is_file():
        rows = _parse_md_rows(md.read_text(encoding="utf-8", errors="replace"))
    if dry_run:
        return {"skill": skill_dir.name, "jsonl": 0, "from_md": len(rows), "dry_run": True}
    skill_label = _skill_label(skill_dir)
    for row in rows:
        for _ in range(row["count"]):
            r = dict(row["rec"])
            r["ts"] = row["last"]
            r["skill"] = r.get("skill") or skill_label
            append_jsonl(skill_dir, r)
    sigs = sync_markdown(skill_dir)
    if rows:
        _ec.ensure_env_profile(skill_dir, skill_dir.name)
    return {"skill": skill_dir.name, "from_md": len(rows),
            "jsonl": len(read_jsonl(skill_dir)), "signatures": sigs}


def migrate_all(skills_root: Optional[str] = None, dry_run: bool = False) -> Dict:
    root = Path(skills_root) if skills_root else _default_home() / "skills"
    if not root.is_dir():
        return {"ok": False, "reason": "no skills dir"}
    done, skipped = [], 0
    seen = set()
    targets = list(root.rglob("logs/" + MD)) + list(root.rglob("logs/" + JSONL))
    for p in sorted(targets):
        sdir = p.parent.parent
        if not (sdir / "SKILL.md").is_file() or sdir in seen:
            continue
        seen.add(sdir)
        rep = migrate_skill_dir(sdir, dry_run=dry_run)
        if rep.get("jsonl") or rep.get("from_md") or rep.get("enriched"):
            done.append(rep)
        else:
            skipped += 1
    return {"ok": True, "dry_run": dry_run, "migrated": len(done),
            "skipped": skipped, "details": done[:8]}


def _default_home() -> Path:
    env = os.environ.get("MEMOMICS_HOME")
    return Path(env) if env else Path(__file__).resolve().parent.parent / "memomics_home"


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="技能错误结构化记录")
    ap.add_argument("action", choices=["dry", "apply", "stats"], nargs="?", default="dry")
    a = ap.parse_args()
    print(json.dumps(migrate_all(dry_run=(a.action != "apply")),
                     ensure_ascii=False, indent=2))
