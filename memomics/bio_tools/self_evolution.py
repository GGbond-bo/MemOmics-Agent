#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自进化工具：knowledge_search（读分流后的长期知识）+ issue_dispatch（待修缺陷派工）。

背景
----
2026-11-22 记忆分流后，MEMORY.md 只留 58 张短卡片，长内容搬进
`memomics_home/knowledge/{rules,facts,playbooks,incidents}.md`；日志提炼出的缺陷在
`memomics_home/experience/{issue,preflight,fix}/`。

这些文件默认**不进上下文**（只有 MEMORY.md 会被塞进 system prompt），所以必须给 agent
一个按需检索的入口，否则分流就等于丢失。这就是 knowledge_search。

issue_dispatch 解决另一半：80 条待修缺陷只有人能看，没人派工。它把
「模块名 → 真实文件路径 → 命中行」自动解析出来，让「修这个」变成可执行的下一步。

依赖：仅标准库。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent.parent   # <安装目录>
KNOWLEDGE_FILES = ("rules.md", "facts.md", "playbooks.md", "incidents.md")
SECTION_RE = re.compile(r"^### (?P<id>\S+) · (?P<date>[^·]*) · (?P<chars>\d+)字(?P<rest>.*)$", re.M)
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_ASCII_TOK = re.compile(r"[A-Za-z][A-Za-z0-9_.\-]{1,}")
_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")


def _home() -> Path:
    env = os.environ.get("MEMOMICS_HOME")
    return Path(env) if env else REPO_ROOT / "memomics_home"


def _tokens(text: str, limit: int = 40) -> List[str]:
    """英文按词、中文按 2-gram（不切词也能命中）。"""
    out: List[str] = []
    for m in _ASCII_TOK.finditer(text or ""):
        out.append(m.group(0).lower())
    for run in _CJK_RUN.findall(text or ""):
        if len(run) == 1:
            out.append(run)
        else:
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
    seen, uniq = set(), []
    for t in out:
        if t in seen:
            continue
        seen.add(t)
        uniq.append(t)
        if len(uniq) >= limit:
            break
    return uniq


# ── knowledge_search ────────────────────────────────
def _iter_knowledge_sections(home: Path):
    kdir = home / "knowledge"
    for fn in KNOWLEDGE_FILES:
        p = kdir / fn
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        # 用 ### 切块；文件头不算
        parts = re.split(r"(?m)^### ", text)
        for idx, block in enumerate(parts[1:], 1):
            head, _, body = block.partition("\n")
            m = SECTION_RE.match("### " + head)
            yield {
                "source": fn[:-3],
                "id": m.group("id") if m else f"{fn[:-3]}#{idx}",
                "meta": (m.group("rest") or "").strip(" ·") if m else "",
                "text": block,
                "path": str(p),
            }


def _iter_experience(home: Path):
    idx = home / "experience" / "index.jsonl"
    if not idx.is_file():
        return
    for line in idx.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        ev = home / "experience" / rec.get("form", "") / rec.get("id", "") / "evidence.json"
        body = ""
        if ev.is_file():
            try:
                body = json.dumps(json.loads(ev.read_text(encoding="utf-8")),
                                  ensure_ascii=False)
            except json.JSONDecodeError:
                body = ""
        yield {
            "source": f"experience.{rec.get('form', '?')}",
            "id": rec.get("id", ""),
            "meta": f"occurrences={rec.get('count', 0)}",
            "text": f"{rec.get('note', '')}\n{body}",
            "path": str(ev),
        }


def knowledge_search(query: str, scope: str = "all", limit: int = 8) -> str:
    """在 knowledge/ 与 experience/ 里检索；返回 JSON 字符串。

    scope: all | rules | facts | playbooks | incidents | issues | preflight | fix
    """
    home = _home()
    q = (query or "").strip()
    if not q:
        return json.dumps({"ok": False, "error": "query 为空"}, ensure_ascii=False)
    toks = _tokens(q)
    if not toks:
        return json.dumps({"ok": False, "error": "query 没有可用检索词"}, ensure_ascii=False)

    scope = (scope or "all").strip().lower()
    pool: List[dict] = []
    if scope in ("all", "rules", "facts", "playbooks", "incidents", "knowledge"):
        for sec in _iter_knowledge_sections(home):
            if scope not in ("all", "knowledge") and sec["source"] != scope:
                continue
            pool.append(sec)
    if scope in ("all", "issues", "preflight", "fix", "experience"):
        for sec in _iter_experience(home):
            form = sec["source"].split(".", 1)[-1]
            if scope not in ("all", "experience") and form != scope:
                continue
            pool.append(sec)

    scored = []
    for sec in pool:
        body = sec["text"]
        low = body.lower()
        hits = sum(1 for t in toks if t in low)
        if not hits:
            continue
        # 命中率 + 覆盖的词数；id/meta 命中额外加权
        ratio = hits / len(toks)
        bonus = 0.5 if any(t in sec["id"].lower() for t in toks) else 0.0
        scored.append((ratio + bonus, hits, sec))
    scored.sort(key=lambda x: (-x[1], -x[0]))
    if not scored:
        return json.dumps({"ok": True, "query": q, "found": 0, "results": [],
                           "hint": "没有命中；换更短的关键词（中文 2-4 字、英文单词）再试"},
                          ensure_ascii=False)

    out = []
    for ratio, hits, sec in scored[:max(1, limit)]:
        body = " ".join(sec["text"].split())
        # 取命中词附近做摘录
        pos = min([body.lower().find(t) for t in toks if t in body.lower()] or [0])
        start = max(0, pos - 60)
        out.append({
            "source": sec["source"], "id": sec["id"], "meta": sec["meta"],
            "score": round(ratio, 2), "hits": hits,
            "snippet": body[start:start + 260],
            "path": sec["path"],
        })
    return json.dumps({"ok": True, "query": q, "found": len(scored),
                       "searched": len(pool), "results": out,
                       "next": "需要全文就 read_file(path)；写回持久结论请用 memory_triage 纪律"},
                      ensure_ascii=False, indent=1)


# ── issue_dispatch ──────────────────────────────────
_SEARCH_ROOTS = ("memomics", "hermes-agent", "webui")


def _resolve_module_file(module: str) -> Optional[Path]:
    """模块名 → 真实文件路径。

    先按点号路径直接拼；拼不到再在三个源码根里按文件名兜底
    （实测 memomics.run_gate 实际在 webui/runtime/run_gate.py，直接拼必失败）。
    """
    mod = (module or "").strip()
    if not mod:
        return None
    rel = mod.replace(".", "/")
    cands = [
        REPO_ROOT / f"{rel}.py",
        REPO_ROOT / "hermes-agent" / f"{rel}.py",
        REPO_ROOT / "webui" / f"{rel}.py",
        REPO_ROOT / "memomics" / f"{rel}.py",
    ]
    if mod.startswith("memomics."):
        cands.append(REPO_ROOT / f"{rel[len('memomics/'):]}.py")
    for c in cands:
        if c.is_file():
            return c
    leaf = mod.split(".")[-1]
    if not leaf or not leaf.replace("_", "").isalnum():
        return None
    for root in _SEARCH_ROOTS:
        base = REPO_ROOT / root
        if not base.is_dir():
            continue
        for f in base.rglob(f"{leaf}.py"):
            if "__pycache__" in f.parts:
                continue
            return f
    return None


_SIG_PATTERNS = (
    re.compile(r"no such column[: ]*(\w+)"),
    re.compile(r"fts5: syntax error near (.+)"),
    re.compile(r"there is no package called ['\"]?(\w+)"),
    re.compile(r"subscript out of bounds"),
    re.compile(r"unknown config keys ignored:?\s*([\w, ]+)"),
    re.compile(r"读取 task_state 失败"),
    re.compile(r"Skill name collision for '([^']+)'"),
    re.compile(r"Ambiguous skill name '([^']+)'"),
    re.compile(r"bad parameter or other API misuse"),
)


def _signature_of(sample: str) -> str:
    for pat in _SIG_PATTERNS:
        m = pat.search(sample or "")
        if m:
            return m.group(0)[:60]
    # 退化：取样本里最长的连续英文片段
    m = max(_ASCII_TOK.finditer(sample or ""), key=lambda x: len(x.group(0)), default=None)
    return m.group(0) if m else ""


# 运行时错误（SQLite/配置）在源码里没有那段文字，按「错误族 → 代码锚点」兜底定位。
_HINT_TOKENS = (
    (re.compile(r"no such column|fts5: syntax", re.I), ("MATCH", "facts_fts")),
    (re.compile(r"bad parameter or other API misuse", re.I), ("sqlite3", "execute")),
    (re.compile(r"unknown config keys", re.I), ("unknown config keys",)),
    (re.compile(r"task_state", re.I), ("task_state",)),
    (re.compile(r"collision|Ambiguous skill", re.I), ("collision", "Ambiguous")),
    (re.compile(r"exceed the limit", re.I), ("exceed the limit",)),
)


def _hint_tokens_for(sample: str) -> List[str]:
    for pat, toks in _HINT_TOKENS:
        if pat.search(sample or ""):
            return list(toks)
    return []


def _grep_tokens(path: Path, tokens: List[str], limit: int = 4) -> List[dict]:
    """按代码锚点找行（多个 token 取并集，保持行号顺序）。"""
    if not tokens or not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out, seen = [], set()
    # 按 token 优先级取：MATCH 这类「真正执行查询」的锚点比 facts_fts（建表）更接近根因
    for tk in tokens:
        for i, ln in enumerate(lines, 1):
            if tk in ln and i not in seen:
                seen.add(i)
                out.append({"line": i, "text": ln.strip()[:140], "token": tk})
                if len(out) >= limit:
                    return out
    return out


def _grep_hits(path: Path, needle: str, limit: int = 3) -> List[dict]:
    if not needle or not path.is_file():
        return []
    out = []
    try:
        for i, ln in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if needle.split(":")[0].strip() and needle[:28].lower() in ln.lower():
                out.append({"line": i, "text": ln.strip()[:140]})
                if len(out) >= limit:
                    break
    except OSError:
        return []
    return out


def _load_issues(home: Path) -> List[dict]:
    idx = home / "experience" / "index.jsonl"
    if not idx.is_file():
        return []
    rows = []
    for line in idx.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("form") != "issue":
            continue
        ev = home / "experience" / "issue" / rec.get("id", "") / "evidence.json"
        detail = {}
        if ev.is_file():
            try:
                detail = json.loads(ev.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                detail = {}
        rows.append({
            "id": rec.get("id"), "occurrences": rec.get("count", 0),
            "module": detail.get("module", ""),
            "sample": detail.get("sample", rec.get("note", "")),
            "first_seen": detail.get("first_seen", ""),
            "last_seen": detail.get("last_seen", ""),
            "sessions": detail.get("sessions", 0),
        })
    rows.sort(key=lambda r: -r["occurrences"])
    return rows


def issue_dispatch(action: str = "list", issue_id: str = "", limit: int = 8) -> str:
    """待修缺陷派工：list（按影响排序）/ detail（含文件与命中行）/ write（生成清单）。"""
    home = _home()
    issues = _load_issues(home)
    if not issues:
        return json.dumps({"ok": True, "found": 0,
                           "hint": "还没有提炼过 issue（跑 /api/memory/insight?refresh=1）"},
                          ensure_ascii=False)

    def enrich(it: dict) -> dict:
        f = _resolve_module_file(it["module"])
        sig = _signature_of(it["sample"])
        hits = _grep_hits(f, sig) if f else []
        anchored = "signature"
        if not hits:
            toks = _hint_tokens_for(it["sample"])
            hits = _grep_tokens(f, toks) if (f and toks) else []
            anchored = "code_anchor" if hits else "none"
        rel = str(f.relative_to(REPO_ROOT)) if f else ""
        if f and hits and anchored == "signature":
            nxt = (f"在 {rel} 第 {hits[0]['line']} 行附近按 signature 修；"
                   f"修完重启服务，观察新日志里该签名是否消失")
        elif f and hits:
            nxt = (f"运行时错误，源码没有原文字。去 {rel} 第 "
                   f"{', '.join(str(h['line']) for h in hits)} 行附近（代码锚点）判根因")
        elif f:
            nxt = f"打开 {rel} 按 sample 人工定位"
        else:
            nxt = "未能自动定位文件：按 module 名人工查"
        return {
            "id": it["id"], "occurrences": it["occurrences"], "module": it["module"],
            "first_seen": it["first_seen"], "last_seen": it["last_seen"],
            "sample": (it["sample"] or "")[:200], "signature": sig,
            "file": rel, "file_exists": bool(f), "hits": hits,
            "anchor": anchored, "next_action": nxt,
        }

    if action == "detail":
        target = [i for i in issues if i["id"] == issue_id]
        if not target:
            if issue_id:
                return json.dumps({"ok": False, "error": f"没有这个 issue: {issue_id}"},
                                  ensure_ascii=False)
            target = issues[:1]
        return json.dumps({"ok": True, "issue": enrich(target[0])},
                          ensure_ascii=False, indent=1)

    top = [enrich(i) for i in issues[:max(1, limit)]]
    total_occ = sum(i["occurrences"] for i in issues)
    payload = {"ok": True, "total_issues": len(issues), "total_occurrences": total_occ,
               "returned": len(top), "items": top}

    if action == "write":
        _win0 = min((i["first_seen"] for i in issues if i["first_seen"]), default="")
        _win1 = max((i["last_seen"] for i in issues if i["last_seen"]), default="")
        lines = ["# 待修缺陷清单（自动生成）", "",
                 f"共 {len(issues)} 条 / {total_occ} 次。按影响排序，"
                 f"由 `memomics/bio_tools/self_evolution.py` 从 `experience/issue/` 生成。", "",
                 f"> 数据窗口：{_win0} ~ {_win1}（取自 logs/errors.log*）。"
                 "已修的问题要等新日志产生后才能确认消失 —— 别把历史计数当成「现在还坏着」。", ""]
        for it in [enrich(i) for i in issues]:
            lines += [f"## {it['occurrences']}× {it['module']}  (`{it['id']}`)",
                      "",
                      f"- 签名：`{it['signature']}`",
                      f"- 时间：{it['first_seen']} ~ {it['last_seen']}",
                      f"- 文件：`{it['file'] or '未定位'}`"
                      + (f"  命中行 {', '.join(str(h['line']) for h in it['hits'])}" if it["hits"] else ""),
                      f"- 下一步：{it['next_action']}",
                      "", "```", it["sample"], "```", ""]
        out = home / "experience" / "ISSUES.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        payload["written"] = str(out)

    return json.dumps(payload, ensure_ascii=False, indent=1)


# ── 注册 ────────────────────────────────────────────
def _register():
    try:
        from tools.registry import registry
    except Exception:
        return

    registry.register(
        name="knowledge_search",
        toolset="memomics",
        schema={
            "name": "knowledge_search",
            "description": (
                "检索 MemOmics 的长期知识库与经验证据链（默认不进上下文，需要时才查）。"
                "覆盖 knowledge/rules|facts|playbooks|incidents 与 experience/ 的 issue/preflight/fix。"
                "当你不确定某个约定、路径、历史坑，或想找『以前怎么处理过类似错误』时调用。"
                "中文按 2 字片段匹配，英文按词；返回来源文件与行内摘录，需要全文再 read_file(path)。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索词：中文 2-4 字或英文单词，越短越好"},
                    "scope": {
                        "type": "string",
                        "enum": ["all", "rules", "facts", "playbooks", "incidents",
                                 "issues", "preflight", "fix"],
                        "default": "all",
                        "description": "限定来源；不确定就 all",
                    },
                    "limit": {"type": "integer", "default": 8, "description": "最多返回条数"},
                },
                "required": ["query"],
            },
        },
        handler=lambda args, **kw: knowledge_search(
            args.get("query", ""), args.get("scope", "all"), int(args.get("limit", 8) or 8)),
        emoji="🔎",
        max_result_size_chars=30_000,
    )

    registry.register(
        name="issue_dispatch",
        toolset="memomics",
        schema={
            "name": "issue_dispatch",
            "description": (
                "待修缺陷派工：把日志提炼出的 issue 按影响（出现次数）排序，自动解析"
                "『模块 → 源码文件 → 命中行』，给出可执行的下一步。"
                "action=list 看待修清单；detail 看单条细节；write 生成 experience/ISSUES.md。"
                "用户问『还有什么没修 / 哪里在一直报错』时用它。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "detail", "write"],
                               "default": "list"},
                    "issue_id": {"type": "string", "description": "action=detail 时的 issue id"},
                    "limit": {"type": "integer", "default": 8},
                },
                "required": [],
            },
        },
        handler=lambda args, **kw: issue_dispatch(
            args.get("action", "list"), args.get("issue_id", ""),
            int(args.get("limit", 8) or 8)),
        emoji="🛠",
        max_result_size_chars=30_000,
    )


_register()
