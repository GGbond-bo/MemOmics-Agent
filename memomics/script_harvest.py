#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用户/生成脚本的提炼、去重与下次触发。

现状（2026-11-22 实测）：`results/*/scripts/` 下有 437 个脚本（140 R + 297 Python），
**字节级完全相同的重复 0 组** —— 因为同一个分析往往有 v26 / v28 这样的迭代版本。
所以去重不能靠 hash，要靠**结构签名**：用了哪些包、做哪类图、读写什么格式。

做法：
  1. 提取结构签名（lang / 库 / 图形动词 / IO 扩展）
  2. 同签名归为一簇 → 每簇选一个**代表脚本**（最近的、且非报错版）
  3. 代表脚本复制到 `knowledge/scripts/<cluster>/<name>`（results/ 会被清理，副本才耐用）
  4. 写 `knowledge/scripts_catalog.json`，供 `script_find` 检索
  5. 下次要画同类图时，`script_find("volcano")` 直接给出可用脚本路径，而不是从零重写
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
CATALOG_NAME = "scripts_catalog.json"
STORE_DIR = "scripts"

# R / Python 的库引用
_R_LIB = re.compile(r"(?:library|require)\(\s*['\"]?([A-Za-z][\w.]*)", re.I)
_R_NS = re.compile(r"\b([A-Za-z][\w.]*)::")
_PY_IMP = re.compile(r"^\s*(?:import\s+([A-Za-z_][\w.]*)|from\s+([A-Za-z_][\w.]*)\s+import)", re.M)

# 图形/分析动词（同时也是检索词）
_VERBS = {
    "volcano": ("volcano",),
    "heatmap": ("heatmap", "pheatmap", "complexheatmap", "doheatmap"),
    "umap": ("umap", "dimplot", "tsne"),
    "dotplot": ("dotplot", "dot_plot"),
    "violin": ("violin", "vlnplot"),
    "barplot": ("barplot", "geom_bar", "geom_col"),
    "line": ("geom_line", "lineplot", "plot("),
    "sankey": ("sankey", "geom_alluvium", "ggsankey"),
    "lollipop": ("lollipop", "geom_segment"),
    "upset": ("upset", "ggupset"),
    "gsea": ("gsea", "fgsea"),
    "enrich": ("enrich", "enrichr", "clusterprofiler", "gprofiler"),
    "deg": ("deseq2", "edger", "limma", "mast", "wilcox", "findmarkers"),
    "trajectory": ("monocle", "slingshot", "scvelo", "paga", "dpt"),
    "cellchat": ("cellchat", "cellphonedb", "liana"),
    "qc": ("qc", "metrics", "mito", "doublet", "scrublet"),
    "archr": ("archr", "addpeakmatrix", "addclusters"),
    "atac": ("atac", "peak", "macs", "fragment"),
}


def _home(home: Optional[str] = None) -> Path:
    if home:
        return Path(home)
    env = os.environ.get("MEMOMICS_HOME")
    return Path(env) if env else REPO_ROOT / "memomics_home"


def signature(path: Path) -> Dict:
    """提取脚本结构签名（失败时返回最小信息，绝不让 harvest 崩）。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    lang = "r" if path.suffix.lower() in (".r", ".rmd") else "py"
    libs = set()
    if lang == "r":
        libs |= {m.group(1).lower() for m in _R_LIB.finditer(text)}
        libs |= {m.group(1).lower() for m in _R_NS.finditer(text)}
    else:
        for m in _PY_IMP.finditer(text):
            libs.add((m.group(1) or m.group(2)).split(".")[0].lower())
    low = text.lower()
    verbs = sorted(v for v, keys in _VERBS.items() if any(k in low for k in keys))
    exts = sorted({m.group(1).lower() for m in re.finditer(
        r"[\w\-]+\.(png|pdf|svg|tiff?|csv|tsv|xlsx|rds|h5ad|loom|txt)", low)})
    return {
        "lang": lang,
        "libs": sorted(libs)[:12],
        "verbs": verbs,
        "io": exts[:8],
        "lines": text.count("\n") + 1,
        "chars": len(text),
        "sha": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12],
    }


def cluster_key(sig: Dict) -> str:
    """簇标识：语言 + 主要库 + 动词。迭代版本（v26/v28）会落到同一簇。"""
    if not sig:
        return "unknown"
    key_libs = ",".join(sig["libs"][:5])
    key_verbs = ",".join(sig["verbs"][:4])
    return f"{sig['lang']}|{key_verbs or 'nov'}|{key_libs or 'nolib'}"


def _slug(text: str, n: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9_.\-]+", "-", text).strip("-").lower()
    return (s or "cluster")[:n]


def harvest(results_root: Optional[str] = None, dry_run: bool = True,
            max_store_kb: int = 300, min_lines: int = 8,
            home: Optional[str] = None) -> Dict:
    """扫描 → 结构去重 → 选代表 → 落副本 + 目录。

    代表脚本优先选 skill.json 的 proven_script/proven_params 明确指向的版本；
    没有成功证据时才退回「最近修改」，并显式标成 unverified，不能谎称可复用。
    """
    root = Path(results_root) if results_root else REPO_ROOT / "results"
    home_p = _home(home)
    kdir = home_p / "knowledge"
    sdir = kdir / STORE_DIR
    if not root.is_dir():
        return {"ok": False, "reason": "no results dir"}

    files = [p for p in root.glob("*/scripts/*")
             if p.suffix.lower() in (".r", ".py", ".rmd") and p.is_file()]
    sigs: Dict[Path, Dict] = {}
    for p in files:
        sig = signature(p)
        if sig and sig["lines"] >= min_lines:
            sigs[p] = sig

    clusters: Dict[str, List[Path]] = defaultdict(list)
    for p, sig in sigs.items():
        clusters[cluster_key(sig)].append(p)

    # 成功证据索引：同名脚本被技能的 proven_script / proven_params 指向才算验证过。
    proven: Dict[str, List[str]] = defaultdict(list)
    skills_root = home_p / "skills"
    if skills_root.is_dir():
        for sj in skills_root.rglob("skill.json"):
            try:
                meta = json.loads(sj.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                continue
            names = [meta.get("proven_script", "")]
            names += [x.get("script", "") for x in (meta.get("proven_params") or [])
                      if isinstance(x, dict)]
            for name in names:
                base = Path(str(name or "")).name
                if base and sj.parent.name not in proven[base]:
                    proven[base].append(sj.parent.name)

    catalog: List[dict] = []
    desired_copies = set()
    stored = 0
    for key, paths in clusters.items():
        # 代表：已验证 > 最近修改 > 行数。没有验证证据必须明说。
        paths.sort(key=lambda x: (bool(proven.get(x.name)), x.stat().st_mtime,
                                  sigs[x]["lines"]), reverse=True)
        rep = paths[0]
        sig = sigs[rep]
        verified_by = proven.get(rep.name, [])
        huge = sig["chars"] > max_store_kb * 1024
        dst = sdir / _slug(key) / rep.name
        entry = {
            "cluster": key,
            "name": rep.name,
            "lang": sig["lang"],
            "verbs": sig["verbs"],
            "libs": sig["libs"][:8],
            "io": sig["io"],
            "lines": sig["lines"],
            "chars": sig["chars"],
            "variants": len(paths),
            "verified": bool(verified_by),
            "verified_by": verified_by[:4],
            "selection_reason": "proven_script" if verified_by else "latest_unverified",
            "source": str(rep.relative_to(REPO_ROOT)) if rep.is_relative_to(REPO_ROOT) else str(rep),
            "stored": (str(dst.relative_to(home_p)) if not huge else ""),
            "skipped_copy": "too_large" if huge else "",
            "last_modified": datetime.fromtimestamp(rep.stat().st_mtime).strftime("%Y-%m-%d"),
        }
        catalog.append(entry)
        if not huge:
            desired_copies.add(dst.resolve())
        if not dry_run and not huge:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(rep, dst)
            stored += 1

    pruned = 0
    if not dry_run and sdir.is_dir():
        # 只清理本工具管理的 scripts/ 副本；results/ 原件与 skills/ 不动。
        # 换代表版本后旧副本若留着，「一簇一个代表」就会被时间重新破坏。
        for old_copy in sdir.rglob("*"):
            if (old_copy.is_file() and old_copy.suffix.lower() in (".r", ".py", ".rmd")
                    and old_copy.resolve() not in desired_copies):
                old_copy.unlink()
                pruned += 1

    catalog.sort(key=lambda e: (-e["variants"], -e["lines"]))
    if not dry_run:
        kdir.mkdir(parents=True, exist_ok=True)
        (kdir / CATALOG_NAME).write_text(
            json.dumps({"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "scanned": len(files), "clusters": len(catalog),
                        "scripts": catalog}, ensure_ascii=False, indent=1),
            encoding="utf-8")
    return {
        "ok": True, "dry_run": dry_run,
        "scanned": len(files), "with_signature": len(sigs),
        "clusters": len(catalog), "stored_copies": stored,
        "pruned_copies": pruned,
        "top_clusters": [{"cluster": e["cluster"][:60], "variants": e["variants"],
                          "name": e["name"]} for e in catalog[:8]],
        "catalog": str(kdir / CATALOG_NAME),
    }


def _load_catalog(home: Optional[Path] = None) -> dict:
    p = (home or _home()) / "knowledge" / CATALOG_NAME
    if not p.is_file():
        return {"scripts": []}
    try:
        return json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {"scripts": []}


def script_find(query: str, limit: int = 5) -> str:
    """按用途检索已沉淀的脚本（给 agent 的工具入口）。"""
    cats = _load_catalog()
    items = cats.get("scripts") or []
    if not items:
        return json.dumps({"ok": False, "error": "脚本目录还没生成，先跑 script_harvest"},
                          ensure_ascii=False)
    q = (query or "").strip().lower()
    toks = [t for t in re.split(r"[^a-z0-9_\u4e00-\u9fff]+", q) if t] or ([q] if q else [])
    scored = []
    for it in items:
        hay = " ".join([it.get("name", ""), it.get("cluster", ""),
                        " ".join(it.get("verbs", [])), " ".join(it.get("libs", []))]).lower()
        hits = sum(1 for t in toks if t in hay)
        if hits:
            scored.append((hits, it))
    scored.sort(key=lambda x: (-x[0], -x[1].get("variants", 0), -x[1].get("lines", 0)))
    out = []
    for hits, it in scored[:max(1, limit)]:
        out.append({
            "name": it.get("name"), "verbs": it.get("verbs"), "libs": it.get("libs"),
            "lines": it.get("lines"), "variants": it.get("variants"),
            "verified": it.get("verified", False),
            "verified_by": it.get("verified_by", []),
            "selection_reason": it.get("selection_reason", "latest_unverified"),
            "stored": (str(_home() / it["stored"]) if it.get("stored") else ""),
            "source": it.get("source"), "last_modified": it.get("last_modified"),
            "hits": hits,
        })
    if not out:
        return json.dumps({"ok": True, "found": 0, "results": [],
                           "hint": "换个更短的用途词（volcano / heatmap / trajectory / qc）"},
                          ensure_ascii=False)
    return json.dumps({"ok": True, "query": q, "found": len(scored), "results": out,
                       "next": "优先选 verified=true 的脚本；其余只是历史候选，先检查再复制改参数。"},
                      ensure_ascii=False, indent=1)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="用户脚本提炼")
    ap.add_argument("action", choices=["dry", "apply", "find", "stats"], nargs="?", default="dry")
    ap.add_argument("query", nargs="?", default="")
    a = ap.parse_args()
    if a.action == "find":
        print(script_find(a.query or "volcano"))
    elif a.action == "stats":
        c = _load_catalog()
        print(json.dumps({"clusters": c.get("clusters"), "scanned": c.get("scanned"),
                          "generated_at": c.get("generated_at")}, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(harvest(dry_run=(a.action == "dry")), ensure_ascii=False, indent=2))
