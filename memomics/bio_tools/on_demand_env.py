# -*- coding: utf-8 -*-
"""按需安装 Python 依赖并写入 MemOmics 环境管理台账（P0 动作空间配套）。

设计约束（2026-12-19 用户明确要求）：
- 不在安装包/启动时预先灌依赖；执行某个动作发现缺少包时才安装；
- 安装目标是**执行该动作的解释器环境**（默认 sys.executable 所在环境）；
- 每次成功/失败/被禁装都追加历史，成功包写进按环境分键的台账；
- 台账落在 memomics_home/env_on_demand.json，env_inventory（环境管理面板/报告/
  agent_digest）实时读取，不需要重启或重扫。

没有第三方依赖：仅标准库 + 子进程调用 ``<interpreter> -m pip install``。
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib
import importlib.metadata
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable

LEDGER_VERSION = 1
LEDGER_FILENAME = "env_on_demand.json"
MAX_HISTORY = 300
_LEDGER_THREAD_LOCK = threading.Lock()
_DIST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")

# import 名 → pip 发行包名（默认同名；只列不一致/常见的别名）
IMPORT_TO_DIST: dict[str, str] = {
    "Bio": "biopython",
    "bs4": "beautifulsoup4",
    "PyPDF2": "PyPDF2",
    "googlesearch": "googlesearch-python",
    "SimpleITK": "SimpleITK",
    "nibabel": "nibabel",
    "langchain_core": "langchain-core",
    "gget": "gget",
    "gseapy": "gseapy",
    "pybiomart": "pybiomart",
    "esm": "fair-esm",
    "nnunet": "nnunet",
    "skimage": "scikit-image",
    "sklearn": "scikit-learn",
    "cv2": "opencv-python-headless",
    "yaml": "PyYAML",
    "PIL": "Pillow",
    "community": "python-louvain",
    "trackpy": "trackpy",
    "FlowCytometryTools": "FlowCytometryTools",
    "flowkit": "flowkit",
    "msprime": "msprime",
    "pyliftover": "pyliftover",
    "accelerate": "accelerate",
    "cooler": "cooler",
    "pybedtools": "pybedtools",
    "RNA": "ViennaRNA",
    "cellpose": "cellpose",
    "DeepPurpose": "DeepPurpose",
    "rdkit": "rdkit",
    "tdc": "PyTDC",
    "libsbml": "python-libsbml",
    "cobra": "cobra",
    "transformers": "transformers",
    "statsmodels": "statsmodels",
    "pysam": "pysam",
    "harmonypy": "harmonypy",
    "leidenalg": "leidenalg",
    "popv": "popv",
    "scvi": "scvi-tools",
    "pykalman": "pykalman",
    "nnunetv2": "nnunetv2",
}


def memomics_home() -> Path:
    env = (os.environ.get("MEMOMICS_HOME") or "").strip()
    if env:
        return Path(env)
    # <root>/memomics/bio_tools/on_demand_env.py → <root>/memomics_home
    return Path(__file__).resolve().parents[2] / "memomics_home"


def ledger_path() -> Path:
    override = (os.environ.get("MEMOMICS_ONDEMAND_LEDGER") or "").strip()
    if override:
        return Path(override)
    return memomics_home() / LEDGER_FILENAME


def _now_iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts if ts is not None else time.time()))


def dist_for_import(import_name: str) -> str:
    root = str(import_name or "").split(".")[0].strip()
    return IMPORT_TO_DIST.get(root, root)


def normalize_requirements(requirements: Iterable[Any] | None) -> list[dict[str, str]]:
    """接受 manifest 的 [{import, dist}] / 'import' 列表 / {'import':..., 'dist':...} 字典。"""
    if not requirements:
        return []
    raw: list[Any]
    if isinstance(requirements, dict):
        raw = [{"import": k, **v} if isinstance(v, dict) else {"import": k, "dist": str(v)}
               for k, v in requirements.items()]
    else:
        raw = list(requirements)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            imp, dist = item, dist_for_import(item)
        elif isinstance(item, dict):
            imp = str(item.get("import") or item.get("import_name") or "").strip()
            dist = str(item.get("dist") or item.get("distribution") or dist_for_import(imp)).strip()
        else:
            continue
        if not imp or imp in seen:
            continue
        seen.add(imp)
        out.append({"import": imp, "dist": dist})
    return out


def env_identity(interpreter: str | None = None) -> dict[str, Any]:
    """当前解释器（或指定解释器）的环境身份；env_id 由真实路径+prefix 派生。"""
    exe = str(interpreter or sys.executable or "python")
    try:
        resolved = os.path.normcase(os.path.realpath(exe))
    except Exception:
        resolved = exe
    prefix = getattr(sys, "prefix", "")
    base_prefix = getattr(sys, "base_prefix", prefix)
    in_venv = bool(base_prefix and prefix and prefix != base_prefix) or hasattr(sys, "real_prefix")
    env_type = "venv" if in_venv else ("conda" if os.environ.get("CONDA_PREFIX") else "python")
    env_id = hashlib.sha1(f"{resolved}|{prefix}".encode("utf-8", "replace")).hexdigest()[:12]
    return {
        "env_id": env_id,
        "interpreter": resolved,
        "python_version": sys.version.split()[0],
        "prefix": prefix,
        "base_prefix": base_prefix,
        "env_type": env_type,
        "platform": sys.platform,
    }


def _auto_install_enabled() -> bool:
    raw = os.environ.get("MEMOMICS_ONDEMAND_AUTO_INSTALL")
    if raw is None or str(raw).strip() == "":
        return True
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


def module_available(import_name: str) -> bool:
    root = str(import_name or "").split(".")[0]
    if not root:
        return True
    try:
        return importlib.util.find_spec(root) is not None
    except Exception:
        return False


def package_version(dist: str, import_name: str | None = None) -> str:
    try:
        return importlib.metadata.version(dist)
    except Exception:
        pass
    if import_name:
        try:
            mod = importlib.import_module(import_name.split(".")[0])
            return str(getattr(mod, "__version__", "") or "")
        except Exception:
            pass
    return ""


def _empty_ledger() -> dict[str, Any]:
    return {"version": LEDGER_VERSION, "updated_at": "", "environments": {}}


def load_ledger(path: Path | str | None = None) -> dict[str, Any]:
    p = Path(path) if path else ledger_path()
    if not p.is_file():
        return _empty_ledger()
    try:
        with open(p, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return _empty_ledger()
        data.setdefault("version", LEDGER_VERSION)
        data.setdefault("updated_at", "")
        envs = data.get("environments")
        if not isinstance(envs, dict):
            data["environments"] = {}
        return data
    except Exception:
        # 台账损坏时保留现场但不阻塞任务；下一次写入会重建合法 JSON
        return _empty_ledger()


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


@contextlib.contextmanager
def _ledger_lock(path: Path, timeout: float = 20.0):
    """线程互斥 + 跨进程锁；Windows 用持久文件字节锁，避开删除重建竞态。"""
    lock_path = path.with_name(f".{path.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if not _LEDGER_THREAD_LOCK.acquire(timeout=timeout):
        raise TimeoutError(f"环境台账线程锁等待超时（{timeout}s）：{lock_path}")
    deadline = time.time() + timeout
    fd: int | None = None
    fh = None
    win_locked = False
    try:
        if os.name == "nt":
            import msvcrt
            fh = open(lock_path, "a+b")
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    win_locked = True
                    break
                except OSError:
                    if time.time() >= deadline:
                        raise TimeoutError(f"环境台账锁等待超时（{timeout}s）：{lock_path}")
                    time.sleep(0.05)
        else:
            while True:
                try:
                    fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.write(fd, f"{os.getpid()}@{time.time()}".encode("ascii"))
                    break
                except FileExistsError:
                    try:
                        age = time.time() - lock_path.stat().st_mtime
                        if age > 120:
                            lock_path.unlink(missing_ok=True)
                            continue
                    except OSError:
                        pass
                    if time.time() >= deadline:
                        raise TimeoutError(f"环境台账锁等待超时（{timeout}s）：{lock_path}")
                    time.sleep(0.05)
        yield
    finally:
        if win_locked and fh is not None:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass
        _LEDGER_THREAD_LOCK.release()


def update_ledger(mutator: Callable[[dict[str, Any]], None], path: Path | str | None = None) -> dict[str, Any]:
    p = Path(path) if path else ledger_path()
    with _ledger_lock(p):
        data = load_ledger(p)
        mutator(data)
        data["version"] = LEDGER_VERSION
        data["updated_at"] = _now_iso()
        _atomic_write_json(p, data)
        return data


def _trim_history(envrec: dict[str, Any]) -> None:
    hist = envrec.get("history")
    if isinstance(hist, list) and len(hist) > MAX_HISTORY:
        envrec["history"] = hist[-MAX_HISTORY:]


def _record_into_ledger(
    action: str,
    identity: dict[str, Any],
    *,
    installed: list[dict[str, Any]],
    missing: list[dict[str, str]],
    already: list[dict[str, str]],
    status: str,
    message: str = "",
    installer: dict[str, Any] | None = None,
    path: Path | str | None = None,
) -> str:
    history_id = uuid.uuid4().hex[:12]
    now = _now_iso()

    def mutate(data: dict[str, Any]) -> None:
        envs = data.setdefault("environments", {})
        envrec = envs.setdefault(identity["env_id"], {})
        envrec.update({
            "env_id": identity["env_id"],
            "interpreter": identity.get("interpreter") or "",
            "python_version": identity.get("python_version") or "",
            "prefix": identity.get("prefix") or "",
            "base_prefix": identity.get("base_prefix") or "",
            "env_type": identity.get("env_type") or "",
            "platform": identity.get("platform") or "",
            "updated_at": now,
        })
        pkgs = envrec.setdefault("packages", {})
        for item in installed:
            dist = item.get("dist") or dist_for_import(item.get("import", ""))
            key = dist.lower()
            rec = pkgs.setdefault(key, {
                "distribution": dist,
                "import": item.get("import") or "",
                "actions": [],
            })
            rec["import"] = item.get("import") or rec.get("import") or ""
            rec["version"] = item.get("version") or rec.get("version") or ""
            rec["status"] = "installed"
            rec["source"] = "on_demand"
            rec["installer"] = "pip"
            rec["interpreter"] = identity.get("interpreter") or ""
            if item.get("installed_at") or not rec.get("installed_at"):
                rec["installed_at"] = item.get("installed_at") or now
            rec["last_verified_at"] = now
            rec["last_used_at"] = now
            acts = rec.setdefault("actions", [])
            if action and action not in acts:
                acts.append(action)
                if len(acts) > 80:
                    rec["actions"] = acts[-80:]
        hist = envrec.setdefault("history", [])
        hist.append({
            "id": history_id,
            "ts": now,
            "action": action,
            "status": status,
            "missing": missing,
            "installed": installed,
            "already": already,
            "message": (message or "")[:1200],
            "installer": installer or {},
        })
        _trim_history(envrec)
        data["last_action"] = action
        data["last_env_id"] = identity["env_id"]

    update_ledger(mutate, path=path)
    return history_id


def touch_action_usage(
    action: str,
    requirements: Iterable[Any] | None,
    *,
    identity: dict[str, Any] | None = None,
    path: Path | str | None = None,
) -> bool:
    """动作成功后更新已登记包的 last_used_at / actions；台账无记录时不写盘。"""
    reqs = normalize_requirements(requirements)
    if not reqs:
        return False
    ident = identity or env_identity()
    now = _now_iso()
    changed = {"flag": False}

    def mutate(data: dict[str, Any]) -> None:
        envrec = (data.get("environments") or {}).get(ident["env_id"])
        if not envrec:
            return
        pkgs = envrec.get("packages") or {}
        for req in reqs:
            rec = pkgs.get(req["dist"].lower())
            if not rec:
                continue
            changed["flag"] = True
            rec["last_used_at"] = now
            rec["last_verified_at"] = now
            acts = rec.setdefault("actions", [])
            if action and action not in acts:
                acts.append(action)
                if len(acts) > 80:
                    rec["actions"] = acts[-80:]
        if changed["flag"]:
            envrec["updated_at"] = now

    if not changed["flag"]:
        # 先只读判断，避免每次纯动作都写台账
        data = load_ledger(path)
        envrec = (data.get("environments") or {}).get(ident["env_id"]) or {}
        if not any(r["dist"].lower() in (envrec.get("packages") or {}) for r in reqs):
            return False
        update_ledger(mutate, path=path)
        return bool(changed["flag"])
    return False


def default_pip_runner(
    specs: list[str],
    *,
    interpreter: str | None = None,
    timeout: int | None = None,
) -> dict[str, Any]:
    exe = str(interpreter or sys.executable)
    cmd = [exe, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", *specs]
    started = time.time()
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=int(timeout or os.environ.get("MEMOMICS_ONDEMAND_PIP_TIMEOUT") or 600),
            env=env,
        )
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "command": cmd,
            "stdout": (proc.stdout or "")[-6000:],
            "stderr": (proc.stderr or "")[-6000:],
            "duration_s": round(time.time() - started, 2),
            "error": "" if proc.returncode == 0 else ((proc.stderr or proc.stdout or "").strip()[-800:]),
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False, "returncode": None, "command": cmd,
            "stdout": str(getattr(exc, "stdout", "") or "")[-1000:],
            "stderr": str(getattr(exc, "stderr", "") or "")[-1000:],
            "duration_s": round(time.time() - started, 2),
            "error": f"pip install 超时（>{timeout or 600}s）",
        }
    except Exception as exc:
        return {
            "ok": False, "returncode": None, "command": cmd, "stdout": "", "stderr": "",
            "duration_s": round(time.time() - started, 2),
            "error": f"{type(exc).__name__}: {exc}",
        }


def ensure_action_requirements(
    action: str,
    requirements: Iterable[Any] | None,
    *,
    auto_install: bool | None = None,
    installer: Callable[[list[str]], dict[str, Any]] | None = None,
    import_ok: Callable[[str], bool] | None = None,
    version_getter: Callable[[str, str], str] | None = None,
    identity: dict[str, Any] | None = None,
    path: Path | str | None = None,
) -> dict[str, Any]:
    """执行前检查 requirements；缺包时按需装进当前执行环境并写台账。

    installer/import_ok/version_getter 可注入（单测不联网、不污染环境）。
    """
    reqs = normalize_requirements(requirements)
    ident = identity or env_identity()
    is_ok = import_ok or module_available
    get_ver = version_getter or package_version
    allow = _auto_install_enabled() if auto_install is None else bool(auto_install)
    already: list[dict[str, str]] = []
    missing: list[dict[str, str]] = []
    for req in reqs:
        (already if is_ok(req["import"]) else missing).append(dict(req))
    result: dict[str, Any] = {
        "ok": True,
        "action": action,
        "env": ident,
        "requirements": reqs,
        "already": already,
        "missing": missing,
        "installed": [],
        "auto_install": allow,
        "installer": {},
        "history_id": "",
        "error": "",
        "error_type": "",
    }
    if not missing:
        return result
    if not allow:
        result.update({
            "ok": False,
            "error_type": "MissingDependency",
            "error": "缺包且已禁用自动安装：" + ", ".join(m["dist"] for m in missing),
        })
        result["history_id"] = _record_into_ledger(
            action, ident, installed=[], missing=missing, already=already,
            status="blocked", message=result["error"], path=path,
        )
        return result

    specs: list[str] = []
    for m in missing:
        dist = str(m["dist"]).strip()
        if not _DIST_RE.match(dist):
            result.update({
                "ok": False, "error_type": "InvalidRequirement",
                "error": f"非法发行包名：{dist!r}",
            })
            result["history_id"] = _record_into_ledger(
                action, ident, installed=[], missing=missing, already=already,
                status="failed", message=result["error"], path=path,
            )
            return result
        specs.append(dist)

    if installer is None:
        inst = default_pip_runner(specs, interpreter=ident.get("interpreter"))
    else:
        inst = installer(specs)
    result["installer"] = inst
    try:
        importlib.invalidate_caches()
    except Exception:
        pass

    installed: list[dict[str, Any]] = []
    still_missing: list[dict[str, str]] = []
    now = _now_iso()
    for m in missing:
        if is_ok(m["import"]):
            installed.append({
                "import": m["import"], "dist": m["dist"],
                "version": get_ver(m["dist"], m["import"]) or "",
                "installed_at": now,
            })
        else:
            still_missing.append(m)
    ok = bool(inst.get("ok")) and not still_missing
    status = "installed" if ok else ("partial" if installed else "failed")
    message = "" if ok else (inst.get("error") or (
        "安装后仍无法导入：" + ", ".join(m["dist"] for m in still_missing)))
    result["installed"] = installed
    result["missing"] = still_missing
    result["ok"] = ok
    if not ok:
        result["error_type"] = "DependencyInstallFailed"
        result["error"] = message
    result["history_id"] = _record_into_ledger(
        action, ident, installed=installed, missing=still_missing, already=already,
        status=status, message=message,
        installer={k: v for k, v in inst.items() if k not in ("stdout", "stderr")},
        path=path,
    )
    return result


def ledger_view(env_id: str | None = None, history_limit: int = 20,
                path: Path | str | None = None) -> dict[str, Any]:
    """给环境管理面板/报告/API 的实时视图（不探测、不安装）。"""
    data = load_ledger(path)
    envs = []
    recent: list[dict[str, Any]] = []
    for eid, er in (data.get("environments") or {}).items():
        if not isinstance(er, dict):
            continue
        if env_id and eid != env_id:
            continue
        pkgs = []
        for key, rec in (er.get("packages") or {}).items():
            if not isinstance(rec, dict):
                continue
            pkgs.append({
                "name": rec.get("distribution") or key,
                "distribution": rec.get("distribution") or key,
                "import": rec.get("import") or "",
                "version": rec.get("version") or "",
                "installed_at": rec.get("installed_at") or "",
                "last_used_at": rec.get("last_used_at") or "",
                "actions": rec.get("actions") or [],
                "source": rec.get("source") or "on_demand",
            })
        pkgs.sort(key=lambda x: x["name"].lower())
        envs.append({
            "env_id": eid,
            "interpreter": er.get("interpreter") or "",
            "python_version": er.get("python_version") or "",
            "prefix": er.get("prefix") or "",
            "env_type": er.get("env_type") or "",
            "updated_at": er.get("updated_at") or "",
            "packages": pkgs,
            "package_count": len(pkgs),
        })
        for h in er.get("history") or []:
            if isinstance(h, dict):
                recent.append({**h, "env_id": eid})
    envs.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
    recent.sort(key=lambda h: h.get("ts") or "", reverse=True)
    try:
        lp = str(Path(path) if path else ledger_path())
    except Exception:
        lp = ""
    return {
        "ok": True,
        "ledger_path": lp,
        "updated_at": data.get("updated_at") or "",
        "environments": envs,
        "package_count": sum(e["package_count"] for e in envs),
        "recent_history": recent[: max(0, int(history_limit))],
    }


def compact_digest(view: dict[str, Any] | None = None) -> str:
    """agent_digest / 面板用的一行摘要；无记录返回空串。"""
    v = view if isinstance(view, dict) else ledger_view()
    envs = v.get("environments") or []
    total = int(v.get("package_count") or 0)
    if not envs or total <= 0:
        return ""
    parts = []
    for env in envs[:3]:
        pkgs = env.get("packages") or []
        brief = "、".join(
            f"{p.get('name')} {p.get('version') or ''}".strip() for p in pkgs[:6]
        )
        more = f" 等{len(pkgs)}个" if len(pkgs) > 6 else ""
        interp = Path(env.get("interpreter") or "").name or "python"
        parts.append(f"{interp}（{env.get('env_id')}）：{brief}{more}")
    return "按需装包台账（env_on_demand.json）：" + "；".join(parts)


__all__ = [
    "IMPORT_TO_DIST", "default_pip_runner", "dist_for_import",
    "env_identity", "ensure_action_requirements", "ledger_path",
    "ledger_view", "load_ledger", "module_available", "normalize_requirements",
    "package_version", "touch_action_usage", "compact_digest",
]
