# -*- coding: utf-8 -*-
"""文献中文标题自动翻译（落盘缓存 + 单飞后台批量翻译 + 轮询进度）（2026-12-26）。

特点：
- 缓存存 papers/.title_zh.json（不动 .pdf_index.json），记录源英文标题哈希 src：
  英文标题未变直接秒回缓存；标题后续被补全修正导致哈希变化会自动重新翻译；
- 同一英文标题只翻一次（多文件共享同题或命中历史同哈希缓存直接复用）；
- 复用 lit_translate.translate_chunk（2026-11-16 已实战验证的防思考串染/体检/单条重试）
  与 literature_library._llm_content（no_think=True，走当前配置模型）；
- 单飞后台线程（已在跑则复用状态），3 批连续全部失败自动熔断收尾，绝不卡 running=true；
- 不写 .pdf_index.json，也不进知识库。
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import socket
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import httpx

from memomics.bio_tools import lit_translate

logger = logging.getLogger("memomics.literature_titles")

SCHEMA = "memomics.paper-title-zh.v1"
_LOCK = threading.RLock()
_JOB_LOCK = threading.RLock()
_JOB = {
    "running": False, "total": 0, "done": 0, "ok_count": 0, "failed": 0,
    "current": "", "started_at": "", "finished_at": "", "last_error": "",
}
_IPV4_CACHE: dict = {}
_IPV4_CACHE_LOCK = threading.Lock()
_TITLE_READ_TIMEOUT = float(os.environ.get("MEMOMICS_TITLE_HTTP_TIMEOUT", "40") or 40)
_TITLE_CONNECT_TIMEOUT = float(os.environ.get("MEMOMICS_TITLE_CONNECT_TIMEOUT", "10") or 10)


def _resolve_ipv4(host: str) -> list:
    now = time.time()
    with _IPV4_CACHE_LOCK:
        rec = _IPV4_CACHE.get(host)
        if rec and now - rec[0] < 60:
            return list(rec[1])
    ips = []
    try:
        for info in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM):
            ip = info[4][0]
            if ip not in ips:
                ips.append(ip)
    except Exception as e:
        logger.debug(f"resolve ipv4 failed for {host}: {e}")
    with _IPV4_CACHE_LOCK:
        _IPV4_CACHE[host] = (now, list(ips))
    return ips


def _extract_chat_content(data: dict) -> str:
    try:
        msg = (data.get("choices") or [{}])[0].get("message") or {}
    except Exception as e:
        raise RuntimeError(f"模型响应缺少 choices/message: {e}") from e
    content = str(msg.get("content") or "").strip()
    if not content:
        # 绝不把 reasoning_content 当译文落盘
        raise RuntimeError("模型只返回了思考过程、未返回正文（可增大 token 或换非推理模型）")
    return content


def _llm_chat_text(prompt: str, label: str, max_tokens: int = 3600) -> str:
    """标题专用快速 LLM 文本调用（比通用 _call_llm_sync 更可控）：

    - 带齐 config.yaml custom_providers.extra_headers（如 opencode zen 的 x-opencode-session）；
    - 本机直连 Cloudflare IPv6 常卡 TLS 握手：无代理时优先用 A 记录 IPv4 建连，
      同时传 extensions={'sni_hostname': 原域名} + Host 头，SNI 与证书域名校验完全不变；
      connect 超时同时约束 TLS 握手（httpcore 对 start_tls 使用 connect timeout）；
    - 单次硬超时（默认读 40s / 连+握手 10s），最多试 2 个 IPv4 地址；不在每次失败后做 150s×3 慢重试；
      429/5xx 才换下一个 IP，4xx 参数/鉴权类错误立即抛出明确原因；
    - 有系统代理环境变量时走代理（代理解析域名，不手动改写 IP）。
    """
    from memomics.bio_tools.debate_analysis import _default_role_llm, _provider_extra_headers

    LL = _ll()
    cfg = _default_role_llm("", "", "deepseek-v4-flash", LL._load_provider_keys())
    api_key = str(cfg.get("api_key") or "").strip()
    base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
    model = str(cfg.get("model") or "deepseek-v4-flash").strip()
    if not api_key or not base_url:
        raise RuntimeError("当前模型提供商缺少 api_key 或 base_url，请先在模型设置中配置")

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    try:
        headers.update(_provider_extra_headers(base_url) or {})
    except Exception as e:
        logger.debug(f"provider extra headers load failed: {e}")

    prefix = LL._NO_THINK_PREFIX if LL._no_think_enabled() else ""
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prefix + prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "stream": False,
    }
    timeout = httpx.Timeout(_TITLE_READ_TIMEOUT, connect=_TITLE_CONNECT_TIMEOUT)
    has_proxy = any(os.environ.get(k) for k in
                    ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"))

    def _post(client: httpx.Client, url: str, hdrs: dict, extensions: dict | None = None) -> str:
        r = client.post(url, headers=hdrs, json=payload, extensions=extensions or {})
        if r.status_code >= 400:
            raise _HttpStatusError(r.status_code, r.text[:180])
        return _extract_chat_content(r.json())

    if has_proxy:
        with httpx.Client(timeout=timeout, trust_env=True) as client:
            try:
                return _post(client, f"{base_url}/chat/completions", headers)
            except _HttpStatusError as he:
                if he.status not in (429, 500, 502, 503, 504):
                    raise RuntimeError(f"模型接口 HTTP {he.status}: {he.body}") from he
                raise RuntimeError(f"模型接口暂时不可用 HTTP {he.status}: {he.body}") from he
            except Exception as e:
                raise RuntimeError(f"模型接口请求失败（走代理）：{type(e).__name__}: {str(e)[:140]}") from e

    parts = urllib.parse.urlsplit(base_url)
    host = parts.hostname or ""
    scheme = parts.scheme or "https"
    port = parts.port or (443 if scheme == "https" else 80)
    ips = _resolve_ipv4(host) if host else []
    if not ips:
        # 解析不出 IPv4（如纯 IPv6 网络）→ 退回默认路径一次
        with httpx.Client(timeout=timeout, trust_env=True) as client:
            return _post(client, f"{base_url}/chat/completions", headers)

    default_port = 443 if scheme == "https" else 80
    host_header = parts.netloc
    errors = []
    for ip in (ips[:2] if len(ips) >= 2 else [ips[0], ips[0]]):
        netloc = ip if port == default_port else f"{ip}:{port}"
        path = (parts.path or "").rstrip("/")
        url = f"{scheme}://{netloc}{path}/chat/completions"
        hdrs = dict(headers)
        hdrs["Host"] = host_header
        try:
            with httpx.Client(timeout=timeout, verify=True, trust_env=False) as client:
                return _post(client, url, hdrs, extensions={"sni_hostname": host})
        except _HttpStatusError as he:
            if he.status not in (429, 500, 502, 503, 504):
                raise RuntimeError(f"模型接口 HTTP {he.status}: {he.body}") from he
            errors.append(f"HTTP {he.status}: {he.body[:80]}")
        except Exception as e:
            errors.append(f"{type(e).__name__}: {str(e)[:90]}")
    raise RuntimeError("模型接口连接失败（已试 IPv4 直连）：" + "；".join(errors)[:200])


class _HttpStatusError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


def _ll():
    from memomics.bio_tools import literature_library as LL
    return LL


def _cache_path() -> str:
    return os.path.join(_ll()._library_dir(), ".title_zh.json")


def _src_hash(title: str) -> str:
    return hashlib.sha1(str(title or "").strip().encode("utf-8")).hexdigest()[:12]


def _mostly_cjk(title: str) -> bool:
    t = str(title or "")
    cjk = lit_translate.cjk_count(t)
    letters = sum(1 for ch in t if ch.isalpha())
    return cjk >= 2 and cjk >= max(2, int(letters * 0.35))


def _clean_title_zh(text: str) -> str:
    t = lit_translate.strip_artifacts(text)
    t = re.sub(r"^\d{1,3}[.、)）]\s*", "", t).strip()
    if len(t) >= 2 and t.startswith("《") and t.endswith("》"):
        t = t[1:-1].strip()
    return t


def _load_cache_unlocked() -> dict:
    p = _cache_path()
    if not os.path.isfile(p):
        return {"schema": SCHEMA, "items": {}}
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("items"), dict):
            return d
    except Exception as e:
        logger.warning(f"title_zh cache corrupt, backing up and rebuilding: {e}")
    try:
        os.replace(p, f"{p}.bad-{int(time.time())}")
    except OSError:
        pass
    return {"schema": SCHEMA, "items": {}}


def _save_items(batch: dict, expected_src_by_file: dict):
    """锁内合并写入缓存（只写文件仍存在且标题哈希仍匹配的条目）。"""
    if not batch:
        return 0
    LL = _ll()
    p = _cache_path()
    written = 0
    with _LOCK:
        with LL._index_file_lock(p):
            # 读当前索引标题映射以核对 src（只读小 JSON）
            idx_path = LL._index_file()
            try:
                idx = LL._load_index(idx_path) if os.path.isfile(idx_path) else []
            except Exception:
                idx = []
            cur_title_by_file = {e.get("file"): str(e.get("title") or "")
                                 for e in (idx or []) if isinstance(e, dict) and e.get("file")}
            data = _load_cache_unlocked()
            for fn, zh in batch.items():
                if not zh:
                    continue
                cur_title = cur_title_by_file.get(fn)
                if cur_title is None or _src_hash(cur_title) != expected_src_by_file.get(fn):
                    continue
                data["items"][fn] = {"zh": zh, "src": _src_hash(cur_title), "updated": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")}
                written += 1
            if written:
                data["schema"] = SCHEMA
                LL._write_json_atomic(p, data)
    return written


def _index_title_entries() -> list:
    LL = _ll()
    idx_path = LL._index_file()
    idx = LL._load_index(idx_path) if os.path.isfile(idx_path) else []
    out = []
    for e in idx or []:
        if isinstance(e, dict) and e.get("file") and str(e.get("title") or "").strip():
            out.append((str(e["file"]), str(e["title"]).strip()))
    return out


def get_titles_zh() -> dict:
    """返回当前有效中文标题映射（按 file）+ 未翻译计数 + 后台任务进度。"""
    try:
        entries = _index_title_entries()
    except Exception as e:
        return {"ok": False, "error": str(e)}
    with _LOCK:
        data = _load_cache_unlocked()
        items = data.get("items") or {}

    titles = {}
    hash_reuse = {}
    for fn, rec in items.items():
        if isinstance(rec, dict) and rec.get("src") and rec.get("zh"):
            hash_reuse.setdefault(rec["src"], rec["zh"])

    untranslated = 0
    for fn, title in entries:
        src = _src_hash(title)
        if _mostly_cjk(title):
            titles[fn] = title
            continue
        rec = items.get(fn)
        if isinstance(rec, dict) and rec.get("src") == src and rec.get("zh"):
            titles[fn] = rec["zh"]
        elif src in hash_reuse:
            titles[fn] = hash_reuse[src]
        else:
            untranslated += 1

    with _JOB_LOCK:
        job = dict(_JOB)
    return {
        "ok": True, "titles": titles, "total": len(entries),
        "untranslated_count": untranslated, "job": job,
    }


def _translate_unique_titles(unique_titles: list, batch_size: int, workers: int, title_to_files: dict,
                             allow_reuse: bool = True) -> tuple:
    """返回 (ok_unique_count, fail_unique_count)，实时把已译好的写入缓存并更新 _JOB 进度。"""
    LL = _ll()
    # 先尝试跨条目复用缓存中已有的同哈希译文
    with _LOCK:
        data = _load_cache_unlocked()
        items = data.get("items") or {}
    reuse_by_hash = {}
    for rec in items.values():
        if isinstance(rec, dict) and rec.get("src") and rec.get("zh"):
            reuse_by_hash.setdefault(rec["src"], rec["zh"])

    remaining = []
    reused = 0
    for t in unique_titles:
        h = _src_hash(t)
        cached_zh = reuse_by_hash.get(h) if allow_reuse else None
        if cached_zh:
            bmap = {fn: cached_zh for fn in title_to_files.get(t, [])}
            _save_items(bmap, {fn: h for fn in title_to_files.get(t, [])})
            reused += 1
            with _JOB_LOCK:
                _JOB["done"] += 1
                _JOB["ok_count"] += 1
                _JOB["current"] = cached_zh[:48]
        else:
            remaining.append(t)

    batches = [remaining[i:i + batch_size] for i in range(0, len(remaining), batch_size)]
    stats = {"ok": 0, "fail": 0}
    consec_full_fail = 0

    def _call_batch_llm(chunk: list, label: str) -> list:
        """单批标题调用 LLM：max_tokens 给足避免推理模型思考截断（translate_chunk 的 600+60*n 太小）。
        解析/体检复用 lit_translate 的纯本地函数，绝不在这里串行逐条重试（防止 N×40s 爆炸）。
        """
        n = len(chunk)
        prompt = (
            "你是生物医学学术标题翻译器。把下面 JSON 数组里的每个英文论文标题翻成准确、简洁的中文学术标题。\n"
            "要求：① 保留基因名/蛋白名/物种拉丁名/技术缩写（如 RNA-seq、scRNA-seq、CRISPR、IGF-1）原样或通用写法；"
            "② 术语用生命科学通用译法；③ 不解释、不加序号、不加书名号；"
            "④ 只输出一个 JSON 数组，长度与输入完全一致（共 %d 项），元素是纯译文。\n"
            "输入：%s" % (n, json.dumps(chunk, ensure_ascii=False))
        )
        max_tokens = min(6000, 2200 + 120 * n)  # 8 个标题给 ~3160 tokens，足够正文且限制冗长思考
        raw = _llm_chat_text(prompt, label, max_tokens=max_tokens)
        vals = lit_translate._parse(raw, n)
        good_map, missing = {}, []
        for i, src in enumerate(chunk):
            zh = _clean_title_zh(vals[i] if i < len(vals) else "")
            ok, _why = lit_translate.validate(zh, src, "zh")
            if ok and lit_translate.cjk_count(zh) >= 1 and zh != src:
                good_map[src] = zh
            else:
                missing.append(src)
        return good_map

    def _do_batch(b_idx: int, chunk: list):
        try:
            good_map = _call_batch_llm(chunk, f"标题中译_批{b_idx + 1}")
            miss = [s for s in chunk if s not in good_map]
            # 只把未通过的标题合并成「同一小批」最多重试 1 次（不做逐条串行重试）
            if miss:
                try:
                    retry_map = _call_batch_llm(miss, f"标题中译_批{b_idx + 1}_补")
                    good_map.update(retry_map)
                except Exception as e2:
                    logger.debug(f"title retry batch {b_idx} failed: {e2}")
            bad_n = max(0, len(chunk) - len(good_map))
            return b_idx, good_map, bad_n, "" if bad_n == 0 else "部分标题译文未过体检"
        except Exception as e:
            logger.debug(f"title batch {b_idx} failed: {e}")
            return b_idx, {}, len(chunk), str(e)[:160]

    if not batches:
        return reused, 0

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = [ex.submit(_do_batch, i, b) for i, b in enumerate(batches)]
        for fut in as_completed(futs):
            b_idx, good_map, bad_n, err = fut.result()
            # 写入缓存（每条按其自身 src 校验）
            write_batch, expect_map = {}, {}
            for src, zh in good_map.items():
                for fn in title_to_files.get(src, []):
                    write_batch[fn] = zh
                    expect_map[fn] = _src_hash(src)
            _save_items(write_batch, expect_map)
            batch_ok, batch_fail = len(good_map), bad_n
            if batch_ok == 0 and batch_fail > 0:
                consec_full_fail += 1
            else:
                consec_full_fail = 0
            with _JOB_LOCK:
                _JOB["done"] += (batch_ok + batch_fail)
                _JOB["ok_count"] += batch_ok
                _JOB["failed"] += batch_fail
                _JOB["current"] = next(iter(good_map.values()), "")[:48] or _JOB["current"]
                if err:
                    _JOB["last_error"] = err
            stats["ok"] += batch_ok
            stats["fail"] += batch_fail

            # 熔断：连续 3 批 0 成功（如模型 Key 失效/网关全挂）→ 取消尚未开始的任务
            if consec_full_fail >= 3:
                for other in futs:
                    if not other.done():
                        other.cancel()
                with _JOB_LOCK:
                    _JOB["last_error"] = err or _JOB.get("last_error") or "连续多批翻译失败（请检查模型渠道/API Key）"
                break

    return reused + stats["ok"], stats["fail"]


def _run_job(pending_titles: list, batch_size: int, workers: int, title_to_files: dict, allow_reuse: bool = True):
    try:
        _translate_unique_titles(pending_titles, batch_size, workers, title_to_files, allow_reuse=allow_reuse)
    except Exception as e:
        logger.warning(f"title zh job failed: {e}")
        with _JOB_LOCK:
            _JOB["last_error"] = str(e)[:200]
    finally:
        with _JOB_LOCK:
            _JOB["running"] = False
            _JOB["finished_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
            # 把未处理的剩余项计入 failed，保证进度闭环
            remaining_cnt = max(0, int(_JOB["total"]) - int(_JOB["done"]))
            if remaining_cnt:
                _JOB["failed"] += remaining_cnt
                _JOB["done"] += remaining_cnt


def start_title_translation(files=None, force: bool = False, background: bool = True,
                            batch_size: int = 8, workers: int = 4) -> dict:
    """启动后台批量翻译未译/过期的英文标题（单飞；无待译项直接返回 started=False）。"""
    entries = _index_title_entries()
    file_filter = None
    if files:
        file_filter = {str(x).strip() for x in files if str(x or "").strip()}

    with _LOCK:
        cache_items = dict((_load_cache_unlocked().get("items") or {}))
    hash_reuse = {}
    for rec in cache_items.values():
        if isinstance(rec, dict) and rec.get("src") and rec.get("zh"):
            hash_reuse.setdefault(rec["src"], rec["zh"])

    title_to_files = {}
    untranslated_files = 0
    for fn, title in entries:
        if file_filter is not None and fn not in file_filter:
            continue
        if _mostly_cjk(title):
            continue
        src = _src_hash(title)
        rec = cache_items.get(fn)
        is_fresh = isinstance(rec, dict) and rec.get("src") == src and bool(rec.get("zh"))
        if is_fresh and not force:
            continue
        untranslated_files += 1
        if src in hash_reuse and not force:
            # 已有同题译文，直接无需进 LLM 队列（读取时会自动复用；顺手落盘绑定）
            _save_items({fn: hash_reuse[src]}, {fn: src})
            untranslated_files -= 1
            continue
        title_to_files.setdefault(title, []).append(fn)

    with _JOB_LOCK:
        if _JOB["running"]:
            return {"ok": True, "started": False, "already_running": True, "job": dict(_JOB)}
        if not title_to_files:
            _JOB.update({"running": False, "total": 0, "done": 0, "ok_count": 0, "failed": 0,
                         "current": "", "finished_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                         "last_error": ""})
            return {"ok": True, "started": False, "job": dict(_JOB), "untranslated_count": 0}
        pending = list(title_to_files.keys())
        _JOB.update({
            "running": True, "total": len(pending), "done": 0, "ok_count": 0, "failed": 0,
            "current": f"准备翻译 {len(pending)} 个标题…",
            "started_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "finished_at": "", "last_error": "",
        })
        job_snap = dict(_JOB)

    if background:
        t = threading.Thread(target=_run_job, args=(pending, batch_size, workers, title_to_files, not force),
                             name="lit-title-zh-translate", daemon=True)
        t.start()
        return {"ok": True, "started": True, "job": job_snap, "untranslated_count": untranslated_files}
    _run_job(pending, batch_size, workers, title_to_files, not force)
    with _JOB_LOCK:
        return {"ok": True, "started": True, "job": dict(_JOB), "untranslated_count": untranslated_files}
