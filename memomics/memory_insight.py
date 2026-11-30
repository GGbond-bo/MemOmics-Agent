#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""记忆洞察：把「日志 → 证据链」的提炼结果做成可查看的产品能力。

三件事：
  1. distill_logs()      —— 从 memomics_home/logs/errors.log* 提炼成证据链（issue/preflight/fix）
  2. experience_stats()  —— 读回统计，供 WebUI「记忆」面板展示
  3. memory_files_stats()—— 记忆文件体检（占用、条目分层、疑似过期）

设计原则（见 docs/self-evolution.md）：
  · 日志不是记忆：只保留「可定位、可复现、可证伪」的部分
  · 一种输入三种产物：环境类→preflight（确定性检查）、语义类→fix（需过闸）、代码缺陷→issue（给人修）
  · 证据链只追加，状态用 state 字段表达

依赖：仅标准库。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional

# ── 日志解析 ────────────────────────────────────────────
_LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+"
    r"(?P<level>DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+(?P<rest>.*)$")
_SID_RE = re.compile(r"\[(memomics-[0-9a-f]{4,12})\]")
_MOD_RE = re.compile(r"^(?P<module>[A-Za-z0-9_.\-]+):\s+")

_NORMALIZERS = [
    (re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}[,.]?\d*"), "<ts>"),
    (re.compile(r"memomics-[0-9a-f]{4,12}"), "<sid>"),
    (re.compile(r"[A-Za-z]:[\\/][^\s\"'\),;]*"), "<path>"),
    (re.compile(r"(?:^|\s)/(?:home|Users|tmp|var|mnt)/[^\s\"'\),;]*"), " <path>"),
    (re.compile(r"pytest-of-\d+|pytest-\d+"), "<tmp>"),
    (re.compile(r"\b0x[0-9a-fA-F]{4,}\b"), "<addr>"),
    (re.compile(r"\(\d+\.\d+s\)|\(\d+\.\d+ms\)"), "(<dur>)"),
    (re.compile(r"\b[0-9a-f]{32,}\b"), "<hash>"),
    (re.compile(r"\b\d{10,}\b"), "<bignum>"),
]

# 环境类：包缺失 / 路径不存在 / 工具缺失
_ENV_PKG_RE = re.compile(r"there is no package called ['\"]?([A-Za-z][\w.]*)", re.I)
_ENV_TOOL_RE = re.compile(r"['\"]([\w.]+)['\"]? not found", re.I)
_ENV_PATH_RE = re.compile(r"Cannot open file[^'\"]*['\"]([^'\"]+)['\"]", re.I)
# 语义类：脚本逻辑错
_SEM_RE = re.compile(
    r"subscript out of bounds|non-numeric argument|could not find function|"
    r"unable to find an inherited method|dim .* do not match|invalid class|"
    r"no slot of name|duplicate 'row.names'|missing value where TRUE/FALSE", re.I)
# 产品缺陷：代码要改
_DEV_RE = re.compile(
    r"memory_bridge|no such column|fts5: syntax error|RunGate|"
    r"Skill name collision|Ambiguous skill name|unknown config keys|"
    r"Refusing background curator patch|读取 task_state 失败", re.I)

_PKG_OK = re.compile(r"^[A-Za-z][A-Za-z0-9._]{2,}$")
_PKG_STOP = {"file", "path", "was", "function", "directory", "command", "error", "tool"}


def _normalize(msg: str) -> str:
    s = msg
    for pat, repl in _NORMALIZERS:
        s = pat.sub(repl, s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:400]


def _family_key(norm: str) -> str:
    """把同一根因的变体归到一族：剥标识符，只留语义骨架。"""
    s = re.sub(r"<[^>]+>", " ", norm)
    s = re.sub(r"['\"][^'\"]*['\"]", " ", s)
    s = re.sub(r"[A-Za-z]:[\\/]\S+", " ", s)
    s = re.sub(r"\b[0-9a-zA-Z_]{1,3}\b", " ", s)
    s = re.sub(r"\b[\w.]*\d[\w.]*\b", " ", s)
    s = re.sub(r"[^\w\u4e00-\u9fff]+", " ", s)
    toks = [t for t in s.lower().split() if t not in _PKG_STOP][:4]
    return " ".join(toks)


def _sha(text: str, n: int = 10) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


def _iter_records(log_paths: Iterable[Path]) -> Iterable[dict]:
    for path in log_paths:
        try:
            raw = path.read_bytes().decode("utf-8", "replace")
        except OSError:
            continue
        for line in raw.splitlines():
            m = _LINE_RE.match(line)
            if not m:
                continue
            rest_raw = m.group("rest")
            sid_m = _SID_RE.search(rest_raw)
            sid = sid_m.group(1) if sid_m else ""
            rest = _SID_RE.sub("", rest_raw).strip()
            mod_m = _MOD_RE.match(rest)
            module = mod_m.group("module") if mod_m else "(unknown)"
            msg = rest[mod_m.end():] if mod_m else rest
            yield {"ts": m.group("ts"), "level": m.group("level"),
                   "sid": sid, "module": module, "message": msg,
                   "file": path.name}


def _classify(norm: str, module: str) -> str:
    if _DEV_RE.search(norm) or _DEV_RE.search(module):
        return "issue"
    if _ENV_PKG_RE.search(norm) or _ENV_TOOL_RE.search(norm) or _ENV_PATH_RE.search(norm):
        return "preflight"
    if _SEM_RE.search(norm):
        return "fix"
    return "noise"


def distill_logs(logs_dir: Optional[str] = None,
                 out_dir: Optional[str] = None,
                 max_files: int = 3,
                 sync_skills: bool = True) -> Dict:
    """从错误日志提炼证据链。返回统计；同时写出 out_dir 下的证据文件。

    只读日志；写入 out_dir（默认 <memomics_home>/experience）。
    sync_skills=True 时顺带把「包缺失」回流成技能侧车 EVOLVED.md（不动 SKILL.md）。
    """
    home = Path(logs_dir).parent if logs_dir else _default_home()
    logs_dir_p = Path(logs_dir) if logs_dir else home / "logs"
    out = Path(out_dir) if out_dir else home / "experience"
    out.mkdir(parents=True, exist_ok=True)

    logs = sorted([p for p in logs_dir_p.glob("errors.log*") if p.is_file()],
                  key=lambda p: (not p.name.endswith(".log"), p.name))[:max_files]
    lines = 0
    groups: Dict[str, dict] = {}
    for rec in _iter_records(logs):
        lines += 1
        norm = _normalize(rec["message"])
        fp = _sha(norm, 12)
        kind = _classify(norm, rec["module"])
        g = groups.setdefault(fp, {"fp": fp, "norm": norm, "module": rec["module"],
                                   "kind": kind, "count": 0,
                                   "first": rec["ts"][:10], "last": rec["ts"][:10],
                                   "sessions": set()})
        g["count"] += 1
        g["first"] = min(g["first"], rec["ts"][:10])
        g["last"] = max(g["last"], rec["ts"][:10])
        if rec["sid"]:
            g["sessions"].add(rec["sid"])

    # 一族一条：同 kind + 同 family 合并
    fam: Dict[tuple, dict] = {}
    for g in groups.values():
        if g["kind"] == "noise":
            continue
        # 包缺失必须按包名分族：_'there is no package called' 剥掉包名后全一样，
        # 会把 8 个包并成 1 条，后面的包直接丢失。
        _pkg_m = _ENV_PKG_RE.search(g["norm"]) if g["kind"] == "preflight" else None
        family = ("pkg::" + _pkg_m.group(1)) if _pkg_m else _family_key(g["norm"])
        key = (g["kind"], g["module"], family)
        f = fam.setdefault(key, {"kind": g["kind"], "module": g["module"],
                                 "family": key[2], "count": 0, "fps": [],
                                 "first": "9999-99-99", "last": "0000-00-00",
                                 "sample": g["norm"], "sessions": set()})
        f["count"] += g["count"]
        f["fps"].append(g["fp"])
        f["first"] = min(f["first"], g["first"])
        f["last"] = max(f["last"], g["last"])
        f["sessions"] |= g["sessions"]

    entries = []
    for (kind, module, family), f in sorted(fam.items(), key=lambda x: -x[1]["count"]):
        eid = _sha(f"{kind}:{module}:{family}")
        d = out / kind / eid
        d.mkdir(parents=True, exist_ok=True)
        payload = {
            "id": eid, "form": kind, "module": module, "root_cause_key": family,
            "occurrences": f["count"], "fingerprints": f["fps"][:8],
            "first_seen": f["first"], "last_seen": f["last"],
            "sessions": len(f["sessions"]), "sample": f["sample"][:220],
            # 日志只证明「观察到过」，不能证明已修/已验证；验证由 reviews 或人工提交。
            "state": "candidate",
            "owner": "code" if kind == "issue" else "pipeline",
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        if kind == "issue":
            payload["needs"] = ["fix code"]
            note = f"[issue] {module}：{f['sample'][:90]}（{f['count']} 次，{f['first']}~{f['last']}）"
        elif kind == "preflight":
            # 只有 "there is no package called 'X'" 才是 R 包缺失；
            # "'X' not found" 多为 shell 工具/变量名，不能混进包预检规则。
            m_pkg = _ENV_PKG_RE.search(f["sample"])
            if m_pkg:
                need = m_pkg.group(1).strip()
                payload["requires"] = need
                payload["check_class"] = "r_package"
                payload["needs"] = [f"R: requireNamespace('{need}', quietly=TRUE)"]
                note = f"[preflight] R 包缺失：{need}（{f['count']} 次）开工前先验"
            else:
                m_tool = _ENV_TOOL_RE.search(f["sample"]) or _ENV_PATH_RE.search(f["sample"])
                need = (m_tool.group(1) if m_tool else "").strip()
                payload["requires"] = need
                payload["check_class"] = "path_or_tool"
                payload["needs"] = ["environment check"]
                note = f"[preflight] 环境缺失：{need or family}（{f['count']} 次）开工前先验"
        else:
            payload["needs"] = ["repro.R", "before=FAIL", "fixed=PASS", "control=PASS"]
            note = f"[fix?] {family}（{f['count']} 次）尚无复现，未过闸，不得注入"
        (d / "evidence.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        (d / "note.md").write_text(note + "\n", encoding="utf-8")
        entries.append({"id": eid, "form": kind, "module": module,
                        "count": f["count"], "state": payload["state"],
                        "note": note, "first": f["first"], "last": f["last"]})

    # preflight 规则清单（确定性检查用）：只收 R 包缺失，按包名合并（同包可能出现在多个模块）
    _rules_by_pkg: Dict[str, dict] = {}
    for e in entries:
        if e["form"] != "preflight":
            continue
        ev = json.loads((out / "preflight" / e["id"] / "evidence.json").read_text("utf-8"))
        if ev.get("check_class") != "r_package":
            continue
        need = (ev.get("requires") or "").strip()
        if not (need and _PKG_OK.match(need) and need.lower() not in _PKG_STOP):
            continue
        cur = _rules_by_pkg.get(need)
        if cur:
            cur["occurrences"] += ev.get("occurrences", 0)
            if ev.get("first_seen", "") < cur.get("first_seen", "9999"):
                cur["first_seen"] = ev.get("first_seen", "")
            if ev.get("last_seen", "") > cur.get("last_seen", ""):
                cur["last_seen"] = ev.get("last_seen", "")
        else:
            _rules_by_pkg[need] = {"id": e["id"], "requires": need, "class": "r_package",
                                   "occurrences": ev.get("occurrences", 0),
                                   "first_seen": ev.get("first_seen", ""),
                                   "last_seen": ev.get("last_seen", "")}
    rules = sorted(_rules_by_pkg.values(), key=lambda r: -r["occurrences"])
    (out / "preflight_rules.json").write_text(
        json.dumps(rules, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "index.jsonl").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in entries), encoding="utf-8")

    by_form = Counter(e["form"] for e in entries)
    sidecar = {"written": 0, "changed": 0, "skills": []}
    if sync_skills:
        try:
            sidecar = sync_skill_sidecars(experience_dir=str(out))
        except Exception as e:  # 回流失败不影响提炼结果
            sidecar = {"ok": False, "error": str(e), "written": 0, "changed": 0, "skills": []}
    return {
        "ok": True,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "logs": [p.name for p in logs], "log_lines": lines,
        "unique_fingerprints": len(groups), "entries": len(entries),
        "by_form": dict(by_form), "out_dir": str(out),
        "rules": len(rules), "sidecar": sidecar,
    }


def _default_home() -> Path:
    env = os.environ.get("MEMOMICS_HOME")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent / "memomics_home"


# ── 回流：把「包缺失」经验写进技能侧车 ─────────────────────
# 为什么不写 SKILL.md：
#   · SKILL.md 是人写的教材，且 memomics_home/skills/** 在更新包里同名覆盖；
#   · EVOLVED.md 是包内不存在的新文件名，永不被覆盖；
#   · skill_view 会把侧车一并交给模型，经验就「跟着 skill 走」，不会沉在日志里。
_SIDECAR = "EVOLVED.md"
_BLOCK_BEGIN = "<!-- mm-evolved:begin pkg_preflight -->"
_BLOCK_END = "<!-- mm-evolved:end pkg_preflight -->"


def _code_ref_patterns(pkg: str) -> List:
    p = re.escape(pkg)
    flags = re.I if pkg.islower() else 0
    return [
        (re.compile(rf"library\(\s*['\"]?{p}['\"]?\s*\)", flags), ),
        (re.compile(rf"require\(\s*['\"]?{p}['\"]?\s*\)", flags), ),
        (re.compile(rf"requireNamespace\(\s*['\"]{p}['\"]", flags), ),
        (re.compile(rf"\b{p}::", flags), ),
    ]


def _skill_references_pkg(skill_dir: Path, pkg: str) -> bool:
    """只认代码级引用（library()/requireNamespace()/pkg::），避免 "master" 误命中 MAST。"""
    files: List[Path] = []
    for pat in ("SKILL.md", "references/*.md", "scripts/*.R", "scripts/*.r",
                "scripts/*.py", "*.R", "*.r"):
        files.extend(skill_dir.glob(pat))
    pats = _code_ref_patterns(pkg)
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for (rx,) in pats:
            if rx.search(text):
                return True
    return False


def sync_skill_sidecars(skills_root: Optional[str] = None,
                        experience_dir: Optional[str] = None,
                        dry_run: bool = False) -> Dict:
    """把 R 包缺失经验回流成技能侧车 EVOLVED.md（幂等，块级替换）。

    只写「代码里真的引用了该包」的技能——所以触发的技能不同，看到的预检项也不同，
    不存在「所有分析都查同一张包表」的问题。
    """
    home = _default_home()
    root = Path(skills_root) if skills_root else home / "skills"
    exp = Path(experience_dir) if experience_dir else home / "experience"
    rules_path = exp / "preflight_rules.json"
    rules: List[dict] = []
    if rules_path.is_file():
        try:
            rules = [r for r in json.loads(rules_path.read_text(encoding="utf-8"))
                     if r.get("class") == "r_package" and r.get("requires")]
        except json.JSONDecodeError:
            rules = []
    if not rules or not root.is_dir():
        return {"ok": False, "reason": "no rules or skills dir", "written": 0, "skills": []}

    # 每个包带上出现次数与时间范围（从证据文件里取）
    detail = {}
    for r in rules:
        ev_path = exp / "preflight" / str(r.get("id", "")) / "evidence.json"
        occ, first, last = r.get("occurrences", 0), "", ""
        if ev_path.is_file():
            try:
                ev = json.loads(ev_path.read_text(encoding="utf-8"))
                occ = ev.get("occurrences", occ)
                first, last = ev.get("first_seen", ""), ev.get("last_seen", "")
            except json.JSONDecodeError:
                pass
        detail[r["requires"]] = {"occ": occ, "first": first, "last": last, "id": r.get("id", "")}

    written, touched = [], []
    for skill_md in sorted(root.rglob("SKILL.md")):
        sdir = skill_md.parent
        hits = [pkg for pkg in detail if _skill_references_pkg(sdir, pkg)]
        if not hits:
            continue
        lines = [_BLOCK_BEGIN,
                 "## 环境预检：R 包（从实际报错提炼）",
                 "",
                 "运行本技能中涉及下列包的步骤前，先确认装好——**只查这次要用的，不要照表全跑**。",
                 ""]
        for pkg in sorted(hits, key=lambda x: -detail[x]["occ"]):
            d = detail[pkg]
            span = f"{d['first']}~{d['last']}" if d["first"] else ""
            lines.append(f"- `{pkg}` — 历史缺失 {d['occ']} 次{f'（{span}）' if span else ''}；"
                         f"用法 `requireNamespace(\"{pkg}\", quietly = TRUE)`")
        lines += ["",
                  "缺包先 `install.packages()` / `BiocManager::install()`，不要带着缺包往下跑。",
                  f"来源：`memomics_home/experience/preflight/`（由 logs/errors.log* 提炼，"
                  f"{datetime.now():%Y-%m-%d} 生成）",
                  _BLOCK_END]
        block = "\n".join(lines)

        path = sdir / _SIDECAR
        old = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        if _BLOCK_BEGIN in old and _BLOCK_END in old:
            head = old.split(_BLOCK_BEGIN)[0]
            tail = old.split(_BLOCK_END, 1)[1]
            new = head + block + tail
        else:
            header = "" if old.strip() else (
                "# EVOLVED.md — 机器维护的经验侧车\n\n"
                "> 由 MemOmics 从真实报错提炼，随更新包不覆盖；教材与规程仍以 `SKILL.md` 为准。\n"
                "> 人工改动会被下一次提炼覆盖，请改 `SKILL.md`。\n")
            new = (old.rstrip() + ("\n\n" if old.strip() else "\n") + header + ("\n" if header else "") + block + "\n")
        if new != old:
            touched.append(sdir.name)
            if not dry_run:
                path.write_text(new, encoding="utf-8")
        written.append(sdir.name)

    return {"ok": True, "dry_run": dry_run, "written": len(written),
            "changed": len(touched), "skills": sorted(set(written)),
            "packages": sorted(detail)}


def skill_sidecar_stats(skills_root: Optional[str] = None) -> Dict:
    root = Path(skills_root) if skills_root else _default_home() / "skills"
    if not root.is_dir():
        return {"count": 0, "skills": []}
    found = sorted({p.parent.name for p in root.rglob(_SIDECAR)})
    return {"count": len(found), "skills": found[:40]}


def experience_stats(out_dir: Optional[str] = None, top: int = 8) -> Dict:
    """读回证据链统计（不依赖 distill 是否跑过）。"""
    out = Path(out_dir) if out_dir else _default_home() / "experience"
    idx = out / "index.jsonl"
    rows: List[dict] = []
    if idx.is_file():
        for line in idx.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    by_form = Counter(r.get("form", "?") for r in rows)
    issues = sorted([r for r in rows if r.get("form") == "issue"],
                    key=lambda r: -int(r.get("count", 0)))[:top]
    pre = sorted([r for r in rows if r.get("form") == "preflight"],
                 key=lambda r: -int(r.get("count", 0)))[:top]
    fixes = [r for r in rows if r.get("form") == "fix"]
    rules_path = out / "preflight_rules.json"
    rules = []
    if rules_path.is_file():
        try:
            rules = json.loads(rules_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            rules = []
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file()) if out.is_dir() else 0
    verified_fix = sum(1 for r in fixes if r.get("state") == "verified")
    sc = skill_sidecar_stats()
    return {
        "ok": out.is_dir(),
        "dir": str(out),
        "exists": out.is_dir(),
        "entries": len(rows),
        "by_form": dict(by_form),
        "size_kb": round(size / 1024, 1),
        "issues": issues,
        "preflight": pre,
        "rules": rules,
        "fix_total": len(fixes),
        "fix_verified": verified_fix,
        "sidecars": sc,
    }


def memory_files_stats(mem_dir: Optional[str] = None) -> Dict:
    """记忆文件体检：占用、条目数、分层、可疑条目。

    分层用的是保守启发式——只用来提示「该人工看一眼」，不自动改动任何内容。
    """
    d = Path(mem_dir) if mem_dir else _default_home() / "memories"
    out: Dict[str, dict] = {}
    for name in ("MEMORY.md", "USER.md"):
        p = d / name
        if not p.is_file():
            out[name] = {"exists": False, "chars": 0, "entries": 0}
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        entries = [e.strip() for e in text.split("\n§\n") if e.strip()]
        bodies = [e for e in entries if not e.lstrip().startswith("# ")]
        cats = Counter()
        for e in bodies:
            if re.search(r"新增|提交|commit|已改|同步|\b[0-9a-f]{7,8}\b", e):
                cats["变更记录"] += 1
            elif re.search(r"必须|禁止|不要|口径|约定|硬约束|一律", e):
                cats["规则/约束"] += 1
            elif re.search(r"技巧|方法|用法|排查法|怎么", e):
                cats["方法与技巧"] += 1
            elif re.search(r"路径|目录|版本|端口|安装|位于", e):
                cats["环境事实"] += 1
            else:
                cats["其它"] += 1
        top5 = sorted(bodies, key=len, reverse=True)[:5]
        out[name] = {
            "exists": True, "chars": len(text), "entries": len(bodies),
            "by_category": dict(cats),
            "longest": [{"chars": len(e), "head": e.splitlines()[0][:70]} for e in top5],
            "has_verify": len(re.findall(r"verify\s*[:：]", text)),
        }
    return out


def run_default() -> Dict:
    """一键：提炼 + 统计（面板刷新按钮用）。"""
    rep = distill_logs()
    rep["experience"] = experience_stats()
    rep["memory"] = memory_files_stats()
    return rep


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="MemOmics 记忆洞察")
    ap.add_argument("action", choices=["distill", "stats", "memory", "all"], nargs="?", default="all")
    a = ap.parse_args()
    if a.action == "distill":
        res = distill_logs()
    elif a.action == "stats":
        res = experience_stats()
    elif a.action == "memory":
        res = memory_files_stats()
    else:
        res = run_default()
    print(json.dumps(res, ensure_ascii=False, indent=2))
