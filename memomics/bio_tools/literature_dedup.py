# -*- coding: utf-8 -*-
"""文献库体检去重、合并、孤儿处理与可回滚修复（2026-12-25）。

对齐 docs/literature-library-architecture.md 与仓库 AGENTS.md 的硬约束：
- 不改现有主 PDF 的存放规则，也不迁移未合并文献；.pdf_index.json 只通过
  literature_library.update_index 在（线程锁 + 跨进程文件锁）内原子更新；
- 所有被替换/移动的源 PDF、源旁路文件、被修改的目标批注 JSON 都先备份到
  papers/.trash/<batch_id>/ 并写 manifest.json；绝不物理删除用户文件；
- 确定的重复（同 sha256 或同主文规范化 DOI）与疑似同题（标题相同但 DOI 不同，
  可能是预印本 vs 正式发表版）严格分区：后者默认不自动合并；
- restore_batch(batch_id) 精确回滚（恢复源 PDF/源索引项/源旁路与目标被改字段，
  只移除本批次新增的批注 id，不抹掉回滚前用户新加的批注或新导入的条目），幂等可重复调用。
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import uuid
from datetime import datetime

logger = logging.getLogger("memomics.literature_dedup")

_MAINT_LOCK = threading.Lock()
_ALLOWED_CLEAN_FIELDS = {
    "title", "doi", "url", "journal", "journal_verified", "journal_source",
    "entry_type", "is_supplement",
}
_MERGE_TRACKED_FIELDS = (
    "title", "journal", "journal_verified", "journal_source", "authors", "year",
    "doi", "url", "volume", "issue", "pages", "pmid", "entry_type", "is_supplement",
    "summary", "summary_done", "knowledge", "knowledge_done", "knowledge_extracted_at",
    "kb_done", "kb_written_count", "translated", "translation_blocks",
    "also_imported_from", "merged_from_files", "possible_duplicate_of",
)
_MISSING = object()


def _ll():
    from memomics.bio_tools import literature_library as LL
    return LL


def _root() -> str:
    return os.path.abspath(_ll()._library_dir())


def _safe_pdf_name(name: str) -> str:
    name = str(name or "").strip()
    if (not name or name in (".", "..") or "/" in name or "\\" in name
            or "\x00" in name or name.startswith(".")
            or not name.lower().endswith(".pdf")
            or os.path.basename(name) != name):
        raise ValueError(f"非法文献文件名: {name!r}")
    return name


def _inside_root(lib_dir: str, rel: str) -> str:
    root = os.path.realpath(lib_dir)
    full = os.path.realpath(os.path.join(root, rel))
    if os.path.commonpath([root, full]) != root:
        raise ValueError(f"路径越界: {rel}")
    return full


def _atomic_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


@contextlib.contextmanager
def _marks_lock(path: str):
    """复用 lit_marks 的每篇文件锁；无 webui 环境时退化为进程内锁。"""
    try:
        from webui import lit_marks
        lk = lit_marks._file_lock(path)
        with lk:
            yield
    except ImportError:
        with _MAINT_LOCK:
            yield


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _pdf_pages(path: str) -> int:
    try:
        import pymupdf as fitz
        with fitz.open(path) as doc:
            return int(doc.page_count)
    except Exception:
        return 0


def _sidecar_files(lib_dir: str, stem: str) -> dict:
    """收集某 stem 的全部旁路产物 {类别: [相对路径, ...]}（只查精确后缀，不误配前缀相近的 stem）。"""
    out = {}
    simple = [
        ("markdown", "markdown", f"{stem}.md"),
        ("summary", "summaries", f"{stem}.md"),
        ("knowledge", "knowledge", f"{stem}.md"),
        ("notes", "notes", f"{stem}.md"),
    ]
    for kind, sub, fname in simple:
        rel = f"{sub}/{fname}"
        if os.path.isfile(os.path.join(lib_dir, sub, fname)):
            out.setdefault(kind, []).append(rel)
    tdir = os.path.join(lib_dir, "translations")
    for fn in (f"{stem}.zh.md", f"{stem}.zh.md.part.json", f"{stem}.anchors.json", f"{stem}.bilingual.json"):
        if os.path.isfile(os.path.join(tdir, fn)):
            out.setdefault("translation", []).append(f"translations/{fn}")
    adir = os.path.join(lib_dir, ".translations")
    ad_files = []
    for fn in (f"{stem}.compare-job.json", f"{stem}.compare-blocks.json", f"{stem}.zh.pdf"):
        if os.path.isfile(os.path.join(adir, fn)):
            ad_files.append(f".translations/{fn}")
    pat = re.compile(r"^" + re.escape(stem) + r"\.p\d+\.pdf$")
    if os.path.isdir(adir):
        for fn in sorted(os.listdir(adir)):
            if pat.match(fn) and os.path.isfile(os.path.join(adir, fn)):
                ad_files.append(f".translations/{fn}")
    if ad_files:
        out["compare"] = ad_files
    mrel = f".annotations/{stem}.json"
    if os.path.isfile(os.path.join(lib_dir, mrel)):
        out["marks"] = [mrel]
    return out


def _member_summary(lib_dir: str, e: dict) -> dict:
    fn = e.get("file") or ""
    stem = os.path.splitext(fn)[0]
    sc = _sidecar_files(lib_dir, stem)
    marks_cnt = 0
    if sc.get("marks"):
        d = _read_json(os.path.join(lib_dir, sc["marks"][0])) or {}
        marks_cnt = len(d.get("marks") or []) if isinstance(d, dict) else 0
    full = os.path.join(lib_dir, fn)
    return {
        "file": fn,
        "title": e.get("title") or "",
        "journal": e.get("journal") or "",
        "year": e.get("year") or "",
        "doi": e.get("doi") or "",
        "size": e.get("size") or 0,
        "sha256": e.get("sha256") or "",
        "on_disk": os.path.isfile(full),
        "summary_done": bool(e.get("summary_done")),
        "knowledge_done": bool(e.get("knowledge_done")),
        "kb_done": bool(e.get("kb_done")),
        "translated": bool(e.get("translated")),
        "journal_verified": bool(e.get("journal_verified")),
        "entry_type": e.get("entry_type") or "",
        "is_supplement": bool(e.get("is_supplement")),
        "marks_count": marks_cnt,
        "sidecar_kinds": sorted(sc.keys()),
    }


def _target_score(m: dict) -> tuple:
    """推荐保留目标打分：成果多、有批注、元数据可信完整优先；同分避开 _N 副本与纯 DOI 文件名。"""
    s = 0
    s += 50 if m["knowledge_done"] else (10 if m["kb_done"] else 0)
    s += 40 if m["summary_done"] else 0
    s += 20 if m["translated"] else 0
    s += min(20, m["marks_count"] * 3)
    s += 10 if m["journal_verified"] else 0
    s += 15 if len(str(m.get("title") or "")) >= 20 else 0
    s += 5 if m["on_disk"] else -1000
    fn = m["file"]
    if re.search(r"_\d+\.pdf$", fn, re.IGNORECASE):
        s -= 8
    if re.match(r"^10\.\d+_", fn):
        s -= 4
    return (s, -len(fn))


def _suggest_clean_for_item(lib_dir: str, e: dict) -> dict | None:
    """识别类似「补充图被错配到 PeerJ supp DOI」的条目，给出可确认的字段清理建议。"""
    LL = _ll()
    doi = LL.canon_doi(e.get("doi"))
    # 幂等根守卫：DOI 已清空（如清理后或本来就无 DOI 的本地补充材料）绝不再报“错配 DOI”
    if not doi:
        return None
    title = str(e.get("title") or "")
    fn = e.get("file") or ""
    is_supp_d = LL.is_supplement_doi(doi)
    fn_prefix = ""
    m = re.match(r"^(10\.\d{4,9})_", fn, re.IGNORECASE)
    if m:
        fn_prefix = m.group(1).lower()
    doi_prefix = doi.split("/", 1)[0].lower() if "/" in doi else ""
    prefix_mismatch = bool(fn_prefix and doi_prefix and fn_prefix != doi_prefix)
    generic_t = LL._is_generic_title(title) or bool(
        re.match(r"^fig(?:ure)?\.?\s*s\d+\s*[:：]\s*supplementary\s+figure$", title.strip(), re.IGNORECASE))
    looks_supp_t = LL._looks_like_supplement_title(title)
    issue = ""
    if (is_supp_d or e.get("is_supplement")) and (generic_t or looks_supp_t or prefix_mismatch):
        issue = "supplement_or_mismatched_doi"
    elif is_supp_d and prefix_mismatch:
        issue = "supplement_doi_on_mismatched_prefix"
    if not issue:
        return None

    new_title = title if (title and not generic_t and not looks_supp_t and len(title) >= 40) else ""
    full_pdf = os.path.join(lib_dir, fn)
    if os.path.isfile(full_pdf):
        guess = (LL._pdf_title_guess(full_pdf) or title).strip()
        txt = LL._pdf_text(full_pdf, pages=2)
        lines = [ln.strip() for ln in (txt or "").splitlines() if ln.strip()]
        caption = ""
        start_idx = 0
        for k, ln0 in enumerate(lines):
            l0 = ln0.lower()
            if l0 == (guess or "").lower() or l0.startswith("supplementary figure"):
                start_idx = k + 1  # 从最后一次图标题之后找图注，跳过第 1 页图形坐标轴文字
        for idx_ln, ln in enumerate(lines[start_idx:], start=start_idx):
            low_ln = ln.lower()
            if re.fullmatch(r"[a-eA-E0-9 (),.\-]{1,12}", ln):
                continue
            # PDF 图注常被硬换行：取标题下第一条 ≥4 词的说明行作句首，小写续行拼到第一个句号
            if len(ln.split()) >= 4 and ln[0].isalpha() and not low_ln.startswith(("doi", "http")):
                cap_parts = [ln]
                for nxt in lines[idx_ln + 1:]:
                    if "." in cap_parts[-1]:
                        break
                    if nxt[:1].islower() and not nxt.lower().startswith(("doi", "http")):
                        cap_parts.append(nxt)
                    else:
                        break
                joined = " ".join(cap_parts)
                if "." in joined:
                    joined = joined.split(".", 1)[0] + "."
                caption = joined[:180].rsplit(" ", 1)[0] if len(joined) > 180 else joined
                break
        if guess and LL._is_generic_title(guess) and caption:
            new_title = f"{guess}: {caption}"[:220]
        elif not new_title and guess:
            new_title = guess
    if not new_title:
        new_title = os.path.splitext(fn)[0]
    is_supp = bool(is_supp_d or looks_supp_t or e.get("is_supplement"))
    fields = {
        "title": new_title,
        "doi": "",
        "url": "",
        "journal": "待定",
        "journal_verified": False,
        "journal_source": "unverified",
        "entry_type": "supplement" if is_supp else (e.get("entry_type") or "article"),
        "is_supplement": is_supp,
    }
    return {
        "file": fn, "issue": issue,
        "current": {"title": title, "doi": doi, "journal": e.get("journal") or ""},
        "fields": fields,
        "reason": "补充材料/通用图号条目被错配了其他文献的 DOI，建议清除错误 DOI 并标为补充材料（PDF 保留不删）",
    }


def scan_library_health() -> dict:
    """只读扫描文献库健康状态（不写任何文件、不发外部网络请求）。"""
    LL = _ll()
    lib_dir = _root()
    os.makedirs(lib_dir, exist_ok=True)
    idx_path = os.path.join(lib_dir, ".pdf_index.json")
    try:
        index = LL._load_index(idx_path) if os.path.isfile(idx_path) else []
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if not isinstance(index, list):
        return {"ok": False, "error": ".pdf_index.json 根节点不是数组"}

    entries = [e for e in index if isinstance(e, dict) and e.get("file")]
    by_file = {}
    file_collisions = []
    for e in entries:
        if e["file"] in by_file:
            file_collisions.append(e["file"])
        by_file[e["file"]] = e

    sha_cache = {}
    for e in entries:
        sh = str(e.get("sha256") or "").strip()
        if not sh:
            p = os.path.join(lib_dir, e["file"])
            if os.path.isfile(p):
                sh = LL._sha256_of(p)
        if sh:
            sha_cache.setdefault(sh, []).append(e["file"])

    disk_pdfs = []
    for name in sorted(os.listdir(lib_dir)):
        if name.startswith(".") or not name.lower().endswith(".pdf"):
            continue
        if os.path.isfile(os.path.join(lib_dir, name)):
            disk_pdfs.append(name)
    orphans = []
    seen_orphan_sha = {}
    for name in disk_pdfs:
        if name in by_file:
            continue
        full = os.path.join(lib_dir, name)
        sha = LL._sha256_of(full)
        dup_of = ""
        kind = "unindexed_pdf"
        if sha and sha in sha_cache:
            dup_of = sha_cache[sha][0]
            kind = "duplicate_copy"
        elif sha and sha in seen_orphan_sha:
            dup_of = seen_orphan_sha[sha]
            kind = "duplicate_copy"
        elif sha:
            seen_orphan_sha[sha] = name
        orphans.append({
            "file": name,
            "size": os.path.getsize(full),
            "sha256": sha,
            "kind": kind,
            "duplicate_of": dup_of,
            "suggested_action": "archive" if kind == "duplicate_copy" else "adopt",
        })

    # 并查集：只有 sha256 相同或主文规范化 DOI 相同才连边（强证据重复），天然产出连通分量
    parent = {e["file"]: e["file"] for e in entries}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    buckets = {}
    for e in entries:
        fn = e["file"]
        sh = str(e.get("sha256") or "").strip()
        if sh:
            buckets.setdefault(("sha256", sh), []).append(fn)
        md = "" if e.get("is_supplement") else LL._is_main_doi(e.get("doi"))
        if md:
            buckets.setdefault(("doi", md), []).append(fn)
    for (_kind, _val), fns in buckets.items():
        for other in fns[1:]:
            union(fns[0], other)

    comps = {}
    for e in entries:
        comps.setdefault(find(e["file"]), []).append(e["file"])

    duplicate_groups, dup_file_to_root = [], {}
    for root_id, fns in comps.items():
        if len(fns) < 2:
            continue
        members = [_member_summary(lib_dir, by_file[f]) for f in fns]
        members.sort(key=_target_score, reverse=True)
        reasons = []
        for kind, val in buckets:
            hit = [f for f in fns if f in buckets[(kind, val)]]
            if len(hit) >= 2 and kind not in reasons:
                reasons.append(kind)
        dois = sorted({LL.canon_doi(m["doi"]) for m in members
                       if m["doi"] and not m["is_supplement"] and LL.canon_doi(m["doi"])})
        gid = "g_" + hashlib.sha1("|".join(sorted(fns)).encode("utf-8")).hexdigest()[:10]
        for f in fns:
            dup_file_to_root[f] = root_id
        duplicate_groups.append({
            "gid": gid,
            "reasons": sorted(reasons),
            "recommended_target": members[0]["file"],
            "mixed_dois": len(dois) > 1,
            "members": members,
        })
    duplicate_groups.sort(key=lambda g: (-len(g["members"]), g["gid"]))

    # 疑似同题（规范化标题一致但不在同一强重复连通分量里）
    title_buckets = {}
    for e in entries:
        if e.get("is_supplement"):
            continue
        tk = LL._norm_title_key(e.get("title"))
        if len(tk) >= 18 and not LL._is_generic_title(e.get("title")):
            title_buckets.setdefault(tk, []).append(e["file"])
    suspect_groups, seen_suspect_sets = [], set()
    for _tk, fns in title_buckets.items():
        fns = sorted(set(fns))
        if len(fns) < 2:
            continue
        roots = {dup_file_to_root.get(f, f) for f in fns}
        if len(roots) == 1 and all(f in dup_file_to_root for f in fns):
            continue
        key_sig = tuple(fns)
        if key_sig in seen_suspect_sets:
            continue
        seen_suspect_sets.add(key_sig)
        members = [_member_summary(lib_dir, by_file[f]) for f in fns]
        members.sort(key=_target_score, reverse=True)
        dois = sorted({LL.canon_doi(m["doi"]) for m in members if m["doi"]})
        has_preprint = any(
            (LL.canon_doi(m["doi"]) or "").startswith("10.1101/")
            or m.get("entry_type") == "preprint"
            or "biorxiv" in (m.get("journal") or "").lower()
            or "medrxiv" in (m.get("journal") or "").lower()
            for m in members
        )
        if len(dois) > 1:
            hint = "DOI 不同，可能是预印本与正式发表版本（也可能同名不同文）；默认不自动合并"
        else:
            hint = "规范化标题相同，请确认是同一篇文献后再合并"
        if has_preprint and len(dois) > 1:
            hint += "（含预印本来源）"
        suspect_groups.append({
            "gid": "s_" + hashlib.sha1("|".join(key_sig).encode("utf-8")).hexdigest()[:10],
            "reason": "title",
            "dois_distinct": len(dois) > 1,
            "has_preprint": has_preprint,
            "hint": hint,
            "recommended_target": members[0]["file"],
            "members": members,
        })

    missing_files = [m for m in (_member_summary(lib_dir, e) for e in entries) if not m["on_disk"]]
    suspect_metadata = []
    for e in entries:
        try:
            sm = _suggest_clean_for_item(lib_dir, e)
            if sm:
                suspect_metadata.append(sm)
        except Exception as ex:
            logger.debug(f"suspect metadata check failed for {e.get('file')}: {ex}")

    return {
        "ok": True,
        "library_dir": lib_dir.replace("\\", "/"),
        "index_count": len(entries),
        "disk_pdf_count": len(disk_pdfs),
        "duplicate_groups": duplicate_groups,
        "suspect_groups": suspect_groups,
        "orphans": orphans,
        "missing_files": missing_files,
        "suspect_metadata": suspect_metadata,
        "index_file_collisions": sorted(set(file_collisions)),
        "summary": {
            "duplicate_groups": len(duplicate_groups),
            "duplicate_extra_files": sum(len(g["members"]) - 1 for g in duplicate_groups),
            "suspect_groups": len(suspect_groups),
            "orphans": len(orphans),
            "duplicate_copy_orphans": sum(1 for o in orphans if o["kind"] == "duplicate_copy"),
            "unindexed_orphans": sum(1 for o in orphans if o["kind"] == "unindexed_pdf"),
            "missing_files": len(missing_files),
            "suspect_metadata": len(suspect_metadata),
        },
    }


class _BatchContext:
    """单批修复的执行上下文：文件级原样备份、created_files 记录、manifest 即时持久化。"""

    def __init__(self, lib_dir: str, batch_id: str):
        self.lib_dir = os.path.abspath(lib_dir)
        self.batch_id = batch_id
        self.trash_dir = os.path.join(self.lib_dir, ".trash", batch_id)
        self.manifest_path = os.path.join(self.trash_dir, "manifest.json")
        self.manifest = {
            "schema": "memomics.lit-dedup-batch.v1",
            "batch_id": batch_id,
            "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "restored": False,
            "backed_up_files": {},      # lib 相对路径 -> trash 内备份路径
            "created_files": [],        # 本批次新建、原不存在的 lib 相对路径
            "merged_groups": [],        # {target, target_before_fields, added_mark_ids, sources:[{entry, pdf_trash_rel}]}
            "adopted_files": [],        # 本批次新登记入索引的孤儿 file
            "cleaned_items": [],        # {file, before_fields}
            "archived_orphan_moves": [],  # {from, trash_rel}
            "actions_done": [],
        }
        self._lock = threading.Lock()
        os.makedirs(self.trash_dir, exist_ok=True)
        idx_src = os.path.join(self.lib_dir, ".pdf_index.json")
        if os.path.isfile(idx_src):
            bdir = os.path.join(self.lib_dir, ".backups")
            os.makedirs(bdir, exist_ok=True)
            shutil.copy2(idx_src, os.path.join(bdir, f".pdf_index.json.{batch_id}.bak"))
            os.makedirs(os.path.join(self.trash_dir, "index"), exist_ok=True)
            shutil.copy2(idx_src, os.path.join(self.trash_dir, "index", "pdf_index.before.json"))
        self.save()

    def _abs(self, lib_rel: str) -> str:
        return _inside_root(self.lib_dir, lib_rel)

    def save(self):
        with self._lock:
            _atomic_json(self.manifest_path, self.manifest)

    def backup_before_change(self, lib_rel: str):
        """在修改 lib_rel 指向的现有文件前备份到 trash；若原不存在则登记 created_files。"""
        lib_rel = lib_rel.replace("\\", "/").lstrip("/")
        full = self._abs(lib_rel)
        if lib_rel == ".pdf_index.json":
            return
        if os.path.isfile(full):
            if lib_rel not in self.manifest["backed_up_files"]:
                rel_bak = f"backup/{lib_rel}"
                dst = os.path.join(self.trash_dir, rel_bak.replace("/", os.sep))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(full, dst)
                self.manifest["backed_up_files"][lib_rel] = rel_bak
                self.save()
        else:
            if (lib_rel not in self.manifest["created_files"]
                    and lib_rel not in self.manifest["backed_up_files"]):
                self.manifest["created_files"].append(lib_rel)
                self.save()

    def move_src_sidecar_to_trash(self, src_lib_rel: str) -> str:
        """把源旁路原件移入 trash/source_sidecars/<原相对路径> 留存（备份与清理合一，可回滚）。"""
        src_lib_rel = src_lib_rel.replace("\\", "/")
        full = self._abs(src_lib_rel)
        if not os.path.isfile(full):
            return ""
        rel_backup = f"source_sidecars/{src_lib_rel}"
        dst_bak = os.path.join(self.trash_dir, rel_backup.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst_bak), exist_ok=True)
        if os.path.exists(dst_bak):
            dst_bak = dst_bak + ".dup-" + uuid.uuid4().hex[:6]
        shutil.move(full, dst_bak)
        return os.path.relpath(dst_bak, self.trash_dir).replace("\\", "/")

    def move_and_copy_sidecar_to_target(self, src_lib_rel: str, dst_lib_rel: str) -> bool:
        """把源旁路移入 trash 备份区；若目标旁路不存在则复制一份到目标 stem 位置。返回是否放入了目标。"""
        src_lib_rel = src_lib_rel.replace("\\", "/")
        dst_lib_rel = dst_lib_rel.replace("\\", "/")
        src_abs, dst_abs = self._abs(src_lib_rel), self._abs(dst_lib_rel)
        if not os.path.isfile(src_abs):
            return False
        rel_backup = self.move_src_sidecar_to_trash(src_lib_rel)
        src_in_trash = os.path.join(self.trash_dir, rel_backup.replace("/", os.sep))
        if os.path.isfile(dst_abs):
            return False  # 目标已有该旁路，保留目标版本；源原件已在 trash 留存
        self.backup_before_change(dst_lib_rel)  # 登记 created_files（目标原本不存在）
        os.makedirs(os.path.dirname(dst_abs), exist_ok=True)
        shutil.copy2(src_in_trash, dst_abs)
        return True

    def park_created_since(self, start_index: int):
        """回滚单源失败时，把本步骤刚为 target 新建的旁路移入 rollback_parked 并从 created_files 撤除。"""
        new_items = self.manifest["created_files"][start_index:]
        self.manifest["created_files"] = self.manifest["created_files"][:start_index]
        for rel in new_items:
            abs_p = self._abs(rel)
            if os.path.isfile(abs_p):
                dst = os.path.join(self.trash_dir, "rollback_parked", rel.replace("/", os.sep))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                try:
                    shutil.move(abs_p, dst)
                except OSError:
                    pass
        self.save()


def _mark_signature(m: dict) -> tuple:
    rects = tuple(sorted(
        (round(float(r.get("x") or 0), 4), round(float(r.get("y") or 0), 4),
         round(float(r.get("w") or 0), 4), round(float(r.get("h") or 0), 4))
        for r in (m.get("rects") or []) if isinstance(r, dict)
    ))
    q = str(m.get("quote") or "").strip()
    if not q and not rects:
        q = str(m.get("comment") or "").strip()
    return (int(m.get("page") or 0), str(m.get("kind") or ""), q[:500], rects)


def _merge_marks_file(ctx: _BatchContext, tgt_rel: str, src_rel: str, tgt_file: str, tgt_sha: str,
                      tgt_pages: int, stats: dict) -> list:
    """只向目标追加不重复的新批注（绝不改动目标原有批注字段，保证回滚=纯删新增 id 严格对称）。"""
    tgt_path, src_path = ctx._abs(tgt_rel), ctx._abs(src_rel)
    src_data = _read_json(src_path) or {}
    src_marks = [m for m in (src_data.get("marks") or []) if isinstance(m, dict)] if isinstance(src_data, dict) else []
    added_ids = []
    if not src_marks:
        ctx.move_src_sidecar_to_trash(src_rel)
        return added_ids

    ctx.backup_before_change(tgt_rel)
    with _marks_lock(tgt_path):
        tgt_data = _read_json(tgt_path) if os.path.isfile(tgt_path) else None
        if not isinstance(tgt_data, dict):
            tgt_data = {"schema": "memomics.paper-marks.v1", "pdf": tgt_file, "sha256": tgt_sha,
                        "revision": 0, "updated": "", "marks": []}
        marks = [m for m in (tgt_data.get("marks") or []) if isinstance(m, dict)]
        existing_sigs = {_mark_signature(m) for m in marks}
        existing_ids = {str(m.get("id") or "") for m in marks}
        for m in src_marks:
            try:
                pg = int(m.get("page") or 0)
            except (TypeError, ValueError):
                pg = 0
            if tgt_pages and pg > tgt_pages:
                stats["skipped_marks_out_of_range"] = stats.get("skipped_marks_out_of_range", 0) + 1
                continue
            sig = _mark_signature(m)
            if sig in existing_sigs:
                continue
            item = copy.deepcopy(m)
            item.pop("pdf", None)
            mid = str(item.get("id") or "").strip()
            if not mid or mid in existing_ids:
                mid = "mk_" + uuid.uuid4().hex[:10]
                while mid in existing_ids:
                    mid = "mk_" + uuid.uuid4().hex[:10]
                item["id"] = mid
            existing_ids.add(mid)
            existing_sigs.add(sig)
            marks.append(item)
            added_ids.append(mid)
            stats["marks_added"] = stats.get("marks_added", 0) + 1
        if added_ids or tgt_data.get("sha256") != tgt_sha:
            tgt_data.update({
                "schema": "memomics.paper-marks.v1",
                "pdf": tgt_file,
                "sha256": tgt_sha or tgt_data.get("sha256") or "",
                "revision": int(tgt_data.get("revision") or 0) + 1,
                "updated": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "marks": marks,
            })
            _atomic_json(tgt_path, tgt_data)
    ctx.move_src_sidecar_to_trash(src_rel)
    return added_ids


def _merge_sidecars_for_source(ctx: _BatchContext, tgt_entry: dict, src_entry: dict,
                               group_rec: dict, stats: dict) -> dict:
    """迁移单个源条目的旁路产物（不覆盖目标已有成果），返回 target_entry 应合并的字段补丁。"""
    LL = _ll()
    tgt_file, src_file = tgt_entry["file"], src_entry["file"]
    tgt_stem, src_stem = os.path.splitext(tgt_file)[0], os.path.splitext(src_file)[0]
    patch = {}
    src_sc = _sidecar_files(ctx.lib_dir, src_stem)

    for kind in ("markdown", "summary", "knowledge", "notes"):
        for rel in src_sc.get(kind) or []:
            sub = rel.split("/", 1)[0]
            dst_rel = f"{sub}/{tgt_stem}.md"
            ctx.move_and_copy_sidecar_to_target(rel, dst_rel)

    zh_migrated = False
    for rel in src_sc.get("translation") or []:
        fn = os.path.basename(rel)
        suffix = fn[len(src_stem):]
        dst_rel = f"translations/{tgt_stem}{suffix}"
        if ctx.move_and_copy_sidecar_to_target(rel, dst_rel) and suffix == ".zh.md":
            zh_migrated = True
    if (zh_migrated or os.path.isfile(os.path.join(ctx.lib_dir, "translations", f"{tgt_stem}.zh.md"))) \
            and not tgt_entry.get("translated") and src_entry.get("translated"):
        patch["translated"] = True
        if src_entry.get("translation_blocks"):
            patch["translation_blocks"] = src_entry["translation_blocks"]

    cmp_rels = src_sc.get("compare") or []
    if cmp_rels:
        tgt_blocks_abs = os.path.join(ctx.lib_dir, ".translations", f"{tgt_stem}.compare-blocks.json")
        if not os.path.isfile(tgt_blocks_abs):
            for rel in cmp_rels:
                fn = os.path.basename(rel)
                suffix = fn[len(src_stem):]
                ctx.move_and_copy_sidecar_to_target(rel, f".translations/{tgt_stem}{suffix}")
            for rel in cmp_rels:
                suffix = os.path.basename(rel)[len(src_stem):]
                if suffix in (".compare-blocks.json", ".compare-job.json"):
                    p = os.path.join(ctx.lib_dir, ".translations", f"{tgt_stem}{suffix}")
                    d = _read_json(p)
                    if isinstance(d, dict):
                        d["pdf"] = tgt_file
                        if suffix == ".compare-job.json":
                            d["path"] = tgt_file
                            if d.get("pdf_rel"):
                                d["pdf_rel"] = f".translations/{tgt_stem}.zh.pdf"
                        _atomic_json(p, d)
            if src_entry.get("translated") and not tgt_entry.get("translated"):
                patch["translated"] = True
        else:
            for rel in cmp_rels:
                ctx.move_src_sidecar_to_trash(rel)

    src_marks_rel = f".annotations/{src_stem}.json"
    if os.path.isfile(os.path.join(ctx.lib_dir, src_marks_rel)):
        tgt_pages = _pdf_pages(os.path.join(ctx.lib_dir, tgt_file))
        added_ids = _merge_marks_file(
            ctx, f".annotations/{tgt_stem}.json", src_marks_rel, tgt_file,
            str(tgt_entry.get("sha256") or ""), tgt_pages, stats,
        )
        if added_ids:
            group_rec.setdefault("added_mark_ids", []).extend(added_ids)

    tmp_view = dict(tgt_entry)
    LL._fill_entry_missing_from_meta(tmp_view, src_entry)
    for k in ("title", "journal", "journal_verified", "journal_source", "authors", "year",
              "doi", "url", "volume", "issue", "pages", "pmid", "entry_type", "is_supplement"):
        if tmp_view.get(k) != tgt_entry.get(k):
            patch[k] = tmp_view.get(k)
    if not tgt_entry.get("summary_done") and src_entry.get("summary_done") and src_entry.get("summary"):
        s_copy = copy.deepcopy(src_entry["summary"])
        if isinstance(s_copy, dict):
            s_copy["markdown_file"] = f"papers/summaries/{tgt_stem}.md"
        patch["summary"] = s_copy
        patch["summary_done"] = True
    if not tgt_entry.get("knowledge_done") and src_entry.get("knowledge"):
        patch["knowledge"] = copy.deepcopy(src_entry["knowledge"])
        patch["knowledge_done"] = bool(src_entry.get("knowledge_done") or src_entry.get("kb_done"))
        if src_entry.get("knowledge_extracted_at"):
            patch["knowledge_extracted_at"] = src_entry["knowledge_extracted_at"]
        if src_entry.get("kb_done") or src_entry.get("kb_written_count"):
            patch["kb_done"] = True
            patch["kb_written_count"] = src_entry.get("kb_written_count") or 0

    src_paths = [src_entry.get("imported_from") or src_file]
    src_paths.extend(src_entry.get("also_imported_from") or [])
    merged_paths = list(tgt_entry.get("also_imported_from") or [])
    for sp in src_paths:
        if sp and sp not in merged_paths and sp != tgt_entry.get("imported_from"):
            merged_paths.append(sp)
    patch["also_imported_from"] = merged_paths[:50]
    mf = list(tgt_entry.get("merged_from_files") or [])
    if src_file not in mf:
        mf.append(src_file)
    patch["merged_from_files"] = mf
    return patch


def _invalidate_caches_for(files: list):
    lib_dir = _root()
    fn_set = set(files)
    try:
        from webui import lit_layout
        for k in list(getattr(lit_layout, "_CACHE", {}).keys()):
            if os.path.basename(str(k)) in fn_set:
                lit_layout._CACHE.pop(k, None)
    except Exception:
        pass
    try:
        from webui import lit_compare_job
        with lit_compare_job._LOCK:
            for f in files:
                lit_compare_job._JOBS.pop(os.path.join(lib_dir, f), None)
    except Exception:
        pass


def _exec_merge(target_file: str, source_files: list, ctx: _BatchContext) -> dict:
    LL = _ll()
    idx_path = os.path.join(ctx.lib_dir, ".pdf_index.json")
    target_file = _safe_pdf_name(target_file)
    clean_sources = []
    for sf in source_files or []:
        sf = _safe_pdf_name(sf)
        if sf != target_file and sf not in clean_sources:
            clean_sources.append(sf)
    if not clean_sources:
        return {"op": "merge", "target": target_file, "ok": False, "error": "没有可合并的源条目"}

    cur_idx = LL._load_index(idx_path)
    by_file = {e.get("file"): e for e in (cur_idx or []) if isinstance(e, dict) and e.get("file")}
    if target_file not in by_file:
        return {"op": "merge", "target": target_file, "ok": False, "error": f"目标条目不在索引中: {target_file}"}

    tgt_now = by_file[target_file]
    group_rec = {
        "target": target_file,
        "target_before_fields": {
            k: ({"__absent__": True} if k not in tgt_now else copy.deepcopy(tgt_now[k]))
            for k in _MERGE_TRACKED_FIELDS
        },
        "added_mark_ids": [],
        "sources": [],
    }
    stats = {"marks_added": 0, "skipped_marks_out_of_range": 0}
    committed_sources, failed_sources = [], []

    for sf in clean_sources:
        cur_idx = LL._load_index(idx_path)
        by_file_now = {e.get("file"): e for e in (cur_idx or []) if isinstance(e, dict) and e.get("file")}
        if sf not in by_file_now or target_file not in by_file_now:
            failed_sources.append({"file": sf, "error": "源或目标已不在索引中"})
            continue
        src_entry = copy.deepcopy(by_file_now[sf])
        tgt_entry = copy.deepcopy(by_file_now[target_file])
        created_start = len(ctx.manifest["created_files"])
        added_ids_before = len(group_rec["added_mark_ids"])
        pdf_trash_rel = ""
        try:
            # A. 迁移旁路（内部把源原件移入 trash/source_sidecars，源原件全程留底）
            src_patch = _merge_sidecars_for_source(ctx, tgt_entry, src_entry, group_rec, stats)

            # B. 源 PDF 移入 .trash/<batch>/pdfs/
            src_pdf_abs = os.path.join(ctx.lib_dir, sf)
            tgt_pdf_abs = os.path.join(ctx.lib_dir, target_file)
            if os.path.isfile(src_pdf_abs):
                if os.path.realpath(src_pdf_abs) == os.path.realpath(tgt_pdf_abs):
                    raise RuntimeError(f"源与目标指向同一物理文件，拒绝合并: {sf}")
                dst_dir = os.path.join(ctx.trash_dir, "pdfs")
                os.makedirs(dst_dir, exist_ok=True)
                dst_pdf = os.path.join(dst_dir, sf)
                if os.path.exists(dst_pdf):
                    dst_pdf = os.path.join(
                        dst_dir, f"{os.path.splitext(sf)[0]}__{uuid.uuid4().hex[:6]}.pdf")
                shutil.move(src_pdf_abs, dst_pdf)
                pdf_trash_rel = os.path.relpath(dst_pdf, ctx.trash_dir).replace("\\", "/")

            # C. 锁内提交索引：把补缺 patch 合到最新 target，移除 source
            def _mut(idx):
                if not isinstance(idx, list):
                    return False
                t_hit = next((e for e in idx if isinstance(e, dict) and e.get("file") == target_file), None)
                if t_hit is None:
                    return False
                for k, v in src_patch.items():
                    if v is not None:
                        t_hit[k] = copy.deepcopy(v)
                if t_hit.get("possible_duplicate_of") in (sf, *clean_sources):
                    t_hit.pop("possible_duplicate_of", None)
                idx[:] = [e for e in idx if not (isinstance(e, dict) and e.get("file") == sf)]
                return True

            LL.update_index(_mut, path=idx_path, default=[])
            group_rec["sources"].append({"entry": src_entry, "pdf_trash_rel": pdf_trash_rel})
            committed_sources.append(sf)
            group_rec_copy = copy.deepcopy(group_rec)
            ctx.manifest["merged_groups"] = [g for g in ctx.manifest["merged_groups"]
                                             if g.get("target") != target_file] + [group_rec_copy]
            try:
                ctx.save()
            except Exception as se:
                logger.warning(f"manifest save failed (index already committed): {se}")
            _invalidate_caches_for([sf, target_file])
        except Exception as ex:
            logger.warning(f"merge source {sf} failed, rolling back this source: {ex}")
            # 只有索引尚未提交本源的更新时，才回滚本源文件与旁路改动（不影响已提交的前序源）
            idx_after = LL._load_index(idx_path)
            still_in_idx = any(isinstance(e, dict) and e.get("file") == sf
                               for e in (idx_after or []) if isinstance(e, dict))
            new_added_ids = group_rec["added_mark_ids"][added_ids_before:]
            _remove_target_added_marks(ctx, target_file, new_added_ids)
            group_rec["added_mark_ids"] = group_rec["added_mark_ids"][:added_ids_before]
            ctx.park_created_since(created_start)
            if still_in_idx and pdf_trash_rel:
                trash_pdf_abs = os.path.join(ctx.trash_dir, pdf_trash_rel.replace("/", os.sep))
                orig_pdf_abs = os.path.join(ctx.lib_dir, sf)
                if still_in_idx and os.path.isfile(trash_pdf_abs) and not os.path.isfile(orig_pdf_abs):
                    shutil.copy2(trash_pdf_abs, orig_pdf_abs)
            if still_in_idx:
                _restore_source_sidecars_from_trash(ctx, sf)
            try:
                ctx.save()
            except Exception:
                pass
            failed_sources.append({"file": sf, "error": str(ex)[:200]})

    return {
        "op": "merge", "target": target_file, "ok": bool(committed_sources),
        "merged_sources": committed_sources, "failed_sources": failed_sources,
        "stats": stats,
    }


def _restore_source_sidecars_from_trash(ctx: _BatchContext, src_file: str):
    src_stem = os.path.splitext(src_file)[0]
    root_dir = os.path.join(ctx.trash_dir, "source_sidecars")
    if not os.path.isdir(root_dir):
        return
    allowed_suffixes = (".zh.md.part.json", ".compare-blocks.json", ".compare-job.json",
                        ".bilingual.json", ".anchors.json", ".zh.pdf", ".zh.md", ".md", ".json")
    for root, _d, fns in os.walk(root_dir):
        for fn in fns:
            if not fn.startswith(src_stem + "."):
                continue
            rest = fn[len(src_stem):]
            base_rest = re.sub(r"\.dup-[0-9a-f]{6}$", "", rest)
            if base_rest not in allowed_suffixes and not re.fullmatch(r"\.p\d+\.pdf", base_rest):
                continue
            sub_rel = os.path.relpath(root, root_dir)
            # 仅恢复本类别的合法目录（防止 .md 后缀跨目录误恢复）
            if sub_rel == ".":
                continue
            orig_dir = _inside_root(ctx.lib_dir, sub_rel)
            orig_dst = os.path.join(orig_dir, src_stem + base_rest)
            if not os.path.isfile(orig_dst):
                os.makedirs(orig_dir, exist_ok=True)
                shutil.copy2(os.path.join(root, fn), orig_dst)


def _remove_target_added_marks(ctx: _BatchContext, target_file: str, added_ids: list):
    if not added_ids:
        return
    t_stem = os.path.splitext(target_file)[0]
    t_marks_path = os.path.join(ctx.lib_dir, ".annotations", f"{t_stem}.json")
    if not os.path.isfile(t_marks_path):
        return
    remove_set = set(added_ids)
    with _marks_lock(t_marks_path):
        cur_md = _read_json(t_marks_path) or {}
        if isinstance(cur_md, dict) and isinstance(cur_md.get("marks"), list):
            before_n = len(cur_md["marks"])
            cur_md["marks"] = [m for m in cur_md["marks"] if m.get("id") not in remove_set]
            if len(cur_md["marks"]) != before_n:
                cur_md["revision"] = int(cur_md.get("revision") or 0) + 1
                cur_md["updated"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
                _atomic_json(t_marks_path, cur_md)


def _exec_adopt_orphans(files: list, ctx: _BatchContext, imported_by: str = "orphan_adopt") -> dict:
    LL = _ll()
    lib_dir = ctx.lib_dir
    idx_path = os.path.join(lib_dir, ".pdf_index.json")
    adopted, skipped, errors = [], [], []
    for fn in files or []:
        try:
            fn = _safe_pdf_name(fn)
        except ValueError as e:
            errors.append({"file": str(fn), "error": str(e)})
            continue
        full = os.path.join(lib_dir, fn)
        if not os.path.isfile(full):
            skipped.append({"file": fn, "reason": "磁盘文件不存在"})
            continue
        sha = LL._sha256_of(full)
        size = os.path.getsize(full)
        text = LL._pdf_text(full, pages=2)
        try:
            meta = LL._crossref_meta_cached(full, text, full, content_sha=sha)
        except Exception as e:
            meta = {"title": os.path.splitext(fn)[0], "journal": "待定", "entry_type": "article"}
            logger.debug(f"adopt orphan metadata failed for {fn}: {e}")
        main_doi = "" if meta.get("is_supplement") else LL._is_main_doi(meta.get("doi"))
        info = {"done": False, "duplicate_of": ""}

        def _mut(idx):
            if not isinstance(idx, list):
                return False
            for e in idx:
                if not isinstance(e, dict):
                    continue
                if e.get("file") == fn:
                    info["duplicate_of"] = fn
                    return False
                if sha and e.get("sha256") == sha:
                    info["duplicate_of"] = e.get("file") or ""
                    return False
                if main_doi and not e.get("is_supplement") and LL._is_main_doi(e.get("doi")) == main_doi:
                    info["duplicate_of"] = e.get("file") or ""
                    LL._fill_entry_missing_from_meta(e, meta, full.replace("\\", "/"))
                    return True
            ent = LL._build_entry_from_meta(full, sha, size, full, meta, imported_by)
            ent["adopted_orphan"] = True
            info["entry"] = ent
            idx.append(ent)
            info["done"] = True
            return True

        try:
            LL.update_index(_mut, path=idx_path, default=[])
        except Exception as e:
            errors.append({"file": fn, "error": str(e)[:200]})
            continue
        if info["done"]:
            adopted.append(fn)
            ctx.manifest["adopted_files"].append(fn)
            ctx.save()
            LL._register_global_reference(info["entry"])
        elif info["duplicate_of"]:
            skipped.append({"file": fn, "reason": "哈希/DOI 命中已有条目，未重复建条目",
                            "matched_file": info["duplicate_of"]})
        else:
            skipped.append({"file": fn, "reason": "已在索引中"})
    ctx.manifest["actions_done"].append({"op": "adopt_orphans", "adopted": adopted})
    ctx.save()
    return {"op": "adopt_orphans", "ok": True, "adopted": adopted, "adopted_count": len(adopted),
            "skipped": skipped, "errors": errors}


def _exec_archive_orphans(files: list, ctx: _BatchContext) -> dict:
    lib_dir = ctx.lib_dir
    LL = _ll()
    cur_idx = LL._load_index(os.path.join(lib_dir, ".pdf_index.json"))
    indexed_names = {e.get("file") for e in (cur_idx or []) if isinstance(e, dict) and e.get("file")}
    archived, skipped, errors = [], [], []
    for fn in files or []:
        try:
            fn = _safe_pdf_name(fn)
        except ValueError as e:
            errors.append({"file": str(fn), "error": str(e)})
            continue
        if fn in indexed_names:
            # 防御红线：archive_orphans 绝不移动已入索引的 PDF
            skipped.append({"file": fn, "reason": "已入索引，不属于孤儿；如需合并请用 merge"})
            continue
        src_abs = os.path.join(lib_dir, fn)
        if not os.path.isfile(src_abs):
            skipped.append({"file": fn, "reason": "文件不存在"})
            continue
        dst_dir = os.path.join(ctx.trash_dir, "pdfs")
        os.makedirs(dst_dir, exist_ok=True)
        dst_pdf = os.path.join(dst_dir, fn)
        if os.path.exists(dst_pdf):
            dst_pdf = os.path.join(dst_dir, f"{os.path.splitext(fn)[0]}__{uuid.uuid4().hex[:6]}.pdf")
        try:
            shutil.move(src_abs, dst_pdf)
            ctx.manifest["archived_orphan_moves"].append({
                "from": fn,
                "trash_rel": os.path.relpath(dst_pdf, ctx.trash_dir).replace("\\", "/"),
            })
            ctx.save()
            archived.append(fn)
        except Exception as e:
            errors.append({"file": fn, "error": str(e)[:200]})
    ctx.manifest["actions_done"].append({"op": "archive_orphans", "archived": archived})
    ctx.save()
    return {"op": "archive_orphans", "ok": True, "archived": archived,
            "archived_count": len(archived), "skipped": skipped, "errors": errors}


def _exec_clean_metadata(file: str, fields: dict, ctx: _BatchContext) -> dict:
    LL = _ll()
    fn = _safe_pdf_name(file)
    clean = {k: v for k, v in (fields or {}).items() if k in _ALLOWED_CLEAN_FIELDS}
    if not clean:
        return {"op": "clean_metadata", "file": fn, "ok": False, "error": "无可修改的白名单字段"}
    if "doi" in clean:
        clean["doi"] = LL.canon_doi(clean["doi"]) or LL._clean_doi(str(clean["doi"] or ""))
        if not clean["doi"] and "url" not in clean:
            clean["url"] = ""
    before = {}
    done = {"ok": False}

    def _mut(idx):
        for e in idx if isinstance(idx, list) else []:
            if isinstance(e, dict) and e.get("file") == fn:
                for k, v in clean.items():
                    before[k] = {"__absent__": True} if k not in e else copy.deepcopy(e[k])
                    e[k] = v
                done["ok"] = True
                return True
        return False

    LL.update_index(_mut, path=os.path.join(ctx.lib_dir, ".pdf_index.json"), default=[])
    if not done["ok"]:
        return {"op": "clean_metadata", "file": fn, "ok": False, "error": "条目不在索引中"}
    ctx.manifest["cleaned_items"].append({
        "file": fn,
        "before_fields": before,
    })
    ctx.manifest["actions_done"].append({"op": "clean_metadata", "file": fn})
    ctx.save()
    return {"op": "clean_metadata", "file": fn, "ok": True, "applied_fields": sorted(clean.keys())}


def _validate_and_plan_actions(actions: list) -> tuple:
    norm, errors = [], []
    for i, a in enumerate(actions or []):
        if not isinstance(a, dict):
            errors.append({"index": i, "error": "action 必须是对象"})
            continue
        op = str(a.get("op") or "").strip().lower()
        try:
            if op == "merge":
                tgt = _safe_pdf_name(a.get("target"))
                srcs = []
                for sf in (a.get("sources") or []):
                    sf = _safe_pdf_name(sf)
                    if sf != tgt and sf not in srcs:
                        srcs.append(sf)
                if not srcs:
                    errors.append({"index": i, "op": op, "error": "sources 为空或与 target 相同"})
                    continue
                norm.append({"op": "merge", "target": tgt, "sources": srcs})
            elif op in ("adopt_orphans", "archive_orphans"):
                fns = []
                for fn in (a.get("files") or []):
                    fn = _safe_pdf_name(fn)
                    if fn not in fns:
                        fns.append(fn)
                norm.append({"op": op, "files": fns})
            elif op == "clean_metadata":
                fn = _safe_pdf_name(a.get("file"))
                fields = {k: v for k, v in (a.get("fields") or {}).items() if k in _ALLOWED_CLEAN_FIELDS}
                norm.append({"op": "clean_metadata", "file": fn, "fields": fields})
            else:
                errors.append({"index": i, "error": f"未知 op: {op!r}"})
        except ValueError as e:
            errors.append({"index": i, "op": op, "error": str(e)})
    return norm, errors


def build_auto_actions(scan: dict, merge_duplicates: bool = True, include_suspect_groups: bool = False,
                       suspect_target_overrides: dict | None = None,
                       adopt_orphans: bool = True, archive_duplicate_orphans: bool = True,
                       clean_suspect_metadata: bool = True) -> list:
    """根据只读 scan 结果构造推荐修复动作（供「一键按推荐修复」预览或后台任务实时执行）。"""
    actions = []
    overrides = suspect_target_overrides or {}
    handled = set()
    if merge_duplicates:
        for g in scan.get("duplicate_groups") or []:
            members = [m["file"] for m in (g.get("members") or []) if m.get("file")]
            if not members:
                continue
            tgt = g.get("recommended_target") or members[0]
            if tgt in handled:
                continue
            srcs = [f for f in members if f != tgt and f not in handled]
            if srcs:
                actions.append({"op": "merge", "target": tgt, "sources": srcs})
                handled.update([tgt] + srcs)
        if include_suspect_groups:
            for g in scan.get("suspect_groups") or []:
                members = [m["file"] for m in (g.get("members") or []) if m.get("file")]
                members = [f for f in members if f not in handled]
                if len(members) < 2:
                    continue
                tgt = overrides.get(g.get("gid")) or g.get("recommended_target") or members[0]
                if tgt not in members:
                    tgt = members[0]
                srcs = [f for f in members if f != tgt]
                actions.append({"op": "merge", "target": tgt, "sources": srcs})
                handled.update([tgt] + srcs)

    orphan_adopt = [o["file"] for o in (scan.get("orphans") or [])
                    if o.get("suggested_action") == "adopt" and o.get("file")]
    orphan_arch = [o["file"] for o in (scan.get("orphans") or [])
                   if o.get("suggested_action") == "archive" and o.get("file")]
    if archive_duplicate_orphans and orphan_arch:
        actions.append({"op": "archive_orphans", "files": orphan_arch})
    if adopt_orphans and orphan_adopt:
        actions.append({"op": "adopt_orphans", "files": orphan_adopt})
    if clean_suspect_metadata:
        for sm in scan.get("suspect_metadata") or []:
            if sm.get("file") and sm.get("fields"):
                actions.append({"op": "clean_metadata", "file": sm["file"], "fields": sm["fields"]})
    return actions


def apply_repairs(actions: list | None = None, dry_run: bool = False, progress_cb=None,
                  auto_opts: dict | None = None) -> dict:
    """执行或预演修复动作。dry_run=True 绝不改索引、不动文件、不建批次目录。"""
    _cb = progress_cb or (lambda *a, **k: None)
    lib_dir = _root()
    if auto_opts is not None and not actions:
        scan = scan_library_health()
        if not scan.get("ok"):
            return scan
        # 合并类动作默认只包含确定重复组；是否合并疑似同题/收孤儿由调用方显式开关决定
        actions = build_auto_actions(scan, **(auto_opts or {}))
    norm, errors = _validate_and_plan_actions(actions or [])

    if dry_run:
        LL = _ll()
        ip = os.path.join(lib_dir, ".pdf_index.json")
        idx = LL._load_index(ip) if os.path.isfile(ip) else []
        by_file = {e.get("file"): e for e in (idx or []) if isinstance(e, dict) and e.get("file")}
        planned = []
        for a in norm:
            item = dict(a)
            item["valid"] = True
            if a["op"] == "merge":
                missing = [f for f in [a["target"]] + a["sources"] if f not in by_file]
                if missing:
                    item["valid"] = False
                    item["error"] = f"条目不在索引中: {missing}"
                item["will_remove_index_entries"] = len(a["sources"])
            elif a["op"] in ("adopt_orphans", "archive_orphans"):
                already = [f for f in a["files"] if f in by_file]
                if a["op"] == "archive_orphans" and already:
                    item["note"] = f"其中 {len(already)} 个已入索引，执行时会自动跳过保护"
                item["files_count"] = len(a["files"])
            planned.append(item)
        return {"ok": len(errors) == 0 and all(p["valid"] for p in planned),
                "dry_run": True, "actions": planned, "validation_errors": errors, "count": len(planned)}

    with _MAINT_LOCK:
        batch_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
        ctx = _BatchContext(lib_dir, batch_id)
        results = []
        total = max(1, len(norm))
        for i, a in enumerate(norm):
            _cb("dedup", i, total, f"执行 {a['op']} ({i + 1}/{total})")
            try:
                if a["op"] == "merge":
                    r = _exec_merge(a["target"], a["sources"], ctx)
                elif a["op"] == "adopt_orphans":
                    r = _exec_adopt_orphans(a["files"], ctx)
                elif a["op"] == "archive_orphans":
                    r = _exec_archive_orphans(a["files"], ctx)
                elif a["op"] == "clean_metadata":
                    r = _exec_clean_metadata(a["file"], a["fields"], ctx)
                else:
                    r = {"op": a.get("op"), "ok": False, "error": "unsupported op"}
                results.append(r)
            except Exception as e:
                logger.exception("dedup action failed: %s", a)
                results.append({"op": a.get("op"), "ok": False, "error": str(e)[:300]})
            ctx.save()
        _cb("dedup", total, total, "完成")
        # 同步一次全局引用库 .bib/.ris（批量 upsert + 从 JSON 重建，一次写盘），消除旧 key 残留
        try:
            from memomics.bio_tools.reference_library import upsert_references_batch
            idx_now = _ll()._load_index(os.path.join(lib_dir, ".pdf_index.json"))
            upsert_references_batch(
                [e for e in (idx_now or []) if isinstance(e, dict)] if isinstance(idx_now, list) else [],
                global_lib=True,
            )
        except Exception as e:
            logger.debug(f"reference resync after dedup failed: {e}")

        after = scan_library_health()
        return {
            "ok": True, "dry_run": False, "batch_id": batch_id,
            "trash_dir": ctx.trash_dir.replace("\\", "/"),
            "actions": results, "validation_errors": errors,
            "summary_after": after.get("summary") if after.get("ok") else None,
            "index_count_after": after.get("index_count") if after.get("ok") else None,
            "disk_pdf_count_after": after.get("disk_pdf_count") if after.get("ok") else None,
        }


def _unpack_before(v):
    if isinstance(v, dict) and v.get("__absent__") is True and len(v) == 1:
        return _MISSING
    return v


def _restore_from_backup_subdir(lib_dir: str, ctx_dir: str, subname: str, only_rel_map: dict | None = None) -> int:
    """把 trash/<batch>/<subname>/ 下备份的文件复制回原相对路径（仅当原路径当前不存在）。返回恢复数。"""
    src_root = os.path.join(ctx_dir, subname)
    cnt = 0
    if not os.path.isdir(src_root):
        return cnt
    for root, _d, fns in os.walk(src_root):
        for fn in fns:
            full_src = os.path.join(root, fn)
            rel_under = os.path.relpath(full_src, src_root).replace("\\", "/")
            if ".dup-" in rel_under:
                rel_under = re.sub(r"\.dup-[0-9a-f]{6}$", "", rel_under)
            orig_abs = _inside_root(lib_dir, rel_under)
            if not os.path.isfile(orig_abs):
                os.makedirs(os.path.dirname(orig_abs), exist_ok=True)
                shutil.copy2(full_src, orig_abs)
                cnt += 1
    return cnt


def restore_batch(batch_id: str) -> dict:
    """按批次 manifest 精确回滚（不物理删除任何文件；幂等可重复调用）。"""
    LL = _ll()
    lib_dir = _root()
    batch_id = str(batch_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", batch_id):
        return {"ok": False, "error": "非法 batch_id"}
    ctx_dir = os.path.join(lib_dir, ".trash", batch_id)
    mpath = os.path.join(ctx_dir, "manifest.json")
    manifest = _read_json(mpath)
    if not isinstance(manifest, dict):
        return {"ok": False, "error": f"批次不存在或无 manifest: {batch_id}"}
    if manifest.get("restored"):
        return {"ok": True, "batch_id": batch_id, "already_restored": True}

    with _MAINT_LOCK:
        manifest = _read_json(mpath) or manifest
        if manifest.get("restored"):
            return {"ok": True, "batch_id": batch_id, "already_restored": True}
        notes = []

        # 1) 移除本批合并进目标批注文件的新增 mark（先处理，避免随后的 created_files park 干扰）
        for g in manifest.get("merged_groups") or []:
            t_stem = os.path.splitext(g.get("target") or "")[0]
            t_marks_rel = f".annotations/{t_stem}.json"
            # 若合并前目标批注文件不存在（在 created_files 中），第 2 步统一 park
            if t_marks_rel in (manifest.get("created_files") or []):
                continue
            added_ids = list(g.get("added_mark_ids") or [])
            if added_ids:
                t_marks_path = os.path.join(lib_dir, t_marks_rel.replace("/", os.sep))
                if os.path.isfile(t_marks_path):
                    with _marks_lock(t_marks_path):
                        cur_md = _read_json(t_marks_path) or {}
                        if isinstance(cur_md, dict) and isinstance(cur_md.get("marks"), list):
                            before_n = len(cur_md["marks"])
                            cur_md["marks"] = [m for m in cur_md["marks"] if m.get("id") not in set(added_ids)]
                            if len(cur_md["marks"]) != before_n:
                                cur_md["revision"] = int(cur_md.get("revision") or 0) + 1
                                cur_md["updated"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
                                _atomic_json(t_marks_path, cur_md)

        # 2) 把本批次新建（原不存在）的旁路文件移到 restore_parked/ 留存（不硬删）
        for rel in reversed(manifest.get("created_files") or []):
            try:
                abs_p = _inside_root(lib_dir, rel)
            except ValueError:
                continue
            if os.path.isfile(abs_p):
                dst = os.path.join(ctx_dir, "restore_parked", rel.replace("/", os.sep))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if not os.path.exists(dst):
                    try:
                        shutil.move(abs_p, dst)
                    except OSError as e:
                        notes.append(f"park {rel} failed: {e}")

        # 3) 恢复源旁路备份到原路径（仅当原路径不存在）
        restored_sidecars = _restore_from_backup_subdir(lib_dir, ctx_dir, "source_sidecars")
        # 注意：对因多源同名备份存在 .dup-xxxx 后缀的文件，_restore_from_backup_subdir 已按去后缀原名恢复

        # 4) 恢复被合并/归档移走的 PDF 回原路径（若原名已被占且非同一文件则另存恢复名）
        moved_pdf_records = []
        for g in manifest.get("merged_groups") or []:
            for srec in g.get("sources") or []:
                rel_t = srec.get("pdf_trash_rel") or ""
                orig_name = (srec.get("entry") or {}).get("file") or ""
                if rel_t and orig_name:
                    moved_pdf_records.append((orig_name, os.path.join(ctx_dir, rel_t.replace("/", os.sep))))
        for m in manifest.get("archived_orphan_moves") or []:
            rel_t = m.get("trash_rel") or ""
            orig_name = m.get("from") or ""
            if rel_t and orig_name:
                moved_pdf_records.append((orig_name, os.path.join(ctx_dir, rel_t.replace("/", os.sep))))

        restored_pdfs = {}
        for orig_name, trash_abs in moved_pdf_records:
            if not os.path.isfile(trash_abs):
                if os.path.isfile(os.path.join(lib_dir, orig_name)):
                    restored_pdfs[orig_name] = orig_name
                continue
            target_abs = os.path.join(lib_dir, orig_name)
            actual_name = orig_name
            if os.path.isfile(target_abs):
                # 原位置已有同名 PDF（可能用户之后重新导入了同名文件）→ 另存恢复名，绝不覆盖
                actual_name = f"{os.path.splitext(orig_name)[0]}.restored_{uuid.uuid4().hex[:4]}.pdf"
                target_abs = os.path.join(lib_dir, actual_name)
            shutil.copy2(trash_abs, target_abs)
            restored_pdfs[orig_name] = actual_name

        # 5) 结构化回滚索引（不整文件覆盖 .pdf_index.json，不丢回滚后的新导入）
        adopt_set = set(manifest.get("adopted_files") or [])

        def _mut(idx):
            if not isinstance(idx, list):
                return False
            idx[:] = [e for e in idx if not (isinstance(e, dict) and e.get("file") in adopt_set)]
            cur_files = {e.get("file") for e in idx if isinstance(e, dict) and e.get("file")}

            for g in manifest.get("merged_groups") or []:
                t_file = g.get("target")
                t_entry = next((e for e in idx if isinstance(e, dict) and e.get("file") == t_file), None)
                if t_entry is not None and isinstance(g.get("target_before_fields"), dict):
                    for k, wrapped in g["target_before_fields"].items():
                        bv = _unpack_before(wrapped)
                        # 批次后新跑出的成果（原字段为空、现在有值）保留不抹掉
                        if k in ("summary_done", "knowledge_done", "kb_done", "translated") and t_entry.get(k) and not bv:
                            continue
                        if k in ("summary", "knowledge") and t_entry.get(k) and not bv:
                            continue
                        if bv is _MISSING:
                            t_entry.pop(k, None)
                        else:
                            t_entry[k] = copy.deepcopy(bv)

            for ci in manifest.get("cleaned_items") or []:
                c_file = ci.get("file")
                t_entry = next((e for e in idx if isinstance(e, dict) and e.get("file") == c_file), None)
                if t_entry is not None:
                    for k, wrapped in (ci.get("before_fields") or {}).items():
                        bv = _unpack_before(wrapped)
                        if bv is _MISSING:
                            t_entry.pop(k, None)
                        else:
                            t_entry[k] = copy.deepcopy(bv)

            for g in manifest.get("merged_groups") or []:
                for srec in g.get("sources") or []:
                    se = copy.deepcopy(srec.get("entry") or {})
                    sf = se.get("file")
                    if not sf:
                        continue
                    if sf not in cur_files:
                        actual_name = restored_pdfs.get(sf, sf)
                        se["file"] = actual_name
                        se["path"] = os.path.join(lib_dir, actual_name).replace("\\", "/")
                        idx.append(se)
                        cur_files.add(actual_name)
            return True

        LL.update_index(_mut, path=os.path.join(lib_dir, ".pdf_index.json"), default=[])
        _invalidate_caches_for(list(restored_pdfs.keys()) + list(manifest.get("adopted_files") or []))

        manifest["restored"] = True
        manifest["restored_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        manifest["restore_notes"] = notes
        _atomic_json(mpath, manifest)
        after = scan_library_health()
        return {
            "ok": True, "batch_id": batch_id, "restored": True,
            "restored_pdfs": len(restored_pdfs), "restored_sidecars": restored_sidecars,
            "notes": notes,
            "summary_after": after.get("summary") if after.get("ok") else None,
            "index_count_after": after.get("index_count") if after.get("ok") else None,
            "disk_pdf_count_after": after.get("disk_pdf_count") if after.get("ok") else None,
        }


def list_batches(limit: int = 20) -> list:
    lib_dir = _root()
    tdir = os.path.join(lib_dir, ".trash")
    out = []
    if not os.path.isdir(tdir):
        return out
    for name in sorted(os.listdir(tdir), reverse=True):
        if name.startswith("."):
            continue
        m = _read_json(os.path.join(tdir, name, "manifest.json"))
        if not isinstance(m, dict):
            continue
        out.append({
            "batch_id": m.get("batch_id") or name,
            "created": m.get("created") or "",
            "restored": bool(m.get("restored")),
            "actions_done": len(m.get("actions_done") or []),
            "merged_groups": len(m.get("merged_groups") or []),
            "adopted_count": len(m.get("adopted_files") or []),
        })
        if len(out) >= limit:
            break
    return out


DEDUP_TOOL_SCHEMA = {
    "name": "literature_dedup_scan",
    "description": (
        "只读体检本地文献库：扫描确定重复组（同 sha256/同主文 DOI）、疑似同题组（标题相同但 DOI 不同，"
        "可能是预印本 vs 正式版）、未入索引的孤儿 PDF、磁盘缺失文件与疑似错配的补充材料 DOI。"
        "只返回报告，不修改任何文件或索引；用户确认合并请引导到文献库「🧹 体检去重」按钮操作（可回滚）。"
    ),
    "parameters": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}


def _register():
    try:
        from tools.registry import registry
        registry.register(
            name="literature_dedup_scan",
            toolset="memomics",
            schema=DEDUP_TOOL_SCHEMA,
            handler=lambda args, **kw: json.dumps(scan_library_health(), ensure_ascii=False, indent=2)[:28000],
            emoji="🧹",
            max_result_size_chars=30_000,
        )
    except Exception as e:
        logger.warning(f"literature_dedup_scan register failed: {e}")


_register()
