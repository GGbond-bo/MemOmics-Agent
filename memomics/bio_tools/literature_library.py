# -*- coding: utf-8 -*-
"""literature_library.py — 本地文献库：导入用户已有的 PDF + 元数据标识（批F，2026-08-16）。

用户问题：文献库"怎么算"——不只是 agent 自己下载的 PDF，用户自己下载好的文献也能导入。
本模块提供：
- import_pdfs(paths): 导入本地 PDF（文件或目录）到全局文献库 memomics_home/papers/
  - 自动提取元数据：DOI 正则 → Crossref 反查（期刊/文章名/作者/年份）
  - 标识字段：journal(期刊) / title(文章名) / authors / year / doi
    / downloaded_at(下载日期=原文件修改时间) / imported_at(导入时间) / sha256
  - 去重：同 sha256 或同 basename+size 跳过
  - 同步注册进全局引用库（BibTeX/RIS，save_reference global_lib）
- list_library(): 列出全部文献（用户导入 + agent 下载的 work/papers 索引合并）
"""
import contextlib
import copy
import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from memomics.bio_tools.evidence_chain import (
    LEVELS as _EVIDENCE_LEVELS,
    evidence_chain_stats as _evidence_chain_stats,
    normalize_conclusion as _normalize_conclusion_item,
    normalize_knowledge_evidence as _normalize_knowledge_evidence,
    validation_locator as _validation_locator,
    validation_text as _validation_text,
)

logger = logging.getLogger("memomics.literature_library")

DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b")
_DOI_PREFIX_RE = re.compile(r"^(?:(?:https?://)?(?:dx\.)?doi\.org/|doi\s*:\s*)", re.IGNORECASE)
_DOI_LABELED_RE = re.compile(
    r"(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)",
    re.IGNORECASE,
)
_DOI_JUNK = ("wileyonlinelibrary", "sciencedirect", "tandfonline", "onlinelibrary",
             "springer", "elsevier", "wiley", "logosociety", "societylogo",
             "logo", "academic", ".com", ".pdf", "pdf")
_CROSSREF_UA = {"User-Agent": "MemOmics-Library/1.1 (mailto:research@localhost)"}


def _clean_doi(raw: str) -> str:
    """清洗 PDF 文本里抓到的 DOI：去 doi: / doi.org 前缀、尾部标点与出版商水印。

    例: "10.1111/acel.70485WILEYlogoSocietylogo" → "10.1111/acel.70485"
    """
    s = (raw or "").strip()
    for _ in range(2):
        s = _DOI_PREFIX_RE.sub("", s).strip()
    s = s.rstrip(".,;)]}>\"'")
    while s:
        low = s.lower()
        cut = None
        for junk in _DOI_JUNK:
            i = low.find(junk)
            if i > 0 and (cut is None or i < cut):
                cut = i
        if cut is None:
            break
        s = s[:cut].rstrip(".,;-_/()[]")
    s = s.rstrip(".,;)]}>\"'")
    return s


def canon_doi(raw: str) -> str:
    """规范化 DOI（小写、无前缀、无水印），非法则返回空串。用于跨来源查重。"""
    s = _clean_doi(raw)
    if not s or not re.match(r"^10\.\d{4,9}/", s, re.IGNORECASE):
        return ""
    if any(ch.isspace() for ch in s):
        return ""
    return s.lower()


def is_supplement_doi(raw: str) -> bool:
    """判断 DOI 后缀是否是补充材料专用后缀（如 PeerJ 的 /supp-1）。"""
    c = canon_doi(raw)
    if not c or "/" not in c:
        return False
    suffix = c.split("/", 1)[1]
    return bool(re.search(r"(?:^|[._/\-])supp(?:l(?:ement(?:ary)?)?)?(?:$|[._/\-]|\d)", suffix))


def _raw_crossref_kind(item: dict):
    """从 Crossref work JSON 提取 (entry_type, is_supplement)。

    注意主论文的 relation 可能含 is-supplemented-by（指向它的补充材料），
    只有 is-supplement-to（本条是被补充对象指向主文的补充件）或 type=component 才算补充材料。
    """
    it = item or {}
    t = str(it.get("type") or "").strip().lower()
    st = str(it.get("subtype") or "").strip().lower()
    rel = it.get("relation") if isinstance(it.get("relation"), dict) else {}
    is_supp = bool(t == "component" or "supplement" in st or rel.get("is-supplement-to"))
    if is_supp:
        return "supplement", True
    if t == "posted-content" or "preprint" in st:
        return "preprint", False
    if t == "proceedings-article":
        return "inproceedings", False
    if t in ("journal-article", ""):
        return "article", False
    return t, False


_GENERIC_TITLE_PATTERNS = (
    r"^(?:supplementary|supplemental)\s+(?:figure|fig\.?|table|materials?|information|data)s?\s*\d*$",
    r"^(?:extended\s+data\s+)?(?:figure|fig\.?|table|scheme)\s+[sS]?\d+[a-z]?$",
    r"^(?:supplementary|supplemental)\s+information$",
    r"^(?:abstract|summary|introduction|graphical abstract)$",
)


def _looks_like_supplement_title(title: str) -> bool:
    t = re.sub(r"\s+", " ", str(title or "").strip().lower())
    if not t:
        return False
    if re.match(r"^(?:supplementary|supplemental|supplement)\b", t):
        return True
    if re.match(r"^fig(?:ure)?\.?\s*s\d+\b", t):
        return True
    return False


def _is_generic_title(title: str) -> bool:
    """标题是否为跨论文高度通用的图/表/标签文本——这类字符串绝不能拿去 Crossref 认领 DOI。

    实测事故：Supplementary Figure 1（22 字符）与 PeerJ 的 Figure S1: Supplementary Figure
    的 SequenceMatcher 相似度达 0.755，按书目检索会直接错配到别家论文的补充图 DOI。
    """
    t = re.sub(r"\s+", " ", str(title or "").strip().lower()).rstrip(".:")
    if not t:
        return True
    for pat in _GENERIC_TITLE_PATTERNS:
        if re.match(pat, t, re.IGNORECASE):
            return True
    alnum = [ch for ch in t if ch.isalnum()]
    return len(alnum) < 10


def _text_looks_like_supplement(text: str) -> bool:
    head = (text or "")[:500].lower()
    if not re.search(r"\bsupplement(?:ary|al)\s+(?:figure|table|information|material|appendix)\b", head):
        return False
    return "abstract" not in head and "introduction" not in head


def _candidate_dois(text: str, max_n: int = 6) -> list:
    """从文本按优先级提取候选 DOI：显式 doi:/doi.org 标注优先，其次正文出现顺序；去重。

    返回 [(clean_doi, canon_doi, is_supp_suffix), ...]。
    """
    raw_list = []
    t = text or ""
    for m in _DOI_LABELED_RE.finditer(t):
        raw_list.append((0, m.start(), m.group(1)))
    for m in DOI_RE.finditer(t):
        raw_list.append((1, m.start(), m.group(0)))
    raw_list.sort(key=lambda x: (x[0], x[1]))
    out, seen = [], set()
    for _, _, raw in raw_list:
        cd = _clean_doi(raw)
        nd = canon_doi(cd)
        if not nd or nd in seen:
            continue
        seen.add(nd)
        out.append((cd, nd, is_supplement_doi(nd)))
        if len(out) >= max_n:
            break
    return out


def _norm_title_key(title: str) -> str:
    return "".join(ch for ch in str(title or "").lower() if ch.isalnum())


def _library_dir() -> str:
    # 与 webui/lit_marks.papers_root() 保持一致：显式指定 papers 目录时优先用它。
    pd = os.environ.get("MEMOMICS_PAPERS_DIR", "")
    if pd:
        return os.path.abspath(pd)
    hh = os.environ.get("MEMOMICS_HOME", "")
    if hh:
        return os.path.join(hh, "papers")
    here = Path(__file__).resolve().parent.parent.parent
    return str(here / "memomics_home" / "papers")


def _index_file() -> str:
    return os.path.join(_library_dir(), ".pdf_index.json")


def _agent_papers_index() -> str:
    root = Path(__file__).resolve().parent.parent.parent
    return str(root / "work" / "papers" / ".pdf_index.json")


def _sha256_of(path: str) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
    except Exception:
        return ""
    return h.hexdigest()


def _pdf_text(path: str, pages: int = 2) -> str:
    try:
        import pymupdf as fitz
        doc = fitz.open(path)
        parts = []
        for i in range(min(pages, doc.page_count)):
            parts.append(doc[i].get_text("text"))
        doc.close()
        return "\n".join(parts)
    except Exception as e:
        logger.debug(f"pdf text failed: {e}")
        return ""


def _pdf_ocr_text(path: str, max_pages: int = 8, max_chars: int = 30000) -> str:
    """扫描版 PDF 兜底：逐页渲染 → RapidOCR（vision_tool 同一引擎，跨平台）。"""
    try:
        import pymupdf as fitz
        from memomics.bio_tools.vision_tool import _ocr_text
        from PIL import Image
        import io
        doc = fitz.open(path)
        parts = []
        total = 0
        for i in range(min(max_pages, doc.page_count)):
            pix = doc[i].get_pixmap(dpi=150)
            img = Image.open(io.BytesIO(pix.tobytes("png")))
            for item in _ocr_text(img):
                t = str(item.get("text") or "").strip()
                if t:
                    # 按 y 粗略分行：简单按原文顺序拼接
                    parts.append(t)
                    total += len(t)
                    if total >= max_chars:
                        break
            if total >= max_chars:
                break
        doc.close()
        return "\n".join(parts)
    except Exception as e:
        logger.warning(f"pdf ocr failed: {e}")
        return ""


def _pdf_title_guess(path: str) -> str:
    """第一页最大字号文本行作为标题猜测。"""
    try:
        import pymupdf as fitz
        doc = fitz.open(path)
        if doc.page_count < 1:
            doc.close()
            return ""
        page = doc[0]
        spans = []
        for block in page.get_text("dict").get("blocks", []):
            for line in block.get("lines", []):
                txt = "".join(s.get("text", "") for s in line.get("spans", [])).strip()
                size = max((s.get("size", 0) for s in line.get("spans", [])), default=0)
                if txt:
                    spans.append((size, txt))
        doc.close()
        if not spans:
            return ""
        # 第一页按阅读顺序，取字号最大且像标题的行（长度 15-300，非纯数字/URL）
        order = [t for _, t in spans]
        best = max(spans, key=lambda x: x[0])
        for size, txt in sorted(spans, key=lambda x: -x[0]):
            if 12 <= len(txt) <= 300 and not re.fullmatch(r"[\d\s./-]+", txt) and "http" not in txt:
                return txt
        return best[1][:300]
    except Exception:
        return ""


def _crossref_by_doi(doi: str, timeout: float = 15.0) -> dict:
    import urllib.parse
    import urllib.request
    url = f"https://api.crossref.org/works/{urllib.parse.quote(doi)}"
    req = urllib.request.Request(url, headers=_CROSSREF_UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    m = (d.get("message") or {})
    authors = [f"{a.get('given','')} {a.get('family','')}".strip()
               for a in m.get("author", [])][:20]
    journal = ""
    ct = m.get("container-title") or []
    if ct:
        journal = ct[0]
    year = ""
    for k in ("published-print", "published-online", "published", "created"):
        v = m.get(k, {}).get("date-parts", [[None]])[0]
        if v and v[0]:
            year = str(v[0])
            break
    # 批O(2026-08-16)：补卷/期/页码/PMID（引用格式正确性必需）
    volume = m.get("volume") or ""
    issue = m.get("issue") or ""
    pages = m.get("page") or ""
    if not pages:
        pages = m.get("article-number") or ""
    pmid = ""
    try:
        _pmid = m.get("PMID") or ""
        if not _pmid:
            for _alt in (m.get("alternative-id") or []):
                if re.fullmatch(r"\d{7,8}", str(_alt)):
                    _pmid = _alt
                    break
        pmid = str(_pmid or "")
    except Exception:
        pass
    _et, _is_supp = _raw_crossref_kind(m)
    return {"title": (m.get("title") or [""])[0], "journal": journal,
            "authors": authors, "year": year, "doi": canon_doi(doi) or _clean_doi(doi),
            "volume": volume, "issue": issue, "pages": pages, "pmid": pmid,
            "entry_type": _et, "is_supplement": _is_supp, "type": m.get("type") or ""}


def _crossref_search_by_title(guess: str, min_ratio: float = 0.72) -> dict:
    """Crossref 书目检索兜底（严格防张冠李戴）。

    - 通用图/表标签、补充材料标签一律不查（避免跨期刊认领同名 Figure S1 的 DOI）；
    - 排除同行评审记录、Crossref component / 补充材料条目、带 /supp 后缀的 DOI；
    - 规范化标题相似度阈值默认 0.72（旧值 0.55 曾把 NDRG1 误配到书章节）。
    """
    g = re.sub(r"\s+", " ", str(guess or "").strip())
    if not g or _is_generic_title(g) or _looks_like_supplement_title(g):
        return {}
    import urllib.parse
    import urllib.request
    url = ("https://api.crossref.org/works?query.bibliographic="
           + urllib.parse.quote(g[:200]) + "&rows=5")
    req = urllib.request.Request(url, headers=_CROSSREF_UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read().decode("utf-8"))
    items = (d.get("message") or {}).get("items") or []
    g_norm = _norm_title_key(g)
    best, best_ratio = None, 0.0
    for it in items:
        title = (it.get("title") or [""])[0] or ""
        low = title.strip().lower()
        if not title or low.startswith("review for"):
            continue
        if is_supplement_doi(it.get("DOI")) or _looks_like_supplement_title(title):
            continue
        _et, _is_supp = _raw_crossref_kind(it)
        if _is_supp:
            continue
        ratio = difflib.SequenceMatcher(None, g_norm[:160], _norm_title_key(title)[:160]).ratio()
        if ratio > best_ratio:
            best, best_ratio = it, ratio
    if not best or best_ratio < min_ratio:
        return {}
    it = best
    doi = canon_doi(it.get("DOI"))
    et, is_supp = _raw_crossref_kind(it)
    ct = it.get("container-title") or []
    journal = ct[0] if ct else ""
    v = (it.get("published") or it.get("issued") or {}).get("date-parts", [[None]])[0]
    year = str(v[0]) if v and v[0] else ""
    return {
        "title": (it.get("title") or [""])[0] or "",
        "journal": journal,
        "authors": [f"{a.get('given', '')} {a.get('family', '')}".strip()
                    for a in it.get("author", [])][:20],
        "year": year,
        "doi": doi,
        "url": f"https://doi.org/{doi}" if doi else (it.get("URL") or ""),
        "volume": it.get("volume") or "",
        "issue": it.get("issue") or "",
        "pages": it.get("page") or it.get("article-number") or "",
        "pmid": "",
        "journal_verified": bool(journal),
        "journal_source": "crossref" if journal else "unverified",
        "entry_type": et,
        "is_supplement": is_supp,
        "metadata_match_score": round(best_ratio, 4),
    }


def _extract_metadata(pdf_path: str, text: str, original_path: str) -> dict:
    """提取主文献元数据（多候选 DOI → Crossref 反查 → 严格标题检索兜底）。

    防错配规则：
    1) 跳过 /supp 补充材料后缀 DOI；Crossref 反查为 component/补充材料的候选也跳过，继续找主文 DOI；
    2) 文本里确有正文 DOI 但 Crossref 网络查询失败时，保留该 DOI，不再拿无关标题检索结果污染 title；
    3) 通用图/表标签（如 Supplementary Figure 1）或补充材料 PDF 不走书目检索认领 DOI。
    """
    cands = _candidate_dois(text)
    supp_dois = []
    fallback_doi = ""
    meta = {"title": "", "journal": "", "authors": [], "year": "", "doi": "",
            "volume": "", "issue": "", "pages": "", "pmid": "",
            "journal_verified": False, "journal_source": "",
            "entry_type": "article", "is_supplement": False, "url": ""}
    for _cd, _nd, _is_supp_sfx in cands:
        if _is_supp_sfx:
            supp_dois.append(_nd)
            continue
        try:
            cr = _crossref_by_doi(_nd)
        except Exception as e:
            logger.debug(f"crossref doi lookup failed ({_nd}): {e}")
            fallback_doi = _nd
            break
        if cr.get("is_supplement") or cr.get("entry_type") == "supplement":
            supp_dois.append(_nd)
            continue
        meta["doi"] = canon_doi(cr.get("doi")) or _nd
        meta["url"] = f"https://doi.org/{meta['doi']}"
        for k in ("title", "journal", "authors", "year", "volume", "issue", "pages", "pmid"):
            if cr.get(k):
                meta[k] = cr[k]
        if meta.get("journal"):
            meta["journal_verified"] = True
            meta["journal_source"] = "crossref"
        else:
            meta["journal"] = "待定"
            meta["journal_source"] = "unverified"
        meta["entry_type"] = cr.get("entry_type") or "article"
        meta["is_supplement"] = bool(cr.get("is_supplement"))
        if supp_dois:
            meta["related_supplement_dois"] = supp_dois[:4]
        return meta

    guess = (_pdf_title_guess(pdf_path)
             or Path(original_path).stem.replace("_", " ").replace("-", " ")).strip()
    if fallback_doi:
        # 文本 DOI 明确存在但 Crossref 暂时不可用：保留真实 DOI，标题只取本地猜测，期刊标待定。
        meta["doi"] = fallback_doi
        meta["url"] = f"https://doi.org/{fallback_doi}"
        meta["title"] = guess
        meta["journal"] = "待定"
        meta["journal_verified"] = False
        meta["journal_source"] = "unverified"
        return meta

    supp_flag = bool(_looks_like_supplement_title(guess) or _text_looks_like_supplement(text))
    if supp_dois and _is_generic_title(guess):
        supp_flag = True
    meta["title"] = guess or Path(pdf_path).stem
    if supp_flag or _is_generic_title(guess):
        meta["entry_type"] = "supplement" if supp_flag else "manuscript"
        meta["is_supplement"] = supp_flag
        meta["doi"] = ""
        meta["url"] = ""
        meta["journal"] = "待定"
        meta["journal_verified"] = False
        meta["journal_source"] = "unverified"
        meta["title_source"] = "local_pdf"
        if supp_dois:
            meta["related_supplement_dois"] = supp_dois[:4]
        return meta

    try:
        found = _crossref_search_by_title(guess, min_ratio=0.72)
    except Exception as e:
        logger.debug(f"crossref bibliographic lookup failed: {e}")
        found = {}
    if found:
        meta.update(found)
        if not meta.get("journal"):
            meta["journal"] = "待定"
            meta["journal_verified"] = False
            meta["journal_source"] = "unverified"
        return meta
    meta["journal"] = "待定"
    meta["journal_verified"] = False
    meta["journal_source"] = "unverified"
    return meta


# ================= 2026-09-17 导入提速：Crossref 结果落盘缓存 + 并发预取 ===================
# 实测单篇 Crossref 反查 1.0–1.4s，且原实现是串行 —— 18 篇导入光网络就 20s+。
# 这里把"同一篇文献"的元数据结果缓存到 .crossref_cache.json（重复导入/补元数据零网络），
# 并按并发预取代价最高的网络查询。
_CROSSREF_CACHE_TTL = 30 * 86400.0   # 命中可用结果：30 天
_CROSSREF_MISS_TTL = 6 * 3600.0      # 未解析出期刊/作者/年份的弱结果：6 小时（避免死 DOI 每次重试）
_cr_cache_mem = None
_cr_cache_lock = threading.Lock()
_cr_cache_dirty = False
_cr_stats = {"hit": 0, "miss": 0, "write": 0}
_cr_cache_mem_path = ""


def _cr_cache_path() -> str:
    return os.path.join(_library_dir(), ".crossref_cache.json")


def _cr_cache_get(key: str):
    global _cr_cache_mem, _cr_cache_mem_path
    path = _cr_cache_path()
    with _cr_cache_lock:
        if _cr_cache_mem is None or _cr_cache_mem_path != path:
            try:
                raw = _load_index(path) if os.path.isfile(path) else {}
            except Exception:
                raw = {}
            _cr_cache_mem = raw if isinstance(raw, dict) else {}
            _cr_cache_mem_path = path
        rec = _cr_cache_mem.get(key)
    if not isinstance(rec, dict):
        return None
    try:
        if time.time() - float(rec.get("ts") or 0) > float(rec.get("ttl") or 0):
            return None
    except Exception:
        return None
    return rec.get("meta") or {}


def _cr_cache_put(key: str, meta: dict, ttl: float):
    global _cr_cache_mem, _cr_cache_dirty, _cr_cache_mem_path
    with _cr_cache_lock:
        path = _cr_cache_path()
        if _cr_cache_mem is None or _cr_cache_mem_path != path:
            _cr_cache_mem = {}
            _cr_cache_mem_path = path
        _cr_cache_mem[key] = {"ts": time.time(), "ttl": float(ttl), "meta": meta}
        _cr_cache_dirty = True


def _cr_cache_flush():
    """把缓存写回磁盘（导入结束时调用一次，避免每篇都写盘）。"""
    global _cr_cache_dirty
    with _cr_cache_lock:
        if not _cr_cache_dirty or not _cr_cache_mem:
            return
        path = _cr_cache_mem_path or _cr_cache_path()
        data = dict(_cr_cache_mem)
        _cr_cache_dirty = False
    try:
        _save_index(path, data)
    except Exception as e:
        logger.debug(f"crossref cache save failed: {e}")


def _meta_cache_key(text: str, original_path: str, content_sha: str = "") -> str:
    """缓存键：有正文 DOI 用 DOI；无 DOI 用文件内容 sha256。

    旧版无 DOI 时用 _pdf_title_guess 作 key，导致两篇同叫 "Supplementary Figure 1" 的不同图
    共用缓存互相串元数据；改为内容指纹后彻底隔离。
    """
    for _cd, _nd, is_supp_sfx in _candidate_dois(text, max_n=3):
        if not is_supp_sfx:
            return "doi:" + _nd
    if content_sha:
        return "sha:" + str(content_sha).lower()
    if original_path and os.path.isfile(original_path):
        _sha = _sha256_of(original_path)
        if _sha:
            return "sha:" + _sha
    stem = _pdf_title_guess(original_path) or Path(original_path).stem
    return "name:" + re.sub(r"\s+", " ", str(stem)).strip().lower()[:200]


def _crossref_meta_cached(pdf_path: str, text: str, original_path: str, content_sha: str = "") -> dict:
    """_extract_metadata + 磁盘缓存（并发调用安全）。"""
    key = _meta_cache_key(text, original_path, content_sha=content_sha)
    hit = _cr_cache_get(key)
    if hit is not None:
        _cr_stats["hit"] += 1
        return dict(hit)
    _cr_stats["miss"] += 1
    meta = _extract_metadata(pdf_path, text, original_path)
    resolved = bool((meta.get("journal") and meta.get("journal") != "待定")
                    or meta.get("authors") or meta.get("year"))
    _cr_cache_put(key, meta, _CROSSREF_CACHE_TTL if resolved else _CROSSREF_MISS_TTL)
    _cr_stats["write"] += 1
    return meta


def _load_index(path: str) -> list:
    """读取 JSON 索引（.pdf_index.json 为 list，.crossref_cache.json 为 dict）。

    关键约束：文件不存在返回 []；但 JSON 损坏/读取异常必须抛错，绝不返回 []——
    否则上层读-改-写会把一个暂时读不出来的索引直接覆盖成空列表，造成整库记录丢失。
    """
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []
    except Exception as e:
        raise RuntimeError(f"索引文件读取失败（已拒绝覆盖保护原数据）: {path}: {e}") from e


_INDEX_LOCK = threading.RLock()
_INDEX_RMW_LOCK = _INDEX_LOCK


@contextlib.contextmanager
def _index_file_lock(path: str):
    """跨进程排他文件锁（在持有本进程 _INDEX_LOCK 的前提下使用，永不删除锁文件）。"""
    lock_path = path + ".lock"
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            deadline = time.time() + 30.0
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.time() >= deadline:
                        raise TimeoutError(f"等待索引跨进程锁超时: {lock_path}")
                    time.sleep(0.05)
            try:
                yield
            finally:
                if locked:
                    try:
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _write_json_atomic(path: str, data) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = os.path.join(
        os.path.dirname(path) or ".",
        f".{os.path.basename(path)}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp",
    )
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _save_index(path: str, entries: list):
    """原子写 JSON（唯一临时文件名 + fsync + os.replace），带线程与跨进程写锁。

    注意：全量覆盖写。对已有索引做增量修改请用 update_index()，避免读-改-写丢更新。
    """
    with _INDEX_LOCK:
        with _index_file_lock(path):
            _write_json_atomic(path, entries)


def update_index(mutator, path: str = "", default=None):
    """在同一临界区（进程内 RLock + 跨进程文件锁）内完成「重读 → 修改 → 原子替换」。

    mutator(cur) 只能原地修改 cur（不替换 cur 本身），通过返回值表达是否写盘：
      - 返回 True（或任意真值）：把原地修改后的 cur 原子写回磁盘；
      - 返回 None / False / 假值：不写盘（用于条件不满足、未命中或检测到并发已写入）。
    返回 (cur, 是否已写盘)。
    mutator 内部禁止再调用 _save_index / update_index（文件锁不可重入嵌套）。
    """
    p = path or _index_file()
    with _INDEX_LOCK:
        with _index_file_lock(p):
            if os.path.isfile(p):
                cur = _load_index(p)
            else:
                cur = copy.deepcopy(default) if default is not None else []
            res = mutator(cur)
            if not res:
                return cur, False
            _write_json_atomic(p, cur)
            return cur, True


def _collect_pdfs(paths) -> list:
    files = []
    seen_real = set()
    for p in paths or []:
        p = str(p or "").strip().strip('"')
        if not p:
            continue
        # 安全：拒绝导入文件系统根（盘符根 / 系统根），防全盘递归
        if p == "/" or re.fullmatch(r"[A-Za-z]:[/\\]*", p):
            continue
        if os.path.isdir(p):
            for root, _dirs, fs in os.walk(p):
                # 跳过隐藏目录
                _dirs[:] = [d for d in _dirs if not d.startswith(".")]
                for f in fs:
                    if f.lower().endswith(".pdf"):
                        full = os.path.join(root, f)
                        rp = os.path.normcase(os.path.realpath(full))
                        if rp not in seen_real:
                            seen_real.add(rp)
                            files.append(full)
        elif os.path.isfile(p) and p.lower().endswith(".pdf"):
            rp = os.path.normcase(os.path.realpath(p))
            if rp not in seen_real:
                seen_real.add(rp)
                files.append(p)
    return files


def _balanced_slice(text: str, open_ch: str, close_ch: str) -> str:
    """从第一个 open_ch 起按引号/转义感知的括号平衡切出完整片段。"""
    i = text.find(open_ch)
    if i < 0:
        return ""
    depth = 0
    instr = False
    esc = False
    for j in range(i, len(text)):
        c = text[j]
        if instr:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                instr = False
            continue
        if c == '"':
            instr = True
            continue
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return text[i:j + 1]
    return ""


def _repair_json_via_llm(bad_text: str, target: str) -> str:
    """LLM 修复近似 JSON（转义换行/引号、删除多余解释）。"""
    try:
        from memomics.bio_tools.debate_analysis import _call_llm_sync, _default_role_llm
        cfg = _default_role_llm("", "", "deepseek-v4-flash", _load_provider_keys())
        r = _call_llm_sync(
            f"下面的内容不是严格的 JSON，请修正为严格的 JSON {target}"
            "（字符串内的换行/引号要转义，删除任何解释性文字），只输出 JSON，不要其他文字:\n"
            + (bad_text or "")[:6000],
            "json_repair", cfg["api_key"], cfg["base_url"], cfg["model"],
            temperature=0.0, max_tokens=3000)
        return r.get("content", "")
    except Exception as e:
        logger.warning(f"json repair failed: {e}")
        return ""


def _no_think_enabled() -> bool:
    """批量文献任务（翻译/提炼/知识提取）默认首轮就抑制推理。

    实测（2026-09-17，dcs-cloud/deepseek-flash，同一 1691 字符翻译单元 2×2 次）：
    带前缀 11.5/13.4s，不带 16.4/19.5s —— 快约 30%，且译文质量一致。
    环境变量 MEMOMICS_LIT_NO_THINK=0 可关掉。"""
    return os.environ.get("MEMOMICS_LIT_NO_THINK", "1").lower() not in ("0", "false", "no", "off")


_NO_THINK_PREFIX = "【不要输出任何思考/推理过程，直接输出最终结果】\n"


def _llm_content(prompt: str, label: str, temperature: float = 0.3,
                 max_tokens: int = 6000, retry_prefix: str = "",
                 no_think: bool = False) -> str:
    """LLM 调用 + 推理占满自动重试（批N 2026-08-16）。

    deepseek-v4-flash 是推理模型，偶尔把输出额度全花在 reasoning 上、
    content 为空（_call_llm_sync 回退返回 reasoning 草稿）→ 检测到后
    重试一次并要求直接输出最终结果。
    no_think=True：首轮就带上"不要思考"前缀（批量翻译/提炼用，实测快 30%，
    且省掉一次"推理占满→整轮重试"的重复调用）。重试仍用原始 prompt，避免前缀叠加。
    """
    from memomics.bio_tools.debate_analysis import _call_llm_sync, _default_role_llm
    cfg = _default_role_llm("", "", "deepseek-v4-flash", _load_provider_keys())
    r = _call_llm_sync((_NO_THINK_PREFIX if (no_think and _no_think_enabled()) else "") + prompt,
                       label, cfg["api_key"], cfg["base_url"], cfg["model"],
                       temperature=temperature, max_tokens=max_tokens)
    if r.get("used_reasoning_fallback"):
        logger.warning(f"{label} reasoning 占满 → 重试直接输出")
        r2 = _call_llm_sync((retry_prefix or "【重要：不要输出任何思考过程，立即输出最终结果】\n") + prompt,
                            label + "_retry", cfg["api_key"], cfg["base_url"], cfg["model"],
                            temperature=0.2, max_tokens=max_tokens)
        return r2.get("content", "") or r.get("content", "")
    return r.get("content", "")


def _llm_chunks_parallel(chunks: list, make_prompt, label_prefix: str,
                         progress_cb=None, phase: str = "extract",
                         max_tokens: int = 4000, retry_prefix: str = "",
                         workers: int = 0) -> list:
    """分块 LLM 提炼并发执行，按输入顺序返回解析后的 JSON dict 列表。

    各分块互不依赖（结果统一合并），并发不改变语义。实测某篇 170k 字符文献切 19 块，
    串行每块 20–40s；并发 5 路后整体 <2 分钟（MEMOMICS_LIT_CHUNK_WORKERS 可覆盖）。
    """
    out = [{} for _ in chunks]
    n = len(chunks)
    if not n:
        return out
    mw = workers or max(1, min(10, int(os.environ.get("MEMOMICS_LIT_CHUNK_WORKERS", "6"))))

    def _run(i: int):
        return _parse_json_object(_llm_content(
            make_prompt(i, chunks[i]), f"{label_prefix}_{i}", temperature=0.2,
            max_tokens=max_tokens, retry_prefix=retry_prefix, no_think=True))

    done = 0
    try:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=min(mw, n)) as ex:
            futs = {ex.submit(_run, i): i for i in range(n)}
            for f in as_completed(futs):
                i = futs[f]
                try:
                    out[i] = f.result() or {}
                except Exception as e:
                    logger.warning(f"{label_prefix} 第{i + 1}块失败: {e}")
                    out[i] = {}
                done += 1
                if progress_cb:
                    progress_cb(phase, done, n, f"{label_prefix} {done}/{n} 块（并发{mw}）")
        # 批P4(2026-09-17)：没产出有效 JSON 的块重试一次——否则那块内容直接蒸发
        # （实测 lung_no-smoking 缺了 Methods 里的 FACETS/GISTIC：24 块里 1-2 块 JSON 没解析出来）
        _empty = [i for i in range(n) if not out[i]]
        if _empty:
            logger.warning(f"{label_prefix} {len(_empty)}/{n} 块未产出有效 JSON → 严格模式重试")

            def _run_strict(i: int):
                return _parse_json_object(_llm_content(
                    "【严格：只输出一个 JSON 对象，第一个字符必须是 { ，不要任何解释或思考】\n"
                    + make_prompt(i, chunks[i]), f"{label_prefix}_fix_{i}", temperature=0.1,
                    max_tokens=max_tokens, retry_prefix=retry_prefix, no_think=True))

            try:
                with ThreadPoolExecutor(max_workers=min(mw, len(_empty))) as ex2:
                    futs2 = {ex2.submit(_run_strict, i): i for i in _empty}
                    for f in as_completed(futs2):
                        i = futs2[f]
                        try:
                            got = f.result() or {}
                        except Exception as e:
                            logger.warning(f"{label_prefix} 第{i + 1}块严格重试失败: {e}")
                            got = {}
                        if got:
                            out[i] = got
                _fixed = sum(1 for i in _empty if out[i])
                if progress_cb:
                    progress_cb(phase, n, n, f"{label_prefix} 空块重试补齐 {_fixed}/{len(_empty)} 块")
            except Exception as e:
                logger.warning(f"strict chunk retry failed: {e}")
    except Exception as e:
        logger.warning(f"parallel chunk LLM failed, fallback serial: {e}")
        done = 0
        for i in range(n):
            try:
                out[i] = _run(i) or {}
            except Exception as e2:
                logger.warning(f"{label_prefix} 第{i + 1}块失败: {e2}")
                out[i] = {}
            done += 1
            if progress_cb:
                progress_cb(phase, done, n, f"{label_prefix} {done}/{n} 块")
    return out


def _cap_json_size(obj, cap: int):
    """把碎片 JSON 压到 ≤cap 字符，且保持 JSON 合法（按完整条目丢弃，不切字符串）。"""
    s = json.dumps(obj, ensure_ascii=False)
    if len(s) <= cap:
        return s
    import copy as _copy
    cur = _copy.deepcopy(obj)

    def _trim(node):
        changed = False
        for k, v in list(node.items()):
            if isinstance(v, list) and v:
                v.pop()
                changed = True
            elif isinstance(v, dict) and v:
                changed = _trim(v) or changed
        return changed

    while len(json.dumps(cur, ensure_ascii=False)) > cap and _trim(cur):
        pass
    return json.dumps(cur, ensure_ascii=False)


def _compact_fragments(parts: list) -> dict:
    """合并去重分块碎片（列表取并集、标量取首个非空）——压缩合并调用的输入。

    旧实现把碎片 JSON 硬截断到 12000 字符，长文献（19 块）后面几块的碎片
    直接被丢掉 → 知识缺失。去重后体积通常只剩零头，可完整送进合并调用。
    """
    agg = {}
    for part in parts:
        for k, v in (part or {}).items():
            if isinstance(v, list):
                bucket = agg.setdefault(k, [])
                seen = {json.dumps(x, ensure_ascii=False, sort_keys=True) for x in bucket}
                for it in v:
                    sig = json.dumps(it, ensure_ascii=False, sort_keys=True)
                    if sig not in seen:
                        seen.add(sig)
                        bucket.append(it)
            elif isinstance(v, str) and v.strip() and not agg.get(k):
                agg[k] = v
    return agg


def _markdown_dir() -> str:
    return os.path.join(_library_dir(), "markdown")


def pdf_to_markdown(path: str, force: bool = False) -> str:
    """PDF → Markdown 落盘（批N 2026-08-16）：memomics_home/papers/markdown/<名>.md。

    pymupdf4llm 优先（标题/段落结构化）；失败回退纯文本；扫描版走 OCR。
    已存在且非 force → 直接复用缓存。
    """
    stem = os.path.splitext(os.path.basename(path))[0]
    os.makedirs(_markdown_dir(), exist_ok=True)
    md_path = os.path.join(_markdown_dir(), f"{stem}.md")
    if os.path.isfile(md_path) and os.path.getsize(md_path) > 100 and not force:
        try:
            with open(md_path, encoding="utf-8") as f:
                return f.read()
        except Exception:
            pass
    md = ""
    try:
        import pymupdf4llm
        md = pymupdf4llm.to_markdown(path)
    except Exception as e:
        logger.warning(f"pymupdf4llm failed ({e}), fallback to raw text")
    if not md or not md.strip():
        md = _pdf_text(path, pages=200)
        if not md.strip():
            md = _pdf_ocr_text(path)
            if md.strip():
                md = "# (OCR 识别版)\n\n" + md
    if md.strip():
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(md)
    return md or ""


def _split_md_sections(md: str) -> list:
    """按 Markdown 标题切分节：[(标题, 内容), ...]。"""
    sections = []
    cur_title, cur = "", []
    for ln in (md or "").splitlines():
        if ln.startswith("#"):
            if cur or cur_title:
                sections.append((cur_title, "\n".join(cur).strip()))
            cur_title, cur = ln.lstrip("#").strip(), []
        else:
            cur.append(ln)
    if cur or cur_title:
        sections.append((cur_title, "\n".join(cur).strip()))
    return [(t, c) for t, c in sections if c.strip()]


def _chunk_sections(sections: list, max_chars: int = 9000) -> list:
    """分节合并成 ≤max_chars 的块（块内保留节标题）；超大节按段落再拆。

    批P2(2026-09-17)：旧实现只合并、从不拆分。遇到 pdf→markdown 没产出 # 标题的
    PDF 时整篇 = 1 节 → 拼出一个 170k 字符的巨型块，一次送模型必然「推理占满/超时」，
    知识提取直接报「未能提取出知识」（实测 lung_no-smoking_clinic.pdf 100% 失败）。
    """
    pieces = []
    for title, content in sections:
        head = f"## {title}\n" if title else ""
        for para in re.split(r"\n\s*\n", (content or "").strip()):
            para = para.strip()
            if not para:
                continue
            while len(para) > max_chars:      # 单段超长（无空行）→ 硬切
                pieces.append(para[:max_chars])
                para = para[max_chars:]
            pieces.append(head + para)
            head = ""
        if head:
            pieces.append(head)
    chunks, cur = [], ""
    for p in pieces:
        if cur and len(cur) + len(p) + 2 > max_chars:
            chunks.append(cur)
            cur = p
        else:
            cur = (cur + "\n\n" + p) if cur else p
    if cur:
        chunks.append(cur)
    return chunks


def _parse_json_object(text: str) -> dict:
    s = _balanced_slice(text or "", "{", "}")
    if not s:
        return {}
    try:
        return json.loads(s)
    except Exception:
        s2 = _balanced_slice(_repair_json_via_llm(s, "对象"), "{", "}")
        if s2:
            try:
                return json.loads(s2)
            except Exception:
                return {}
        return {}


def _parse_json_array(text: str) -> list:
    s = _balanced_slice(text or "", "[", "]")
    if not s:
        return []
    try:
        return json.loads(s)
    except Exception:
        s2 = _balanced_slice(_repair_json_via_llm(s, "数组"), "[", "]")
        if s2:
            try:
                return json.loads(s2)
            except Exception:
                return []
        return []


_CLASSIFY_LOCK = threading.Lock()


def _apply_classification_bg(index_file: str, keymap: dict, fut):
    """后台补写 LLM 精细分类标签（不阻塞导入返回；只改条目 tags，不动其它字段）。"""
    try:
        tags = fut.result() or {}
    except Exception as e:
        logger.warning(f"background classification failed: {e}")
        return
    if not tags:
        return
    try:
        with _CLASSIFY_LOCK:
            info = {"changed": 0}

            def _mut(cur):
                if not isinstance(cur, list):
                    return False
                for fname, key in (keymap or {}).items():
                    tg = tags.get(key)
                    if not tg:
                        continue
                    for e in cur:
                        if isinstance(e, dict) and e.get("file") == fname and e.get("tags"):
                            e["tags"] = tg
                            info["changed"] += 1
                            break
                return info["changed"] > 0

            update_index(_mut, path=index_file, default=[])
            changed = info["changed"]
            logger.info(f"background classification applied: {changed}/{len(keymap or {})}")
    except Exception as e:
        logger.warning(f"background classification save failed: {e}")


def _size_int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _is_main_doi(doi: str) -> str:
    nd = canon_doi(doi)
    if not nd or is_supplement_doi(nd):
        return ""
    return nd


def _fill_entry_missing_from_meta(entry: dict, meta: dict, extra_source: str = "") -> bool:
    """只补缺不覆盖：把 meta 里已核实而 entry 缺失/待定的字段补进去。返回是否有改动。"""
    if not isinstance(entry, dict) or not isinstance(meta, dict):
        return False
    changed = False

    def _blank(v):
        return v is None or v == "" or v == "待定" or v == []

    cur_title = str(entry.get("title") or "").strip()
    new_title = str(meta.get("title") or "").strip()
    title_weak = (not cur_title or cur_title == Path(entry.get("file") or "").stem
                  or _is_generic_title(cur_title))
    if title_weak and new_title and not _is_generic_title(new_title) and meta.get("journal"):
        entry["title"] = new_title
        changed = True
    for k in ("journal", "year", "volume", "issue", "pages", "pmid", "url"):
        v = meta.get(k)
        if _blank(entry.get(k)) and v and str(v).strip() and str(v).strip() != "待定":
            entry[k] = str(v).strip()
            changed = True
    if _blank(entry.get("authors")) and meta.get("authors"):
        entry["authors"] = list(meta["authors"])
        changed = True
    cur_doi_main = _is_main_doi(entry.get("doi")) if not entry.get("is_supplement") else ""
    new_doi_main = _is_main_doi(meta.get("doi")) if not meta.get("is_supplement") else ""
    if not entry.get("doi") and new_doi_main and cur_doi_main == "":
        entry["doi"] = new_doi_main
        if not entry.get("url"):
            entry["url"] = f"https://doi.org/{new_doi_main}"
        changed = True
    if entry.get("journal") and entry.get("journal") != "待定" and meta.get("journal_verified"):
        if not entry.get("journal_verified"):
            entry["journal_verified"] = True
            entry["journal_source"] = meta.get("journal_source") or "crossref"
            changed = True
    if not entry.get("entry_type") and meta.get("entry_type"):
        entry["entry_type"] = meta["entry_type"]
        entry["is_supplement"] = bool(meta.get("is_supplement"))
        changed = True
    if extra_source:
        lst = entry.setdefault("also_imported_from", [])
        if isinstance(lst, list) and extra_source not in lst and len(lst) < 20:
            lst.append(extra_source)
            changed = True
    return changed


def _register_global_reference(entry: dict) -> None:
    try:
        from memomics.bio_tools.reference_library import save_reference
        authors = entry.get("authors") or []
        if isinstance(authors, list):
            authors = ";".join(str(a) for a in authors)
        save_reference("add", {
            "title": entry.get("title") or os.path.splitext(entry.get("file") or "")[0],
            "authors": authors,
            "year": entry.get("year") or "", "doi": entry.get("doi") or "",
            "journal": entry.get("journal") or "", "url": entry.get("url") or "",
            "entry_type": entry.get("entry_type") or "article",
            "volume": entry.get("volume") or "", "issue": entry.get("issue") or "",
            "pages": entry.get("pages") or "", "pmid": entry.get("pmid") or "",
            "note": f"local_pdf: {entry.get('path') or ''}",
        }, global_lib=True)
    except Exception as e:
        logger.warning(f"reference library register failed: {e}")


def _copy_exclusive(src: str, lib_dir: str, base_name: str, reserved_names: set) -> tuple:
    """以排他创建（'xb'）方式复制文件进 lib_dir，永不覆盖磁盘上已存在的同名文件。

    返回 (dest_path, dest_name)。抛异常前清理已部分写入的新文件。
    """
    stem, ext = os.path.splitext(base_name)
    n = 0
    while True:
        dest_name = base_name if n == 0 else f"{stem}_{n}{ext}"
        n += 1
        if dest_name in reserved_names:
            continue
        dest = os.path.join(lib_dir, dest_name)
        if os.path.exists(dest):
            continue
        try:
            with open(src, "rb") as fi, open(dest, "xb") as fo:
                shutil.copyfileobj(fi, fo, length=1024 * 256)
                fo.flush()
                os.fsync(fo.fileno())
            reserved_names.add(dest_name)
            return dest, dest_name
        except FileExistsError:
            continue
        except Exception:
            try:
                if os.path.isfile(dest):
                    os.remove(dest)
            except OSError:
                pass
            raise


def _sanitize_filename(name: str) -> str:
    cleaned = "".join(c if (c.isalnum() or c in "._-") else "_" for c in str(name or ""))
    return cleaned.strip(".") or "paper.pdf"


def _build_entry_from_meta(dest: str, sha: str, size: int, src: str, meta: dict, imported_by: str) -> dict:
    title = meta.get("title") or ""
    doi = _clean_doi(meta.get("doi") or "")
    is_supp = bool(meta.get("is_supplement")) or is_supplement_doi(doi)
    entry = {
        "file": os.path.basename(dest),
        "path": dest.replace("\\", "/"),
        "sha256": sha,
        "size": size,
        "title": title,
        "journal": meta.get("journal") or "待定",
        "journal_verified": bool(meta.get("journal_verified")),
        "journal_source": meta.get("journal_source") or "unverified",
        "authors": meta.get("authors") or [],
        "year": meta.get("year") or "",
        "doi": doi,
        "url": meta.get("url") or (f"https://doi.org/{doi}" if doi and not is_supp else ""),
        "volume": meta.get("volume") or "",
        "issue": meta.get("issue") or "",
        "pages": meta.get("pages") or "",
        "pmid": meta.get("pmid") or "",
        "downloaded_at": datetime.fromtimestamp(os.path.getmtime(src)).strftime("%Y-%m-%d %H:%M:%S"),
        "imported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "imported_by": (imported_by or "").strip()[:64],
        "source": "user_import",
        "imported_from": src.replace("\\", "/"),
        "entry_type": meta.get("entry_type") or ("supplement" if is_supp else "article"),
        "is_supplement": is_supp,
        "tags": _rule_classify(title),
    }
    if is_supp:
        entry["entry_type"] = "supplement"
        # 补充材料的 DOI 若是 /supp 后缀或已明确是补充件，不当作主文 DOI 参与合并
    return entry


def import_pdfs(paths, progress_cb=None, imported_by: str = "") -> str:
    """导入本地 PDF 到全局文献库（去重 + 元数据标识 + 分类标签 + 引用库注册）。

    progress_cb(phase, done, total, detail): 进度回调——
    phase ∈ collect/file/classify/done；detail=当前文件名或说明。
    imported_by: 导入人标识（多用户场景记录在条目上）。

    查重与一致性保证（2026-12-25 治理升级）：
    - 预筛：真实路径去重 → 同名同大小短路（不算 sha）→ sha256（索引 + 本批内实时集合）
      → 磁盘未入索引孤儿收养（同 sha 直接登记已有孤儿文件，不再复制出 _1 副本）；
    - 元数据预取后二次查重：非补充材料 DOI 命中已有/本批已入库条目 → 不复制 PDF，
      只补缺字段到已有条目并记 skipped（防同 DOI 不同文件名重复入库）；
    - 标题相同但 DOI 不同（可能预印本/正式版）不强行丢弃：正常入库并标 possible_duplicate_of；
    - 逐篇原子提交索引（线程锁 + 跨进程文件锁内重读双检），索引落盘失败自动清理本次复制的新文件，
      不产生「磁盘有 PDF 但索引无记录」的新孤儿。
    """
    all_files = _collect_pdfs(paths)
    if not all_files:
        return json.dumps({"ok": False, "error": "未找到 PDF 文件（支持 .pdf 文件或目录路径）"},
                          ensure_ascii=False)
    truncated = max(0, len(all_files) - 200)
    files = all_files[:200]
    _t0 = time.time()
    _cb = progress_cb or (lambda *a, **k: None)
    _cb("collect", 0, len(files), f"共发现 {len(files)} 个 PDF")
    lib_dir = _library_dir()
    os.makedirs(lib_dir, exist_ok=True)
    index_file = os.path.join(lib_dir, ".pdf_index.json")
    try:
        index = _load_index(index_file) if os.path.isfile(index_file) else []
        if not isinstance(index, list):
            raise RuntimeError("索引根节点不是数组")
    except Exception as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)

    def _main_doi_of_entry(e):
        if not isinstance(e, dict) or e.get("is_supplement"):
            return ""
        return _is_main_doi(e.get("doi"))

    by_sha = {e.get("sha256") for e in index if isinstance(e, dict) and e.get("sha256")}
    sha_to_file = {e.get("sha256"): e.get("file") for e in index
                   if isinstance(e, dict) and e.get("sha256")}
    by_doi = {_main_doi_of_entry(e): e for e in index if _main_doi_of_entry(e)}
    by_title = {}
    for e in index:
        if not isinstance(e, dict) or e.get("is_supplement"):
            continue
        tk = _norm_title_key(e.get("title"))
        if len(tk) >= 20 and not _is_generic_title(e.get("title")):
            by_title.setdefault(tk, e.get("file"))
    by_name_size = set()
    indexed_names = set()
    for e in index:
        if not isinstance(e, dict):
            continue
        fn = e.get("file") or ""
        if fn:
            indexed_names.add(fn)
            sz = _size_int(e.get("size"))
            by_name_size.add((fn, sz))
            for alt in (os.path.basename(str(e.get("imported_from") or "")), fn):
                if alt:
                    by_name_size.add((alt, sz))

    # 磁盘顶层未入索引的孤儿 PDF 映射（只对这些少量孤儿算 sha，不碰已索引文件）
    orphan_by_sha, orphan_real = {}, {}
    try:
        for name in sorted(os.listdir(lib_dir)):
            if name.startswith(".") or not name.lower().endswith(".pdf") or name in indexed_names:
                continue
            full = os.path.join(lib_dir, name)
            if not os.path.isfile(full):
                continue
            _sz = os.path.getsize(full)
            _sh = _sha256_of(full) if _sz > 0 else ""
            if _sh:
                orphan_by_sha.setdefault(_sh, full)
            orphan_real[os.path.normcase(os.path.realpath(full))] = full
    except Exception as e:
        logger.debug(f"orphan pre-scan failed: {e}")

    imported, skipped, errors = [], [], []
    adopted_files = []
    _n_done = 0
    reserved_names = set(indexed_names)

    # ---- ① 本地预筛（快）：空文件 / 非 PDF / 索引同名同大小 / 本批实时 sha 去重 ----
    _cands = []
    batch_sha = set()
    batch_name_size = set()
    for src in files:
        try:
            _sz = os.path.getsize(src)
            if _sz == 0:
                errors.append({"file": os.path.basename(src),
                               "error": "文件为空(0字节)，可能是下载失败的残留，请重新下载"})
                _n_done += 1
                continue
            with open(src, "rb") as _f:
                _head = _f.read(5)
            if not _head.startswith(b"%PDF-"):
                errors.append({"file": os.path.basename(src),
                               "error": "不是有效的 PDF 文件（文件头非 %PDF-）"})
                _n_done += 1
                continue
            _bn = os.path.basename(src)
            if (_bn, _sz) in by_name_size:
                skipped.append({"file": _bn, "reason": "重复(同名同大小)"})
                _n_done += 1
                continue
            if (_bn, _sz) in batch_name_size:
                skipped.append({"file": _bn, "reason": "同批次重复(同名同大小)"})
                _n_done += 1
                continue
        except Exception as e:
            errors.append({"file": os.path.basename(src), "error": str(e)[:200]})
            _n_done += 1
            continue
        sha = _sha256_of(src)
        if sha and sha in by_sha:
            skipped.append({"file": os.path.basename(src), "reason": "重复(sha256)",
                            "matched_file": sha_to_file.get(sha, "")})
            _n_done += 1
            continue
        if sha and sha in batch_sha:
            skipped.append({"file": os.path.basename(src), "reason": "同批次重复(sha256)"})
            _n_done += 1
            continue
        if sha:
            batch_sha.add(sha)  # 预筛阶段立即登记，防止同批重叠目录/改名副本全部漏过
        batch_name_size.add((_bn, _sz))
        src_real = os.path.normcase(os.path.realpath(src))
        adopt_path = ""
        if src_real in orphan_real:
            adopt_path = orphan_real[src_real]
        elif sha and sha in orphan_by_sha:
            _op = orphan_by_sha[sha]
            if os.path.normcase(os.path.realpath(_op)) != src_real:
                adopt_path = _op
        _cands.append({"src": src, "sha": sha, "size": _sz, "adopt_path": adopt_path,
                       "idx": len(_cands)})

    # ---- ②③ 元数据预取：本地解析首页文本（快）→ 并发 Crossref 反查（网络是瓶颈）----
    _metas, _texts = {}, {}
    if _cands:
        _cb("meta", 0, len(_cands), f"解析首页文本（{len(_cands)} 篇）…")
        for _c in _cands:
            _src = _c["src"]
            try:
                _texts[_src] = _pdf_text(_src, pages=2)
            except Exception:
                _texts[_src] = ""
        _workers = min(8, max(1, len(_cands)))
        _n_meta = 0
        with ThreadPoolExecutor(max_workers=_workers) as _ex:
            _futs = {_ex.submit(_crossref_meta_cached, _c["src"], _texts.get(_c["src"], ""),
                                _c["src"], _c["sha"]): _c for _c in _cands}
            for _f in as_completed(_futs):
                _c = _futs[_f]
                _src = _c["src"]
                try:
                    _metas[_src] = _f.result() or {}
                except Exception as e:
                    logger.debug(f"metadata prefetch failed for {_src}: {e}")
                    _metas[_src] = {}
                _n_meta += 1
                _cb("meta", _n_meta, len(_futs), f"并发查询元数据 {_n_meta}/{len(_futs)}")

    # ---- ④ 分类（LLM，实测 15–20s/批）与后面的复制入库并行：LLM 等待被本地 IO 掩盖 ----
    _cls_pool, _cls_fut, _cls_order = None, None, []
    if _cands:
        try:
            _cls_order = [_c["src"] for _c in _cands]
            _cls_items = []
            for _i, _src in enumerate(_cls_order):
                _m = _metas.get(_src) or {}
                _cls_items.append({"file": f"__{_i}",
                                   "title": (_m.get("title") or os.path.basename(_src))[:200],
                                   "journal": (_m.get("journal") or "")[:80]})
            _cls_pool = ThreadPoolExecutor(max_workers=1)
            _cls_fut = _cls_pool.submit(_classify_papers, _cls_items)
        except Exception as e:
            logger.debug(f"classify prefetch failed: {e}")

    _keymap = {}
    _ref_sync_items = []
    for _c in _cands:
        src, sha, size = _c["src"], _c["sha"], _c["size"]
        _cb("file", _n_done, len(files), os.path.basename(src))
        dest, copied_new, adopt_path = "", False, _c.get("adopt_path") or ""
        try:
            # 元数据：直接用预取结果（源文件已解析 + 已并发 Crossref），命中缓存时零网络
            meta = _metas.get(src) or _extract_metadata(_c.get("adopt_path") or src, _texts.get(src, ""), src)
            # ---- 元数据二次查重（只针对主文 DOI；补充材料靠 sha 判重）----
            main_doi = "" if meta.get("is_supplement") else _is_main_doi(meta.get("doi"))
            if main_doi and main_doi in by_doi:
                ex_file = by_doi[main_doi].get("file")

                def _merge_meta_mut(cur, ef=ex_file, m=meta, s=src.replace("\\", "/")):
                    for e in cur if isinstance(cur, list) else []:
                        if isinstance(e, dict) and e.get("file") == ef:
                            return _fill_entry_missing_from_meta(e, m, s)
                    return False

                _cur_after, _ = update_index(_merge_meta_mut, path=index_file, default=[])
                _ex_now = next((e for e in (_cur_after or []) if isinstance(e, dict) and e.get("file") == ex_file),
                               by_doi[main_doi])
                if isinstance(_ex_now, dict) and _ex_now.get("title"):
                    _ref_sync_items.append(dict(_ex_now))
                skipped.append({"file": os.path.basename(src), "reason": f"重复(DOI 已入库: {main_doi})",
                                "matched_file": ex_file})
                _n_done += 1
                continue

            tk = _norm_title_key(meta.get("title"))
            possible_dup = ""
            if tk and len(tk) >= 20 and not meta.get("is_supplement") and not _is_generic_title(meta.get("title")):
                _mt = by_title.get(tk)
                if _mt:
                    possible_dup = _mt

            if adopt_path and os.path.isfile(adopt_path):
                # 孤儿收养：磁盘文件已在 papers/ 顶层，直接登记它，不复制 _1 副本
                dest = adopt_path
                if os.path.basename(dest) in reserved_names:
                    dest, _dn = _copy_exclusive(src, lib_dir, _sanitize_filename(os.path.basename(src)),
                                                reserved_names)
                    adopt_path = ""
                    copied_new = True
                else:
                    reserved_names.add(os.path.basename(dest))
            else:
                base_name = _sanitize_filename(os.path.basename(src))
                dest, _dn = _copy_exclusive(src, lib_dir, base_name, reserved_names)
                copied_new = True

            entry = _build_entry_from_meta(dest, sha, size, src, meta, imported_by)
            if possible_dup:
                entry["possible_duplicate_of"] = possible_dup
            if not copied_new:
                entry["adopted_orphan"] = True

            _cinfo = {"status": "appended", "matched_file": ""}

            def _append_mut(cur, ent=entry, _sha=sha, _mdoi=main_doi, _m=meta, _s=src.replace("\\", "/"), _ci=_cinfo):
                if not isinstance(cur, list):
                    return False
                for e in cur:
                    if not isinstance(e, dict):
                        continue
                    _esha = e.get("sha256")
                    _emdoi = "" if e.get("is_supplement") else _is_main_doi(e.get("doi"))
                    if (_sha and _esha == _sha) or (_mdoi and _emdoi == _mdoi):
                        # 锁内双检发现其他并发任务已入库：只补缺字段，不再新增条目
                        _fill_entry_missing_from_meta(e, _m, _s)
                        _ci.update(status="duplicate", matched_file=e.get("file") or "")
                        return True
                cur.append(ent)
                return True

            update_index(_append_mut, path=index_file, default=[])
            if _cinfo["status"] == "duplicate":
                if copied_new and dest and os.path.isfile(dest):
                    try:
                        os.remove(dest)  # 只删本次刚排他创建的副本，绝不动源文件/已登记文件
                    except OSError:
                        pass
                    reserved_names.discard(os.path.basename(dest))
                skipped.append({"file": os.path.basename(src),
                                "reason": "重复(并发任务已入库)",
                                "matched_file": _cinfo.get("matched_file", "")})
                _n_done += 1
                continue

            imported.append({k: entry[k] for k in
                             ("file", "title", "journal", "year", "doi", "downloaded_at")})
            if sha:
                by_sha.add(sha)
                sha_to_file[sha] = entry["file"]
            if main_doi:
                by_doi[main_doi] = entry
            if tk and not possible_dup and len(tk) >= 20 and not meta.get("is_supplement"):
                by_title.setdefault(tk, entry["file"])
            if not copied_new:
                adopted_files.append(entry["file"])
            _keymap[entry["file"]] = f"__{_c['idx']}"
            _ref_sync_items.append(entry)
        except Exception as e:
            # 索引落盘失败时回收本次新复制的文件，保证磁盘与索引一致（不新增孤儿）
            if copied_new and dest and os.path.isfile(dest):
                try:
                    os.remove(dest)
                except OSError:
                    pass
            errors.append({"file": os.path.basename(src), "error": str(e)[:200]})
        _n_done += 1
        _cb("file", _n_done, len(files), f"已处理 {_n_done}/{len(files)}")

    # 规则标签已在建条目时写入；后台 LLM 精细分类只改写本次新入库条目的 tags。
    if _keymap and _cls_fut is not None:
        _cb("classify", _n_done, len(files),
            f"已按规则打标 {len(_keymap)} 篇；LLM 精细分类后台进行（不阻塞导入）")
        threading.Thread(target=_apply_classification_bg,
                         args=(index_file, _keymap, _cls_fut), daemon=True).start()
    if _cls_pool is not None:
        try:
            _cls_pool.shutdown(wait=False)
        except Exception:
            pass
    if _ref_sync_items:
        try:
            from memomics.bio_tools.reference_library import upsert_references_batch
            upsert_references_batch(_ref_sync_items, global_lib=True)
        except Exception as e:
            logger.warning(f"reference batch register failed: {e}")
    _cr_cache_flush()
    _elapsed = time.time() - _t0
    _cb("done", _n_done, len(files), f"完成：导入 {len(imported)} 篇（{_elapsed:.1f}s）")
    return json.dumps({
        "ok": True, "imported": len(imported), "skipped": len(skipped), "errors": errors,
        "entries": imported, "library_dir": lib_dir.replace("\\", "/"),
        "skipped_details": skipped[:200],
        "adopted_orphans": adopted_files,
        "truncated": truncated,
        "bibtex_file": os.path.join(os.path.dirname(_library_dir()) or "", "references.bib").replace("\\", "/"),
        "ris_file": os.path.join(os.path.dirname(_library_dir()) or "", "references.ris").replace("\\", "/"),
        "elapsed_s": round(_elapsed, 2),
        "crossref_cache": dict(_cr_stats),
    }, ensure_ascii=False, indent=2)


def list_library() -> str:
    """列出全部文献：用户导入 + agent 下载（批O5f 2026-08-16 起跨库去重）。

    正式库（user_import，含 download_pdf 自动入库的）优先；agent 下载索引里与
    正式库重复的条目（同 sha256 或同文件名，历史遗留双份）不再重复显示。
    """
    out = []
    seen_sha, seen_name = set(), set()
    for label, idx_path in (("user_import", os.path.join(_library_dir(), ".pdf_index.json")),
                            ("agent_download", _agent_papers_index())):
        if not idx_path or not os.path.isfile(idx_path):
            continue
        try:
            entries = _load_index(idx_path)
        except Exception as ex:
            logger.warning(f"list_library skip unreadable index {idx_path}: {ex}")
            continue
        for e in entries if isinstance(entries, list) else []:
            _sha = (e.get("sha256") or "").strip()
            _fname = (e.get("file") or "").strip().lower()
            if label == "agent_download" and ((_sha and _sha in seen_sha)
                                              or (_fname and _fname in seen_name)):
                continue
            _s = e.get("summary") or {}
            out.append({
                "source": label,
                "file": e.get("file"), "title": e.get("title") or "",
                "journal": e.get("journal") or "", "year": e.get("year") or "",
                "doi": e.get("doi") or "",
                "authors": e.get("authors") or [],
                "volume": e.get("volume") or "", "issue": e.get("issue") or "",
                "pages": e.get("pages") or "", "pmid": e.get("pmid") or "",
                "journal_verified": bool(e.get("journal_verified")),
                "journal_source": e.get("journal_source") or "",
                "entry_type": e.get("entry_type") or "",
                "is_supplement": bool(e.get("is_supplement")),
                "possible_duplicate_of": e.get("possible_duplicate_of") or "",
                "downloaded_at": e.get("downloaded_at") or e.get("imported_at") or "",
                "imported_by": e.get("imported_by") or "",
                "path": e.get("path") or "",
                "tags": e.get("tags") or {},
                "summary_done": bool(e.get("summary_done")),
                "kb_done": bool(e.get("kb_done")),
                "knowledge_done": bool(e.get("knowledge_done")),
                "translated": bool(e.get("translated")),
                "summary_idea": str(_s.get("idea") or "")[:160],
                "meta_complete": bool(e.get("volume") and e.get("pages")),
            })
            if _sha:
                seen_sha.add(_sha)
            if _fname:
                seen_name.add(_fname)
    return json.dumps({"ok": True, "total": len(out), "library": out,
                       "library_dir": _library_dir().replace("\\", "/")},
                      ensure_ascii=False, indent=2)


def _load_provider_keys() -> dict:
    hh = os.environ.get("MEMOMICS_HOME", "")
    if hh:
        try:
            with open(os.path.join(hh, "provider_keys.json"), encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


# ── 自动分类打标（批G 2026-08-16）──
_SPECIES_VOCAB = ["human", "mouse", "rat", "zebrafish", "drosophila", "c.elegans",
                  "macaque", "monkey", "pig", "rabbit", "other"]
_DIRECTION_VOCAB = ["aging", "exercise", "t2d", "cancer", "development", "immunity",
                    "neurodegeneration", "metabolism", "regeneration", "inflammation",
                    "other"]

# 规则回退（LLM 不可用时按标题关键词粗分）
_RULE_SPECIES = [("mouse", ["mouse", "murine", "mus musculus"]),
                 ("human", ["human", "homo sapiens", "patient"]),
                 ("rat", ["rat", "rattus"]),
                 ("zebrafish", ["zebrafish", "danio"]),
                 ("drosophila", ["drosophila", "fly"]),
                 ("macaque", ["macaque", "monkey", "rhesus"])]
_RULE_TISSUE = [("skeletal_muscle", ["muscle", "myofiber", "myotube"]),
                ("liver", ["liver", "hepatocyte"]),
                ("brain", ["brain", "neuron", "cortex"]),
                ("heart", ["heart", "cardiac", "cardiomyocyte"]),
                ("adipose", ["adipose", "adipocyte", "fat"]),
                ("lung", ["lung", "pulmonary"]),
                ("kidney", ["kidney", "renal"]),
                ("blood", ["blood", "pbmc", "immune cell"])]
_RULE_DIR = [("aging", ["aging", "ageing", "senescen", "aged", "age-related"]),
             ("exercise", ["exercise", "training", "contraction"]),
             ("t2d", ["diabet", "t2d", "insulin", "glucose"]),
             ("cancer", ["cancer", "tumor", "tumour", "oncolog"]),
             ("development", ["development", "embryo", "differentiation"]),
             ("immunity", ["immun", "t cell", "macrophage"]),
             ("regeneration", ["regenerat", "repair", "satellite"]),
             ("neurodegeneration", ["alzheimer", "parkinson", "neurodegenerat"])]
_RULE_ASSAY = [("ATAC", ["atac", "chromatin accessibility", "peak"]),
               ("spatial", ["spatial", "visium", "slide-seq"]),
               ("RNA", ["scrna", "single-cell", "single cell", "rna-seq", "transcriptom"]),
               ("bulk", ["bulk", "microarray"])]

# AI / 科研智能体论文分类（2026-11-01）：独立 ai_agent/<子类>/，不塞进生物五级目录。
_AI_STRONG_KW = ("agent", "agentic", "llm", "large language model", "language model",
                 "multi-agent", "multi agent", "ai system", "artificial intelligence",
                 "copilot", "autonomous")
_AI_STRONG_RE = re.compile(
    r"(?<![a-z0-9])(?:agents?|agentic|llms?|large language models?|language models?|"
    r"multi[- ]agents?|ai systems?|artificial intelligence|copilot|autonomous)(?![a-z0-9])"
)
_AI_SUB_KW = [
    ("overview", ["survey", "overview", "review", "taxonomy", "landscape"]),
    ("benchmarks", ["benchmark", "evaluation suite", "test suite", "dataset"]),
    ("evaluation", ["evaluation", "evaluate", "metric", "judge", "assessment", "benchmarking"]),
    ("frameworks", ["framework", "architecture", "platform", "system", "pipeline"]),
    ("agent_design", ["planning", "memory", "tool use", "tool-use", "reasoning", "reflection",
                      "multi-agent", "agent design", "workflow"]),
    ("systems", ["infrastructure", "orchestration", "runtime", "serving", "deployment"]),
    ("applications", ["scientific discovery", "biomedical", "chemistry", "earth science",
                      "application", "drug discovery"]),
]


def _rule_ai_subcategory(text: str) -> str:
    tl = (text or "").lower()
    for sub, kws in _AI_SUB_KW:
        if any(k in tl for k in kws):
            return sub
    return "general"


def _rule_classify(title: str) -> dict:
    tl = (title or "").lower()
    species = [s for s, kws in _RULE_SPECIES if any(k in tl for k in kws)] or ["unknown"]
    tissue = [t for t, kws in _RULE_TISSUE if any(k in tl for k in kws)]
    direction = [d for d, kws in _RULE_DIR if any(k in tl for k in kws)]
    assay = "RNA"
    for a, kws in _RULE_ASSAY:
        if any(k in tl for k in kws):
            assay = a
            break
    is_ai = bool(_AI_STRONG_RE.search(tl))
    return {"species": species, "tissue": tissue, "direction": direction, "assay": assay,
            "domain": "ai" if is_ai else "biology",
            "ai_subcategory": _rule_ai_subcategory(title) if is_ai else ""}


def _classify_papers(entries: list) -> dict:
    """批量 LLM 分类打标：物种/组织/方向/assay/kb_category。失败回退规则匹配。"""
    tags = {}
    items = [{"file": e.get("file", ""), "title": (e.get("title") or "")[:200],
              "journal": (e.get("journal") or "")[:80]}
             for e in entries]
    prompt = (
        "你是生物信息学/AI 文献分类器。对下列文献按科研维度打标签，输出 JSON 数组（不要任何其他文字）：\n"
        f"物种可选: {_SPECIES_VOCAB}\n方向可选: {_DIRECTION_VOCAB}\n"
        "组织用英文小写下划线（如 skeletal_muscle、liver，未知给空数组）\n"
        "assay 可选: RNA / ATAC / spatial / bulk（单细胞转录组=RNA）\n"
        "kb_category 可选: 01_生物学知识 / 02_质控参数 / 03_测序方法\n"
        "domain 可选: biology / ai（AI agent、LLM、benchmark、evaluation、科研智能体论文=ai）\n"
        "ai_subcategory 可选: frameworks / benchmarks / evaluation / agent_design / systems / applications / overview / general\n"
        "格式: [{\"file\":\"...\",\"species\":[\"mouse\"],\"tissue\":[\"skeletal_muscle\"],"
        "\"direction\":[\"aging\"],\"assay\":\"RNA\",\"kb_category\":\"01_生物学知识\","
        "\"domain\":\"biology\",\"ai_subcategory\":\"\"}]\n"
        "文献列表:\n" + json.dumps(items, ensure_ascii=False)
    )
    try:
        # 2026-09-17：改用 _llm_content（no_think + 推理占满自动重试）。实测原实现 max_tokens=3000
        # 被 reasoning 全吃掉、无重试 → 11 篇 0/11 拿到 kb_category，静默退回规则标签
        # （用户在文献库里看到的物种/方向是规则结果，后台 LLM 精细分类从未生效）。
        txt = _llm_content(prompt, "lit_classify", temperature=0.2, max_tokens=8000,
                           retry_prefix="【不要思考，立即输出 JSON 数组，第一个字符必须是 [ 】\n",
                           no_think=True)
        arr = _parse_json_array(txt)
        for it in arr:
            if isinstance(it, dict) and it.get("file"):
                tags[it["file"]] = {
                    "species": it.get("species") or ["unknown"],
                    "tissue": it.get("tissue") or [],
                    "direction": it.get("direction") or [],
                    "assay": it.get("assay") or "RNA",
                    "kb_category": it.get("kb_category") or "01_生物学知识",
                    "domain": it.get("domain") or "biology",
                    "ai_subcategory": it.get("ai_subcategory") or "",
                }
    except Exception as e:
        logger.warning(f"LLM classification failed, fallback to rules: {e}")
    for e in entries:
        if e.get("file") not in tags:
            tags[e["file"]] = _rule_classify(e.get("title") or "")
    return tags


def _classify_single(title: str) -> dict:
    try:
        r = _classify_papers([{"file": "__single__", "title": title, "journal": ""}])
        return r.get("__single__", _rule_classify(title))
    except Exception:
        return _rule_classify(title)


def backfill_ai_tags() -> str:
    """Backfill domain/ai_subcategory for existing library entries (no PDF re-extraction)."""
    idx_file = os.path.join(_library_dir(), ".pdf_index.json")
    changed = []

    def _mut(idx):
        if not isinstance(idx, list):
            return False
        for e in idx:
            if not isinstance(e, dict):
                continue
            auto = _rule_classify(e.get("title") or "")
            if auto.get("domain") != "ai":
                continue
            tags = dict(e.get("tags") or {})
            if tags.get("domain") == "ai" and tags.get("ai_subcategory") == auto.get("ai_subcategory"):
                continue
            tags["domain"] = "ai"
            tags["ai_subcategory"] = auto.get("ai_subcategory") or "general"
            e["tags"] = tags
            changed.append({"file": e.get("file"), "title": e.get("title"),
                            "ai_subcategory": tags["ai_subcategory"]})
        return bool(changed)

    update_index(_mut, path=idx_file, default=[])
    return json.dumps({"ok": True, "changed": len(changed), "papers": changed},
                      ensure_ascii=False, indent=2)


def kb_extract_from_paper(file_or_title: str, progress_cb=None, force: bool = False) -> str:
    """把文献库中的一篇文献提炼成知识库条目（批G 2026-08-16；批O 2026-08-16 升级为
    结构化知识提取：生物学知识[结论/基因marker/细胞类型/通路/类器官/化学信息]
    + 生信知识[测序方法/流程/软件包/参数/QC/参考基因组/数据库]）。

    流程: 定位 PDF → 全文分块 → LLM 结构化提取 → knowledge/<名>.md 落盘
          + save_knowledge 五级目录 YAML（带 DOI/原文溯源 evidence）。
    progress_cb(phase, done, total, detail): 可选进度回调。
    force=True 时即使已入库也重新提炼（默认幂等跳过，防并发重复调用）。
    兼容旧调用方（agent 工具/一键入库），内部委托 extract_paper_knowledge。
    """
    r = json.loads(extract_paper_knowledge(file_or_title, progress_cb=progress_cb, force=force))
    if r.get("ok"):
        return json.dumps({
            "ok": True, "paper": r.get("paper"), "doi": r.get("doi"),
            "file": r.get("file"), "written": r.get("written") or [],
            "rejected": r.get("rejected") or [],
            "claims_written": r.get("claims_written"),
            "knowledge": r.get("knowledge") or {},
            "note": ("kb-evidence-v3 已入库：claim 级结论 → 01_生物学知识（含 quote/定位/L0-L3）；"
                     "生信知识(测序/流程/包/参数) → 03_测序方法；质控 → 02_质控参数。带 DOI 溯源。")},
            ensure_ascii=False, indent=2)
    return json.dumps(r, ensure_ascii=False)


def extract_all_papers(progress_cb=None) -> str:
    """一键入库（批I 2026-08-16；批O 2026-08-16 升级为结构化知识提取）：
    对文献库中未入库（kb_done≠true）的文献逐篇提取知识进知识库。
    （kb_done 与 knowledge_done 同步：提取成功即标记 kb_done。）

    progress_cb(phase, done, total, detail)。
    """
    r = json.loads(extract_all_knowledge(progress_cb=progress_cb))
    if r.get("ok"):
        r["note"] = ("kb-evidence-v3 结构化知识已写入 papers/knowledge/ 与 knowledge_base "
                     "五级目录；claim 级结论带 quote/定位/上下文，未通过门禁的保持可重试。")
    return json.dumps(r, ensure_ascii=False, indent=2)


def _md_blocks(md: str) -> list:
    """段落级切块（与前端 litSplitBlocks 同规则）：空行切块 + 标题行独立成块。

    批O2(2026-08-16)：保证译文与原文段落数严格 1:1，中英对照逐段对齐。
    """
    blocks = []
    for seg in re.split(r"\n\s*\n", md or ""):
        seg = seg.strip()
        if not seg:
            continue
        cur = []
        for ln in seg.splitlines():
            if re.match(r"^#{1,6}\s", ln) and cur:
                blocks.append("\n".join(cur))
                cur = []
            cur.append(ln)
        if cur:
            blocks.append("\n".join(cur))
    return blocks


def _batch_blocks(blocks: list, max_chars: int = 6000, max_blocks: int = 4) -> list:
    """段落分组（每批 ≤max_chars 字符 且 ≤max_blocks 段，块内保持完整段落）。"""
    batches, cur, cur_n, cur_b = [], [], 0, 0
    for b in blocks:
        if cur and (cur_b >= max_blocks or cur_n + len(b) > max_chars):
            batches.append(cur)
            cur, cur_n, cur_b = [], 0, 0
        cur.append(b)
        cur_n += len(b)
        cur_b += 1
    if cur:
        batches.append(cur)
    return batches


def _parse_numbered_output(out: str, n: int) -> list:
    """解析 '###N###' 编号译文输出 → [译文1, 译文2, ...]（缺失给空串）。"""
    res = [""] * n
    cur_idx, cur = None, []
    for ln in (out or "").splitlines():
        m = re.match(r"^#{1,6}\s*(\d{1,3})\s*#{1,6}\s*(.*)$", ln.strip())
        if not m:
            m = re.match(r"^###(\d{1,3})###\s*(.*)$", ln.strip())
        if m:
            idx = int(m.group(1))
            if cur_idx is not None and 1 <= cur_idx <= n and cur:
                res[cur_idx - 1] = "\n".join(cur).strip()
            cur_idx, cur = idx, ([m.group(2)] if m.group(2).strip() else [])
        elif cur_idx is not None:
            cur.append(ln)
    if cur_idx is not None and 1 <= cur_idx <= n and cur:
        res[cur_idx - 1] = "\n".join(cur).strip()
    return res


_TRANS_PROMPT_HEAD = (
    "你是生物医学文献翻译专家。把下面编号的段落逐一翻译成学术严谨的中文。\n"
    "输出格式（严格遵守）：每段先单独一行输出编号标记 ###N###（N=段落编号），"
    "紧接着输出该段译文（可多行）；下一段从新的 ###N### 行开始。\n"
    "规则：① 段落以 # 开头的保持 Markdown 标题格式（# 号与编号保留在行首）"
    "② 术语用规范译名，基因名/蛋白名/阈值/数字/单位/统计量保持原文"
    "③ 人名、机构名保留英文 ④ 忠实原文不意译不增删 ⑤ 不要输出任何解释。\n\n")


def _translate_block_batch(blocks: list) -> list:
    """按 ###N### 编号批量直译一组段落，返回与输入等长的译文列表。

    三层兜底：① 首次整批编号直译 ② 全空→整体重试 ③ 部分缺失→只对缺失段
    重新发一次小批（编号沿用原编号）。仍缺失的段由调用方单段兜底。
    """
    prompt = _TRANS_PROMPT_HEAD
    for i, b in enumerate(blocks):
        prompt += f"[{i + 1}]\n{b}\n\n"
    out = _llm_content(prompt, "lit_trans_blocks", temperature=0.2, max_tokens=12000,
                       retry_prefix="【不要思考，立即按 ###N### 编号输出译文】\n",
                       no_think=True)
    res = _parse_numbered_output(out, len(blocks))
    missing = [i for i, t in enumerate(res) if not t]
    if not any(res):
        # 全空（可能整段输出格式不符/推理占满）→ 整体重试
        out2 = _llm_content(
            "【重要：不要输出任何思考过程，立即按 ###N### 编号逐段输出译文，"
            "每段必须以 ###数字### 单独一行开头】\n" + prompt,
            "lit_trans_blocks_retry", temperature=0.1, max_tokens=12000,
            retry_prefix="【直接输出译文，不要思考】\n", no_think=True)
        res = _parse_numbered_output(out2, len(blocks))
        missing = [i for i, t in enumerate(res) if not t]
    if missing and any(res):
        # 部分缺失（多为输出截断）→ 缺失段单独再发一小批
        sub_prompt = _TRANS_PROMPT_HEAD
        for i in missing:
            sub_prompt += f"[{i + 1}]\n{blocks[i]}\n\n"
        out3 = _llm_content(
            "【重要：不要输出任何思考过程，立即按 ###N### 编号逐段输出译文】\n" + sub_prompt,
            "lit_trans_blocks_sub", temperature=0.1, max_tokens=12000,
            retry_prefix="【直接输出译文，不要思考】\n", no_think=True)
        part3 = _parse_numbered_output(out3, len(blocks))
        for i in missing:
            if part3[i]:
                res[i] = part3[i]
    return res


def _normalize_zh(results: list, blocks: list) -> list:
    """译文块归一化：折叠块内空行/残余编号；空块回填原文。保证 zh 段数 == 原文段数。"""
    zh_parts = []
    for i, t in enumerate(results):
        t = (t or "").strip()
        t = re.sub(r"\n\s*\n+", "\n", t)
        t = re.sub(r"^#{1,6}\s*\d{1,3}\s*#{1,6}\s*", "", t, count=1)
        zh_parts.append(t or (blocks[i] if i < len(blocks) else ""))
    return zh_parts


def _split_text_sentences(text: str, max_chars: int = 1800) -> list:
    """按句子边界把长文本切成 ≤max_chars 的片段（单句超长时硬切）。"""
    out, cur = [], ""
    for part in re.split(r"(?<=[.!?。！？])\s+", text or ""):
        if not part:
            continue
        if cur and len(cur) + len(part) + 1 > max_chars:
            out.append(cur.strip())
            cur = part
        else:
            cur = (cur + " " + part) if cur else part
        while len(cur) > max_chars:
            out.append(cur[:max_chars].strip())
            cur = cur[max_chars:]
    if cur.strip():
        out.append(cur.strip())
    return [x for x in out if x] or [(text or "").strip()]


def _split_units(blocks: list, max_chars: int = 1800) -> list:
    """块 → 翻译单元 [(块下标, 文本)…]。

    PDF→Markdown 常把整页/整节并成一个“段”（实测某篇 31 段里 18 段 >6000 字符、
    最大 8995），整段送模型单次要 30–120s 且极易被 max_tokens 截断。
    这里按句子边界把超大段拆成小单元，译完再拼回原段，中英对照仍严格 1:1。
    """
    units = []
    for bi, b in enumerate(blocks):
        if len(b) <= max_chars:
            units.append((bi, b))
        else:
            for piece in _split_text_sentences(b, max_chars):
                units.append((bi, piece))
    return units


def _join_unit_texts(pieces: list) -> str:
    """把同一段的单元译文拼回一段（相邻都是中文则不插空格）。"""
    out = ""
    for p in pieces:
        p = (p or "").strip()
        if not p:
            continue
        if not out:
            out = p
            continue
        if re.search(r"[\u4e00-\u9fff]$", out) or re.match(r"^[\u4e00-\u9fff]", p):
            out += p
        else:
            out += " " + p
    return out


def translate_paper(file_or_title: str, progress_cb=None, force: bool = False) -> str:
    """学术中文翻译（批N2 2026-08-16；批O2 2026-08-16 升级为段落级编号直译）。

    旧实现按 9000 字符整块直译，段落会合并/分裂 → 中英对照无法逐段对齐。
    新实现：PDF→Markdown → 段落切块（与前端 litSplitBlocks 同规则）→
    每批 ≤8 段按 ###N### 编号直译 → 译文段落数与原文严格 1:1。
    幂等：已翻译且非 force 直接返回（不重复花钱）。
    progress_cb(phase, done, total, detail)。
    """
    _cb = progress_cb or (lambda *a, **k: None)
    try:
        lib = json.loads(list_library()).get("library", [])
    except Exception:
        lib = []
    needle = (file_or_title or "").strip().lower()
    hit = None
    for e in lib:
        if needle and (needle in (e.get("file") or "").lower()
                       or needle in (e.get("title") or "").lower()):
            hit = e
            break
    if not hit:
        return json.dumps({"ok": False, "error": f"文献库中未找到 '{file_or_title}'"},
                          ensure_ascii=False)
    pdf_path = _resolve_paper_path(hit)
    if not pdf_path or not os.path.isfile(pdf_path):
        return json.dumps({"ok": False, "error": f"PDF 文件不存在: {pdf_path}"}, ensure_ascii=False)
    stem = os.path.splitext(hit.get("file") or "")[0]
    os.makedirs(_translations_dir(), exist_ok=True)
    zh_path = os.path.join(_translations_dir(), f"{stem}.zh.md")
    if not force and os.path.isfile(zh_path) and os.path.getsize(zh_path) > 100:
        return json.dumps({"ok": True, "skipped": True, "paper": hit.get("title"),
                           "file": hit.get("file"),
                           "note": "已翻译过（幂等跳过）。force=true 可重新翻译。"},
                          ensure_ascii=False)
    _cb("convert", 0, 1, f"PDF → Markdown: {hit.get('file')}")
    md = pdf_to_markdown(pdf_path)
    if not md.strip():
        return json.dumps({"ok": False, "error": "PDF 无文字层且 OCR 不可用"}, ensure_ascii=False)
    blocks = _md_blocks(md)
    if not blocks:
        return json.dumps({"ok": False, "error": "Markdown 切段失败"}, ensure_ascii=False)
    # 批O3：断点续译——服务重启中断后，从 .part.json 恢复已译段落，只补未译批次
    part_json = zh_path + ".part.json"
    results = [""] * len(blocks)
    if force and os.path.isfile(part_json):
        try:
            with open(part_json, encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, list) and len(saved) == len(blocks):
                results = saved
                _cb("convert", 0, 1, f"断点续译：已恢复 {sum(1 for t in saved if t)}/{len(blocks)} 段")
        except Exception as e:
            logger.warning(f"translation part load failed: {e}")

    def _flush_part():
        try:
            with open(part_json, "w", encoding="utf-8") as f:
                json.dump(results, f, ensure_ascii=False)
        except Exception as e:
            logger.warning(f"translation part flush failed: {e}")

    # 批P1(2026-09-17)：超大段先拆成小单元再翻译。实测单段 3630 字符的整段直译要 32s，
    # 8–9k 字符的段会顶到 120s 超时/被 max_tokens 截断 → 拆单元后单次输出小，快且不截断。
    _uns = _split_units(blocks)
    _unit_text = [""] * len(_uns)
    batches = _batch_blocks([t for _bi, t in _uns], max_chars=6000, max_blocks=4)
    indexed = []
    _off = 0
    for batch in batches:
        indexed.append((_off, batch))
        _off += len(batch)
    # 断点续译：已完成的段（.part.json 里已有译文）直接用旧结果，其单元不再翻
    _block_done = [bool(results[i]) for i in range(len(blocks))]
    _units_of = {}
    for _ui, (_bi, _t) in enumerate(_uns):
        _units_of.setdefault(_bi, []).append(_ui)

    def _block_flush(bi):
        """某段所有单元都译完 → 拼回该段（保证译文段数 == 原文段数）。"""
        if _block_done[bi]:
            return
        _idxs = _units_of.get(bi) or []
        if _idxs and all(_unit_text[j] for j in _idxs):
            results[bi] = _join_unit_texts([_unit_text[j] for j in _idxs])
            _block_done[bi] = True

    pending = []
    for off, batch in indexed:
        if all(_block_done[_uns[off + k][0]] for k in range(len(batch))):
            continue
        pending.append((off, batch))
    # 批P1：默认 5 路并发（MEMOMICS_LIT_TRANS_WORKERS 可覆盖）
    _mw = max(1, min(10, int(os.environ.get("MEMOMICS_LIT_TRANS_WORKERS", "6"))))
    if pending:
        _cb("translate", 0, len(pending),
            f"段落级编号直译 {len(pending)}/{len(indexed)} 批（{len(_uns)} 单元，并发{_mw}）")
    _n_done = 0
    try:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        def _one(off_batch):
            off, batch = off_batch
            return off, _translate_block_batch(batch)

        with ThreadPoolExecutor(max_workers=min(_mw, max(1, len(pending)))) as _ex:
            _futs = [_ex.submit(_one, ib) for ib in pending]
            for _f in as_completed(_futs):
                off, part = _f.result()
                for k, t in enumerate(part):
                    if t:
                        _unit_text[off + k] = t
                for bi in {_uns[off + k][0] for k in range(len(part))}:
                    _block_flush(bi)
                _n_done += 1
                _flush_part()  # 每完成一批落盘一次（服务重启可续）
                _cb("translate", _n_done, len(pending),
                    f"段落级翻译 {_n_done}/{len(pending)} 批（{sum(1 for d in _block_done if d)}/{len(blocks)} 段完成）")
    except Exception as e:
        logger.warning(f"parallel translate failed, fallback serial: {e}")
        _n_done = 0
        for off, batch in pending:
            part = _translate_block_batch(batch)
            for k, t in enumerate(part):
                if t:
                    _unit_text[off + k] = t
            for bi in {_uns[off + k][0] for k in range(len(part))}:
                _block_flush(bi)
            _n_done += 1
            _flush_part()
            _cb("translate", _n_done, len(pending), f"段落级翻译第 {_n_done}/{len(pending)} 批")
    # 缺单元兜底直译（单单元送模型，保证 1:1 完整）
    for _ui, (_bi, _txt) in enumerate(_uns):
        if _unit_text[_ui] or _block_done[_bi]:
            continue
        _cb("translate", _ui, len(_uns), f"补译第 {_ui + 1}/{len(_uns)} 单元")
        _unit_text[_ui] = _llm_content(
            "把下面这段英文文献翻译成学术严谨的中文（保持 Markdown 标题格式），"
            "输出为**单个段落，不要空行**，只输出译文：\n" + _txt,
            f"lit_trans_fix_{_ui}", temperature=0.2, max_tokens=6000,
            retry_prefix="【不要思考，立即输出译文】\n", no_think=True).strip()
        _block_flush(_bi)
        _flush_part()
    # 批O2c：块归一化——折叠块内空行/残余编号；仍为空的段落回填原文
    # （保证译文段落数与原文严格一致，中英对照逐段对齐不漂移）
    zh_parts = _normalize_zh(results, blocks)
    zh = "\n\n".join(zh_parts)
    if not zh.strip():
        return json.dumps({"ok": False, "error": "翻译失败：LLM 未返回译文"}, ensure_ascii=False)
    _cb("write", len(blocks), len(blocks), "写入 translations/<名>.zh.md")
    with open(zh_path, "w", encoding="utf-8") as f:
        f.write(zh)
    try:
        if os.path.isfile(part_json):
            os.remove(part_json)
    except Exception:
        pass
    # 索引标记 translated + 段落数（对照对齐依据）
    try:
        _idx_file = os.path.join(_library_dir(), ".pdf_index.json")

        def _mut(idx):
            hit_found = False
            for _e in idx if isinstance(idx, list) else []:
                if isinstance(_e, dict) and _e.get("file") == hit.get("file"):
                    _e["translated"] = True
                    _e["translation_blocks"] = len(blocks)
                    hit_found = True
            return hit_found

        update_index(_mut, path=_idx_file, default=[])
    except Exception as e:
        logger.warning(f"translated mark failed: {e}")
    _cb("done", len(blocks), len(blocks), "翻译完成")
    # 2026-10-07：译完顺手重建双语对照缓存（句级锚定），对照视图打开零等待
    try:
        threading.Thread(target=lambda: build_bilingual(hit.get("file") or "", rebuild=True),
                         daemon=True).start()
    except Exception:
        pass
    return json.dumps({"ok": True, "paper": hit.get("title"), "file": hit.get("file"),
                       "translation_file": f"memomics_home/papers/translations/{stem}.zh.md",
                       "blocks": len(blocks), "chars": len(zh)}, ensure_ascii=False, indent=2)


# ── 方向1：全文思路提炼（给人看，批J 2026-08-16）──
_SUMMARY_FIELDS = ["idea", "background", "species", "tissue", "problem",
                   "solution", "methods", "conclusion", "validation"]
_SUMMARY_FIELD_LABELS = {
    "idea": "思路", "background": "背景", "species": "物种", "tissue": "组织",
    "problem": "问题", "solution": "怎么解决", "methods": "方法",
    "conclusion": "结论", "validation": "怎么验证",
}


def _summaries_dir() -> str:
    return os.path.join(_library_dir(), "summaries")


def _translations_dir() -> str:
    return os.path.join(_library_dir(), "translations")


def _knowledge_dir() -> str:
    return os.path.join(_library_dir(), "knowledge")


def _load_summary_file(stem: str) -> str:
    p = os.path.join(_summaries_dir(), f"{stem}.md")
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except Exception:
        return ""


def _resolve_paper_path(entry: dict) -> str:
    """文献 PDF 实际路径解析（批O5 2026-08-16：发布包可移植）。

    索引里存的是打包机上的绝对路径；用户解压到别的目录后路径失效。
    兜底策略：① 存路径存在直接用 ② 按文件名在当前文献库根目录找
    ③ 找不到才返回原路径（调用方会给出"PDF 不存在"错误）。
    """
    p = (entry.get("path") or "").strip()
    if p and os.path.isfile(p):
        return p
    f = (entry.get("file") or "").strip()
    if f:
        cand = os.path.join(_library_dir(), f)
        if os.path.isfile(cand):
            return cand
        # 宽松兜底：库内递归找同名文件（防历史条目放在子目录）
        try:
            for root, _dirs, fs in os.walk(_library_dir()):
                _dirs[:] = [d for d in _dirs if not d.startswith(".")]
                if f in fs:
                    return os.path.join(root, f)
        except Exception:
            pass
    return p


def _find_raw_entry(file_or_title: str) -> dict:
    """在两份索引里找原始条目：精确 file > 精确 DOI > 精确 title > 唯一/前缀子串。

    旧实现纯子串取第一个命中，短关键词（如 "cell"）或相似文件名容易串文献。
    """
    raw = (file_or_title or "").strip()
    needle = raw.lower()
    if not needle:
        return {}
    nd = canon_doi(raw)
    all_entries = []
    for idx_path in (os.path.join(_library_dir(), ".pdf_index.json"),
                     _agent_papers_index()):
        if not idx_path or not os.path.isfile(idx_path):
            continue
        try:
            for e in _load_index(idx_path):
                if isinstance(e, dict):
                    all_entries.append(e)
        except Exception as ex:
            logger.warning(f"_find_raw_entry skip unreadable index: {ex}")
    for e in all_entries:
        if (e.get("file") or "").strip().lower() == needle:
            return e
    if nd:
        for e in all_entries:
            if canon_doi(e.get("doi")) == nd:
                return e
    for e in all_entries:
        if (e.get("title") or "").strip().lower() == needle:
            return e
    cands = [e for e in all_entries
             if needle in (e.get("file") or "").lower()
             or needle in (e.get("title") or "").lower()]
    if cands:
        cands.sort(key=lambda e: (0 if (e.get("file") or "").lower().startswith(needle) else 1,
                                  len(e.get("title") or e.get("file") or "")))
        return cands[0]
    return {}


def _parse_summary_md(md: str) -> dict:
    """把 summaries/<stem>.md 的九项标题反解析回 dict（index 缺失时的兜底）。"""
    out = {}
    label_to_key = {v: k for k, v in _SUMMARY_FIELD_LABELS.items()}
    cur = None
    for ln in (md or "").splitlines():
        if ln.startswith("## "):
            key = label_to_key.get(ln[3:].strip())
            cur = key
            out.setdefault(key, [])
            continue
        if cur and ln.strip():
            out[cur].append(ln.strip())
    return {k: "\n".join(v).strip() for k, v in out.items() if v}


def _citations_for(entry: dict) -> dict:
    """为文献条目生成全套专业引文（GB/T 7714 ×2 / APA / NLM / MLA / BibTeX / RIS）。"""
    try:
        from memomics.bio_tools.reference_library import (_to_bibtex, _to_ris,
                                                          format_citation)
    except Exception:
        return {}
    meta = {"title": entry.get("title") or "", "authors": entry.get("authors") or "",
            "year": entry.get("year") or "", "doi": entry.get("doi") or "",
            "journal": entry.get("journal") or "",
            "url": entry.get("url") or (f"https://doi.org/{entry['doi']}" if entry.get("doi") else ""),
            "entry_type": entry.get("entry_type") or "article",
            "volume": entry.get("volume") or "", "issue": entry.get("issue") or "",
            "pages": entry.get("pages") or "", "pmid": entry.get("pmid") or ""}
    out = {"bibtex": _to_bibtex(meta), "ris": _to_ris(meta)}
    for style in ("gbt7714-numeric", "gbt7714-author-year", "apa", "nlm", "mla"):
        try:
            out[style] = format_citation(meta, style)
        except Exception as e:
            logger.warning(f"citation {style} failed: {e}")
            out[style] = ""
    return out


def get_summary(file_or_title: str) -> str:
    """查看某篇文献的完整详情（批O 2026-08-16 修复：从原始索引读全文摘要/作者/知识）。

    修复历史 bug：旧实现从 list_library 投影读 summary/authors（投影里根本没有
    这两个字段）→ 九项摘要恒为空、引用恒无作者。现在直读 .pdf_index.json 原始条目，
    摘要缺失时回退解析 summaries/<stem>.md。
    """
    hit = _find_raw_entry(file_or_title)
    if not hit:
        return json.dumps({"ok": False, "error": f"文献库中未找到 '{file_or_title}'"},
                          ensure_ascii=False)
    summary = dict(hit.get("summary") or {})
    stem = os.path.splitext(hit.get("file") or "")[0]
    md = _load_summary_file(stem)
    if not md and summary.get("markdown"):
        md = summary.get("markdown", "")
    if not summary:
        parsed = _parse_summary_md(md)
        if parsed:
            summary = parsed
    src_md = os.path.join(_markdown_dir(), f"{stem}.md")
    zh_md = os.path.join(_translations_dir(), f"{stem}.zh.md")
    knowledge = hit.get("knowledge") or {}
    k_md = os.path.join(_knowledge_dir(), f"{stem}.md")
    return json.dumps({"ok": True, "file": hit.get("file"), "title": hit.get("title"),
                       "journal": hit.get("journal"), "year": hit.get("year"),
                       "doi": hit.get("doi"), "authors": hit.get("authors") or [],
                       "volume": hit.get("volume") or "", "issue": hit.get("issue") or "",
                       "pages": hit.get("pages") or "", "pmid": hit.get("pmid") or "",
                       "imported_by": hit.get("imported_by") or "",
                       "summary": summary, "markdown": md,
                       "knowledge": knowledge,
                       "markdown_file": src_md.replace("\\", "/") if os.path.isfile(src_md) else "",
                       "translation_file": zh_md.replace("\\", "/") if os.path.isfile(zh_md) else "",
                       "knowledge_file": k_md.replace("\\", "/") if os.path.isfile(k_md) else "",
                       "citations": _citations_for(hit),
                       "summary_done": bool(hit.get("summary_done")),
                       "knowledge_done": bool(hit.get("knowledge_done")),
                       "kb_done": bool(hit.get("kb_done")),
                       "translated": bool(hit.get("translated")),
                       "meta_complete": bool(hit.get("volume") and hit.get("pages")),
                       }, ensure_ascii=False)


def summarize_paper(file_or_title: str, progress_cb=None, force: bool = False) -> str:
    """全文思路提炼（方向1，给人看）：9 项结构化摘要 + summaries/<名>.md 落盘。

    独立调用 LLM API（deepseek-v4-flash），模板与 literature-full-summary skill 一致。
    progress_cb(phase, done, total, detail)。force=True 时即使已提炼也重新提炼
    （默认幂等：已提炼直接返回，防并发重复调用烧 token）。
    """
    _cb = progress_cb or (lambda *a, **k: None)
    try:
        lib = json.loads(list_library()).get("library", [])
    except Exception:
        lib = []
    needle = (file_or_title or "").strip().lower()
    hit = None
    for e in lib:
        if needle and (needle in (e.get("file") or "").lower()
                       or needle in (e.get("title") or "").lower()):
            hit = e
            break
    if not hit:
        return json.dumps({"ok": False, "error": f"文献库中未找到 '{file_or_title}'"},
                          ensure_ascii=False)
    # 幂等守卫：直读索引原始条目（list_library 投影不含 summary 对象）
    _raw = {}
    for _e in _load_index(os.path.join(_library_dir(), ".pdf_index.json")):
        if _e.get("file") == hit.get("file"):
            _raw = _e
            break
    if not force and _raw.get("summary_done") and _raw.get("summary"):
        return json.dumps({"ok": True, "skipped": True, "paper": hit.get("title"),
                           "file": hit.get("file"),
                           "note": "已提炼过（幂等跳过）。如需重新提炼，用 force=true。"},
                          ensure_ascii=False)
    pdf_path = _resolve_paper_path(hit)
    if not pdf_path or not os.path.isfile(pdf_path):
        return json.dumps({"ok": False, "error": f"PDF 文件不存在: {pdf_path}"}, ensure_ascii=False)
    # 批N(2026-08-16)：PDF → Markdown 落盘 → 分节分块解读（替代 30K 字符一锅炖）
    _cb("convert", 0, 1, f"PDF → Markdown: {hit.get('file')}")
    md_text = pdf_to_markdown(pdf_path)
    if not md_text.strip():
        return json.dumps({"ok": False, "error": "PDF 无文字层且 OCR 不可用"}, ensure_ascii=False)
    stem = os.path.splitext(hit.get("file") or "")[0]
    md_path = os.path.join(_markdown_dir(), f"{stem}.md")
    _cb("summarize", 0, 1, f"分节解读(9项): {hit.get('title') or hit.get('file')} (md {len(md_text)} 字符)")
    base = (
        "你是生物医学文献解读员。按 literature-full-summary skill 的九问模板逐项提炼：\n"
        'JSON 字段：{"idea":"作者核心想法/切入点","background":"领域现状与空白",'
        '"species":"human/mouse/...","tissue":"skeletal_muscle/liver/...",'
        '"problem":"要回答的具体科学问题","solution":"如何设计实验/分析来回答",'
        '"methods":"关键技术/算法/统计方法(含阈值)","conclusion":"主要发现与结论",'
        '"validation":"如何验证(独立队列/实验/交叉方法)"}\n'
        "规则：每项 2-6 句中文，忠实原文；缺项写'未提及'，禁止编造；物种/组织用英文小写。\n"
        f"文献标题: {hit.get('title')} | 期刊: {hit.get('journal')} | DOI: {hit.get('doi')}\n"
    )
    summary = {}
    bullets = {}  # 批O: 合并失败时的兜底（分块要点直接拼成九项，不再整篇失败）
    try:
        if len(md_text) <= 18000:
            # 短文献：单次调用（Markdown 结构化后质量更好）
            txt = _llm_content(
                base + "输出 JSON 对象（不要其他文字）。以下为文献 Markdown（# 为标题）:\n" + md_text,
                "lit_summary", temperature=0.3, max_tokens=6000,
                retry_prefix="【重要：不要输出任何思考过程，立即输出最终 JSON 对象，第一个字符必须是 { 】\n",
                no_think=True)
            summary = _parse_json_object(txt)
        else:
            # 长文献：分节分块 → 每块提炼要点 → 合并成 9 项
            _cb("summarize", 0, 1, f"长文献分块解读: {len(_split_md_sections(md_text))} 节")
            chunks = _chunk_sections(_split_md_sections(md_text))
            bullets = {k: [] for k in _SUMMARY_FIELDS}

            def _sum_prompt(_i, chunk):
                return ("你是文献解读助手。对下面的文献片段，按 9 个字段各提炼 1-2 句要点，"
                        '输出 JSON：{"idea":[],"background":[],"species":[],"tissue":[],'
                        '"problem":[],"solution":[],"methods":[],"conclusion":[],"validation":[]}'
                        "（值都是字符串数组；该片段没涉及的字段给空数组；不要其他文字）\n" + chunk)

            _parts = _llm_chunks_parallel(
                chunks, _sum_prompt, "lit_chunk", progress_cb=_cb, phase="summarize",
                max_tokens=6000, retry_prefix="【不要思考，立即输出 JSON 数组，第一个字符必须是 { 】\n")
            for part in _parts:
                for k in _SUMMARY_FIELDS:
                    for v in (part.get(k) or []):
                        if isinstance(v, str) and v.strip():
                            bullets[k].append(v.strip())
            merged = "\n".join(f"{k}: " + "；".join(bullets[k][:12]) for k in _SUMMARY_FIELDS)
            txt = _llm_content(
                base + "以下是从全文各节提炼出的要点（按字段聚合），请据此写出最终的 9 项摘要，"
                "输出 JSON 对象（不要其他文字）:\n" + merged[:9000],
                "lit_summary_merge", temperature=0.3, max_tokens=12000,
                retry_prefix="【不要思考，立即输出最终 JSON 对象，第一个字符必须是 { 】\n",
                no_think=True)
            summary = _parse_json_object(txt)
    except Exception as e:
        logger.warning(f"lit_summary LLM 调用异常: {e}")
        summary = {}
    if not summary and bullets and any(bullets.values()):
        # 批O 兜底：合并调用失败时直接用分块要点拼九项（不烧 token、不整篇失败）
        logger.warning(f"lit_summary merge 失败，用分块要点兜底: file={hit.get('file')}")
        summary = {k: ("；".join(v[:8]) if v else "") for k, v in bullets.items()}
    if not summary or not any(summary.get(k) for k in _SUMMARY_FIELDS):
        logger.warning(f"lit_summary 最终失败: file={hit.get('file')}")
        return json.dumps({"ok": False,
                           "error": f"未能提炼出摘要（{hit.get('file')}：LLM 未输出有效 JSON，"
                                    "已自动重试；可稍后再试）"},
                          ensure_ascii=False)
    # 落盘 summaries/<stem>.md + 索引标记
    _cb("write", 1, 1, "写入摘要文件 + 标记已提炼")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    md_lines = [f"# {hit.get('title') or hit.get('file')}",
                f"> 期刊 {hit.get('journal') or '—'} · {hit.get('year') or '—'} · DOI {hit.get('doi') or '—'} · 提炼于 {now}",
                ""]
    for k in _SUMMARY_FIELDS:
        v = str(summary.get(k) or "").strip() or "未提及"
        md_lines.append(f"## {_SUMMARY_FIELD_LABELS[k]}\n\n{v}\n")
    md = "\n".join(md_lines)
    os.makedirs(_summaries_dir(), exist_ok=True)
    with open(os.path.join(_summaries_dir(), f"{stem}.md"), "w", encoding="utf-8") as f:
        f.write(md)
    try:
        _idx_file = os.path.join(_library_dir(), ".pdf_index.json")

        def _mut(idx):
            found = False
            for _e in idx if isinstance(idx, list) else []:
                if isinstance(_e, dict) and _e.get("file") == hit.get("file"):
                    _e["summary"] = dict(summary)
                    _e["summary"].update({"markdown_file": f"papers/summaries/{stem}.md",
                                          "extracted_at": now})
                    _e["summary_done"] = True
                    found = True
            return found

        update_index(_mut, path=_idx_file, default=[])
    except Exception as e:
        logger.warning(f"summary mark failed: {e}")
    _cb("done", 1, 1, "全文提炼完成")
    return json.dumps({"ok": True, "paper": hit.get("title"), "file": hit.get("file"),
                       "summary": summary, "markdown_file": f"memomics_home/papers/summaries/{stem}.md"},
                      ensure_ascii=False, indent=2)


def summarize_all_papers(progress_cb=None) -> str:
    """一键全文提炼（方向1）：只处理未提炼（summary_done≠true）的文章。"""
    try:
        lib = json.loads(list_library()).get("library", [])
    except Exception:
        lib = []
    if not lib:
        return json.dumps({"ok": False, "error": "文献库为空"}, ensure_ascii=False)
    pending = [e for e in lib if not e.get("summary_done")]
    if not pending:
        return json.dumps({"ok": True, "total": len(lib), "pending": 0,
                           "results": [], "note": "全部文章都已提炼"},
                          ensure_ascii=False)
    _cb = progress_cb or (lambda *a, **k: None)
    n = len(pending)
    results = [None] * n
    # 2026-10-07 提速：篇级 2 路并发（篇内块级并发不变；MEMOMICS_LIT_PAPER_WORKERS 可调）
    _pw = max(1, min(3, int(os.environ.get("MEMOMICS_LIT_PAPER_WORKERS", "2"))))

    def _one(i, e):
        name = e.get("file") or e.get("title") or ""
        _cb("paper", i, n, f"[{i + 1}/{n}] 全文提炼: {e.get('title') or name}")
        try:
            r = json.loads(summarize_paper(name, progress_cb=(
                lambda ph, d, t, det, _i=i: _cb(ph, _i + (d / max(t, 1)) * 0.9, n,
                                                f"[{_i + 1}/{n}] {det}")
            )))
        except Exception as ex:
            r = {"ok": False, "error": str(ex)[:200]}
        return i, {"paper": e.get("title") or name, "ok": r.get("ok"),
                   "error": r.get("error", "")}

    with ThreadPoolExecutor(max_workers=_pw) as ex:
        for fut in as_completed([ex.submit(_one, i, e) for i, e in enumerate(pending)]):
            i, row = fut.result()
            results[i] = row
    results = [r for r in results if r]
    ok_n = sum(1 for r in results if r["ok"])
    _cb("done", n, n, f"全文提炼完成: {ok_n}/{n} 篇成功")
    return json.dumps({"ok": ok_n > 0, "total": len(lib), "pending": n, "succeeded": ok_n,
                       "results": results,
                       "note": "9 项摘要已写入 memomics_home/papers/summaries/，可在文献库查看。"},
                      ensure_ascii=False, indent=2)


# ── 方向3：结构化知识提取（生物学知识 + 生信知识，批O 2026-08-16）──
# 2026-10-31 证据链升级（kb-evidence-v2）：claim 级 quote/上下文/claim-specific validation；
# 方法/参数类（测序/流程/软件/参数/QC/数据库）不做可信度分级，只要求 source 溯源。
# kb-evidence-v2 的常量、归一化与校验统一在 evidence_chain.py；
# 这里只保留渲染与入库适配，避免“提示词/后端各有一套等级规则”。


_KNOWLEDGE_SCHEMA_HINT = (
    '{"biology":{"conclusions":['
    '{"id":"C01","text":"一个原子生物结论（中文，一句；不把方法、结果、推测混在一起）",'
    '"evidence_level":"L0|L1|L2|L3",'
    '"source":{"doi":"文章 DOI","locator":"章节/图号/页码，如 Results 第2段 / Fig.3B / p.7",'
    '"quote":"支持该结论的英文原文原句（逐字复制，不翻译）","type":"primary|secondary"},'
    '"assay":"与该结论直接相关的测序或实验技术（如 snRNA-seq / RNAscope / IF；不适用写原文未报告）",'
    '"experimental_object":"物种、组织、细胞/模型（物种用 Homo_sapiens/Mus_musculus/Rattus_norvegicus 等专业名）",'
    '"species":["Homo_sapiens|Mus_musculus|Rattus_norvegicus|Macaca_mulatta"],'
    '"tissue":"skeletal_muscle",'
    '"cohort":"样本量 n、分组、条件、独立队列；未报告写原文未报告",'
    '"background":"该结论回答的具体科学问题（不要写套话）",'
    '"validation":{"method":"针对该结论的直接验证方法；湿实验必须具体，计算证据写计算/组学方法",'
    '"locator":"验证对应的图/表/章节","claim_specific":true,'
    '"design":"wet_lab|computational|clinical|secondary|speculation"},'
    '"evidence_type":"computational|wet_lab|clinical|secondary|speculation|observational",'
    '"grading_reason":"为什么是该级；明确指出它不能支持什么"}'
    '],'
    '"markers":[{"gene":"基因名","cell_type":"被注释的细胞类型/区域","direction":"up|down|na",'
    '"species":["Mus_musculus"],'
    '"assay":"用于注释的实验/测序技术","context":"该 marker 的用途或限定条件",'
    '"source":{"doi":"文章 DOI","locator":"章节/图号/页码","quote":"英文原句"}}],'
    '"wet_lab":[{"experiment":"湿实验名称（如 CUBIC 全组织成像 / RNAscope / 动物干预）",'
    '"model":"物种、组织、细胞/动物模型（专业物种名）","species":["Mus_musculus"],'
    '"conditions":"分组、时间点、处理条件","reagents":[{"name":"试剂/抗体/探针","vendor":"厂商",'
    '"catalog":"货号","dose":"浓度/稀释/剂量"}],"readout":"读数/定量指标","n":"样本量",'
    '"source":{"doi":"文章 DOI","locator":"章节/图号/页码","quote":"英文原句"}}],'
    '"organoids":[{"name":"类器官/3D 培养名称","species":["Homo_sapiens"],"tissue":"skeletal_muscle",'
    '"model_type":"organoid","media":"培养基","cytokines":["细胞因子/生长因子"],"matrix":"基质胶/支架",'
    '"duration":"培养时长","passage":"传代数","readout":"读数/应用",'
    '"source":{"doi":"文章 DOI","locator":"章节/图号/页码","quote":"英文原句"}}]},'
    '"bioinfo":{"sequencing":[{"tech":"测序技术(如 scRNA-seq 10x v3)","platform":"测序平台",'
    '"library":"建库","read_depth":"测序深度/读数"}],'
    '"pipeline":["分析步骤1 → 步骤2 → ..."],'
    '"software":[{"name":"软件/包名","version":"版本","lang":"R/Python","purpose":"用途"}],'
    '"parameters":[{"tool":"所属工具","param":"参数名","value":"参数值","context":"使用场景"}],'
    '"qc_params":[{"param":"质控参数","value":"阈值","context":"说明"}],'
    '"reference_genome":"参考基因组","databases":[{"name":"数据库","purpose":"用途"}]}}'
)

_EVIDENCE_RULES = (
    "硬规则（kb-evidence-v3，必须逐条遵守）：\n"
    "① biology.conclusions 只从 RESULTS 小节（含其子标题）提取；SUMMARY/ABSTRACT/eTOC/"
    "INTRODUCTION/DISCUSSION/METHODS/REFERENCES/图注不作为 claim 来源；Discussion 只允许 "
    "Limitations 产 L0。若本片段不是 RESULTS，biology.conclusions 输出 []，只提 bioinfo。\n"
    "② 每个片段只输出 3–6 条高价值、原子化的结论；优先不同图/不同实验的结论；同一句不要拆成"
    "多条重复 claim；整篇最终 8–15 条。\n"
    "③ 每条必须给 source.quote（英文原句，逐字复制）和 source.locator（必须含 Results 小节名 + "
    "Fig.X/图号/页码）；没有图号或定位就删掉该条，不能改写或编造 quote。\n"
    "④ L2 必须是针对该条结论的直接湿实验/功能验证，validation.claim_specific=true；"
    "只有整篇论文有 IF/RNAscope/动物实验、但这条结论的 validation 是 snRNA/UMAP/聚类/差异表达/"
    "CellChat/富集/相关分析 → 只能 L1。3D 成像、共聚焦、RNAscope、CUBIC、EdU、动物/细胞实验"
    "都算湿实验，必须在 validation.method 写明。\n"
    "⑤ L3 只给临床试验、随机/前瞻研究或足够规模（默认 n≥100）的独立临床验证；"
    "人组织小样本（如 n=3–20）、观察性 bulk、公共芯片再分析不是 L3。\n"
    "⑥ 综述/二手转述 source.type=secondary 最高 L1；预印本 source.type=preprint 最高 L1；"
    "数据库注释（CellMarker/PanglaoDB 等）source.type=database 只算线索（L0）。"
    "不要把综述引用的原始实验当成该综述自己的 L2。\n"
    "⑦ L0 = 无来源或来源无法核实（没有 DOI、DOI 核不上、找不到原文、quote 回查不上）；"
    "作者推测/未来工作同样归 L0。L0 只作线索，不得当结论。\n"
    "⑦b L1 = 来源已核实：source.doi 真实且与本文一致、source.quote 逐字出现在原文、"
    "source.locator 含 Results 小节名 + Fig.X/页码；任何一项核实不了就只能是 L0，不许写 L1。\n"
    "⑦c 三件事必须分开写：①原文给出**相反**结论 → source.contradicted=true（系统记 contradicted）；"
    "②原文只是“未来工作/推测/未验证” → 照常 L0（系统记 unsupported）；"
    "③根本没查到出处 → 不写 source（系统记 no_source）。三者都不能说成“有证据”。\n"
    "⑧ 每条必须写 assay、experimental_object、cohort、background；确实不适用写“不适用”，"
    "未报告写“原文未报告”，不能留空。\n"
    "⑨ 方法/参数/QC 只进 bioinfo，标 source_only，不参与 L0–L3。\n"
    "⑩ bioinfo 只保留可复用的测序平台/建库/流程/软件/参数/QC；同一技术、软件或参数不要重复；"
    "平台/版本/深度原文未报告时不要单独列一条；总数控制在 sequencing≤12、software≤20、"
    "parameters≤25、qc_params≤15。\n"
    "⑪ markers 只收文章明确用于注释/鉴定的 marker（gene → cell_type/region），必须有 assay 和"
    "source；不要把所有差异基因倒进来，总数≤20。\n"
    "⑫ wet_lab 只收真正的湿实验：写清 experiment、model、conditions、reagents（名称/厂商/货号/"
    "浓度或稀释）、readout、n 和 source；总数≤8。没有湿实验就输出 []，不要编造。\n"
    "⑬ 物种统一用专业名：Homo_sapiens / Mus_musculus / Rattus_norvegicus / Macaca_mulatta / "
    "Macaca_fascicularis / Danio_rerio / Drosophila_melanogaster / Caenorhabditis_elegans / "
    "Sus_scrofa / Oryctolagus_cuniculus；不要混用 human/mouse/rat/小鼠/大鼠。\n"
    "⑭ 实验性文章同样按此 schema：有 marker 就填 markers，有湿实验就填 wet_lab；没有就空数组。\n"
    "⑮ 类器官/3D 培养放 organoids：name、species、tissue、model_type=organoid、media、cytokines、"
    "matrix、duration、passage、readout、source；没有就空数组。\n"
    "⑯ 组织统一用受控名：skeletal_muscle / cardiac_muscle / smooth_muscle / liver / brain / lung / "
    "kidney / heart / blood / pbmc / bone_marrow / spleen / intestine / colon / skin / adipose / "
    "pancreas / retina / eye / bladder / uterus / prostate / ovary / testis / thymus / tumor / other；"
    "model_type 统一用 in_vivo / ex_vivo / organoid / cell_line / primary_cells / human_sample / other。"
)


_AI_SCHEMA_HINT = (
    '{"ai":{"problem":"论文要解决的 AI/科研智能体问题",'
    '"method":"核心方法/系统/框架（一句）",'
    '"architecture":["关键组件/模块/流程，最多 8 条"],'
    '"contributions":["作者声称的贡献，最多 6 条"],'
    '"benchmarks":[{"name":"benchmark/数据集","task":"任务","metric":"指标",'
    '"result":"本文结果（数字必须原文原样）","baseline":"最强 baseline/对比",'
    '"source":{"doi":"文章 DOI","locator":"章节/表/图/页码","quote":"英文原句"}}],'
    '"results":["关键实验结果（数字原样）"],'
    '"limitations":["作者承认或实验暴露的局限"],'
    '"claims":[{"text":"可复核的 AI 结论（如某模块在什么设定下提升什么指标）",'
    '"evidence_level":"L1|L2",'
    '"source":{"doi":"文章 DOI","locator":"章节/表/图/页码","quote":"英文原句"},'
    '"evaluation":"benchmark/消融/人工评审等证据类型"}]}}'
)
_AI_RULES = (
    "AI 论文提炼硬规则：\n"
    "① 只输出与 AI/科研智能体相关的问题、方法、架构、benchmark、结果、局限、claims；"
    "不要提取生物 marker/湿实验/类器官。\n"
    "② benchmark 的 name/task/metric/result/baseline 必须原文原样；数字不许改写或估算。\n"
    "③ claims 只保留有 source.quote 和 locator 的结论；L2=有 benchmark/消融/人工评审直接支持，"
    "L1=仅有方法描述或间接证据。\n"
    "④ 不要把作者展望写成结果；limitations 只写作者承认或结果直接暴露的。\n"
    "⑤ 分类子类由系统 tags 决定（frameworks/benchmarks/evaluation/agent_design/systems/applications/overview）。"
)


def _md_table(rows: list, columns: list) -> str:
    if not rows:
        return ""
    head = "| " + " | ".join(columns) + " |\n| " + " | ".join(["---"] * len(columns)) + " |\n"
    body = ""
    for r in rows:
        if not isinstance(r, dict):
            continue
        cells = [str(r.get(c) or "").replace("\n", " ").replace("|", "/") for c in columns]
        body += "| " + " | ".join(cells) + " |\n"
    return head + body


def _unknown_value(value) -> bool:
    s = str(value or "").strip().lower()
    return (not s) or s in {"原文未报告", "未报告", "not reported", "n/a", "na", "none",
                            "unknown", "—", "-", "未提供"} or "未报告" in s


def _compact_rows(rows, keys, limit: int, drop_if: tuple = ()):
    """Dedupe/cap bioinfo rows and drop generic rows that carry no reusable value."""
    out, seen = [], set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        vals = {k: str(row.get(k) or "").strip() for k in keys}
        if not vals.get(keys[0]) or _unknown_value(vals.get(keys[0])):
            continue
        if drop_if and all(_unknown_value(vals.get(k)) for k in drop_if):
            continue
        sig = tuple(vals[k].lower() for k in keys)
        if sig in seen:
            continue
        seen.add(sig)
        out.append({**row, **vals})
        if len(out) >= limit:
            break
    return out


def _compact_bioinfo(bi: dict) -> dict:
    """Keep the reusable methods/params, not a paper-wide dump of every table row."""
    bi = dict(bi or {})
    bi["sequencing"] = _compact_rows(
        bi.get("sequencing"), ["tech", "platform", "library", "read_depth"], 12,
        drop_if=("platform", "library", "read_depth"))
    bi["software"] = _compact_rows(
        bi.get("software"), ["name", "version", "lang", "purpose"], 20,
        drop_if=("version", "lang", "purpose"))
    bi["parameters"] = _compact_rows(
        bi.get("parameters"), ["tool", "param", "value", "context"], 25,
        drop_if=("value",))
    bi["qc_params"] = _compact_rows(
        bi.get("qc_params"), ["param", "value", "context"], 15,
        drop_if=("value",))
    bi["databases"] = _compact_rows(
        bi.get("databases"), ["name", "purpose"], 8,
        drop_if=("purpose",))
    pipe, seen = [], set()
    for step in bi.get("pipeline") or []:
        s = str(step or "").strip()
        if s and s not in seen:
            seen.add(s)
            pipe.append(s)
        if len(pipe) >= 20:
            break
    bi["pipeline"] = pipe
    return bi


def _is_ai_tags(tags: dict) -> bool:
    return str((tags or {}).get("domain") or "").lower() == "ai"


def _merge_ai(base: dict, extra: dict) -> dict:
    out = dict(base or {})
    for key in ("architecture", "contributions", "results", "limitations", "benchmarks", "claims"):
        vals = list(out.get(key) or [])
        seen = {json.dumps(x, ensure_ascii=False, sort_keys=True) for x in vals}
        for x in (extra or {}).get(key) or []:
            sig = json.dumps(x, ensure_ascii=False, sort_keys=True)
            if sig not in seen:
                seen.add(sig)
                vals.append(x)
        out[key] = vals
    for key in ("problem", "method"):
        if not out.get(key) and (extra or {}).get(key):
            out[key] = extra[key]
    return out


def _ai_to_markdown(ai: dict, title: str, meta_line: str) -> str:
    ai = ai or {}
    L = [f"# {title}", f"> {meta_line}", "", "## 🤖 AI / 科研智能体"]
    if ai.get("problem"):
        L.append(f"### 问题\n{ai['problem']}\n")
    if ai.get("method"):
        L.append(f"### 方法\n{ai['method']}\n")
    for label, key in (("关键组件", "architecture"), ("贡献", "contributions"),
                       ("结果", "results"), ("局限", "limitations")):
        vals = ai.get(key) or []
        if vals:
            L.append(f"### {label}\n" + "\n".join(f"- {v}" for v in vals) + "\n")
    benches = ai.get("benchmarks") or []
    if benches:
        L.append("### Benchmark\n" + _md_table(
            benches, ["name", "task", "metric", "result", "baseline"]) + "\n")
    claims = ai.get("claims") or []
    if claims:
        L.append("### 可复核 claim")
        for c in claims:
            src = c.get("source") or {}
            L.append(f"- **[{c.get('evidence_level') or 'L1'}]** {c.get('text') or ''}")
            if src.get("quote"):
                L.append(f"  - 原文：{src['quote']}")
            L.append(f"  - 位置：{src.get('locator') or '—'} ｜ 评估：{c.get('evaluation') or '—'}")
        L.append("")
    return "\n".join(L)


def _knowledge_to_markdown(k: dict, title: str, meta_line: str) -> str:
    """结构化知识 JSON → 人类可读 Markdown（knowledge/<stem>.md）。"""
    bio = k.get("biology") or {}
    bi = k.get("bioinfo") or {}
    L = [f"# {title}", f"> {meta_line}", ""]
    L.append("## 🧬 生物学知识")
    # 证据链（kb-evidence-v2）：结论带 [L0-L3] 级别 + claim 级 quote/上下文/验证
    _concs = [_normalize_conclusion_item(c) for c in (bio.get("conclusions") or [])]
    _concs = [c for c in _concs if c["text"]]
    if _concs:
        _stats = _evidence_chain_stats(k)
        _dist = _stats["level_distribution"]
        L.append("### 📌 原子结论（kb-evidence-v2：L0 无来源或核不了 / L1 来源已核实 / L2 原文有实验验证 / L3 临床验证）")
        L.append(f"> 本篇证据分布：L3×{_dist['L3']} · L2×{_dist['L2']} · L1×{_dist['L1']} · L0×{_dist['L0']}"
                 f"（最高 {_stats['max_level']}；quote 已验证 {_stats.get('source_verified', 0)} 条，"
                 f"可入库 claim {_stats.get('kb_eligible', 0)} 条，待复核 {_stats.get('review_required', 0)} 条）\n")
        for c in _concs:
            _src = c.get("source") or {}
            _val = _validation_text(c)
            _vloc = _validation_locator(c)
            L.append(f"- **[{c['evidence_level']}]** {c['text']}")
            if _src.get("quote"):
                L.append(f"  - 原文：{_src['quote']}")
            _ctx = []
            if _src.get("locator"):
                _ctx.append(f"位置：{_src['locator']}")
            if c.get("assay"):
                _ctx.append(f"技术：{c['assay']}")
            if c.get("experimental_object"):
                _ctx.append(f"对象：{c['experimental_object']}")
            if c.get("species"):
                _ctx.append("物种：" + ", ".join(c["species"]))
            if c.get("tissue"):
                _ctx.append(f"组织：{c['tissue']}")
            if c.get("cohort"):
                _ctx.append(f"队列：{c['cohort']}")
            if _ctx:
                L.append("  - " + " ｜ ".join(_ctx))
            if _val or c.get("background"):
                _meta = []
                if _val:
                    _meta.append(f"验证：{_val}" + (f"（{_vloc}）" if _vloc else ""))
                if c.get("background"):
                    _meta.append(f"背景：{c['background']}")
                L.append("  - " + " ｜ ".join(_meta))
            if c.get("review_required"):
                L.append(f"  - ⚠️ 待复核：{c.get('level_cap_reason') or '来源/上下文不完整'}")
        L.append("")
    for label, key in (("🫁 细胞类型", "cell_types"), ("🔀 通路", "pathways")):
        vals = bio.get(key) or []
        if vals:
            L.append(f"### {label}\n" + "\n".join(f"- {v}" for v in vals) + "\n")
    markers = bio.get("gene_markers") or []
    if markers:
        L.append("### 🧬 基因 Marker\n" + _md_table(
            markers, ["gene", "cell_type", "direction", "context"]))
    new_markers = bio.get("markers") or []
    if new_markers:
        L.append("### 🧬 注释 Marker（文章明确用于注释/鉴定）")
        for m in new_markers:
            src = m.get("source") or {}
            L.append(f"- **{m.get('gene')}** → {m.get('cell_type') or '—'}（{m.get('direction') or 'na'}）"
                     f" ｜ 技术：{m.get('assay') or '—'} ｜ {m.get('context') or ''}"
                     f" ｜ 来源：{src.get('locator') or '—'}")
        L.append("")
    wet = bio.get("wet_lab") or []
    if wet:
        L.append("### 🧪 湿实验条件与试剂")
        for w in wet:
            src = w.get("source") or {}
            L.append(f"- **{w.get('experiment')}** ｜ 模型：{w.get('model') or '—'} ｜ "
                     f"条件：{w.get('conditions') or '—'} ｜ n：{w.get('n') or '—'}")
            if w.get("reagents"):
                L.append("  - 试剂：" + "；".join(
                    f"{r.get('name') or '—'}（{r.get('vendor') or '—'} {r.get('catalog') or ''}，"
                    f"{r.get('dose') or '剂量未报告'}）" for r in w["reagents"]))
            L.append(f"  - 读数：{w.get('readout') or '—'} ｜ 来源：{src.get('locator') or '—'}")
        L.append("")
    organoids = bio.get("organoids") or []
    if organoids:
        L.append("### 🧫 类器官/3D 培养")
        for o in organoids:
            src = o.get("source") or {}
            L.append(f"- **{o.get('name')}** ｜ 物种：{', '.join(o.get('species') or []) or '—'} ｜ "
                     f"组织：{o.get('tissue') or '—'} ｜ 类型：{o.get('model_type') or 'organoid'}")
            L.append(f"  - 培养基：{o.get('media') or '—'} ｜ 细胞因子：{', '.join(o.get('cytokines') or []) or '—'}"
                     f" ｜ 基质：{o.get('matrix') or '—'} ｜ 时长：{o.get('duration') or '—'}"
                     f" ｜ 传代：{o.get('passage') or '—'}")
            L.append(f"  - 读数：{o.get('readout') or '—'} ｜ 来源：{src.get('locator') or '—'}")
        L.append("")
    organoid = bio.get("organoid") or []
    if organoid:
        L.append("### 🧫 类器官/培养条件\n" + _md_table(
            organoid, ["name", "species", "media", "cytokines", "matrix", "duration"]))
    chems = bio.get("chemicals") or []
    if chems:
        L.append("### ⚗️ 化合物/化学信息\n" + _md_table(
            chems, ["compound", "target", "dose", "ic50", "model", "effect"]))
    if not any(bio.get(x) for x in ("conclusions", "cell_types", "pathways",
                                    "gene_markers", "markers", "wet_lab", "organoids",
                                    "organoid", "chemicals")):
        L.append("（未提及）\n")
    L.append("## 💻 生信知识")
    seqs = bi.get("sequencing") or []
    if seqs:
        L.append("### 🔬 测序方法\n" + _md_table(
            seqs, ["tech", "platform", "library", "read_depth"]))
    pipe = bi.get("pipeline") or []
    if pipe:
        L.append("### 🧭 分析流程\n" + "\n".join(f"- {p}" for p in pipe) + "\n")
    soft = bi.get("software") or []
    if soft:
        L.append("### 📦 软件/包\n" + _md_table(soft, ["name", "version", "lang", "purpose"]))
    params = bi.get("parameters") or []
    if params:
        L.append("### 🎛️ 关键参数\n" + _md_table(params, ["tool", "param", "value", "context"]))
    qc = bi.get("qc_params") or []
    if qc:
        L.append("### 🧹 质控参数\n" + _md_table(qc, ["param", "value", "context"]))
    if bi.get("reference_genome"):
        L.append(f"### 🧬 参考基因组\n{bi['reference_genome']}\n")
    dbs = bi.get("databases") or []
    if dbs:
        L.append("### 🗄️ 数据库\n" + _md_table(dbs, ["name", "purpose"]))
    if not any(bi.get(x) for x in ("sequencing", "pipeline", "software", "parameters",
                                   "qc_params", "reference_genome", "databases")):
        L.append("（未提及）\n")
    return "\n".join(L)


def _safe_kb_name(stem: str, prefix: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_.\-]", "_", stem or "paper")[:40].strip("_") or "paper"
    return f"{prefix}_{name}"[:64]


def _kb_write_fallbacks(tags: dict, k: dict) -> tuple:
    """物种列表标准化 + 组织/方向兜底（五级目录必填，缺失用 other 占位）。

    批O3: 物种走 save_knowledge.canonical_species（human→Homo_sapiens 等），
    返回去重后的标准物种列表（跨物种文章 → 多物种）。
    """
    from memomics.bio_tools.save_knowledge import canonical_species
    species = []
    for s in (tags.get("species") or []) or ["other"]:
        c = canonical_species(s)
        if c and c not in species:
            species.append(c)
    if not species:
        species = ["other"]
    ti = ((tags.get("tissue") or [""])[0] or "other").lower().replace(" ", "_")
    dr = ((tags.get("direction") or [""])[0] or "other").lower().replace(" ", "_")
    for seg in (ti, dr):
        if not re.fullmatch(r"[\w\u4e00-\u9fff_-]{1,64}", seg):
            ti, dr = "other", "other"
            break
    return species, ti, dr


def _enrich_tags_from_summary(tags: dict, hit: dict) -> dict:
    """入库前的 tags 兜底回填（2026-10-13，用户反馈：提取的知识在浏览树里看不到对应物种/课题目录）。

    根因：tags 是标题规则分类（_rule_classify），生物论文标题大多不带物种 → species=["unknown"]
    → 生物学条目全落进 other/ 目录，用户在 Homo_sapiens/skeletal_muscle 下什么都看不到。
    回填链：tags 缺失 → 9 项提炼摘要的 species/tissue（读过全文，远比标题准；
    实测 devcel 肌肉衰老篇 tags=unknown 但 summary.species="mouse;human"）
    → 方向再兜底用规则词表扫「标题 + 摘要 idea/problem/background」。
    """
    t = dict(tags or {})
    s = hit.get("summary") or {}

    def _flat(v):
        if isinstance(v, list):
            return ";".join(str(x) for x in v)
        return str(v or "")

    def _bad_species(v):
        return (not v) or all(str(x).strip().lower() in ("", "unknown", "other") for x in v)

    if _bad_species(t.get("species")):
        sp = [x.strip() for x in re.split(r"[;,;、/|]", _flat(s.get("species"))) if x.strip()]
        if sp:
            t["species"] = sp
    if not t.get("tissue"):
        # 组织兜底只收规整的 snake_case 词（规则词表形态）；摘要里的自由文本短语
        # （如「研究覆盖35种 human 组织」）会污染目录名，一律拒收
        ti = [x.strip().lower().replace(" ", "_")
              for x in re.split(r"[;,;、/|]", _flat(s.get("tissue"))) if x.strip()]
        ti = [x for x in ti if re.fullmatch(r"[a-z][a-z0-9_]{1,40}", x)]
        if ti:
            t["tissue"] = ti
    if not t.get("direction"):
        blob = " ".join([str(hit.get("title") or ""),
                         _flat(s.get("idea")), _flat(s.get("problem")), _flat(s.get("background"))])
        dr = _rule_classify(blob).get("direction") or []
        if dr:
            t["direction"] = dr
    return t


def _write_knowledge_entries(hit: dict, k: dict, tags: dict, evidence: str) -> tuple:
    """把结构化知识写进 knowledge_base（批O3 2026-08-16 跨物种/化学域版）：

    - 生物学知识（结论/marker/细胞类型/通路/类器官）→ 每个物种各写一份 01_生物学知识
      （跨物种文章按物种拆分；基因名大小写由提取 prompt 保证，人全大写/鼠首字母大写）
    - 生信知识（测序/流程/软件/参数/参考基因组/数据库）→ 物种无关，只写一份
      common/general/03_测序方法/<assay>/
    - 质控阈值 → common/general/02_质控参数/<assay>/
    - 化合物 → 每化合物一条 chemistry/compounds/（化学类文章可检索复用）
    """
    from memomics.bio_tools.save_knowledge import save_knowledge
    written, rejected = [], []
    tags = _enrich_tags_from_summary(tags, hit)   # 2026-10-13：tags 缺失物种/组织/方向 → 摘要回填
    species_list, ti, dr = _kb_write_fallbacks(tags, k)
    stem = os.path.splitext(hit.get("file") or "")[0]
    bio = k.get("biology") or {}
    bi = k.get("bioinfo") or {}
    assay = str(tags.get("assay") or "RNA").upper()

    # 证据链汇总（kb-evidence-v2）：只统计可入库 claim；review-only 留在报告/索引
    chain_source_only = {"standard": "kb-evidence-v2", "grading": "source_only",
                         "note": "方法/参数/质控类知识不做可信度分级，来源见 evidence 字段"}

    def _record(r, extra_note: str = ""):
        rec = {kk: r.get(kk) for kk in ("status", "name", "path", "error") if r.get(kk)}
        if extra_note:
            rec["note"] = extra_note
        (written if r.get("status") == "success" else rejected).append(rec)

    # AI / 科研智能体论文：独立 ai_agent/<子类>/，不写进生物五级目录。
    if _is_ai_tags(tags):
        ai = k.get("ai") or {}
        sub = (tags.get("ai_subcategory") or _rule_ai_subcategory(hit.get("title") or "")
               or "general")
        content = _ai_to_markdown(
            ai, hit.get("title") or hit.get("file") or "AI paper",
            f"DOI {hit.get('doi') or '—'} · {hit.get('journal') or '—'} · 提取于 "
            f"{datetime.now().strftime('%Y-%m-%d %H:%M')}")
        r = json.loads(save_knowledge(
            name=_safe_kb_name(stem, "paper_ai"),
            content=content, source="literature", evidence=evidence,
            verified="partially_verified", domain="ai", direction=sub,
            evidence_chain={"standard": "kb-ai-v1", "grading": "source_only",
                            "note": "AI 论文：benchmark/消融/人工评审证据；不套用生物 L0-L3"},
            claims=ai.get("claims") or []))
        _record(r, f"domain=ai/{sub}")
        return written, rejected

    # 1) 生物学知识条目 —— 每个物种一份（按 claim 的 species 过滤，避免把小鼠结论写到人条目）
    conclusions = [_normalize_conclusion_item(c) for c in (bio.get("conclusions") or [])]
    conclusions = [c for c in conclusions if c["text"] and c.get("kb_eligible") is True]
    review_only = [c for c in (_normalize_conclusion_item(x) for x in (bio.get("conclusions") or []))
                   if c.get("text") and c.get("kb_eligible") is not True]
    if review_only:
        rejected.append({
            "status": "rejected", "name": "claims",
            "error": f"{len(review_only)} 条 claim 未进入正式知识库（quote/上下文/定位未通过）",
            "claim_ids": [c.get("id") for c in review_only],
            "reasons": [c.get("level_cap_reason") for c in review_only][:10],
        })
    new_markers = bio.get("markers") or []
    wet = bio.get("wet_lab") or []
    organoids = bio.get("organoids") or []
    chems = bio.get("chemicals") or []

    def _render_bio(sp_claims, sp_markers, sp_wet, sp_organoids):
        parts = []
        if sp_claims:
            _lines = []
            for c in sp_claims:
                _src = c.get("source") or {}
                _val = _validation_text(c)
                _vloc = _validation_locator(c)
                _lines.append(f"- **[{c['evidence_level']}]** {c['text']}")
                if _src.get("quote"):
                    _lines.append(f"  - 原文：{_src['quote']}")
                _ctx = []
                if _src.get("doi"):
                    _ctx.append(f"DOI：{_src['doi']}")
                if _src.get("locator"):
                    _ctx.append(f"位置：{_src['locator']}")
                if c.get("assay"):
                    _ctx.append(f"技术：{c['assay']}")
                if c.get("experimental_object"):
                    _ctx.append(f"对象：{c['experimental_object']}")
                if c.get("species"):
                    _ctx.append("物种：" + ", ".join(c["species"]))
                if c.get("tissue"):
                    _ctx.append(f"组织：{c['tissue']}")
                if c.get("cohort"):
                    _ctx.append(f"队列：{c['cohort']}")
                if _ctx:
                    _lines.append("  - " + " ｜ ".join(_ctx))
                _meta = []
                if _val:
                    _meta.append(f"验证：{_val}" + (f"（{_vloc}）" if _vloc else ""))
                if c.get("background"):
                    _meta.append(f"背景：{c['background']}")
                if _meta:
                    _lines.append("  - " + " ｜ ".join(_meta))
                if c.get("review_required"):
                    _lines.append(f"  - ⚠️ 待复核：{c.get('level_cap_reason') or '来源/上下文不完整'}")
            parts.append("## 原子结论（kb-evidence-v2：L0 推测 / L1 有来源未验证 / "
                         "L2 claim-specific 湿实验 / L3 临床级）\n" + "\n".join(_lines))
        if sp_markers:
            _lines = []
            for m in sp_markers:
                _src = m.get("source") or {}
                _lines.append(f"- **{m.get('gene')}** → {m.get('cell_type') or '—'}（{m.get('direction') or 'na'}）"
                              f" ｜ 技术：{m.get('assay') or '—'} ｜ {m.get('context') or ''}"
                              f" ｜ 来源：{_src.get('locator') or '—'}")
            parts.append("## 注释 Marker（文章明确用于注释/鉴定）\n" + "\n".join(_lines))
        if sp_wet:
            _lines = []
            for w in sp_wet:
                _src = w.get("source") or {}
                _lines.append(f"- **{w.get('experiment')}** ｜ 模型：{w.get('model') or '—'} ｜ "
                              f"条件：{w.get('conditions') or '—'} ｜ n：{w.get('n') or '—'}")
                if w.get("reagents"):
                    _lines.append("  - 试剂：" + "；".join(
                        f"{r.get('name') or '—'}（{r.get('vendor') or '—'} {r.get('catalog') or ''}，"
                        f"{r.get('dose') or '剂量未报告'}）" for r in w["reagents"]))
                _lines.append(f"  - 读数：{w.get('readout') or '—'} ｜ 来源：{_src.get('locator') or '—'}")
            parts.append("## 湿实验条件与试剂\n" + "\n".join(_lines))
        if sp_organoids:
            _lines = []
            for o in sp_organoids:
                _src = o.get("source") or {}
                _lines.append(f"- **{o.get('name')}** ｜ 物种：{', '.join(o.get('species') or []) or '—'} ｜ "
                              f"组织：{o.get('tissue') or '—'} ｜ 类型：{o.get('model_type') or 'organoid'}")
                _lines.append(f"  - 培养基：{o.get('media') or '—'} ｜ 细胞因子："
                              f"{', '.join(o.get('cytokines') or []) or '—'} ｜ 基质：{o.get('matrix') or '—'}"
                              f" ｜ 时长：{o.get('duration') or '—'} ｜ 传代：{o.get('passage') or '—'}")
                _lines.append(f"  - 读数：{o.get('readout') or '—'} ｜ 来源：{_src.get('locator') or '—'}")
            parts.append("## 类器官/3D 培养\n" + "\n".join(_lines))
        for label, key in (("细胞类型", "cell_types"), ("通路", "pathways")):
            vals = bio.get(key) or []
            if vals:
                parts.append(f"## {label}\n" + "\n".join(f"- {v}" for v in vals))
        old_markers = bio.get("gene_markers") or []
        if old_markers:
            parts.append("## 基因 Marker\n" + "\n".join(
                f"- {m.get('gene')}：{m.get('cell_type') or '—'}，{m.get('direction') or '—'}，{m.get('context') or ''}"
                for m in old_markers if isinstance(m, dict)))
        organoid = bio.get("organoid") or []
        if organoid:
            parts.append("## 类器官/培养条件\n" + "\n".join(
                f"- {o.get('name')}：{o.get('species') or ''} | 培养基 {o.get('media') or '—'} | "
                f"细胞因子 {', '.join(o.get('cytokines') or [])} | 基质 {o.get('matrix') or '—'} | {o.get('duration') or '—'}"
                for o in organoid if isinstance(o, dict)))
        chems = bio.get("chemicals") or []
        if chems:
            parts.append("## 化合物/化学信息\n" + "\n".join(
                f"- {c.get('compound')}：靶点 {c.get('target') or '—'} | 剂量 {c.get('dose') or '—'} | "
                f"IC50 {c.get('ic50') or '—'} | 模型 {c.get('model') or '—'} | {c.get('effect') or ''}"
                for c in chems if isinstance(c, dict)))
        return "\n\n".join(parts)

    multi = len(species_list) > 1
    for sp in species_list:
        # Claims/markers/wet-lab are species-scoped when the model supplied species;
        # ambiguous (no species) items fall back to all species only for single-species papers.
        any_claim_sp = any(c.get("species") for c in conclusions)
        sp_claims = [c for c in conclusions if sp in (c.get("species") or [])] if any_claim_sp else conclusions
        any_m_sp = any(m.get("species") for m in new_markers)
        sp_markers = [m for m in new_markers if sp in (m.get("species") or [])] if any_m_sp else new_markers
        any_w_sp = any(w.get("species") for w in wet)
        sp_wet = [w for w in wet if sp in (w.get("species") or [])] if any_w_sp else wet
        any_o_sp = any(o.get("species") for o in organoids)
        sp_organoids = [o for o in organoids if sp in (o.get("species") or [])] if any_o_sp else organoids
        if not (sp_claims or sp_markers or sp_wet or sp_organoids):
            continue
        chain = _evidence_chain_stats({"biology": {"conclusions": sp_claims}})
        r = json.loads(save_knowledge(
            name=_safe_kb_name(stem, "paper_bio") + (f"_{sp.lower()}" if multi else ""),
            content=_render_bio(sp_claims, sp_markers, sp_wet, sp_organoids),
            source="literature", evidence=evidence,
            verified="partially_verified",
            species=sp, tissue=ti, direction=dr,
            kb_category="01_生物学知识", assay_type=assay,
            evidence_chain=chain, claims=sp_claims,
            markers=sp_markers, wet_lab=sp_wet, organoids=sp_organoids))
        _record(r, f"species={sp}")

    # 2) 生信知识条目 —— 物种无关，common 域一份
    bi_parts = []
    seqs = bi.get("sequencing") or []
    if seqs:
        lines = [f"- {s.get('tech')} | 平台 {s.get('platform') or '—'} | 建库 {s.get('library') or '—'} | 深度 {s.get('read_depth') or '—'}"
                 for s in seqs if isinstance(s, dict)]
        bi_parts.append("## 测序方法\n" + "\n".join(lines))
    pipe = bi.get("pipeline") or []
    if pipe:
        bi_parts.append("## 分析流程\n" + "\n".join(f"- {p}" for p in pipe))
    soft = bi.get("software") or []
    if soft:
        lines = [f"- {s.get('name')} {s.get('version') or ''}（{s.get('lang') or ''}）：{s.get('purpose') or ''}"
                 for s in soft if isinstance(s, dict)]
        bi_parts.append("## 软件/包\n" + "\n".join(lines))
    params = bi.get("parameters") or []
    if params:
        lines = [f"- {p.get('tool')}.{p.get('param')} = {p.get('value')}（{p.get('context') or ''}）"
                 for p in params if isinstance(p, dict)]
        bi_parts.append("## 关键参数\n" + "\n".join(lines))
    if bi.get("reference_genome"):
        bi_parts.append(f"## 参考基因组\n{bi['reference_genome']}")
    dbs = bi.get("databases") or []
    if dbs:
        bi_parts.append("## 数据库\n" + "\n".join(
            f"- {d.get('name')}：{d.get('purpose') or ''}" for d in dbs if isinstance(d, dict)))
    if bi_parts:
        r = json.loads(save_knowledge(
            name=_safe_kb_name(stem, "paper_bioinfo"),
            content="\n\n".join(bi_parts),
            source="literature", evidence=evidence,
            verified="partially_verified",
            domain="common", direction="general",
            kb_category="03_测序方法", assay_type=assay,
            evidence_chain=chain_source_only))
        _record(r, "domain=common")

    # 3) 质控参数条目 —— 物种无关，common 域
    qc = bi.get("qc_params") or []
    if qc:
        content = "\n".join(f"- {q.get('param')} = {q.get('value')}（{q.get('context') or ''}）"
                            for q in qc if isinstance(q, dict))
        r = json.loads(save_knowledge(
            name=_safe_kb_name(stem, "paper_qc"),
            content=content, source="literature", evidence=evidence,
            verified="partially_verified",
            domain="common", direction="general",
            kb_category="02_质控参数", assay_type=assay,
            evidence_chain=chain_source_only))
        _record(r, "domain=common")

    # 4) 化合物条目 —— chemistry/compounds/ 每化合物一条（化学类文章）
    for c in chems:
        if not isinstance(c, dict) or not c.get("compound"):
            continue
        slug = re.sub(r"[^A-Za-z0-9_.\-]", "_", str(c["compound"]))[:40].strip("_") or "compound"
        c_content = "\n".join(
            f"- {label}: {c.get(key) or '—'}"
            for label, key in (("靶点", "target"), ("剂量", "dose"), ("IC50/EC50", "ic50"),
                               ("模型", "model"), ("效应", "effect")))
        # 2026-10-13 修：chem_<stem>_<slug> 拼接常超 64 字符被铁轨拒收（条目丢失）。
        # 截断到 63 字符 + 8 位哈希防碰撞（同篇两个长名化合物截断后同名的问题）。
        import hashlib as _hl
        _raw_name = _safe_kb_name(stem, "chem") + f"_{slug}"
        _cname = _raw_name if len(_raw_name) <= 64 else (
            _raw_name[:54] + "_" + _hl.md5(_raw_name.encode("utf-8")).hexdigest()[:8])
        r = json.loads(save_knowledge(
            name=_cname,
            content=c_content, source="literature", evidence=evidence,
            verified="partially_verified",
            domain="chemistry", direction="compounds",
            evidence_chain=chain_source_only))
        _record(r, "domain=chemistry")
    return written, rejected


def extract_paper_knowledge(file_or_title: str, progress_cb=None, force: bool = False) -> str:
    """结构化知识提取（批O 2026-08-16）：生物学知识 + 生信知识。

    - 生物学知识：结论、基因 marker、细胞类型、通路、类器官/培养条件、化合物/化学信息
    - 生信知识：测序方法（技术/平台/建库/深度）、分析流程、软件包（含版本/语言）、
      关键参数、质控阈值、参考基因组、数据库
    产物：memomics_home/papers/knowledge/<名>.md（人读）+ 索引 knowledge JSON（机读）
          + knowledge_base 五级目录 YAML 条目（给 AI 检索复用）。
    """
    _cb = progress_cb or (lambda *a, **k: None)
    hit = _find_raw_entry(file_or_title)
    if not hit:
        return json.dumps({"ok": False, "error": f"文献库中未找到 '{file_or_title}'"},
                          ensure_ascii=False)
    if not force and hit.get("knowledge_done") and hit.get("knowledge"):
        return json.dumps({"ok": True, "skipped": True, "paper": hit.get("title"),
                           "file": hit.get("file"),
                           "note": "已提取过（幂等跳过）。force=true 可重新提取。"},
                          ensure_ascii=False)
    pdf_path = _resolve_paper_path(hit)
    if not pdf_path or not os.path.isfile(pdf_path):
        return json.dumps({"ok": False, "error": f"PDF 文件不存在: {pdf_path}"}, ensure_ascii=False)
    _cb("convert", 0, 1, f"PDF → Markdown: {hit.get('file')}")
    md_text = pdf_to_markdown(pdf_path)
    if not md_text.strip():
        return json.dumps({"ok": False, "error": "PDF 无文字层且 OCR 不可用"}, ensure_ascii=False)
    tags = hit.get("tags") or _classify_single(hit.get("title") or "")
    if "domain" not in tags:
        _auto = _rule_classify(hit.get("title") or "")
        tags = {**tags, "domain": _auto.get("domain", "biology"),
                "ai_subcategory": _auto.get("ai_subcategory", "")}
    _auto2 = _rule_classify(hit.get("title") or "")
    if _auto2.get("domain") == "ai" and not _is_ai_tags(tags):
        tags = {**tags, "domain": "ai", "ai_subcategory": _auto2.get("ai_subcategory", "general")}
    is_ai = _is_ai_tags(tags)
    if is_ai:
        base = (
            "你是 AI / 科研智能体文献提炼专家。从论文中提取可复核的方法、benchmark、结果和局限，"
            "输出 JSON 对象（不要其他文字）：\n" + _AI_SCHEMA_HINT + "\n" + _AI_RULES + "\n"
            f"文献标题: {hit.get('title')} | 期刊: {hit.get('journal')} | DOI: {hit.get('doi')}\n"
            f"预分类: {json.dumps(tags, ensure_ascii=False)}\n"
        )
    else:
        base = (
            "你是生信文献证据提炼专家。从文献中提取**可复核的原子生物学结论**（给 AI 分析系统检索使用），"
            "输出 JSON 对象（不要其他文字）：\n"
            + _KNOWLEDGE_SCHEMA_HINT + "\n" + _EVIDENCE_RULES + "\n"
            "补充：基因名/参数值/阈值/版本号必须原文原样；参数要带 tool 和 context；"
            "方法类内容只放 bioinfo，不做 L0–L3 分级。\n"
            f"文献标题: {hit.get('title')} | 期刊: {hit.get('journal')} | DOI: {hit.get('doi')}\n"
            f"预分类: {json.dumps(tags, ensure_ascii=False)}\n"
        )
    knowledge = {}
    bullets = {}
    try:
        _single_limit = 60000 if is_ai else 18000
        if len(md_text) <= _single_limit:
            txt = _llm_content(
                base + "输出 JSON 对象（不要其他文字）。以下为文献 Markdown（# 为标题）:\n" + md_text,
                "lit_knowledge", temperature=0.3, max_tokens=16000 if is_ai else 8000,
                retry_prefix="【重要：不要输出任何思考过程，立即输出最终 JSON 对象，第一个字符必须是 { 】\n",
                no_think=True)
            knowledge = _parse_json_object(txt)
        else:
            _cb("extract", 0, 1, f"长文献分块提取: {len(_split_md_sections(md_text))} 节")
            chunks = _chunk_sections(_split_md_sections(md_text), max_chars=7000)
            bullets = {"biology": [], "bioinfo": []}

            def _know_prompt(_i, chunk):
                if is_ai:
                    return ("你是 AI 文献证据提炼助手。对下面的文献片段，按 schema 提炼 AI 方法/"
                            "benchmark/结果/局限，输出 JSON 对象（不要其他文字）：\n"
                            + _AI_SCHEMA_HINT + "\n" + _AI_RULES + "\n"
                            "（该片段没涉及的字段给空数组/空串）\n" + chunk)
                return ("你是文献证据提炼助手。对下面的文献片段，按给出的 schema 提炼**原子结论**，"
                        "输出 JSON 对象（不要其他文字）：\n" + _KNOWLEDGE_SCHEMA_HINT + "\n"
                        + _EVIDENCE_RULES + "\n"
                        "（该片段没涉及的字段给空数组/空串）\n" + chunk)

            # max_tokens 4000 → 10000：实测 24 块里 20 块把 4000 额度全用在 reasoning 上、
            # content 为空 → 每块都白跑一遍再重试。给足额度后一次成型（推理+JSON 都装得下）。
            _parts = _llm_chunks_parallel(
                chunks, _know_prompt, "lit_know_chunk", progress_cb=_cb, phase="extract",
                max_tokens=12000, retry_prefix="【不要思考，立即输出 JSON 对象，第一个字符必须是 { 】\n")
            for part in _parts:
                for sec in ("biology", "bioinfo"):
                    bullets[sec].append(part.get(sec) or {})
            # 去重压缩后再合并：旧实现 merged[:12000] 会把后面几块的碎片直接截掉
            merged = json.dumps({sec: _compact_fragments(bullets[sec])
                                 for sec in ("biology", "bioinfo")}, ensure_ascii=False)
            # 批P3(2026-09-17)：碎片超长时不硬上合并调用。实测 24 块碎片（72k 字符）时
            # 合并调用必然失败（输出 JSON 过长 → 解析失败 → 退化），白花 20s 还丢内容。
            # 小/中篇走 LLM 合并（去重 + 冲突消解）；超长直接走下面的确定性聚合（内容一条不丢）。
            if len(merged) <= 14000:
                txt = _llm_content(
                    base + "以下是从全文各节提取出的结论碎片（biology.conclusions 可能有重复/冲突），"
                    "请合并去重后输出最终的完整 JSON 对象（不要其他文字）"
                    "（同一结论合并时保留 source.quote/locator、assay、experimental_object、cohort、"
                    "background、validation、evidence_type；多个级别取较低级别，validation 合并全部依据）:\n" + merged,
                    "lit_knowledge_merge", temperature=0.3, max_tokens=12000,
                    retry_prefix="【不要思考，立即输出最终 JSON 对象，第一个字符必须是 { 】\n",
                    no_think=True)
                knowledge = _parse_json_object(txt)
            else:
                logger.info(f"lit_knowledge 碎片 {len(merged)} 字符（{len(chunks)} 块）→ 跳过 LLM 合并，"
                            "用确定性聚合（去重并集，内容不丢）")
    except Exception as e:
        logger.warning(f"lit_knowledge LLM 调用异常: {e}")
        knowledge = {}
    if not knowledge and bullets.get("biology") and bullets.get("bioinfo"):
        # 兜底：合并失败时直接聚合分块碎片（列表字段并集、标量字段取首个非空）
        logger.warning(f"lit_knowledge merge 失败，用分块碎片兜底: file={hit.get('file')}")
        knowledge = {"biology": {}, "bioinfo": {}}
        for sec in ("biology", "bioinfo"):
            agg = {}
            for part in bullets[sec]:
                for k2, v2 in (part or {}).items():
                    if isinstance(v2, list):
                        agg.setdefault(k2, [])
                        for it in v2:
                            if it not in agg[k2]:
                                agg[k2].append(it)
                    elif isinstance(v2, str) and v2 and not agg.get(k2):
                        agg[k2] = v2
            knowledge[sec] = agg
    # AI 论文：首轮常只给 problem/method；缺 benchmark/claims 时做一次聚焦补提取。
    if is_ai:
        _ai0 = knowledge.get("ai") or {}
        if not _ai0.get("benchmarks") or not _ai0.get("claims"):
            try:
                _focus = _llm_content(
                    "只提取这篇 AI 论文的 architecture、contributions、benchmarks、results、"
                    "limitations、claims，输出 JSON 对象（不要其他文字）：\n"
                    + _AI_SCHEMA_HINT + "\n" + _AI_RULES + "\n"
                    "重点：benchmark 的 name/task/metric/result/baseline 必须原文原样；"
                    "claims 必须有 source.quote/locator。\n"
                    "文献 Markdown:\n" + md_text[:50000],
                    "lit_ai_focus", temperature=0.2, max_tokens=14000,
                    retry_prefix="【不要思考，立即输出 JSON 对象，第一个字符必须是 { 】\n",
                    no_think=True)
                _extra = _parse_json_object(_focus)
                if _extra.get("ai"):
                    knowledge["ai"] = _merge_ai(_ai0, _extra["ai"])
            except Exception as e:
                logger.warning(f"lit_ai_focus failed: {e}")

    # 证据链归一化（kb-evidence-v3）：来源可核实性 + claim-specific 校验 + 原文 quote 回查 + 防虚高降级
    # DOI 联网核实默认关闭（避免离线/CI 抖动）；批量入库时设 MEMOMICS_DOI_VERIFY=1 打开。
    _doi_ok = None
    if os.environ.get("MEMOMICS_DOI_VERIFY", "0").strip().lower() in ("1", "true", "on", "yes"):
        try:
            from memomics.bio_tools.source_verifier import resolve_doi
            _doi_ok = resolve_doi(hit.get("doi") or "", hit.get("title") or "")
        except Exception:
            _doi_ok = None
    knowledge = _normalize_knowledge_evidence(knowledge, source_text=md_text,
                                              expected_doi=hit.get("doi") or "",
                                              doi_resolved=_doi_ok)
    knowledge["bioinfo"] = _compact_bioinfo(knowledge.get("bioinfo") or {})
    bio = knowledge.get("biology") or {}
    bi = knowledge.get("bioinfo") or {}
    if not any(bio.values()) and not any(bi.values()) and not knowledge.get("ai"):
        return json.dumps({"ok": False,
                           "error": f"未能提取出知识（{hit.get('file')}：LLM 未输出有效 JSON，"
                                    "已自动重试；可稍后再试）"},
                          ensure_ascii=False)
    # 落盘 knowledge/<stem>.md + 索引 knowledge JSON
    _cb("write", 1, 1, "写入知识文件 + 知识库条目")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    stem = os.path.splitext(hit.get("file") or "")[0]
    meta_line = (f"期刊 {hit.get('journal') or '—'} · {hit.get('year') or '—'} · "
                 f"DOI {hit.get('doi') or '—'} · 提取于 {now}")
    os.makedirs(_knowledge_dir(), exist_ok=True)
    with open(os.path.join(_knowledge_dir(), f"{stem}.md"), "w", encoding="utf-8") as f:
        f.write(_ai_to_markdown(knowledge.get("ai") or {}, hit.get("title") or hit.get("file"), meta_line)
                if is_ai else
                _knowledge_to_markdown(knowledge, hit.get("title") or hit.get("file"), meta_line))
    evidence = f"DOI {hit.get('doi')} | {hit.get('title')} | {hit.get('path')}"
    written, rejected = _write_knowledge_entries(hit, knowledge, tags, evidence)
    try:
        _idx_file = os.path.join(_library_dir(), ".pdf_index.json")

        def _mut(idx):
            found = False
            for _e in idx if isinstance(idx, list) else []:
                if isinstance(_e, dict) and _e.get("file") == hit.get("file"):
                    _e["tags"] = tags
                    _e["knowledge"] = knowledge
                    _e["knowledge_extracted_at"] = now
                    if written:
                        _e["knowledge_done"] = True
                        _e["kb_done"] = True
                        _e["kb_written_count"] = len(written)
                    else:
                        # 全部拒绝/0 条写入不能标成功，否则下次会被幂等跳过、永远补不回来。
                        _e["knowledge_done"] = False
                        _e["knowledge_rejected_count"] = len(rejected)
                    found = True
            return found

        update_index(_mut, path=_idx_file, default=[])
    except Exception as e:
        logger.warning(f"knowledge mark failed: {e}")
    _claims_written = sum(1 for c in ((knowledge.get("biology") or {}).get("conclusions") or [])
                          if isinstance(c, dict) and c.get("kb_eligible") is True)
    _claims_written += len((knowledge.get("ai") or {}).get("claims") or [])
    _cb("done", 1, 1, f"知识提取完成: {len(written)} 个条目 / {_claims_written} 条 claim")
    _note_ok = ("AI/科研智能体论文 → ai_agent/<子类>（问题/方法/benchmark/结果/局限 + claims）；"
                "不套用生物 L0-L3。" if is_ai else
                "生物学结论 → 01_生物学知识（kb-evidence-v2，claim 级 quote/定位/上下文/L0-L3）；"
                "生信知识(测序/流程/包/参数) → 03_测序方法；质控 → 02_质控参数。带 DOI 溯源。")
    _note_fail = ("未写入任何知识库条目（可能全部被 quote/上下文/L2-L3 门禁拒绝）；"
                  "knowledge_done 保持 false，可修正后重试。")
    return json.dumps({
        "ok": bool(written), "paper": hit.get("title"), "file": hit.get("file"), "doi": hit.get("doi"),
        "knowledge": knowledge, "written": written, "rejected": rejected,
        "claims_written": _claims_written,
        "knowledge_file": f"memomics_home/papers/knowledge/{stem}.md",
        "note": _note_ok if written else _note_fail},
        ensure_ascii=False, indent=2)


def extract_all_knowledge(progress_cb=None) -> str:
    """一键知识提取：只处理未提取（knowledge_done≠true）的文章（批O）。"""
    try:
        lib = json.loads(list_library()).get("library", [])
    except Exception:
        lib = []
    if not lib:
        return json.dumps({"ok": False, "error": "文献库为空"}, ensure_ascii=False)
    pending = [e for e in lib if not e.get("knowledge_done")]
    if not pending:
        return json.dumps({"ok": True, "total": len(lib), "pending": 0,
                           "results": [], "note": "全部文章都已提取知识"},
                          ensure_ascii=False)
    _cb = progress_cb or (lambda *a, **k: None)
    n = len(pending)
    results = [None] * n
    # 2026-10-07 提速：篇级 2 路并发（篇内块级并发不变；MEMOMICS_LIT_PAPER_WORKERS 可调）
    _pw = max(1, min(3, int(os.environ.get("MEMOMICS_LIT_PAPER_WORKERS", "2"))))

    def _one(i, e):
        name = e.get("file") or e.get("title") or ""
        _cb("paper", i, n, f"[{i + 1}/{n}] 知识提取: {e.get('title') or name}")
        try:
            r = json.loads(extract_paper_knowledge(name, progress_cb=(
                lambda ph, d, t, det, _i=i: _cb(ph, _i + (d / max(t, 1)) * 0.9, n,
                                                f"[{_i + 1}/{n}] {det}")
            )))
        except Exception as ex:
            r = {"ok": False, "error": str(ex)[:200]}
        return i, {"paper": e.get("title") or name, "ok": r.get("ok"),
                   "written": len(r.get("written") or []),
                   "rejected": len(r.get("rejected") or []),
                   "error": r.get("error", "")}

    with ThreadPoolExecutor(max_workers=_pw) as ex:
        for fut in as_completed([ex.submit(_one, i, e) for i, e in enumerate(pending)]):
            i, row = fut.result()
            results[i] = row
    results = [r for r in results if r]
    ok_n = sum(1 for r in results if r["ok"])
    _cb("done", n, n, f"知识提取完成: {ok_n}/{n} 篇成功")
    return json.dumps({
        "ok": ok_n > 0, "total": len(lib), "pending": n, "succeeded": ok_n,
        "written_total": sum(r["written"] for r in results),
        "results": results,
        "note": "仅统计真正写入的条目；被 quote/上下文/L2-L3 门禁拒绝的文章保持 knowledge_done=false，可修正后重试。"},
        ensure_ascii=False, indent=2)


# ── 一键全流程管线（2026-10-07）：翻译 + 9项摘要 + 证据链知识提取 + 双语缓存重建 ──
def process_paper_full(file_or_title: str, progress_cb=None, force: bool = False) -> str:
    """一篇文献的完整入库管线（幂等：已完成的步骤自动跳过，force=True 全部重跑）：

    ① 学术中文翻译（段落级 1:1 对齐）→ ② 9 项全文摘要 → ③ 结构化知识提取（证据链 L0-L3）
    → ④ 双语对照缓存重建（点译文句→框原文句，打开对照视图零等待）。
    """
    _cb = progress_cb or (lambda *a, **k: None)
    hit = _find_raw_entry(file_or_title)
    if not hit:
        return json.dumps({"ok": False, "error": f"文献库中未找到 '{file_or_title}'"},
                          ensure_ascii=False)
    name = hit.get("file") or file_or_title
    steps = {}

    def _step_cb(label):
        def _c(phase, done, total, detail):
            _cb("step", 0, 4, f"[{label}] {detail}")
        return _c

    # ① 翻译
    _cb("step", 1, 4, f"① 翻译: {name}")
    try:
        r = json.loads(translate_paper(name, progress_cb=_step_cb("翻译"), force=force))
        steps["translate"] = {"ok": bool(r.get("ok")), "skipped": bool(r.get("skipped")),
                              "error": r.get("error", "")}
    except Exception as e:
        steps["translate"] = {"ok": False, "error": str(e)[:200]}
    # ② 9 项摘要
    _cb("step", 2, 4, f"② 全文提炼(9项): {name}")
    try:
        r = json.loads(summarize_paper(name, progress_cb=_step_cb("提炼"), force=force))
        steps["summarize"] = {"ok": bool(r.get("ok")), "skipped": bool(r.get("skipped")),
                              "error": r.get("error", "")}
    except Exception as e:
        steps["summarize"] = {"ok": False, "error": str(e)[:200]}
    # ③ 证据链知识提取
    _cb("step", 3, 4, f"③ 知识提取(证据链): {name}")
    try:
        r = json.loads(extract_paper_knowledge(name, progress_cb=_step_cb("知识"), force=force))
        steps["extract"] = {"ok": bool(r.get("ok")), "skipped": bool(r.get("skipped")),
                            "written": len(r.get("written") or []), "error": r.get("error", "")}
    except Exception as e:
        steps["extract"] = {"ok": False, "error": str(e)[:200]}
    # ④ 双语对照缓存重建（只有翻译存在才有意义；CPU 本地操作，秒级）
    if steps["translate"].get("ok"):
        _cb("step", 4, 4, f"④ 双语对照锚定: {name}")
        try:
            r = json.loads(build_bilingual(name, rebuild=True))
            steps["bilingual"] = {"ok": bool(r.get("ok")),
                                  "modules": len(r.get("modules") or []), "error": r.get("error", "")}
        except Exception as e:
            steps["bilingual"] = {"ok": False, "error": str(e)[:200]}
    else:
        steps["bilingual"] = {"ok": False, "error": "无译文，跳过"}
    ok_all = all(s.get("ok") for s in steps.values() if s)
    _cb("done", 4, 4, f"全流程完成: {name}")
    return json.dumps({"ok": ok_all, "paper": hit.get("title") or name, "file": name,
                       "steps": steps,
                       "note": "翻译→提炼→证据链知识→双语锚定 四步全跑完（已完成步骤幂等跳过）"},
                      ensure_ascii=False, indent=2)


def process_all_papers(progress_cb=None, force: bool = False) -> str:
    """全库一键全流程（并行 2 篇，MEMOMICS_LIT_PAPER_WORKERS 可覆盖；每篇内部块级仍并发）。

    默认只处理"三步有缺"的文献（全部完成的一律跳过，零成本）；
    force=True 重跑全部（谨慎：重新调用 LLM，124 篇要跑数小时）。
    """
    try:
        lib = json.loads(list_library()).get("library", [])
    except Exception:
        lib = []
    if not lib:
        return json.dumps({"ok": False, "error": "文献库为空"}, ensure_ascii=False)
    if force:
        pending = lib
    else:
        pending = [e for e in lib if not (e.get("translated") and e.get("summary_done")
                                          and e.get("knowledge_done"))]
    if not pending:
        return json.dumps({"ok": True, "total": len(lib), "pending": 0, "results": [],
                           "note": "全部文献都已完成 翻译+提炼+知识提取"},
                          ensure_ascii=False)
    _cb = progress_cb or (lambda *a, **k: None)
    n = len(pending)
    mw = max(1, min(3, int(os.environ.get("MEMOMICS_LIT_PAPER_WORKERS", "2"))))
    results = []
    _done = [0]
    _lock = threading.Lock()

    def _one(e):
        name = e.get("file") or e.get("title") or ""
        try:
            r = json.loads(process_paper_full(name, force=force))
        except Exception as ex:
            r = {"ok": False, "error": str(ex)[:200]}
        with _lock:
            _done[0] += 1
            i = _done[0]
        _cb("paper", i, n, f"[{i}/{n}] {'✅' if r.get('ok') else '❌'} {name[:60]}")
        return {"paper": e.get("title") or name, "ok": r.get("ok"),
                "steps": {k2: v2.get("ok") for k2, v2 in (r.get("steps") or {}).items()},
                "error": r.get("error", "")}

    with ThreadPoolExecutor(max_workers=mw) as ex:
        futs = [ex.submit(_one, e) for e in pending]
        for f in as_completed(futs):
            try:
                results.append(f.result())
            except Exception as ex:
                results.append({"paper": "?", "ok": False, "error": str(ex)[:200]})
    ok_n = sum(1 for r in results if r["ok"])
    _cb("done", n, n, f"全流程完成: {ok_n}/{n} 篇")
    return json.dumps({"ok": ok_n > 0, "total": len(lib), "pending": n, "succeeded": ok_n,
                       "results": results, "paper_workers": mw,
                       "note": "翻译+9项提炼+证据链知识+双语锚定 四步管线；每篇已完成步骤幂等跳过。"},
                      ensure_ascii=False, indent=2)


# ── 元数据补全（批O 2026-08-16：引用格式正确性）──
_MOJIBAKE_MARKERS = ("茅", "帽", "鈥", "铆", "锚", "脜", "猫", "縫")


def _meta_suspect(e: dict) -> str:
    """判断元数据是否需要补全。返回 '' = 不需要。"""
    if not e.get("doi"):
        return "no_doi"
    blob = (str(e.get("title") or "") + " " + str(e.get("journal") or "") +
            " " + " ".join(e.get("authors") or []))
    if any(mk in blob for mk in _MOJIBAKE_MARKERS):
        return "mojibake"
    low = (e.get("doi") or "").lower()
    if any(j in low for j in _DOI_JUNK):
        return "junk_doi"
    if not (e.get("volume") and e.get("pages")):
        return "incomplete"
    return ""


def _crossref_by_doi_cached(doi: str) -> dict:
    """带磁盘缓存的 Crossref DOI 反查（enrich 与导入共用缓存，不再绕开缓存直打网络）。"""
    nd = canon_doi(doi) or _clean_doi(doi)
    if not nd:
        return {}
    key = "cr_doi:" + nd.lower()
    hit = _cr_cache_get(key)
    if hit is not None:
        _cr_stats["hit"] += 1
        return dict(hit)
    _cr_stats["miss"] += 1
    cr = _crossref_by_doi(nd)
    _cr_cache_put(key, cr, _CROSSREF_CACHE_TTL if cr.get("journal") else _CROSSREF_MISS_TTL)
    _cr_stats["write"] += 1
    return cr


def enrich_paper_metadata(file_or_title: str, progress_cb=None) -> str:
    """Crossref 补全/修正单篇元数据（卷/期/页码/PMID/作者乱码/错误 DOI/标题）。

    治理增强：使用 DOI 磁盘缓存；过滤 /supp 与 Crossref supplement 候选；补全回填
    journal_verified/journal_source；新 DOI 若与库内另一篇主文撞车则拒绝制造重复并提示先合并。
    """
    _cb = progress_cb or (lambda *a, **k: None)
    hit = _find_raw_entry(file_or_title)
    if not hit:
        return json.dumps({"ok": False, "error": f"文献库中未找到 '{file_or_title}'"},
                          ensure_ascii=False)
    pdf_path = _resolve_paper_path(hit)
    if not pdf_path or not os.path.isfile(pdf_path):
        return json.dumps({"ok": False, "error": f"PDF 文件不存在: {pdf_path}"}, ensure_ascii=False)
    _cb("read", 0, 1, f"重新提取 DOI: {hit.get('file')}")
    text = _pdf_text(pdf_path, pages=2)
    hit_doi = canon_doi(hit.get("doi"))
    cands = _candidate_dois(text)
    try_dois = []
    for _cd, _nd, is_sfx in cands:
        if not is_sfx and _nd not in try_dois:
            try_dois.append(_nd)
    # 与现条目不同的文本 DOI 优先（用于纠正旧脏 DOI），现 DOI 排在其后
    try_dois = [d for d in try_dois if d != hit_doi] + ([hit_doi] if hit_doi in try_dois else [])
    if hit_doi and not is_supplement_doi(hit_doi) and hit_doi not in try_dois:
        try_dois.append(hit_doi)

    _updated = {}
    for _d in try_dois[:3]:
        try:
            cr = _crossref_by_doi_cached(_d)
        except Exception as e:
            logger.debug(f"crossref {(_d)} failed: {e}")
            continue
        if cr.get("is_supplement") or cr.get("entry_type") == "supplement":
            continue
        if cr.get("title") or cr.get("journal") or cr.get("authors"):
            _updated = dict(cr)
            _updated["doi"] = canon_doi(cr.get("doi")) or _d
            _updated["journal_verified"] = bool(_updated.get("journal"))
            _updated["journal_source"] = "crossref" if _updated.get("journal") else "unverified"
            _cb("fetch", 0, 1, f"Crossref 命中 DOI: {_d}")
            break

    if not _updated:
        guess = str(hit.get("title") or "").strip()
        if _is_generic_title(guess) or guess.lower() == Path(hit.get("file") or "").stem.lower():
            guess = _pdf_title_guess(pdf_path) or guess
        is_supp_local = bool(hit.get("is_supplement") or _looks_like_supplement_title(guess))
        if is_supp_local:
            return json.dumps({
                "ok": False, "skipped_supplement": True,
                "error": "该条目为补充材料/图表或标题为通用图号，已跳过书目检索以防错配其他论文 DOI",
            }, ensure_ascii=False)
        if guess:
            try:
                _found = _crossref_search_by_title(guess, min_ratio=0.72)
                if _found:
                    _updated = _found
                    _cb("fetch", 0, 1, f"Crossref 书目检索命中: {_updated.get('title', '')[:60]}")
            except Exception as e:
                logger.debug(f"crossref biblio enrich failed: {e}")

    if not _updated:
        return json.dumps({"ok": False, "error": "Crossref 未命中（DOI 无效且标题检索失败），元数据未改动"},
                          ensure_ascii=False)

    idx_file = os.path.join(_library_dir(), ".pdf_index.json")
    new_main_doi = "" if _updated.get("is_supplement") else _is_main_doi(_updated.get("doi"))
    if new_main_doi and new_main_doi != hit_doi:
        try:
            for other in _load_index(idx_file):
                if isinstance(other, dict) and other.get("file") != hit.get("file"):
                    if not other.get("is_supplement") and _is_main_doi(other.get("doi")) == new_main_doi:
                        return json.dumps({
                            "ok": False, "duplicate_doi_conflict": True,
                            "conflict_file": other.get("file"),
                            "error": f"补全得到的 DOI 已属于库内另一篇文献 ({other.get('file')})，请先在「体检去重」中合并重复条目",
                        }, ensure_ascii=False)
        except Exception as e:
            return json.dumps({"ok": False, "error": f"读取索引检查重复 DOI 失败: {e}"}, ensure_ascii=False)

    _cb("write", 1, 1, "更新索引与引用库")
    info = {"changed": [], "entry": {}}
    target_file = hit.get("file")

    def _mut(idx):
        if not isinstance(idx, list):
            return False
        for _e in idx:
            if isinstance(_e, dict) and _e.get("file") == target_file:
                for k in ("title", "journal", "authors", "year", "doi", "volume", "issue", "pages", "pmid"):
                    _raw = _updated.get(k)
                    if isinstance(_raw, list):
                        if _raw and _e.get(k) != _raw:
                            _e[k] = list(_raw)
                            info["changed"].append(k)
                    else:
                        v = str(_raw or "").strip()
                        if v and v != str(_e.get(k) or ""):
                            _e[k] = v
                            info["changed"].append(k)
                if _e.get("doi"):
                    _e["url"] = f"https://doi.org/{_e['doi']}"
                if "journal_verified" in _updated or _updated.get("journal"):
                    _e["journal_verified"] = bool(_updated.get("journal_verified") or _updated.get("journal"))
                    _e["journal_source"] = _updated.get("journal_source") or (
                        "crossref" if _e.get("journal_verified") else "unverified")
                if _updated.get("entry_type") and _e.get("entry_type") != _updated["entry_type"]:
                    _e["entry_type"] = _updated["entry_type"]
                    _e["is_supplement"] = bool(_updated.get("is_supplement"))
                info["entry"] = dict(_e)
                break
        return bool(info["entry"])

    update_index(_mut, path=idx_file, default=[])
    _cr_cache_flush()
    if info["entry"]:
        _register_global_reference(info["entry"])
    _cb("done", 1, 1, "元数据补全完成")
    return json.dumps({"ok": True, "paper": _updated.get("title") or hit.get("title"),
                       "file": hit.get("file"), "changed": info["changed"], "meta": _updated},
                      ensure_ascii=False, indent=2)


def enrich_all_metadata(progress_cb=None) -> str:
    """一键补全：对所有疑似缺卷/期/页、乱码作者、脏 DOI 的文献做 Crossref 补全（批O）。"""
    try:
        lib = json.loads(list_library()).get("library", [])
    except Exception:
        lib = []
    suspects = []
    for e in lib:
        reason = _meta_suspect(e)
        if reason:
            suspects.append((e, reason))
    if not suspects:
        return json.dumps({"ok": True, "total": len(lib), "pending": 0,
                           "results": [], "note": "元数据已全部完整"}, ensure_ascii=False)
    _cb = progress_cb or (lambda *a, **k: None)
    n = len(suspects)
    results = []
    for i, (e, reason) in enumerate(suspects):
        name = e.get("file") or e.get("title") or ""
        _cb("paper", i, n, f"[{i + 1}/{n}] 补全({reason}): {name[:80]}")
        try:
            r = json.loads(enrich_paper_metadata(name))
        except Exception as ex:
            r = {"ok": False, "error": str(ex)[:200]}
        results.append({"paper": e.get("title") or name, "file": e.get("file"),
                        "ok": r.get("ok"), "changed": r.get("changed") or [],
                        "error": r.get("error", "")})
        time.sleep(0.4)  # 温和限速，防 Crossref 限流
    ok_n = sum(1 for r in results if r["ok"])
    _cb("done", n, n, f"元数据补全完成: {ok_n}/{n} 篇")
    return json.dumps({"ok": ok_n > 0, "total": len(lib), "pending": n, "succeeded": ok_n,
                       "results": results, "note": "Crossref 补全卷/期/页码/PMID，修正乱码作者与脏 DOI。"},
                      ensure_ascii=False, indent=2)


def export_citations() -> str:
    """导出整库引文：BibTeX / RIS / GB/T 7714 全量文本（按主文 DOI / sha256 去重，bib key 消歧）。"""
    lib = []
    seen_keys = set()
    for idx_path in (os.path.join(_library_dir(), ".pdf_index.json"),
                     _agent_papers_index()):
        if not idx_path or not os.path.isfile(idx_path):
            continue
        try:
            rows = _load_index(idx_path)
        except Exception:
            continue
        for e in rows if isinstance(rows, list) else []:
            if not isinstance(e, dict):
                continue
            _md = "" if e.get("is_supplement") else _is_main_doi(e.get("doi"))
            _sh = str(e.get("sha256") or "").strip()
            dk = f"doi:{_md}" if _md else (f"sha:{_sh}" if _sh else f"file:{str(e.get('file') or '').lower()}")
            if dk in seen_keys:
                continue
            seen_keys.add(dk)
            lib.append(e)
    if not lib:
        return json.dumps({"ok": False, "error": "文献库为空"}, ensure_ascii=False)
    metas, riss, gbts = [], [], []
    n = 0
    for e in lib:
        c = _citations_for(e)
        if not c:
            continue
        metas.append(e)
        riss.append(c.get("ris", ""))
        g = c.get("gbt7714-numeric", "")
        if g:
            n += 1
            gbts.append(g.replace("[1] ", f"[{n}] ", 1))
    try:
        from memomics.bio_tools.reference_library import bibtex_from_metas
        bib_text = bibtex_from_metas(metas)
    except Exception:
        bib_text = "\n\n".join(x.get("bibtex", "") for x in ( _citations_for(e) for e in metas ) if x.get("bibtex"))
    return json.dumps({
        "ok": True, "total": len(metas),
        "bibtex": bib_text,
        "ris": "\n\n".join(r for r in riss if r),
        "gbt7714": "\n".join(gbts),
    }, ensure_ascii=False, indent=2)


def _norm_ws(s: str) -> str:
    """空白归一化（用于跨页面/PDF 文本匹配）。"""
    return re.sub(r"\s+", " ", (s or "")).strip()


def _pdf_pages_text(path: str) -> list:
    """逐页文本（空白归一化，用于段落→页码定位）。"""
    try:
        import pymupdf as fitz
        doc = fitz.open(path)
        pages = [_norm_ws(doc[i].get_text("text")) for i in range(doc.page_count)]
        doc.close()
        return pages
    except Exception as e:
        logger.warning(f"pdf pages text failed: {e}")
        return []


def _pdf_toc(path: str) -> list:
    """PDF 书签目录 → [{'level':int,'title':str,'page':int(0-based)}, ...]。"""
    try:
        import pymupdf as fitz
        doc = fitz.open(path)
        toc = doc.get_toc()
        doc.close()
        out = []
        for level, title, page in (toc or []):
            t = _norm_ws(title)
            if not t:
                continue
            pg = max(0, min(int(page) - 1, 9999))
            out.append({"level": int(level), "title": t[:120], "page": pg})
        return out
    except Exception as e:
        logger.warning(f"pdf toc failed: {e}")
        return []


def _pdf_heading_pages(path: str) -> list:
    """无书签时的模块检测：每页最大字号行 → [{'title','page'}, ...]（批O4）。

    过滤规则：行文本 6-90 字符、不以句末标点结尾、字号 ≥ 该页正文字号的 1.15 倍。
    """
    try:
        import pymupdf as fitz
        doc = fitz.open(path)
        out = []
        for i in range(doc.page_count):
            page = doc[i]
            body_sizes = []
            cands = []
            for block in page.get_text("dict").get("blocks", []):
                for line in block.get("lines", []):
                    txt = "".join(s.get("text", "") for s in line.get("spans", [])).strip()
                    size = max((s.get("size", 0) for s in line.get("spans", [])), default=0)
                    if len(txt) >= 20:
                        body_sizes.append(size)
                    if 6 <= len(txt) <= 90 and not txt.endswith((".", ",", ";")) and size >= 10:
                        cands.append((size, txt))
            if not cands:
                continue
            body_med = sorted(body_sizes)[len(body_sizes) // 2] if body_sizes else 10
            cands = sorted(cands, key=lambda x: -x[0])
            best = cands[0]
            if best[0] >= body_med * 1.15 or len(body_sizes) < 3:
                out.append({"title": _norm_ws(best[1])[:120], "page": i, "level": 1})
        doc.close()
        return out
    except Exception as e:
        logger.warning(f"pdf heading pages failed: {e}")
        return []


def _map_blocks_to_pages(blocks: list, pages_text: list) -> list:
    """段落 → 页码（0-based）。前缀精确匹配 → 缩略前缀 → 全文包含兜底。"""
    page_of = []
    for b in blocks:
        nb = _norm_ws(re.sub(r"^#{1,6}\s*", "", b))
        hit = -1
        for prefix_len in (48, 28, 16):
            key = nb[:prefix_len]
            if len(key) < 8:
                continue
            for i, pt in enumerate(pages_text):
                if key in pt:
                    hit = i
                    break
            if hit >= 0:
                break
        if hit < 0 and len(nb) >= 8:
            for i, pt in enumerate(pages_text):
                if nb[:12] and nb[:12] in pt:
                    hit = i
                    break
        page_of.append(hit if hit >= 0 else -1)
    return page_of


def _find_block_rect(path: str, page_no: int, text: str) -> list:
    """段落首句在页面上的归一化矩形 [x0,y0,x1,y1]（0~1），找不到返回 null。

    用 page.search_for 逐级缩短前缀定位（PyMuPDF C 级文本定位，无需 OCR）。
    """
    try:
        import pymupdf as fitz
        doc = fitz.open(path)
        if page_no < 0 or page_no >= doc.page_count:
            doc.close()
            return None
        page = doc[page_no]
        p_w, p_h = page.rect.width, page.rect.height
        key = _norm_ws(re.sub(r"^#{1,6}\s*", "", text))
        words = key.split()
        for n in (12, 8, 5, 3):
            if len(words) < n:
                continue
            probe = " ".join(words[:n])
            rects = page.search_for(probe)
            if rects:
                r = rects[0]
                doc.close()
                return [round(r.x0 / p_w, 4), round(r.y0 / p_h, 4),
                        round(r.x1 / p_w, 4), round(r.y1 / p_h, 4)]
        doc.close()
        return None
    except Exception:
        return None


# ── 批Q(2026-09-23)：句级锚定引擎（点译文任意一句 → 精确框出原文）────────────────────
# 旧实现 _find_block_rect 只把"整段前 12/8/5/3 个词"在整页里 search_for 取第一个命中：
#   ① 双栏 PDF 常命中另一栏的同词 → 高亮框错位；
#   ② PDF→Markdown 的"段"可达数千字符，一次搜不到 → rect 为空（点译文毫无反应）。
# 新实现：把 PDF 文本层按"行"重建（行内间距 >12pt 断行、行尾连字符合并），
# 段落/句子用 token 锚定 + 贪婪扩展落到行区间 → 每句都有页码 + 逐行并集矩形。

_ANCH_TOK_RE = re.compile(r"\w+(?:['\u2019\-/]\w+)*")
_ANCH_SENT_RE = re.compile(r"[^.!?\u3002\uff01\uff1f]+(?:[.!?\u3002\uff01\uff1f]+[\"'\u201d\u2019)\]]*)?")
_ANCH_HYPHEN_RE = re.compile(r"[-\u2010\u00ad]\s*$")
_ANCH_TITLE_RE = re.compile(r"^#{1,6}\s*")
_ANCH_GAP_BREAK = 12.0     # 行内视觉断档（pt）：大于此值视为分栏/分列，断开成两行
_ANCH_LIG = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u00ad": "",
    "\u00a0": " ", "\u2002": " ", "\u2003": " ", "\u2007": " ", "\u2009": " ",
    "\u200a": " ", "\u202f": " ", "\u3000": " ",
}


def _anch_norm_chars(s: str):
    """归一化（大小写/连字/引号/空白）→ (归一化串, 每个字符对应的原串下标)。

    连续空白折叠成单个空格：Markdown 里"行尾空格 + 换行"与 PDF 文本层的换行
    归一化后必须一致，否则整句永远匹配不上（实测某句因此漏配）。
    """
    out, idx = [], []
    prev_space = False
    for i, ch in enumerate(s or ""):
        lo = ch.lower()
        rep = _ANCH_LIG.get(lo)
        if rep is None:
            rep = " " if ch.isspace() else lo
        for r in rep:
            if r == " ":
                if prev_space:
                    continue
                prev_space = True
            else:
                prev_space = False
            out.append(r)
            idx.append(i)
    return "".join(out), idx


def _anch_norm_map(s: str):
    """归一化（大小写/连字/引号/空白）并给出每个归一化字符对应的原串下标。"""
    return _anch_norm_chars(s)


def _anch_tokens(norm_text: str) -> list:
    """归一化文本 → [(token, start, end)…]（锚定用的最小单位）。"""
    out = []
    for m in _ANCH_TOK_RE.finditer(norm_text or ""):
        t = m.group(0).strip("-'/")
        if len(t) >= 2:
            out.append((t, m.start(), m.end()))
    return out


_ANCH_ABBREV = {"fig", "figs", "eq", "eqs", "no", "nos", "vs", "etc", "al", "ref", "refs",
                "sec", "approx", "ca", "dr", "prof", "suppl", "supp", "resp", "sd", "sem",
                "min", "max", "inc", "ltd", "co", "st", "chr", "tab", "table", "extended", "data"}


def _anch_ends_abbrev(text: str, pos: int) -> bool:
    """pos 处是否是"缩写/编号"造成的假句末（Fig. / e.g. / A. / 5d,）。"""
    tail = (text or "")[max(0, pos - 18):pos]
    ch = (tail[-1:] or "")
    if ch in ",;:":
        return True
    w = re.search(r"([A-Za-z][A-Za-z\.]{0,12})\s*$", tail)
    if not w:
        return False
    word = w.group(1).strip(".").lower()
    if word in _ANCH_ABBREV:
        return True
    return len(word) == 1   # 单字母（人名缩写）不当句末


def _sentence_ranges(text: str) -> list:
    """句级切分（含末尾标点与右引号）→ [(start, end)…]（原串下标）。

    缩写/编号（Fig. 3a,b / e.g. / A. Smith）不算句末；下一片段以小写字母开头时
    也并回前句——否则会切出 "5e,f)." 这类永远定位不到的碎句。
    """
    out = []
    for m in _ANCH_SENT_RE.finditer(text or ""):
        raw = m.group(0)
        a = m.start() + (len(raw) - len(raw.lstrip()))
        b = m.end() - (len(raw) - len(raw.rstrip()))
        if b - a < 2:
            continue
        if not out:
            out.append([a, b])
            continue
        prev = out[-1]
        nxt = text[a:a + 1]
        prev_ch = text[prev[1] - 2:prev[1] - 1]
        merge = (_anch_ends_abbrev(text, prev[1]) or nxt.islower()
                 or (prev_ch.isdigit() and nxt.isdigit()))   # "88." + "5%" 不是句末
        if merge:
            prev[1] = b
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _anch_gap_split(xs: list, gap: float = _ANCH_GAP_BREAK) -> list:
    """按坐标间隔把一行切成若干段 → [[下标…]…]（栏/表格分列时用）。"""
    out, cur = [], []
    for i, x in enumerate(xs or []):
        if cur and (x - xs[i - 1]) > gap:
            out.append(cur)
            cur = []
        cur.append(i)
    if cur:
        out.append(cur)
    return out


def _anch_push_line(lines: list, page_no: int, seg: list, blk: int = -1):
    if not seg:
        return
    txt = "".join(c["c"] for c in seg).strip()
    if not txt or not txt.strip("-\u2010\u00ad"):
        return
    lines.append({
        "page": page_no, "blk": blk, "text": txt,
        "x0": min(c["bbox"][0] for c in seg), "y0": min(c["bbox"][1] for c in seg),
        "x1": max(c["bbox"][2] for c in seg), "y1": max(c["bbox"][3] for c in seg),
    })


def _pdf_line_layer(path: str) -> dict:
    """PDF 文本层 → 行（按 PDF 自身阅读顺序逐页）＋页面尺寸。

    行内字距 >_ANCH_GAP_BREAK 断成两行：双栏/多列表格同行文字不会被连成一行，
    两栏各自的换行才能被正确识别为"续行"（供连字符合并与矩形并集使用）。
    """
    out = {"n_pages": 0, "page_wh": [], "lines": []}
    try:
        import pymupdf as fitz
        doc = fitz.open(path)
    except Exception as e:
        logger.warning(f"text layer open failed: {e}")
        return out
    try:
        for pno in range(doc.page_count):
            page = doc[pno]
            out["page_wh"].append((page.rect.width or 595.0, page.rect.height or 842.0))
            raw = page.get_text("rawdict")
            for bi, blk in enumerate(raw.get("blocks", [])):
                if blk.get("type") != 0:
                    continue
                for ln in blk.get("lines", []):
                    chars = [c for sp in ln.get("spans", []) for c in sp.get("chars", []) if c.get("c")]
                    if not chars:
                        continue
                    seg = [chars[0]]
                    for prev, ch in zip(chars, chars[1:]):
                        if ch["bbox"][0] - prev["bbox"][2] > _ANCH_GAP_BREAK:
                            _anch_push_line(out["lines"], pno, seg, bi)
                            seg = []
                        seg.append(ch)
                    _anch_push_line(out["lines"], pno, seg, bi)
    except Exception as e:
        logger.warning(f"text layer build failed: {e}")
    finally:
        try:
            doc.close()
        except Exception:
            pass
    out["n_pages"] = len(out["page_wh"])
    return out


def _anch_is_continuation(a: dict, b: dict) -> bool:
    """b 是否是 a 的续行（同页同栏同块、紧邻下一行）——用于行尾连字符合并。

    必须同块：否则上一栏末行会与下一栏首行被连成"一行"，矩形横跨两栏。
    """
    if a.get("page") != b.get("page") or a.get("blk") != b.get("blk"):
        return False
    h = max(1.0, a["y1"] - a["y0"])
    gap = b["y0"] - a["y1"]
    return -1.5 <= gap <= max(8.0, 2.2 * h) and abs(b["x0"] - a["x0"]) <= 45.0


def _anch_index(lines: list, page_wh: list) -> dict:
    """行列表 → 锚定索引（拼接文本 + 归一化映射 + token 表 + 每页区间）。"""
    idx = {"lines": lines, "page_wh": page_wh, "ztext": "", "norm": "", "n2z": [],
           "z2n": [], "atom_of_z": [], "atoms": [], "toks": [], "tok_starts": [],
           "page_n": {}}
    if not lines:
        return idx
    atoms, parts, pos = [], [], 0
    i, n = 0, len(lines)
    while i < n:
        j = i
        while (j + 1 < n and _ANCH_HYPHEN_RE.search(lines[j].get("text") or "")
               and _anch_is_continuation(lines[j], lines[j + 1])):
            j += 1
        chunk = ""
        for k in range(i, j + 1):
            t = lines[k].get("text") or ""
            if k < j and _ANCH_HYPHEN_RE.search(t):
                t = _ANCH_HYPHEN_RE.sub("", t)
            chunk += t
        atoms.append({"lines": list(range(i, j + 1)), "z0": pos, "z1": pos + len(chunk)})
        parts.append(chunk)
        pos += len(chunk) + 1        # 行间以单个空格相接
        i = j + 1
    ztext = " ".join(parts)
    atom_of_z = [0] * len(ztext)
    for ai, a in enumerate(atoms):
        for z in range(a["z0"], min(a["z1"] + 1, len(ztext))):
            atom_of_z[z] = ai
    norm, n2z = _anch_norm_chars(ztext)
    z2n = [None] * (len(ztext) + 1)
    for ni, zi in enumerate(n2z):
        if z2n[zi] is None:
            z2n[zi] = ni
    nxt = len(n2z)
    for zi in range(len(ztext), -1, -1):
        if z2n[zi] is None:
            z2n[zi] = nxt
        else:
            nxt = z2n[zi]
    toks, starts, tok_pos, page_of_n = [], [], {}, []
    for m in _ANCH_TOK_RE.finditer(norm):
        t = m.group(0).strip("-'/")
        if len(t) < 2:
            continue
        toks.append((t, m.start(), m.end()))
        starts.append(m.start())
        tok_pos.setdefault(t, []).append(len(toks) - 1)
    page_n = {}
    for a in atoms:
        p = lines[a["lines"][0]]["page"]
        z0 = a["z0"]
        z1 = min(a["z1"], len(ztext) - 1) if ztext else 0
        n0, n1 = z2n[z0], z2n[z1]
        if p not in page_n:
            page_n[p] = [n0, n1]
        else:
            page_n[p][0] = min(page_n[p][0], n0)
            page_n[p][1] = max(page_n[p][1], n1)
    page_of_n = [0] * (len(norm) + 1)
    for ai, a in enumerate(atoms):
        p = lines[a["lines"][0]]["page"]
        n0, n1 = z2n[a["z0"]], z2n[min(a["z1"], max(0, len(ztext) - 1))]
        for n in range(n0, min(n1 + 1, len(page_of_n))):
            page_of_n[n] = p
    idx.update({"ztext": ztext, "norm": norm, "n2z": n2z, "z2n": z2n,
                "atom_of_z": atom_of_z, "atoms": atoms, "toks": toks,
                "tok_starts": starts, "tok_pos": tok_pos, "page_n": page_n,
                "page_of_n": page_of_n})
    return idx


def _anch_probes(qn: str, qtoks: list) -> list:
    """按 token 边界截取探针（长→短；前 1–3 个 token 在 PDF 里缺失时允许跳过）。

    探针必须完整 token 收尾（半截词永远匹配不上）；命中后由 _anch_refine 向两侧扩展
    把整句补齐，因此"短而稳"的探针反而最容易成功。
    """
    out = []
    if not qtoks:
        return [(qn.strip()[:400], 0, 0, len(qn.strip()[:400]))]
    for skip in (0, 1, 2, 3):
        if skip >= len(qtoks) - 1:
            break
        s0 = qtoks[skip][1]
        limits = (600, 320, 180, 90) if skip == 0 else (600,)
        for limit in limits:
            end, e0, e1 = None, 0, 0
            for (_t, s, e) in qtoks[skip:]:
                if e - s0 <= limit:
                    end, e0, e1 = e, s0, e
                else:
                    break
            if end and end - s0 >= 24:
                out.append((qn[s0:end], skip, e0, e1))
    return out


def _anch_find_norm(norm: str, probe: str, start: int = 0) -> int:
    """探针在归一化文本中的位置（先精确；首端有胶连残留时从下一个完整 token 起找）。

    start>0 时从该处往后继续找——同一探针在长文里会出现多次（方法/图注模板相似），
    必须逐个比相似度再决定，不能先到先得。
    """
    if not probe:
        return -1
    hit = norm.find(probe, start)
    if hit >= 0:
        return hit
    for cut in (1, 2, 3, 5):
        p2 = probe[cut:]
        if len(p2) < 24:
            break
        hit = norm.find(p2, start)
        if hit >= 0:
            return hit
    return -1


def _anch_refine(idx: dict, qtoks: list, n0: int, n1: int, q0: int = 0, q1: int = 0):
    """贪婪向两侧扩展 token 覆盖 → (n0, n1, 覆盖率)。

    q0/q1 是本次探针在"归一化 query"里的区间（query 坐标），覆盖率按 query token 算。
    """
    import bisect as _bs
    toks, starts = idx["toks"], idx["tok_starts"]
    norm = idx["norm"]

    def _cross_sentence(a: int, b: int) -> bool:
        """[a,b) 之间是否已经跨过句号（句号+空格+大写/数字）——跨过就不再扩展。"""
        return re.search(r"[.!?][\"\')\]]?\s+[A-Z0-9\u2018\u201c]", norm[a:b]) is not None

    def _step(sign: int):
        """向一侧扩展一格：优先直连；否则允许"跳过 1-2 个多余 token"（容断字/漏词）。

        返回 (新 ai, 新 qi, 新 edge, 用掉的跳跃数) 或 None。
        跳跃必须同时受字符间隔 _ANCH_MAX_GAP 与跨句检测约束，避免匹配拉飞。
        """
        return None

    # 起点：query 侧从"探针覆盖范围之后"继续（q1 是 query 坐标！不能拿它跟目标坐标 n1 比），
    #       目标侧从探针在文本层里的结束位置继续。
    qi = 0
    while qi < len(qtoks) and qtoks[qi][2] <= max(q1, 0):
        qi += 1
    ai = _bs.bisect_left(starts, n1)
    edge, skips = n1, 0
    while qi < len(qtoks) and ai < len(toks) and skips <= _ANCH_MAX_SKIP:
        direct = (toks[ai][0] == qtoks[qi][0] and 0 <= toks[ai][1] - edge <= _ANCH_MAX_GAP
                  and not _cross_sentence(n1, toks[ai][1]))
        if direct:
            edge, n1, ai, qi = toks[ai][2], toks[ai][2], ai + 1, qi + 1
            continue
        # 目标层多出 token（PDF 有 "a" 而 md 没有）→ 跳过它
        tskip = next((k for k in range(1, _ANCH_SKIP_T + 1)
                      if ai + k < len(toks) and toks[ai + k][0] == qtoks[qi][0]
                      and 0 <= toks[ai + k][1] - edge <= _ANCH_MAX_GAP
                      and not _cross_sentence(n1, toks[ai + k][1])), None)
        # query 层多出 token（md 有而 PDF 没有）→ 跳过它
        qskip = next((k for k in range(1, _ANCH_SKIP_Q + 1)
                      if qi + k < len(qtoks) and toks[ai][0] == qtoks[qi + k][0]
                      and 0 <= toks[ai][1] - edge <= _ANCH_MAX_GAP
                      and not _cross_sentence(n1, toks[ai][1])), None)
        if tskip is not None and (qskip is None or tskip <= qskip):
            ai += tskip
            skips += tskip
        elif qskip is not None:
            qi += qskip
            skips += qskip
        else:
            break
    qi = len(qtoks) - 1
    while qi >= 0 and qtoks[qi][1] >= max(q0, 0):
        qi -= 1
    ai = _bs.bisect_left(starts, n0) - 1
    edge, skips = n0, 0
    while qi >= 0 and ai >= 0 and skips <= _ANCH_MAX_SKIP:
        direct = (toks[ai][0] == qtoks[qi][0] and 0 <= edge - toks[ai][2] <= _ANCH_MAX_GAP
                  and not _cross_sentence(toks[ai][2], n0))
        if direct:
            edge, n0, ai, qi = toks[ai][1], toks[ai][1], ai - 1, qi - 1
            continue
        tskip = next((k for k in range(1, _ANCH_SKIP_T + 1)
                      if ai - k >= 0 and toks[ai - k][0] == qtoks[qi][0]
                      and 0 <= edge - toks[ai - k][2] <= _ANCH_MAX_GAP
                      and not _cross_sentence(toks[ai - k][2], n0)), None)
        qskip = next((k for k in range(1, _ANCH_SKIP_Q + 1)
                      if qi - k >= 0 and toks[ai][0] == qtoks[qi - k][0]
                      and 0 <= edge - toks[ai][2] <= _ANCH_MAX_GAP
                      and not _cross_sentence(toks[ai][2], n0)), None)
        if tskip is not None and (qskip is None or tskip <= qskip):
            ai -= tskip
            skips += tskip
        elif qskip is not None:
            qi -= qskip
            skips += qskip
        else:
            break
    covered = sum(1 for (_t, s, e) in qtoks if s >= q0 and e <= q1) if q1 > q0 else 0
    return n0, n1, covered / max(1, len(qtoks))


def _anch_lines_rects(idx: dict, line_idx) -> list:
    """行下标 → 按页并集的归一化矩形 [{"page","rect","li"}…]（跨页自动拆分）。"""
    lines = idx["lines"]
    wh = idx.get("page_wh") or []
    groups = []
    for li in sorted(set(line_idx)):
        if li < 0 or li >= len(lines):
            continue
        ln = lines[li]
        if groups and groups[-1]["page"] == ln["page"] and li == groups[-1]["li"][-1] + 1:
            g = groups[-1]
            g["li"].append(li)
            g["x0"] = min(g["x0"], ln["x0"])
            g["y0"] = min(g["y0"], ln["y0"])
            g["x1"] = max(g["x1"], ln["x1"])
            g["y1"] = max(g["y1"], ln["y1"])
        else:
            groups.append({"page": ln["page"], "li": [li], "x0": ln["x0"], "y0": ln["y0"],
                           "x1": ln["x1"], "y1": ln["y1"]})
    out = []
    for g in groups:
        w, h = wh[g["page"]] if g["page"] < len(wh) else (595.0, 842.0)
        w = w or 595.0
        h = h or 842.0
        out.append({"page": g["page"], "li": g["li"],
                    "rect": [round(g["x0"] / w, 4), round(g["y0"] / h, 4),
                             round(g["x1"] / w, 4), round(g["y1"] / h, 4)]})
    return out


def _anch_span_rects(idx: dict, n0: int, n1: int) -> list:
    """归一化区间 → 文本层行区间矩形。"""
    n2z, atoms = idx["n2z"], idx["atoms"]
    if not n2z or not atoms:
        return []
    z0 = n2z[max(0, min(n0, len(n2z) - 1))]
    z1 = n2z[max(0, min(n1 - 1, len(n2z) - 1))]
    a0 = idx["atom_of_z"][z0]
    a1 = idx["atom_of_z"][min(z1, len(idx["atom_of_z"]) - 1)]
    li = []
    for ai in range(a0, a1 + 1):
        li.extend(atoms[ai]["lines"])
    return _anch_lines_rects(idx, li)


def _anch_pages(idx: dict, qtoks: list) -> list:
    """按 query token 命中数给候选页排名（全局探针失败时的逐页兜底）。"""
    norm = idx["norm"]
    score = {}
    for t in [x[0] for x in qtoks[:40]]:
        p = norm.find(t)
        if p < 0:
            continue
        for pg, (n0, n1) in idx["page_n"].items():
            if n0 <= p <= n1:
                score[pg] = score.get(pg, 0) + 1
                break
    return [p for p, _s in sorted(score.items(), key=lambda kv: -kv[1])[:2]]


def _anch_similarity(qn: str, seg: str) -> float:
    """query 归一化文本与命中片段归一化文本的相似度（抗断字/空格差异）。"""
    if not qn or not seg:
        return 0.0
    return difflib.SequenceMatcher(None, qn[:600], seg[:600]).ratio()


def _anch_span_ok(reps: list) -> bool:
    """矩形是否可信：跨行数不超上限，且不是"整页/整栏"式的大框。"""
    if not reps:
        return False
    li = [x for rep in reps for x in rep.get("li") or []]
    if not li or (max(li) - min(li)) > _ANCH_MAX_SPAN:
        return False
    for rep in reps:
        r = rep.get("rect") or []
        if len(r) == 4 and (r[2] - r[0]) > 0.55 and (r[3] - r[1]) > 0.55:
            return False
    return True


def _anch_grow_from(idx: dict, qtoks: list, qi: int, ni: int):  # noqa: D401
    """从"query 第 qi 个 token 命中文本层第 ni 个 token"出发向两侧对齐扩展。

    比"从句子开头找探针"更稳：句子开头若是页眉残留/被截断，仍能从中间某处锚定。
    """
    toks = idx["toks"]
    i, j = ni, qi
    while i > 0 and j > 0 and toks[i - 1][0] == qtoks[j - 1][0]:
        i -= 1
        j -= 1
    i0, j0 = i, j
    i, j = ni, qi
    while i + 1 < len(toks) and j + 1 < len(qtoks) and toks[i + 1][0] == qtoks[j + 1][0]:
        i += 1
        j += 1
    run = i - i0 + 1
    return toks[i0][1], toks[i][2], run / max(1, len(qtoks)), run


def _anch_search(q: str, idx: dict, hint_pages=None) -> list:
    """query → 文本层矩形（整篇定位失败时逐页重试）。"""
    norm = idx["norm"]
    qn, _qm = _anch_norm_map(q)
    qtoks = _anch_tokens(qn)
    if not qtoks:
        return []
    probes = _anch_probes(qn, qtoks)
    hint = set(hint_pages or [])
    best = None
    for probe, _skip, q0, q1 in probes:
        # 扫描该探针的所有出现位置再取最优——段落模板相似（方法/图注/重复句式）时
        # "先到先得"会把第 2 页的段锚到第 1 页（实测合成样例），必须比相似度。
        start = 0
        seen_pos = 0
        while seen_pos < _ANCH_SCAN_MAX:
            hit = _anch_find_norm(norm, probe, start)
            if hit < 0:
                break
            start = hit + 1
            seen_pos += 1
            n0, n1, cov = _anch_refine(idx, qtoks, hit, hit + len(probe), q0, q1)
            if cov < _ANCH_MATCH_FLOOR:
                continue
            sim = _anch_similarity(qn, norm[n0:n1])
            if sim < _ANCH_SIM_MIN:
                continue
            pg = idx["page_of_n"][n0] if idx.get("page_of_n") else -1
            # 先按"相似度量级"排序，量级相同时优先段落已知页（歧义句靠上下文页消歧），
            # 最后才用精细相似度——"同模板重复句"必须让位给同页候选。
            score = (round(sim, 1), 1 if (hint and pg in hint) else 0, round(sim, 3), -n0)
            if best is None or score > best[0]:
                best = (score, n0, n1)
            if score[0] >= 0.999 and score[1]:
                break
        if best and best[0][0] >= 0.999 and best[0][1]:
            break
    if best and best[0][0] >= _ANCH_SIM_MIN:
        reps = _anch_span_rects(idx, best[1], best[2])
        if _anch_span_ok(reps):
            return reps
    for p in _anch_pages(idx, qtoks):
        n0p, n1p = idx["page_n"][p]
        sub = norm[n0p:n1p + 1]
        for probe, _skip, q0, q1 in probes:
            hit = sub.find(probe)
            if hit < 0:
                continue
            n0, n1, cov = _anch_refine(idx, qtoks, n0p + hit, n0p + hit + len(probe), q0, q1)
            reps = _anch_span_rects(idx, n0, n1) if cov >= 0.5 else []
            if reps:
                return reps
    # 末级兜底：任取句中一个 token 命中处向两侧扩展，取覆盖最长的一段
    best = None
    tok_pos = idx.get("tok_pos") or {}
    for qi in list(range(min(8, len(qtoks)))) + list(range(max(0, len(qtoks) - 4), len(qtoks))):
        for ni in (tok_pos.get(qtoks[qi][0]) or [])[:8]:
            n0, n1, cov, run = _anch_grow_from(idx, qtoks, qi, ni)
            if run < 10 or cov < 0.45:
                continue
            pg = idx["page_of_n"][n0] if idx.get("page_of_n") else -1
            score = (1 if (hint_pages and pg in hint_pages) else 0, round(cov, 3))
            if best is None or score > best[0]:
                best = (score, n0, n1)
    if best:
        reps = _anch_span_rects(idx, best[1], best[2])
        if _anch_span_ok(reps):
            return reps
    return []


def _anch_locate(query: str, idx: dict, memo: dict = None, hint_pages=None) -> list:
    """把一段文本锚定到文本层行 → [{"page","rect","li"}…]。"""
    q = _ANCH_TITLE_RE.sub("", (query or "").strip())
    if len(q) < 6 or not idx.get("norm"):
        return []
    key = (q[:120], tuple(sorted(hint_pages)) if hint_pages else None)
    if memo is not None and key in memo:
        return memo[key]
    res = _anch_search(q, idx, hint_pages=hint_pages)
    if memo is not None:
        memo[key] = res
    return res


def _anch_window(idx: dict, li0: int, li1: int, before: int = 0, after: int = 0,
                 lo: int = -1, hi: int = -1) -> list:
    """行区间 [li0,li1] 向两侧扩 before/after 行（lo/hi 为段落边界）→ 矩形。"""
    a = max(0, li0 - before) if lo < 0 else max(lo, li0 - before)
    b = (li1 + after) if hi < 0 else min(hi, li1 + after)
    if b < a:
        b = a
    return _anch_lines_rects(idx, list(range(a, b + 1)))


_ANCH_BRIDGE_LINES = 3      # 相邻句之间的空白行（页眉/夹注）允许跨过
_ANCH_MAX_SPAN = 34         # 锚定跨行上限（超过视为误配，宁可不框也不要框错）
_ANCH_MAX_GAP = 60          # 相邻 token 间允许的原始字符间隔（防"和/的"这类常用词把匹配拉飞）
_ANCH_MATCH_FLOOR = 0.45    # 最低 token 覆盖率：低于此判为误配，宁可退回段落框
_ANCH_SCAN_MAX = 60         # 每个探针最多检查多少个出现位置（再取最优相似度）
_ANCH_SKIP_T = 3            # 扩展时允许跳过的目标 token 数（PDF 多词）
_ANCH_SKIP_Q = 2            # 扩展时允许跳过的 query token 数（md 多词）
_ANCH_MAX_SKIP = 10         # 单侧扩展允许的累计跳跃上限
_ANCH_SIM_GOOD = 0.78       # 归一化文本相似度闸门（防"匹配到别处的相似句子"）
_ANCH_SIM_MIN = 0.55        # 最低可接受相似度

def _anch_running_patterns(layer: dict) -> list:
    """页眉/页脚/页码行的正则（批Q）。

    Markdown 会把每页的 "532 | Nature | Vol 643 | 10 July 2025"、"Article" 混进段落，
    这些"运行页眉"既不是正文、又常与其它页重复 → 锚定前必须先剥掉。
    判据（从严，避免误伤正文）：① 页面上/下缘 5% 带内；② 行首是页码数字且行短；
    ③ 同一行文本在 ≥3 个不同页面出现（running head）。
    """
    lines = layer.get("lines") or []
    wh = layer.get("page_wh") or []
    occ = {}
    for ln in lines:
        txt = (ln.get("text") or "").strip()
        parts = txt.split()
        if not parts or len(parts) > 18:
            continue
        p = ln.get("page", 0)
        h = (wh[p][1] if p < len(wh) else 842.0) or 842.0
        occ.setdefault(txt.lower(), []).append(
            {"page": p, "y0": ln.get("y0", 0), "y1": ln.get("y1", 0), "h": h, "n": len(parts)})
    pats = []
    for key, rows in occ.items():
        ntok = rows[0]["n"]
        edge = any(r["y0"] < 0.05 * r["h"] or r["y1"] > 0.95 * r["h"] for r in rows)
        numbered = ntok <= 12 and re.match(r"^\d{1,4}\s*(?:\||$)", key) is not None
        pages = {r["page"] for r in rows}
        ys = [r["y0"] for r in rows]
        repeated = (len(pages) >= 5 and ntok <= 6
                    and (max(ys) - min(ys)) <= 10.0)
        if not (edge or numbered or repeated):
            continue
        pats.append(r"\s+".join(re.escape(x) for x in key.split()))
    pats.sort(key=len, reverse=True)
    return pats[:400]


def _anch_strip_heads(text: str, pats: list) -> str:
    """剥掉段落里混入的运行页眉/页脚（只影响锚定用的副本，不动译文展示）。"""
    for pat in pats:
        if not pat:
            continue
        # 词边界包夹：绝不允许把 "high" 这样的短页眉从 "highlighting" 里切掉
        rx = r"(?<![A-Za-z0-9])" + pat + r"(?![A-Za-z0-9])"
        if re.search(rx, text, flags=re.IGNORECASE):
            text = re.sub(rx, " ", text, flags=re.IGNORECASE)
    return text


def _anch_running_heads(idx: dict) -> list:
    return idx.get("head_pats") or []





_ANCH_MD_HYPHEN_RE = re.compile(r"([A-Za-z]{2,})[-\u2010]\n\s*([a-z]{2,})")


def _anch_join_md_hyphens(text: str) -> str:
    """"approxi-\nmately" → "approximately"（只用于锚定副本）。

    PDF 文本层里换行断字是同一行的两段，Markdown 却保留连字符+换行；
    不先接回去，含断字的整句永远匹配不上（实测该文有 151 处）。
    真连字符（single-cell、two-tailed）的下一段以大写/数字开头，不受影响。
    """
    prev = None
    while prev != text:
        prev = text
        text = _ANCH_MD_HYPHEN_RE.sub(lambda m: m.group(1) + m.group(2), text)
    return text


def _anch_prepare(text: str, idx: dict):
    """段落 → (锚定用的 clean 文本, 句区间列表)。

    先剥 Markdown 标题前缀、接回断字、剥掉混入段落的运行页眉，再切句；
    切句结果与译文侧（_sentence_ranges）一致，句对才能一一对应。
    """
    title = _ANCH_TITLE_RE.match(text or "")
    clean = text[title.end():] if title else (text or "")
    clean = _anch_join_md_hyphens(clean)
    clean = _anch_strip_heads(clean, _anch_running_heads(idx))
    return clean, _sentence_ranges(clean)


def _anchor_paragraph(text: str, idx: dict) -> dict:
    """段落级锚定 → {page, rects, units, pre, post}（批Q 2026-09-23）。

    逐句锚定：units[i] 与原文第 i 句一一对应（前端点译文任意一句 → 精确框原文那一句）；
    rects = 已定位句子的行并集（段落级"整段定位"）；pre/post = 首/末句上下一行的上下文宽框。
    句级定位失败的句子退化为 union 矩形并标 weak（前端虚线框），绝不整页乱框。
    """
    res = {"page": -1, "rects": [], "units": [], "pre": [], "post": []}
    if not text or not idx.get("lines") or not idx.get("norm"):
        return res
    clean, sents = _anch_prepare(text, idx)
    if not sents:
        return res
    memo = {}
    # 段落整体先锚一次：拿到"这一段在第几页" → 句级歧义（模板重复句）靠它消歧
    par = _anch_locate(clean, idx, memo)
    hint0 = [par[0]["page"]] if par else None
    found = [None] * len(sents)
    for i, (s, e) in enumerate(sents):
        found[i] = _anch_locate(clean[s:e], idx, memo, hint0)
    located = [i for i, f in enumerate(found) if f]
    # 第二轮：用已定位的邻近句所在页做提示重试（跨栏/跨页句子常靠这一步救回）
    for i in [i for i, f in enumerate(found) if not f]:
        if not located:
            break
        near = min(located, key=lambda j: abs(j - i))
        hint = [found[near][0]["page"]]
        found[i] = _anch_locate(clean[sents[i][0]:sents[i][1]], idx, memo, hint)
        if found[i]:
            located.append(i)
    located.sort()
    # 段级 = 已定位句行并集（相邻句间隔 ≤_ANCH_BRIDGE_LINES 行则补齐中间行）
    li_all = []
    for i in located:
        sp = found[i]
        li_all.extend(range(min(sp[0]["li"]), max(sp[0]["li"]) + 1))
    li_all = sorted(set(li_all))
    if len(li_all) > _ANCH_MAX_SPAN:
        li_all = li_all[:_ANCH_MAX_SPAN]
    rects = _anch_lines_rects(idx, li_all) if li_all else []
    page = rects[0]["page"] if rects else -1
    pre = post = rects
    if located:
        f0, f1 = found[located[0]], found[located[-1]]
        pre = _anch_window(idx, min(f0[0]["li"]), max(f0[0]["li"]), before=2)
        post = _anch_window(idx, min(f1[0]["li"]), max(f1[0]["li"]), after=2)
    # 第三轮：位置推断——句子 i 没锚到，但前后句都锚到了 → 它必然夹在两者之间的行里
    infer = {}
    for i in range(len(sents)):
        if found[i]:
            continue
        prev = max([j for j in located if j < i], default=None)
        nxt = min([j for j in located if j > i], default=None)
        cand = []
        if prev is not None and nxt is not None:
            a, b = found[prev][0], found[nxt][0]
            la, lb = max(a["li"]), min(b["li"])
            if a["page"] == b["page"] and 0 <= lb - la - 1 <= 12:
                cand = _anch_lines_rects(idx, list(range(la + 1, lb)))
        if not cand and prev is not None:
            a = found[prev][0]
            cand = _anch_window(idx, max(a["li"]), max(a["li"]), after=2)
        if not cand and nxt is not None:
            b = found[nxt][0]
            cand = _anch_window(idx, min(b["li"]), min(b["li"]), before=2)
        if cand and _anch_span_ok(cand):
            infer[i] = cand
    units = []
    for i in range(len(sents)):
        sp = found[i]
        if sp and len(sp) == 1 and _anch_span_ok(sp):
            units.append({"p": sp[0]["page"], "r": sp[0]["rect"]})
        elif i in infer:
            c0 = infer[i][0]
            units.append({"p": c0["page"], "r": c0["rect"], "i": 1})
        elif sp:
            # 跨了页/栏：只留与最长片段同页的那部分，避免把整页都框进去
            best = max(sp, key=lambda x: len(x.get("li") or []))
            units.append({"p": best["page"], "r": best["rect"], "w": 1})
        else:
            units.append({"p": page, "r": (rects[0]["rect"] if rects else None), "w": 1})
    res.update({"page": page, "rects": rects, "pre": pre, "post": post, "units": units})
    return res


def _bilingual_cache_path(stem: str) -> str:
    return os.path.join(_translations_dir(), f"{stem}.bilingual.json")


# ---------------------------------------------------------------- 批Q：中英句级配对
_ANCH_CUE_RE = re.compile(r"[a-z]{0,3}\d{1,4}(?:[a-z]\d{0,2})?(?:[.,]\d+)*%?|[a-z]{4,}", re.I)
_ANCH_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ZH_HEAD_NUM_RE = re.compile(r"\d+")


def _anch_cues(text: str) -> list:
    """句中的"锚点线索"：数字/编号（88.5%、2,293,951、CM08、E04、Fig. 3a）。

    翻译会保留数字与编号的先后顺序，用它们做中英句对的骨架对齐（LCS），
    比按句数比例切分稳得多——译文合并/拆句时也不会整段错位。
    """
    out = []
    for m in _ANCH_CUE_RE.finditer(text or ""):
        t = m.group(0).lower().strip(".")
        if len(t) >= 2 and (t[:1].isdigit() or re.match(r"^[a-z]{1,3}\d", t)):
            out.append(t)
    return out


def _anch_lcs_pairs(a: list, b: list) -> list:
    """最长公共子序列的配对下标 → [(ia, ib)…]（单调递增）。"""
    n, m = len(a), len(b)
    if not n or not m:
        return []
    if n * m > 400000:            # 超大段落退化为空（调用方走比例对齐）
        return []
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        row, nxt = dp[i], dp[i + 1]
        for j in range(m - 1, -1, -1):
            row[j] = nxt[j + 1] + 1 if a[i] == b[j] else max(nxt[j], row[j + 1])
    pairs, i, j = [], 0, 0
    while i < n and j < m:
        if a[i] == b[j]:
            pairs.append((i, j))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs


def _align_sentence_pairs(text_en: str, sents_en: list, text_zh: str, sents_zh: list) -> list:
    """中文句 → 英文句下标（单调不减，长度 = 中文句数）。

    骨架：两侧都出现的编号/数字做 LCS 配对；锚点之间按句数比例插值。
    与译文侧 litSplitSentences 的切分规则保持一致（同样断句 → 下标可直连）。
    """
    nz, ne = len(sents_zh or []), len(sents_en or [])
    if not nz or not ne:
        return []
    if nz == ne:
        return list(range(ne))
    flat_en = [(i, c) for i, (s, e) in enumerate(sents_en) for c in _anch_cues(text_en[s:e])]
    flat_zh = [(k, c) for k, (s, e) in enumerate(sents_zh) for c in _anch_cues(text_zh[s:e])]
    anchors = []
    if flat_en and flat_zh:
        for ia, ib in _anch_lcs_pairs([c for _, c in flat_en], [c for _, c in flat_zh]):
            i, k = flat_en[ia][0], flat_zh[ib][0]
            if anchors and (i <= anchors[-1][0] or k <= anchors[-1][1]):
                continue
            anchors.append([i, k])
    out = [0] * nz
    if not anchors:
        for k in range(nz):
            out[k] = min(ne - 1, int(round((k + 0.5) * ne / nz - 0.5)))
        return out
    i0, k0 = anchors[0]
    for k in range(0, k0):
        out[k] = max(0, min(ne - 1, int(round(i0 * (k + 1) / (k0 + 1)))))
    for ai in range(len(anchors)):
        i_a, k_a = anchors[ai]
        out[k_a] = i_a
        i_b, k_b = anchors[ai + 1] if ai + 1 < len(anchors) else (ne - 1, nz - 1)
        span_k, span_i = k_b - k_a, i_b - i_a
        for d in range(1, span_k):
            out[k_a + d] = i_a + int(round(d * span_i / span_k)) if span_k else i_a
    i_z, k_z = anchors[-1]
    for k in range(k_z + 1, nz):
        out[k] = i_z + int(round((k - k_z) * (ne - 1 - i_z) / max(1, nz - 1 - k_z)))
    for k in range(1, nz):
        if out[k] < out[k - 1]:
            out[k] = out[k - 1]
    return [max(0, min(ne - 1, x)) for x in out]


def _zh_sentence_payload(en: str, zh: str, anchor: dict, idx, zh_heads: set) -> list:
    """把一段中英对照切成"句子对" → [{z, u, w}]。

    o=[start,end] 为译文句中该句在 zh 段落里的字符区间（前端按区间切片渲染，零漂移）；
    u=对应原文句下标（_align_sentence_pairs）；w=1 表示该句锚定不可靠（前端画虚线框）。
    只返回需要渲染的句子——运行页眉整句被丢弃。
    """
    if not zh or not (zh or "").strip():
        return []
    if not idx:
        return [{"o": [s, e], "u": -1} for s, e in _sentence_ranges(zh)]
    clean_en, sents_en = _anch_prepare(en or "", idx)
    sents_zh = _sentence_ranges(zh)
    if not sents_zh:
        return []
    pairs = _align_sentence_pairs(clean_en, sents_en, zh, sents_zh)
    units = (anchor or {}).get("units") or []
    out = []
    # 区间必须首尾相接：_sentence_ranges 会裁掉句首尾空白，句间残留（如参考文献编号
    # "1."）若不并入下一句就会在渲染时凭空消失（实测 47 个编号被吞）。
    cursor = 0
    for k, (s, e) in enumerate(sents_zh):
        kind = _zh_head_kind(zh[s:e], zh_heads)
        if kind == "head":
            cursor = e                      # 页眉整句丢弃，连它前面的间隙一起丢
            continue
        if kind == "num":
            continue                        # 编号不单独成句，字符留给下一句（cursor 不动）
        u = pairs[k] if k < len(pairs) else -1
        unit = units[u] if 0 <= u < len(units) else None
        item = {"o": [cursor, e], "u": u}
        cursor = e
        if unit is None or not unit.get("r") or unit.get("w"):
            item["w"] = 1
        out.append(item)
    return out


def _zh_running_keys(zh_text: str) -> set:
    """中文译文里重复出现的运行页眉/页脚行（数字归一后统计出现次数）。"""
    cnt = {}
    for ln in (zh_text or "").splitlines():
        ln = ln.strip()
        if not (2 <= len(ln) <= 90):
            continue
        key = _ZH_HEAD_NUM_RE.sub("#", ln.lower())
        if key.count("#") > 6:
            continue
        cnt[key] = cnt.get(key, 0) + 1
    # 整行重复出现 >=3 次才算运行页眉；正文句子几乎不可能整行重复，
    # 因此不会误伤（译文页眉里含"第643卷/2025年7月10日"这类中文，不能用"无中文"当判据）。
    return {k for k, v in cnt.items() if v >= 3}


def _zh_head_kind(seg: str, keys: set) -> str:
    """该片段是"页眉/散文"里的哪一种 → 'head' | 'num' | ''。

    'head'：重复出现的运行页眉/页脚（>=3 次相同整行）→ 整句丢弃。
    'num'：纯编号/分隔片段（"48."、"1."）→ 不单独成句，但字符必须并入下一句，
           否则渲染时参考文献编号会凭空消失（实测 47 个编号被吞）。
    """
    t = (seg or "").strip()
    if not t:
        return "head"
    key = _ZH_HEAD_NUM_RE.sub("#", " ".join(t.split()).lower())
    if key in keys:
        return "head"
    if re.fullmatch(r"[\s\d|.–—]+", t):
        return "num"
    return ""


def _zh_head_only(seg: str, keys: set) -> bool:
    """兼容旧调用：是否整句丢弃（页眉或纯空片段）。"""
    return _zh_head_kind(seg, keys) == "head"


_BILINGUAL_SCHEMA = 3  # 模块结构版本（变动时自动重建缓存；批Q 句级锚定 + 中英句对）
# 锚定引擎版本：算法改动必须 +1，否则老缓存（算法旧、结果差）会一直生效，
# 用户看到的就是"改了没效果"（本文件曾因此连踩两次）。
_ANCHOR_ENGINE = "q3"


def _anchor_cache_path(stem: str) -> str:
    return os.path.join(_translations_dir(), f"{stem}.anchors.json")


def _anchor_cache_ok(stem: str, md_path: str, zh_path: str) -> bool:
    """句级锚点缓存是否仍可用（schema 一致，且不早于原文 md / 译文）。"""
    p = _anchor_cache_path(stem)
    if not os.path.isfile(p):
        return False
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return False
    if (not data.get("paras") or data.get("_schema") != _BILINGUAL_SCHEMA
            or data.get("_engine") != _ANCHOR_ENGINE):
        return False
    mt = os.path.getmtime(p)
    for src in (md_path, zh_path):
        if os.path.isfile(src) and os.path.getmtime(src) > mt:
            return False
    return True


def build_anchor_map(pdf_path: str, md_path: str, stem: str = "",
                     force: bool = False, progress_cb=None) -> list:
    """原文段落 → 文本层句级锚点（批Q 2026-09-23）。

    返回 [{"page","rects","pre","post","units":[{"p","r"}…]}…]，与 _md_blocks(md) 一一对应；
    缓存 translations/<stem>.anchors.json（原文 md 更新时自动重建）。
    """
    _cb = progress_cb or (lambda *a, **k: None)
    try:
        with open(md_path, encoding="utf-8") as f:
            md = f.read()
    except Exception as e:
        logger.warning(f"anchor md read failed: {e}")
        return []
    blocks = _md_blocks(md)
    stem = stem or os.path.splitext(os.path.basename(md_path))[0]
    cache_path = _anchor_cache_path(stem) if stem else ""
    if cache_path and not force and _anchor_cache_ok(stem, md_path,
                                                     os.path.join(_translations_dir(), f"{stem}.zh.md")):
        try:
            with open(cache_path, encoding="utf-8") as f:
                data = json.load(f)
            if len(data.get("paras") or []) == len(blocks):
                return data["paras"]
        except Exception as e:
            logger.warning(f"anchor cache read failed: {e}")
    if not os.path.isfile(pdf_path):
        return [{"page": -1, "rects": [], "units": [], "pre": [], "post": []}] * len(blocks)
    _cb("anchor", 0, len(blocks), "构建句级锚点（文本层逐行定位）…")
    _layer = _pdf_line_layer(pdf_path)
    idx = _anch_index(_layer["lines"], _layer["page_wh"])
    idx["head_pats"] = _anch_running_patterns(_layer)
    paras, n_hit, n_units, n_u_hit, done = [], 0, 0, 0, 0
    for b in blocks:
        a = _anchor_paragraph(b, idx)
        if a.get("rects"):
            n_hit += 1
        n_units += len(a.get("units") or [])
        n_u_hit += sum(1 for u in (a.get("units") or []) if u.get("r"))
        paras.append(a)
        done += 1
        if done % 8 == 0 or done == len(blocks):
            _cb("anchor", done, len(blocks),
                f"句级锚点 {done}/{len(blocks)} 段（命中 {n_hit} 段 / {n_u_hit} 句）")
    logger.info(f"anchor map {stem}: 段命中 {n_hit}/{len(blocks)}，句命中 {n_u_hit}/{n_units}")
    if cache_path:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump({"ok": True, "_schema": _BILINGUAL_SCHEMA, "stem": stem,
                           "_engine": _ANCHOR_ENGINE,
                           "blocks": len(blocks), "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                           "paras": paras}, f, ensure_ascii=False)
        except Exception as e:
            logger.warning(f"anchor cache write failed: {e}")
    return paras


def build_bilingual(file_or_title: str, rebuild: bool = False, progress_cb=None) -> str:
    """构建双语对照文档（批O4 2026-08-16；批Q 2026-09-23 句级锚定）。

    结构：
      {ok, file, stem, title, pages, has_zh,
       toc_source: 'toc'|'headings'|'none',
       modules: [{id, title, start_page, end_page, paras: [
                  {page, en, zh, rect:[x0,y0,x1,y1]|null}]}]}
    模块边界优先取 PDF 书签（get_toc），无书签时按页眉字号检测，都无 → 单模块"全文"。
    段落→页码/矩形走句级锚定（_anchor_paragraph）：文本层逐行定位，每句一个矩形，
    前端点译文任意一句即可精确框选原文（整段命中率低时退回 _find_block_rect 整体搜索）。
    结果缓存 translations/<stem>.bilingual.json（md/zh 更新时自动重建）。
    """
    hit = _find_raw_entry(file_or_title)
    if not hit:
        return json.dumps({"ok": False, "error": f"文献库中未找到 '{file_or_title}'"},
                          ensure_ascii=False)
    pdf_path = _resolve_paper_path(hit)
    if not pdf_path or not os.path.isfile(pdf_path):
        return json.dumps({"ok": False, "error": f"PDF 文件不存在: {pdf_path}"}, ensure_ascii=False)
    stem = os.path.splitext(hit.get("file") or "")[0]
    md_path = os.path.join(_markdown_dir(), f"{stem}.md")
    zh_path = os.path.join(_translations_dir(), f"{stem}.zh.md")
    cache_path = _bilingual_cache_path(stem)
    try:
        if not rebuild and os.path.isfile(cache_path):
            _src_newer = False
            for _p in (md_path, zh_path):
                if os.path.isfile(_p) and os.path.getmtime(_p) > os.path.getmtime(cache_path):
                    _src_newer = True
                    break
            if not _src_newer:
                with open(cache_path, encoding="utf-8") as f:
                    _cached = f.read()
                try:
                    _cj = json.loads(_cached)
                    if (_cj.get("_schema") == _BILINGUAL_SCHEMA
                            and _cj.get("_engine") == _ANCHOR_ENGINE):
                        return _cached
                except Exception:
                    pass
    except Exception:
        pass
    # 原文 Markdown + 对齐译文
    md = pdf_to_markdown(pdf_path)
    blocks_en = _md_blocks(md)
    zh_text = ""
    if os.path.isfile(zh_path):
        try:
            with open(zh_path, encoding="utf-8") as f:
                zh_text = f.read()
        except Exception:
            zh_text = ""
    blocks_zh = _md_blocks(zh_text) if zh_text.strip() else []
    # 对齐（段数一致时 1:1；不一致按标题锚点/比例配平）
    if blocks_zh and len(blocks_zh) == len(blocks_en):
        pairs = [[i, i] for i in range(len(blocks_en))]
    elif blocks_zh:
        pairs = _align_blocks_backend(blocks_en, blocks_zh)
    else:
        pairs = [[i, None] for i in range(len(blocks_en))]
    # 段落 → 页码（批Q：优先用句级锚点的行级页号，命中更准）
    pages_text = _pdf_pages_text(pdf_path)
    page_of = _map_blocks_to_pages(blocks_en, pages_text) if pages_text else [-1] * len(blocks_en)
    anchors = []
    try:
        anchors = build_anchor_map(pdf_path, md_path, stem=stem, progress_cb=progress_cb)
    except Exception as e:
        logger.warning(f"anchor map failed: {e}")
    if anchors and len(anchors) == len(blocks_en):
        for i, a in enumerate(anchors):
            if (a or {}).get("page", -1) >= 0:
                page_of[i] = a["page"]
    # 批Q：中英句级配对（点译文任意一句 → 精确框原文那一句）
    _zh_heads = _zh_running_keys(zh_text)
    _anch_idx = None
    try:
        _lay = _pdf_line_layer(pdf_path)
        _anch_idx = _anch_index(_lay["lines"], _lay["page_wh"])
        _anch_idx["head_pats"] = _anch_running_patterns(_lay)
    except Exception as e:
        logger.warning(f"anchor index failed: {e}")
    # 模块边界
    toc = _pdf_toc(pdf_path)
    toc_source = "toc"
    if not toc:
        toc = _pdf_heading_pages(pdf_path)
        toc_source = "headings" if toc else "none"
    if not toc:
        toc = [{"title": hit.get("title") or "全文", "page": 0, "level": 1}]
    # 批O4：level-1 条目 = 模块；level>1 子节归入上一模块（subs 带页码可点击定位）
    _lvs = sorted({t.get("level", 1) for t in toc})
    _top_lv = 1 if 1 in _lvs else (_lvs[0] if _lvs else 1)
    modules = []
    for t in toc:
        lv = t.get("level", 1)
        page = max(0, min(t["page"], len(pages_text) - 1 if pages_text else 0))
        if not modules or lv <= _top_lv:
            modules.append({"title": t["title"], "start_page": page,
                            "end_page": page, "paras": [], "subs": []})
        else:
            modules[-1]["subs"].append({"title": t["title"], "page": page})
            modules[-1]["end_page"] = max(modules[-1]["end_page"], page)
    # end_page = 下一模块起始页 - 1（且 ≥ start，防同页条目倒挂）
    for i, m in enumerate(modules):
        if i + 1 < len(modules):
            m["end_page"] = max(m["start_page"], modules[i + 1]["start_page"] - 1)
        else:
            m["end_page"] = max(m["start_page"], (len(pages_text) - 1) if pages_text else m["start_page"])
    # 段落归属模块（按模块页区间）
    for idx, m in enumerate(modules):
        start, end = m["start_page"], m["end_page"]
        for pi, (ei, zi) in enumerate(pairs):
            pg = page_of[ei] if ei is not None else -1
            if pg < 0 or not (start <= pg <= end):
                continue
            en = blocks_en[ei] if ei is not None else ""
            zh = blocks_zh[zi] if zi is not None and zi < len(blocks_zh) else ""
            a = anchors[ei] if (ei is not None and ei < len(anchors)) else {}
            rects = (a or {}).get("rects") or []
            if not rects and en:
                _fr = _find_block_rect(pdf_path, pg, en)
                if _fr:
                    rects = [{"page": pg, "rect": _fr, "li": []}]
            # rect 保持"单个扁平矩形"的老形状（旧前端/外部调用方依赖），
            # rects 是批Q新增的多行并集列表 [{page, rect, li}…]
            m["paras"].append({"page": pg, "en": en, "zh": zh,
                               "rect": (rects[0]["rect"] if rects else None),
                               "rects": rects,
                               "pre": (a or {}).get("pre") or [],
                               "post": (a or {}).get("post") or [],
                               "units": (a or {}).get("units") or [],
                               "zs": _zh_sentence_payload(en, zh, a, _anch_idx, _zh_heads)})
        m["id"] = idx
    out = json.dumps({
        "ok": True, "file": hit.get("file"), "stem": stem,
        "title": hit.get("title") or "", "pages": len(pages_text),
        "has_zh": bool(blocks_zh), "toc_source": toc_source,
        "_schema": _BILINGUAL_SCHEMA, "_engine": _ANCHOR_ENGINE,
        "modules": modules,
        "note": "左侧为原版 PDF（含图），右侧为按模块组织的译文；"
                "点译文任意一句即框出对应原文（句级对齐），点原文页可回定位译文。",
    }, ensure_ascii=False)
    try:
        with open(cache_path, "w", encoding="utf-8") as f:
            f.write(out)
    except Exception as e:
        logger.warning(f"bilingual cache write failed: {e}")
    return out


def _align_blocks_backend(L: list, R: list) -> list:
    """与前端 litAlignBlocks 同规则的段落配平（后端版，供 build_bilingual 用）。"""
    if len(L) == len(R):
        return [[i, i] for i in range(len(L))]

    def _heads(arr):
        return [i for i, b in enumerate(arr) if re.match(r"^#{1,6}\s", b)]

    hL, hR = _heads(L), _heads(R)
    if hL and len(hL) == len(hR):
        pairs, li, ri = [], 0, 0
        for k in range(len(hL)):
            for j in range(max(hL[k] - li, hR[k] - ri)):
                pairs.append([li + j if li + j < hL[k] else None,
                              ri + j if ri + j < hR[k] else None])
            pairs.append([hL[k], hR[k]])
            li, ri = hL[k] + 1, hR[k] + 1
        while li < len(L) or ri < len(R):
            pairs.append([li if li < len(L) else None, ri if ri < len(R) else None])
            li += 1
            ri += 1
        return pairs
    n = max(len(L), len(R))
    out = []
    for j in range(n):
        lj = j if len(L) == n else round(j * (len(L) - 1) / max(n - 1, 1))
        rj = j if len(R) == n else round(j * (len(R) - 1) / max(n - 1, 1))
        out.append([lj, rj])
    return out


# ── 会话绑定（12 小时自动换绑，批J 2026-08-16）──
_BIND_TTL_SECONDS = 12 * 3600
def get_binding() -> dict:
    """当前文献库会话绑定：{session_id, bound_at, expired, remaining_hours}。"""
    p = os.path.join(_library_dir(), ".binding.json")
    try:
        with open(p, encoding="utf-8") as f:
            b = json.load(f)
    except Exception:
        return {"session_id": "", "expired": True, "remaining_hours": 0}
    bound_at = b.get("bound_at_ts", 0)
    remaining = max(0.0, _BIND_TTL_SECONDS - (time.time() - bound_at))
    expired = remaining <= 0
    return {"session_id": b.get("session_id", ""), "bound_at": b.get("bound_at", ""),
            "expired": expired, "remaining_hours": round(remaining / 3600, 1)}


def bind_session(session_id: str, force: bool = False) -> dict:
    """绑定文献库到会话。未绑定/已过期(12h) 自动绑定新会话；force 强制换绑。"""
    cur = get_binding()
    sid = (session_id or "").strip()
    if not sid:
        return {"ok": False, "error": "session_id required", **cur}
    if not force and cur.get("session_id") and not cur.get("expired"):
        return {"ok": True, "auto": False, **cur}
    b = {"session_id": sid, "bound_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
         "bound_at_ts": time.time()}
    os.makedirs(_library_dir(), exist_ok=True)
    with open(os.path.join(_library_dir(), ".binding.json"), "w", encoding="utf-8") as f:
        json.dump(b, f, ensure_ascii=False, indent=2)
    return {"ok": True, "auto": not force, **get_binding()}


SCHEMA = {
    "name": "literature_import",
    "description": (
        "导入用户已有的本地 PDF 文献（文件或目录路径）到全局文献库 memomics_home/papers/。"
        "自动提取并标识：期刊(journal)、文章名(title)、作者、年份、DOI、下载日期；"
        "自动注册进引用库（BibTeX/RIS）。重复文件自动跳过。"
        "用户说'这是我下载的文献/论文 PDF'时用它导入，不要用 download_pdf 重复下载。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "本地 PDF 文件或目录的绝对路径列表（目录会递归收集 .pdf）"
            }
        },
        "required": ["paths"]
    }
}


EXTRACT_SCHEMA = {
    "name": "kb_extract_from_paper",
    "description": (
        "把文献库里的一篇文献（用户导入或 download_pdf 下载的）做结构化知识提取并写入知识库："
        "生物学知识（结论/基因marker/细胞类型/通路/类器官培养条件/化合物化学信息）→ 01_生物学知识；"
        "生信知识（测序方法/分析流程/软件包含版本/关键参数/QC阈值/参考基因组/数据库）→ 03_测序方法；"
        "质控阈值 → 02_质控参数。写入 knowledge_base 五级目录（物种/组织/方向/类别/assay），"
        "evidence 带 DOI 溯源，另存人读版 memomics_home/papers/knowledge/<名>.md。"
        "用户说'把这篇文献的参数/生物学知识/生信知识提炼进知识库/入库'时使用。"
        "【重要】用户要'总结文章思路/论文解读/全文提炼/9项摘要'时不要用本工具——那走 summarize_paper。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "file_or_title": {
                "type": "string",
                "description": "文献文件名或文章名（支持子串匹配，如 paper_demo.pdf 或 aging muscle atlas）"
            }
        },
        "required": ["file_or_title"]
    }
}


def _register():
    try:
        from tools.registry import registry
        registry.register(
            name="literature_import",
            toolset="memomics",
            schema=SCHEMA,
            handler=lambda args, **kw: import_pdfs(args.get("paths") or []),
            emoji="📥",
            max_result_size_chars=30_000,
        )
        registry.register(
            name="kb_extract_from_paper",
            toolset="memomics",
            schema=EXTRACT_SCHEMA,
            handler=lambda args, **kw: kb_extract_from_paper(args.get("file_or_title", "")),
            emoji="🧬",
            max_result_size_chars=20_000,
        )
        registry.register(
            name="summarize_paper",
            toolset="memomics",
            schema={
                "name": "summarize_paper",
                "description": (
                    "文献全文思路提炼（给人看的方向）：对文献库里一篇文章提取 9 项结构化摘要"
                    "（思路、背景、物种、组织、问题、怎么解决、方法、结论、怎么验证），写入 "
                    "memomics_home/papers/summaries/ 并标记已提炼。"
                    "用户说'总结这篇文章/这篇文章的思路/讲了什么/论文解读/全文提炼/9项摘要'时使用。"
                    "【重要】提炼生信参数/知识库条目（给 AI 调用）走 kb_extract_from_paper，"
                    "两者分工不同，不要混用。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "file_or_title": {"type": "string",
                                          "description": "文献文件名或文章名（子串匹配）"}
                    },
                    "required": ["file_or_title"]
                }
            },
            handler=lambda args, **kw: summarize_paper(args.get("file_or_title", "")),
            emoji="📝",
            max_result_size_chars=20_000,
        )
    except Exception as e:
        logger.warning(f"literature library register failed: {e}")


_register()
