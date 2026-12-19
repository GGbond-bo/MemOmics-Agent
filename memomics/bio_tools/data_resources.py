# -*- coding: utf-8 -*-
"""MemOmics data lake 资源管理器（P0 数据层）。

- 首批来自 Biomni v0.0.8 data lake（S3: biomni-release）；
- 按动作/物种按需下载到 memomics_home/data_lake，不预装 ~11GB 全量；
- 下载先写 .part，校验大小/SHA256 后原子替换；失败清理，不留下半截文件；
- 持久化台账 memomics_home/data_resources.json（环境、pack、文件、版本/哈希/来源/触发动作、历史）；
- env_inventory（🧩 环境管理）实时读取，展示数据资源状态。

注意：下载大文件（sgRNA 各约 360MB）默认在动作执行时发生，不阻塞 UI 启动。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

LEDGER_VERSION = 1
LEDGER_FILENAME = "data_resources.json"
MANIFEST_PATH = Path(__file__).resolve().parent / "data_resources_manifest.json"
MAX_HISTORY = 200
CHUNK_SIZE = 1024 * 1024


class DataResourceError(RuntimeError):
    pass


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def _memomics_home() -> Path:
    env = (os.environ.get("MEMOMICS_HOME") or "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2] / "memomics_home"


def data_lake_dir() -> Path:
    env = (os.environ.get("MEMOMICS_DATA_LAKE") or "").strip()
    if env:
        return Path(env)
    return _memomics_home() / "data_lake"


def ledger_path() -> Path:
    env = (os.environ.get("MEMOMICS_DATA_LEDGER") or "").strip()
    if env:
        return Path(env)
    return _memomics_home() / LEDGER_FILENAME


def load_manifest(path: Path | str | None = None) -> dict[str, Any]:
    p = Path(path) if path else MANIFEST_PATH
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("packs"), dict):
        raise DataResourceError(f"数据资源 manifest 非法：{p}")
    return data


def _all_packs(man: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out = dict(man.get("packs") or {})
    out.update(man.get("large_optional_packs") or {})
    return out


def _empty_ledger() -> dict[str, Any]:
    return {"version": LEDGER_VERSION, "updated_at": "", "packs": {}, "history": []}


def load_ledger(path: Path | str | None = None) -> dict[str, Any]:
    p = Path(path) if path else ledger_path()
    if not p.is_file():
        return _empty_ledger()
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return _empty_ledger()
        data.setdefault("version", LEDGER_VERSION)
        data.setdefault("updated_at", "")
        data.setdefault("packs", {})
        data.setdefault("history", [])
        return data
    except Exception:
        return _empty_ledger()


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@contextlib.contextmanager
def _file_lock(path: Path, timeout: float | None = None, stale_after: float = 7200):
    path.parent.mkdir(parents=True, exist_ok=True)
    timeout = float(timeout if timeout is not None else os.environ.get("MEMOMICS_DATA_LOCK_TIMEOUT", "1800"))
    deadline = time.time() + timeout
    fd = None
    while True:
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()}@{time.time()}".encode("ascii"))
            break
        except FileExistsError:
            try:
                raw = path.read_text(encoding="ascii", errors="ignore").strip()
                try:
                    holder = int(raw.split("@", 1)[0])
                except Exception:
                    holder = 0
                age = time.time() - path.stat().st_mtime
                if holder and holder != os.getpid() and not _pid_alive(holder):
                    path.unlink(missing_ok=True)
                    continue
                if age > stale_after or (not holder and age > 5):
                    path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.time() >= deadline:
                raise DataResourceError(f"等待数据文件锁超时：{path}")
            time.sleep(0.1)
    try:
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _pid_alive(pid: int) -> bool:
    """跨平台判断 PID 是否仍在运行（用于快速回收被终止进程留下的锁）。"""
    try:
        if os.name == "nt":
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and int(code.value) == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def _update_ledger(mutator: Callable[[dict[str, Any]], None], ledger: Path | str | None = None) -> dict[str, Any]:
    p = Path(ledger) if ledger else ledger_path()
    with _file_lock(p.with_name(f".{p.name}.lock"), timeout=30):
        data = load_ledger(p)
        mutator(data)
        data["version"] = LEDGER_VERSION
        data["updated_at"] = _now_iso()
        hist = data.get("history")
        if isinstance(hist, list) and len(hist) > MAX_HISTORY:
            data["history"] = hist[-MAX_HISTORY:]
        _atomic_write(p, data)
        return data


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK_SIZE), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_problem(path: Path, info: dict[str, Any], verify_hash: bool = True) -> str:
    if not path.is_file():
        return "missing"
    try:
        actual = path.stat().st_size
    except OSError:
        return "unreadable"
    expected = int(info.get("size") or 0)
    if actual <= 0:
        return "empty"
    if expected and actual != expected:
        return f"size_mismatch:{actual}!={expected}"
    expected_sha = (info.get("sha256") or "").strip().lower()
    if verify_hash and expected_sha:
        try:
            actual_sha = _sha256_file(path).lower()
        except OSError:
            return "unreadable"
        if actual_sha != expected_sha:
            return "sha256_mismatch"
    return ""


def _auto_download_enabled() -> bool:
    raw = os.environ.get("MEMOMICS_DATA_AUTO_DOWNLOAD")
    if raw is None or str(raw).strip() == "":
        return True
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


def select_packs_for_action(action: str, params: dict[str, Any] | None = None,
                            manifest: dict[str, Any] | None = None) -> list[str]:
    man = manifest or load_manifest()
    req = (man.get("action_requirements") or {}).get(action)
    if not req:
        req = (man.get("helper_packs") or {}).get(action)
    if not req:
        req = (man.get("large_action_requirements") or {}).get(action)
    if not req:
        return []
    if isinstance(req, str):
        return [req]
    if isinstance(req, list):
        return [str(x) for x in req]
    if isinstance(req, dict):
        param = str(req.get("param") or "")
        val = str((params or {}).get(param) or "").strip().lower()
        mapping = req.get("map") or {}
        if not val:
            return [str(x) for x in (req.get("default") or [])]
        if val not in mapping:
            return []
        return [str(x) for x in (mapping.get(val) or [])]
    return []


def describe_action_requirements(action: str, manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    man = manifest or load_manifest()
    req = (man.get("action_requirements") or {}).get(action)
    if not req:
        req = (man.get("helper_packs") or {}).get(action)
    if not req:
        req = (man.get("large_action_requirements") or {}).get(action)
    if not req:
        return {}
    packs = _all_packs(man)
    def brief(pid: str) -> dict[str, Any]:
        p = packs.get(pid) or {}
        return {
            "id": pid, "title": p.get("title") or pid,
            "description": p.get("description") or "",
            "tier": p.get("tier") or ("large_optional" if pid in (man.get("large_optional_packs") or {}) else "small"),
            "auto_download": bool(p.get("auto_download", pid not in (man.get("large_optional_packs") or {}))),
            "files": [{"name": f.get("name"), "size": f.get("size"), "sha256": f.get("sha256")}
                      for f in (p.get("files") or [])],
        }
    if isinstance(req, dict):
        ids = sorted({x for xs in (req.get("map") or {}).values() for x in xs}) + list(req.get("default") or [])
        uniq = list(dict.fromkeys(ids))
        return {"selector": {"param": req.get("param"), "map": req.get("map") or {}},
                "packs": [brief(i) for i in uniq]}
    ids = [req] if isinstance(req, str) else list(req)
    return {"selector": None, "packs": [brief(i) for i in ids]}


def _default_http_download(url: str, tmp_path: Path, info: dict[str, Any], timeout: int | None = None) -> dict[str, Any]:
    import requests
    exp_size = int(info.get("size") or 0)
    exp_sha = (info.get("sha256") or "").strip().lower()
    read_timeout = int(timeout or os.environ.get("MEMOMICS_DATA_READ_TIMEOUT", "120"))
    try:
        workers = int(os.environ.get("MEMOMICS_DATA_RANGE_WORKERS", "8") or "8")
    except Exception:
        workers = 8
    # S3 单连接有时被限到 ~15KB/s；对 >=1MiB 的小文件做 Range 并发分片（仍只会走到 <=10MiB 的包）。
    if exp_size >= 1024 * 1024 and workers > 1 and "biomni-release.s3.amazonaws.com" in url:
        n = min(workers, max(2, math.ceil(exp_size / (1024 * 1024))))
        chunk = math.ceil(exp_size / n)
        ranges = [(i * chunk, min(exp_size - 1, (i + 1) * chunk - 1)) for i in range(n)]
        chunks: dict[int, bytes] = {}

        def fetch(idx_range):
            idx, (start, end) = idx_range
            last_err = None
            for attempt in range(3):
                try:
                    r = requests.get(url, headers={"Range": f"bytes={start}-{end}",
                                                   "Accept-Encoding": "identity",
                                                   "User-Agent": "MemOmics-data-resources/1"},
                                     timeout=(10, max(60, read_timeout)))
                    if r.status_code != 206 or len(r.content) != end - start + 1:
                        raise DataResourceError(f"Range {start}-{end} status={r.status_code} len={len(r.content)}")
                    return idx, r.content
                except Exception as exc:
                    last_err = exc
                    time.sleep(0.4 * (attempt + 1))
            raise DataResourceError(f"分片 {start}-{end} 下载失败：{type(last_err).__name__}: {last_err}")

        try:
            with ThreadPoolExecutor(max_workers=min(8, n)) as pool:
                futs = [pool.submit(fetch, (i, rg)) for i, rg in enumerate(ranges)]
                for fut in as_completed(futs):
                    idx, data = fut.result()
                    chunks[idx] = data
            with open(tmp_path, "wb") as fh:
                for i in range(n):
                    fh.write(chunks[i])
            size = tmp_path.stat().st_size
            digest = hashlib.sha256()
            with open(tmp_path, "rb") as fh:
                for block in iter(lambda: fh.read(CHUNK_SIZE), b""):
                    digest.update(block)
            hexd = digest.hexdigest()
            if exp_size and size != exp_size:
                raise DataResourceError(f"下载大小不符：{size} != {exp_size}")
            if exp_sha and hexd.lower() != exp_sha:
                raise DataResourceError(f"SHA256 不符：{hexd} != {exp_sha}")
            return {"size": size, "sha256": hexd, "ranged": True}
        except Exception:
            # 分片异常时回退到单连接常规下载（外层还有重试）
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    h = hashlib.sha256()
    size = 0
    with requests.get(url, stream=True, timeout=(20, read_timeout)) as r:
        r.raise_for_status()
        clen = int(r.headers.get("Content-Length") or 0)
        if exp_size and clen and clen != exp_size:
            raise DataResourceError(f"远端大小不符：{clen} != {exp_size}")
        with open(tmp_path, "wb") as fh:
            for chunk in r.iter_content(CHUNK_SIZE):
                if not chunk:
                    continue
                fh.write(chunk)
                h.update(chunk)
                size += len(chunk)
    if exp_size and size != exp_size:
        raise DataResourceError(f"下载大小不符：{size} != {exp_size}")
    digest = h.hexdigest()
    if exp_sha and digest.lower() != exp_sha:
        raise DataResourceError(f"SHA256 不符：{digest} != {exp_sha}")
    return {"size": size, "sha256": digest}


def _record_history(ledger: Path, event: dict[str, Any]) -> None:
    def mutate(data):
        data.setdefault("history", []).append(event)
    try:
        _update_ledger(mutate, ledger)
    except Exception:
        pass


def _record_installed(ledger: Path, action: str, packs: list[str], downloaded: list[dict[str, Any]],
                      manifest: dict[str, Any], dest: Path, error: str = "") -> None:
    now = _now_iso()
    all_packs = _all_packs(manifest)
    by_pack: dict[str, list[dict[str, Any]]] = {}
    for d in downloaded:
        by_pack.setdefault(d["pack"], []).append(d)
    with _file_lock(ledger.with_name(f".{ledger.name}.lock"), timeout=30):
        data = load_ledger(ledger)
        store = data.setdefault("packs", {})
        for pid in packs:
            pdef = all_packs.get(pid) or {}
            rec = store.setdefault(pid, {"id": pid, "files": {}, "actions": []})
            rec["title"] = pdef.get("title") or pid
            rec["source"] = "biomni-s3" if all(str(f.get("url", "")).startswith("https://biomni-release.s3.amazonaws.com") for f in (pdef.get("files") or [])) else "custom"
            rec["last_action"] = action
            rec["last_used_at"] = now
            acts = rec.setdefault("actions", [])
            if action and action not in acts:
                acts.append(action)
            for info in pdef.get("files") or []:
                name = info.get("name") or ""
                fp = dest / name
                if name and fp.is_file():
                    frec = rec.setdefault("files", {}).setdefault(name, {})
                    frec.update({
                        "name": name, "size": fp.stat().st_size,
                        "sha256": info.get("sha256") or frec.get("sha256") or "",
                        "source_url": info.get("url") or frec.get("source_url"),
                        "last_verified_at": now,
                    })
                    frec.setdefault("installed_at", now)
            for d in by_pack.get(pid, []):
                rec["files"][d["name"]] = {
                    "name": d["name"], "size": d.get("size"), "sha256": d.get("sha256"),
                    "source_url": d.get("url"), "installed_at": d.get("installed_at") or now,
                    "last_verified_at": now, "action": action,
                }
            # 根据实际文件重算 pack 状态
            files = pdef.get("files") or []
            total = len(files)
            present = 0
            for info in files:
                if not _file_problem(dest / info.get("name", ""), info, verify_hash=False):
                    present += 1
            rec["status"] = "installed" if total and present == total else ("partial" if present else "missing")
            rec["installed_files"] = present
            rec["total_files"] = total
            rec["updated_at"] = now
        data["data_lake_dir"] = str(dest)
        data["updated_at"] = now
        hist = data.setdefault("history", [])
        hist.append({"id": uuid.uuid4().hex[:12], "ts": now, "action": action, "packs": packs,
                     "status": "ok" if not error else "failed", "files": [d["name"] for d in downloaded],
                     "bytes": sum(int(d.get("size") or 0) for d in downloaded), "error": error[:600]})
        if len(hist) > MAX_HISTORY:
            data["history"] = hist[-MAX_HISTORY:]
        data["version"] = LEDGER_VERSION
        _atomic_write(ledger, data)


def _touch_usage(ledger: Path, action: str, packs: list[str], manifest: dict[str, Any], dest: Path) -> None:
    now = _now_iso()
    all_packs = _all_packs(manifest)
    try:
        with _file_lock(ledger.with_name(f".{ledger.name}.lock"), timeout=30):
            data = load_ledger(ledger)
            store = data.setdefault("packs", {})
            for pid in packs:
                pdef = all_packs.get(pid) or {}
                rec = store.setdefault(pid, {"id": pid, "files": {}, "actions": []})
                rec["title"] = pdef.get("title") or pid
                rec["last_action"] = action
                rec["last_used_at"] = now
                acts = rec.setdefault("actions", [])
                if action and action not in acts:
                    acts.append(action)
                for info in pdef.get("files") or []:
                    name = info.get("name") or ""
                    path = dest / name
                    if name and path.is_file():
                        frec = rec.setdefault("files", {}).setdefault(name, {})
                        frec.update({
                            "name": name, "size": path.stat().st_size,
                            "sha256": (info.get("sha256") or frec.get("sha256") or ""),
                            "last_verified_at": now,
                        })
                        frec.setdefault("installed_at", _now_iso())
                files = pdef.get("files") or []
                rec["total_files"] = len(files)
                rec["installed_files"] = sum(1 for f in files if (dest / f.get("name", "")).is_file())
                rec["status"] = "installed" if files and rec["installed_files"] == len(files) else ("partial" if rec["installed_files"] else "missing")
            data["data_lake_dir"] = str(dest)
            data["version"] = LEDGER_VERSION
            _atomic_write(ledger, data)
    except Exception:
        pass


def _ensure_packs(action: str, packs: list[str], *, params: dict[str, Any] | None = None,
                  auto_download: bool | None = None, manifest: dict[str, Any] | None = None,
                  data_dir: Path | str | None = None, ledger: Path | str | None = None,
                  downloader: Callable | None = None, verify_hash: bool = True,
                  retries: int | None = None, allow_large: bool = False) -> dict[str, Any]:
    man = manifest or load_manifest()
    pdefs = _all_packs(man)
    dest = Path(data_dir) if data_dir else data_lake_dir()
    led = Path(ledger) if ledger else ledger_path()
    allow = _auto_download_enabled() if auto_download is None else bool(auto_download)
    allow = bool(allow)
    unknown = [p for p in packs if p not in pdefs]
    if unknown:
        return {"ok": False, "action": action, "error_type": "UnknownDataPack",
                "error": f"未知数据包：{', '.join(unknown)}", "data_lake_dir": str(dest),
                "packs": packs, "required_files": [], "missing": [], "downloaded": []}
    files = []
    for pid in packs:
        for info in pdefs[pid].get("files") or []:
            files.append((pid, info))
    problems = []
    for pid, info in files:
        pdef = pdefs[pid]
        tier = pdef.get("tier") or ("large_optional" if pid in (man.get("large_optional_packs") or {}) else "small")
        auto = bool(info.get("auto_download", pdef.get("auto_download", tier == "small")))
        prob = _file_problem(dest / info.get("name", ""), info, verify_hash=verify_hash)
        if prob:
            problems.append({"name": info.get("name"), "pack": pid, "problem": prob,
                             "size": info.get("size"), "url": info.get("url"), "tier": tier,
                             "auto_download": bool(auto or allow_large),
                             "manual_only": not bool(auto or allow_large)})
    base = {"action": action, "packs": packs, "data_lake_dir": str(dest),
            "required_files": [i.get("name") for _, i in files], "ledger_path": str(led),
            "auto_download": allow}
    if not problems:
        if packs:
            _touch_usage(led, action, packs, man, dest)
        return {**base, "ok": True, "missing": [], "downloaded": [], "status": "verified"}
    blocked = [x for x in problems if x["manual_only"]]
    todo = [x for x in problems if not x["manual_only"]]
    if not todo:
        names = "、".join(f"{x['name']}（{round(int(x.get('size') or 0) / 1048576, 1)} MB）" for x in blocked)
        return {**base, "ok": False, "error_type": "LargeDataOptional",
                "error": f"该动作需要的大文件只登记、不自动下载：{names}。"
                         "如确实需要，可手动显式调用 data_resources.fetch_pack(pack_id, allow_large=True) 下载到数据湖后再执行。",
                "missing": problems, "downloaded": [], "status": "large_optional",
                "hint": "python scripts/data_resources_cli.py fetch <pack> --allow-large（或 Python API fetch_pack(..., allow_large=True)）"}
    if not allow:
        auto_names = "、".join(x["name"] for x in todo)
        return {**base, "ok": False, "error_type": "MissingData",
                "error": "缺少数据文件且已禁用自动下载：" + auto_names,
                "missing": problems, "downloaded": [], "status": "missing"}

    downloaded: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    max_retries = int(os.environ.get("MEMOMICS_DATA_DOWNLOAD_RETRIES", "2") if retries is None else retries)
    lock_timeout = float(os.environ.get("MEMOMICS_DATA_LOCK_TIMEOUT", "1800"))
    for pid in packs:
        mine = [x for x in todo if x["pack"] == pid]
        if not mine:
            continue
        dest.mkdir(parents=True, exist_ok=True)
        pack_lock = led.with_name(f".data-download-{pid}.lock")
        try:
            with _file_lock(pack_lock, timeout=lock_timeout):
                for item in mine:
                    name = item["name"]
                    pdef = next(i for i in (pdefs[pid].get("files") or []) if i.get("name") == name)
                    final = dest / name
                    # 其他进程可能刚下载完
                    if not _file_problem(final, pdef, verify_hash=verify_hash):
                        meta = {"size": final.stat().st_size, "sha256": _sha256_file(final)}
                        downloaded.append({"name": name, "pack": pid, "size": meta["size"],
                                           "sha256": meta["sha256"], "url": pdef.get("url"),
                                           "installed_at": _now_iso(), "reused": True})
                        continue
                    tmp = dest / f".{name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.part"
                    err = ""
                    ok = False
                    meta: dict[str, Any] = {}
                    for attempt in range(max_retries + 1):
                        try:
                            if downloader is None:
                                meta = _default_http_download(str(pdef.get("url")), tmp, pdef)
                            else:
                                try:
                                    meta = downloader(str(pdef.get("url")), tmp, pdef)
                                except TypeError:
                                    meta = downloader(str(pdef.get("url")), tmp)
                            if not isinstance(meta, dict):
                                meta = {}
                            probe = dict(pdef)
                            if meta.get("sha256") and not probe.get("sha256"):
                                probe["sha256"] = meta["sha256"]
                            if meta.get("size") and not probe.get("size"):
                                probe["size"] = meta["size"]
                            prob = _file_problem(tmp, probe, verify_hash=verify_hash)
                            if prob:
                                raise DataResourceError(f"下载后校验失败：{prob}")
                            os.replace(tmp, final)
                            digest = meta.get("sha256") or _sha256_file(final)
                            meta = {"size": final.stat().st_size, "sha256": digest}
                            ok = True
                            break
                        except Exception as exc:
                            err = f"{type(exc).__name__}: {exc}"[:600]
                            try:
                                tmp.unlink(missing_ok=True)
                            except OSError:
                                pass
                            if attempt < max_retries:
                                time.sleep(min(2.0, 0.2 * (attempt + 1)))
                    if ok:
                        downloaded.append({"name": name, "pack": pid, "size": meta["size"],
                                           "sha256": meta["sha256"], "url": pdef.get("url"),
                                           "installed_at": _now_iso()})
                    else:
                        failures.append({"name": name, "pack": pid, "problem": "download_failed",
                                         "error": err, "url": pdef.get("url"),
                                         "size": pdef.get("size")})
        except DataResourceError as exc:
            failures.append({"name": ",".join(i["name"] for i in mine), "pack": pid,
                             "problem": "lock_timeout", "error": str(exc)[:400]})
    if downloaded:
        _record_installed(led, action, packs, downloaded, man, dest,
                          error=(failures[0].get("error", "") if failures else
                                 ("large_optional:" + ",".join(x["name"] for x in blocked) if blocked else "")))
    if failures:
        _record_history(led, {"id": uuid.uuid4().hex[:12], "ts": _now_iso(), "action": action, "packs": packs,
                              "status": "partial" if downloaded else "failed",
                              "files": [d["name"] for d in downloaded], "errors": failures})
    # 成功下载/复用的文件不算 missing
    done = {(d["pack"], d["name"]) for d in downloaded}
    still_small = [x for x in todo if (x["pack"], x["name"]) not in done and (x["pack"], x["name"]) not in {(f.get("pack"), f.get("name")) for f in failures}]
    all_missing = failures + still_small + [x for x in blocked if (x["pack"], x["name"]) not in done]
    if failures:
        return {**base, "ok": False, "error_type": "DataDownloadFailed",
                "error": f"数据资源获取失败：{len(failures)} 个文件；首个错误：{(failures[0].get('error') or '')[:300]}",
                "missing": all_missing,
                "downloaded": downloaded, "status": "partial" if downloaded else "failed"}
    if still_small or blocked:
        if blocked and not still_small:
            return {**base, "ok": False, "error_type": "LargeDataOptional",
                    "error": "小文件已就绪；大文件（>10MiB）只登记、不自动下载：" + "、".join(x["name"] for x in blocked),
                    "missing": all_missing, "downloaded": downloaded,
                    "status": "partial" if downloaded else "large_optional"}
        return {**base, "ok": False, "error_type": "MissingData",
                "error": "数据文件仍未就绪：" + "、".join(x["name"] for x in (still_small + blocked)),
                "missing": all_missing, "downloaded": downloaded,
                "status": "partial" if downloaded else "missing"}
    return {**base, "ok": True, "missing": [], "downloaded": downloaded, "status": "downloaded"}


def ensure_action_data(action: str, params: dict[str, Any] | None = None, *,
                       auto_download: bool | None = None, manifest: dict[str, Any] | None = None,
                       data_dir: Path | str | None = None, ledger: Path | str | None = None,
                       downloader: Callable | None = None, verify_hash: bool = True,
                       retries: int | None = None, allow_large: bool = False) -> dict[str, Any]:
    man = manifest or load_manifest()
    packs = select_packs_for_action(action, params, man)
    if not packs:
        return {"ok": True, "action": action, "packs": [], "required_files": [],
                "data_lake_dir": str(Path(data_dir) if data_dir else data_lake_dir()),
                "missing": [], "downloaded": [], "status": "not_required"}
    return _ensure_packs(action, packs, params=params, auto_download=auto_download, manifest=man,
                         data_dir=data_dir, ledger=ledger, downloader=downloader,
                         verify_hash=verify_hash, retries=retries, allow_large=allow_large)


def fetch_pack(pack_id: str, **kwargs) -> dict[str, Any]:
    kwargs.pop("params", None)
    return _ensure_packs(f"fetch:{pack_id}", [pack_id], **kwargs)


def ensure_all(*, auto_download: bool | None = None, manifest: dict[str, Any] | None = None,
               data_dir: Path | str | None = None, ledger: Path | str | None = None,
               downloader: Callable | None = None, verify_hash: bool = True,
               retries: int | None = None) -> dict[str, Any]:
    man = manifest or load_manifest()
    packs = list((man.get("packs") or {}).keys())
    return _ensure_packs("fetch:all", packs, auto_download=auto_download, manifest=man,
                         data_dir=data_dir, ledger=ledger, downloader=downloader,
                         verify_hash=verify_hash, retries=retries)


def status(*, manifest: dict[str, Any] | None = None, data_dir: Path | str | None = None,
           ledger: Path | str | None = None, verify_hashes: bool = False,
           history_limit: int = 15) -> dict[str, Any]:
    man = manifest or load_manifest()
    dest = Path(data_dir) if data_dir else data_lake_dir()
    led = Path(ledger) if ledger else ledger_path()
    ld = load_ledger(led)

    def describe(pid: str, pdef: dict[str, Any], tier: str) -> tuple[dict[str, Any], int, int, int, int]:
        files_out = []
        expected_bytes = 0
        installed_bytes = 0
        present = 0
        missing = []
        for info in pdef.get("files") or []:
            name = info.get("name") or ""
            p = dest / name
            exp = int(info.get("size") or 0)
            expected_bytes += exp
            problem = _file_problem(p, info, verify_hash=verify_hashes)
            actual = p.stat().st_size if p.is_file() else 0
            if not problem:
                present += 1
                installed_bytes += actual
            else:
                missing.append({"name": name, "reason": problem, "url": info.get("url"),
                                "size": exp})
            lrec = (((ld.get("packs") or {}).get(pid) or {}).get("files") or {}).get(name) or {}
            files_out.append({
                "name": name, "url": info.get("url"), "expected_size": exp,
                "size": actual, "present": not problem, "problem": problem,
                "sha256_manifest": info.get("sha256"),
                "sha256_ledger": lrec.get("sha256"),
                "installed_at": lrec.get("installed_at") or "",
                "last_verified_at": lrec.get("last_verified_at") or "",
            })
        total = len(pdef.get("files") or [])
        state = "installed" if present == total and total else ("partial" if present else "missing")
        if tier == "large_optional" and state == "missing":
            state = "not_downloaded"
        rec = {
            "id": pid, "title": pdef.get("title") or pid,
            "description": pdef.get("description") or "",
            "license_note": pdef.get("license_note") or "",
            "state": state, "installed_files": present, "total_files": total,
            "expected_bytes": expected_bytes, "installed_bytes": installed_bytes,
            "files": files_out, "missing": missing,
            "tier": tier, "auto_download": bool(pdef.get("auto_download", tier == "small")),
        }
        return rec, expected_bytes, installed_bytes, total, present

    packs_out = []
    total_expected = total_installed = total_files = installed_files = 0
    for pid, pdef in (man.get("packs") or {}).items():
        rec, eb, ib, tf, pf = describe(pid, pdef, "small")
        packs_out.append(rec)
        total_expected += eb
        total_installed += ib
        total_files += tf
        installed_files += pf
    large_out = []
    large_bytes = 0
    large_present_files = 0
    for pid, pdef in (man.get("large_optional_packs") or {}).items():
        rec, eb, _ib, tf, pf = describe(pid, pdef, "large_optional")
        large_out.append(rec)
        large_bytes += eb
        large_present_files += pf
    hist = ld.get("history") or []
    return {
        "ok": True, "data_lake_dir": str(dest), "ledger_path": str(led),
        "manifest_path": str(MANIFEST_PATH), "updated_at": ld.get("updated_at") or "",
        "download_policy": "auto_download_on_first_action" if _auto_download_enabled() else "manual_only",
        "auto_download_small_only": True, "small_file_max_bytes": 10485760,
        "data_lake_exists": dest.is_dir(),
        "packs": packs_out, "pack_count": len(packs_out), "total_files": total_files,
        "installed_files": installed_files, "expected_bytes": total_expected,
        "installed_bytes": total_installed,
        "installed_packs": sum(1 for p in packs_out if p["state"] == "installed"),
        "large_optional": large_out,
        "large_optional_pack_count": len(large_out),
        "large_optional_bytes": large_bytes,
        "large_optional_present_files": large_present_files,
        "recent_history": hist[-max(0, int(history_limit)):],
    }


def ledger_view(**kwargs) -> dict[str, Any]:
    return status(**kwargs)


def compact_digest(view: dict[str, Any] | None = None) -> str:
    v = view if isinstance(view, dict) else status()
    packs = v.get("packs") or []
    installed = [p["id"] for p in packs if p.get("state") == "installed"]
    partial = [p["id"] for p in packs if p.get("state") == "partial"]
    if not installed and not partial:
        base = f"数据资源（data_lake）：0/{v.get('total_files', 0)} 个小文件；按需下载到 {v.get('data_lake_dir', '')}"
        if v.get("large_optional_pack_count"):
            base += f"；大文件仅登记不下载（{v['large_optional_pack_count']} 包）"
        return base
    missing = [p["id"] for p in packs if p.get("state") != "installed"]
    txt = (f"数据资源（data_lake）：{v.get('installed_files', 0)}/{v.get('total_files', 0)} 文件"
           f"（{round(int(v.get('installed_bytes') or 0) / 1048576, 1)} MB）；已装 packs："
           + ("、".join(installed + partial) or "无"))
    if missing:
        txt += "；未装/不完整：" + "、".join(missing)
    if v.get("large_optional_pack_count"):
        txt += (f"；大文件仅登记不自动下载：{v['large_optional_pack_count']} 包/"
                f"{round(float(v.get('large_optional_bytes') or 0) / 1048576, 1)} MB")
    return txt


__all__ = [
    "DataResourceError", "MANIFEST_PATH", "compact_digest", "data_lake_dir",
    "describe_action_requirements", "ensure_action_data", "ensure_all", "fetch_pack",
    "ledger_path", "ledger_view", "load_ledger", "load_manifest", "select_packs_for_action", "status",
]
