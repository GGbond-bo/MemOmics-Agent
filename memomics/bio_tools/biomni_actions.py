# -*- coding: utf-8 -*-
"""Biomni 来源动作 + Lab 工作流的统一可执行入口（动作空间 P0）。

- Biomni tool 动作：加载 vendored ``biomni.tool.<module>`` 的真实函数；执行前按 manifest
  检查顶层 Python 依赖，缺包时用 on_demand_env 装到**当前执行解释器**并写环境台账；
- ``create_registration_visualization``：本地真实实现（biomni_extra_actions）；
- Lab/custom 19 个工作流：名单来自 manifest，包装 `--list/--schema/--script` 真实脚本执行。

每个技能下的 ``scripts/run.py`` 是薄壳，只调用 ``cli_main(action_id, argv)``。
"""
from __future__ import annotations

import importlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import data_resources as datares
from . import on_demand_env as ondemand

_PACKAGE_DIR = Path(__file__).resolve().parent
MANIFEST_PATH = _PACKAGE_DIR / "biomni_actions_manifest.json"
VENDOR_ROOT = _PACKAGE_DIR / "biomni_vendor"
_MANIFEST: dict[str, Any] | None = None
_MAX_LAZY_INSTALLS = 6

# 科研使用边界：上游函数的输出容易被当成“结论”；统一附加证据说明，不改变原始结果。
_RESEARCH_CAVEATS = {
    "query_drug_interactions": (
        "Evidence note (MemOmics): DDInter 2.0 records reflect database-listed drug interactions and "
        "severity labels. A missing record is not evidence of safety; verify the original source and clinical context."
    ),
    "check_drug_combination_safety": (
        "Evidence note (MemOmics): The safety score is a heuristic derived from DDInter severity counts, "
        "not a validated clinical risk prediction. Use it for hypothesis triage only."
    ),
    "analyze_interaction_mechanisms": (
        "Evidence note (MemOmics): DDInter provides interaction severity/category records; the mechanism text "
        "above is a generic template, not curated literature evidence. Verify mechanisms against primary "
        "pharmacology sources before scientific or clinical claims."
    ),
    "find_alternative_drugs_ddinter": (
        "Evidence note (MemOmics): Candidates are drugs with no DDInter-listed Major interaction against the "
        "specified contraindicated drugs; they are not necessarily therapeutic equivalents. The candidate pool "
        "can be broad and include drugs from unrelated classes; verify indication, class, dose, and full "
        "interaction profile before any substitution."
    ),
}


class ActionDependencyError(RuntimeError):
    """按需依赖检查/安装失败（CLI 输出结构化 JSON）。"""

    def __init__(self, message: str, *, result: dict[str, Any] | None = None,
                 error_type: str = "MissingDependency", exit_code: int = 2):
        super().__init__(message)
        self.result = result or {}
        self.error_type = error_type
        self.exit_code = exit_code


class ActionParametersError(ValueError):
    pass


def load_manifest() -> dict[str, Any]:
    global _MANIFEST
    if _MANIFEST is None:
        with open(MANIFEST_PATH, "r", encoding="utf-8") as fh:
            _MANIFEST = json.load(fh)
    return _MANIFEST


def list_actions(kind: str | None = None) -> list[str]:
    actions = load_manifest().get("actions") or {}
    if kind:
        return sorted(k for k, v in actions.items() if v.get("kind") == kind)
    return sorted(actions)


def get_action_meta(action: str) -> dict[str, Any]:
    actions = load_manifest().get("actions") or {}
    meta = actions.get(action)
    if not isinstance(meta, dict):
        raise KeyError(f"未知动作：{action}")
    return meta


def _ensure_vendor_on_path() -> None:
    vendor = str(VENDOR_ROOT)
    if vendor not in sys.path:
        sys.path.insert(0, vendor)


def _resolve_callable(meta: dict[str, Any]):
    kind = meta.get("kind")
    if kind == "biomni_tool":
        _ensure_vendor_on_path()
    module = importlib.import_module(str(meta["module"]))
    fn = getattr(module, str(meta["function"]))
    if not callable(fn):
        raise TypeError(f"{meta['module']}.{meta['function']} 不是可调用对象")
    return fn


def _requirement_for_missing(name: str | None) -> list[dict[str, str]]:
    root = str(name or "").split(".")[0].strip()
    if not root:
        return []
    return [{"import": root, "dist": ondemand.dist_for_import(root)}]


def _auto_install_arg(auto_install: bool | None) -> bool:
    if auto_install is None:
        return ondemand._auto_install_enabled()
    return bool(auto_install)


def _auto_download_arg(auto_download: bool | None) -> bool:
    if auto_download is None:
        return datares._auto_download_enabled()
    return bool(auto_download)


def _prepare_data_params(action: str, meta: dict[str, Any], params: dict[str, Any],
                         auto_download: bool | None = None):
    """数据资源预检/按需下载，并在动作接受 data_lake_path 时自动填充默认数据湖目录。"""
    payload = dict(params or {})
    if not datares.describe_action_requirements(action):
        return payload, None
    has_param = any(p.get("name") == "data_lake_path" for p in (meta.get("parameters") or []))
    explicit = str(payload.get("data_lake_path") or "").strip() if has_param else ""
    default_dir = datares.data_lake_dir()
    if has_param and explicit:
        try:
            same_as_default = Path(explicit).expanduser().resolve() == default_dir.expanduser().resolve()
        except Exception:
            same_as_default = False
        if same_as_default:
            res = datares.ensure_action_data(action, params=payload, auto_download=auto_download,
                                             data_dir=explicit)
        else:
            # 用户明确指定外部数据湖：只校验，不往该目录自动下载
            res = datares.ensure_action_data(action, params=payload, auto_download=False,
                                             data_dir=explicit)
    else:
        res = datares.ensure_action_data(action, params=payload, auto_download=auto_download)
    if not res.get("ok"):
        et = res.get("error_type") or "MissingData"
        raise ActionDependencyError(
            res.get("error") or "数据资源不可用", result=res, error_type=et,
            exit_code=3 if et == "DataDownloadFailed" else 2,
        )
    if has_param:
        payload["data_lake_path"] = str(res.get("data_lake_dir") or default_dir)
    return payload, res


def _raise_if_dependency_not_ready(res: dict[str, Any]) -> None:
    if res.get("ok"):
        return
    et = res.get("error_type") or "MissingDependency"
    if et == "DependencyInstallFailed":
        raise ActionDependencyError(
            res.get("error") or "依赖安装失败", result=res,
            error_type=et, exit_code=3,
        )
    raise ActionDependencyError(
        res.get("error") or "缺少运行依赖", result=res,
        error_type=et, exit_code=2,
    )


def _invoke_function(action: str, meta: dict[str, Any], params: dict[str, Any],
                     *, auto_install: bool | None = None):
    allow = _auto_install_arg(auto_install)
    reqs = meta.get("requirements") or []
    # 1) 顶层依赖预检：缺什么装什么（只装进当前解释器的环境）
    pre = ondemand.ensure_action_requirements(action, reqs, auto_install=allow)
    _raise_if_dependency_not_ready(pre)
    attempted: set[str] = set()
    last_install = pre

    for attempt in range(_MAX_LAZY_INSTALLS + 1):
        try:
            fn = _resolve_callable(meta)
            result = fn(**params)
            if reqs:
                try:
                    ondemand.touch_action_usage(action, reqs)
                except Exception:
                    pass
            note = _RESEARCH_CAVEATS.get(action)
            if note and isinstance(result, str) and note not in result:
                result = result.rstrip() + "\n\n" + note + "\n"
            return result
        except ModuleNotFoundError as exc:
            root = str(exc.name or "").split(".")[0].strip()
            if not root or root in attempted or attempt >= _MAX_LAZY_INSTALLS:
                # 已尝试安装仍缺，或模块内依赖没有可映射的发行包
                err = {
                    "ok": False, "action": action,
                    "error_type": "MissingDependency",
                    "error": f"执行 {action} 时缺依赖：{exc}",
                    "missing": _requirement_for_missing(root or str(exc.name or "")),
                    "env": ondemand.env_identity(),
                }
                raise ActionDependencyError(err["error"], result=err, exit_code=2) from exc
            attempted.add(root)
            lazy_req = _requirement_for_missing(root)
            last_install = ondemand.ensure_action_requirements(
                action, lazy_req, auto_install=allow,
            )
            _raise_if_dependency_not_ready(last_install)
            try:
                importlib.invalidate_caches()
            except Exception:
                pass
            continue
        except ImportError as exc:
            # 模块存在但内部符号/ABI 导入失败：给出结构化错误（不做盲目重装）
            err = {
                "ok": False, "action": action,
                "error_type": "MissingDependency",
                "error": f"执行 {action} 时导入失败：{type(exc).__name__}: {exc}",
                "env": ondemand.env_identity(),
            }
            raise ActionDependencyError(err["error"], result=err, exit_code=2) from exc
    raise AssertionError("unreachable")


def _validate_params(action: str, meta: dict[str, Any], params: dict[str, Any]) -> None:
    if meta.get("kind") not in ("biomni_tool", "memomics_action"):
        return
    declared = {p["name"]: p for p in (meta.get("parameters") or [])}
    unknown = [k for k in params if k not in declared]
    if unknown:
        raise ActionParametersError(
            f"{action} 不接受参数：{', '.join(unknown)}；可用参数：{', '.join(declared) or '（无）'}"
        )
    missing = [n for n, p in declared.items() if p.get("required") and n not in params]
    if missing:
        raise ActionParametersError(f"{action} 缺少必填参数：{', '.join(missing)}")


def invoke_action(action: str, params: dict[str, Any] | None = None,
                  *, auto_install: bool | None = None,
                  auto_download: bool | None = None) -> Any:
    """Python API：执行动作并返回原始结果（错误抛异常）。"""
    meta = get_action_meta(action)
    if meta.get("kind") == "workflow":
        raise ValueError("workflow 动作请通过 CLI/脚本运行器执行")
    payload = dict(params or {})
    payload, _data_res = _prepare_data_params(action, meta, payload, auto_download=auto_download)
    _validate_params(action, meta, payload)
    return _invoke_function(action, meta, payload, auto_install=auto_install)


def _schema_payload(action: str, meta: dict[str, Any]) -> dict[str, Any]:
    out = {
        "ok": True,
        "action": action,
        "kind": meta.get("kind"),
        "skill_dir": meta.get("skill_dir"),
    }
    for key in ("module", "function", "language", "description", "requirements",
                "optional_requirements", "parameters"):
        if key in meta:
            out[key] = meta.get(key)
    _data_req = datares.describe_action_requirements(action)
    if _data_req:
        out["data_requirements"] = _data_req
    if action in _RESEARCH_CAVEATS:
        out["evidence_note"] = _RESEARCH_CAVEATS[action]
    if meta.get("kind") == "workflow":
        out["scripts"] = meta.get("scripts") or []
        out["default_script"] = meta.get("default_script")
        out["r_packages"] = meta.get("r_packages") or []
        out["python_packages"] = meta.get("python_packages") or []
    out["usage"] = (
        "python scripts/run.py --params '<json>'" if meta.get("kind") != "workflow"
        else "python scripts/run.py --script <scripts/...> [-- <args...>]"
    )
    out["dependency_policy"] = (
        "执行时缺包 → 安装到当前执行解释器 → 写入 memomics_home/env_on_demand.json"
    )
    return out


def _coerce_scalar(raw: str) -> Any:
    s = str(raw).strip()
    low = s.lower()
    if low in ("true", "false", "null", "none"):
        return {"true": True, "false": False, "null": None, "none": None}[low]
    if s.startswith(("[", "{", '"')):
        try:
            return json.loads(s)
        except Exception:
            return raw
    if re.fullmatch(r"[+-]?\d{1,18}", s):
        try:
            return int(s)
        except Exception:
            return raw
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?", s):
        try:
            return float(s)
        except Exception:
            return raw
    return raw


def _parse_function_cli(action: str, meta: dict[str, Any], argv: list[str]) -> tuple[dict[str, Any], bool, bool]:
    params: dict[str, Any] = {}
    auto_install: bool | None = None
    auto_download: bool | None = None
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in ("--schema", "--help", "-h"):
            return {}, _auto_install_arg(auto_install), _auto_download_arg(auto_download)
        if tok == "--no-auto-install":
            auto_install = False
            i += 1
            continue
        if tok == "--auto-install":
            auto_install = True
            i += 1
            continue
        if tok == "--no-auto-download":
            auto_download = False
            i += 1
            continue
        if tok == "--auto-download":
            auto_download = True
            i += 1
            continue
        if tok in ("--params", "--json"):
            if i + 1 >= len(argv):
                raise ActionParametersError("--params 缺少 JSON 值")
            raw = argv[i + 1]
            i += 2
        elif tok.startswith("--params="):
            raw = tok.split("=", 1)[1]
            i += 1
        elif tok in ("--params-file",):
            if i + 1 >= len(argv):
                raise ActionParametersError("--params-file 缺少路径")
            with open(argv[i + 1], "r", encoding="utf-8-sig") as fh:
                raw = fh.read()
            i += 2
        elif tok.startswith("--params-file="):
            with open(tok.split("=", 1)[1], "r", encoding="utf-8-sig") as fh:
                raw = fh.read()
            i += 1
        elif tok.startswith("--"):
            body = tok[2:]
            if "=" in body:
                key, val = body.split("=", 1)
                i += 1
            else:
                key = body
                if i + 1 >= len(argv):
                    raise ActionParametersError(f"--{key} 缺少值")
                val = argv[i + 1]
                i += 2
            key = key.replace("-", "_")
            params[key] = _coerce_scalar(val)
            continue
        else:
            raise ActionParametersError(f"无法识别的参数：{tok}（参数请用 --params JSON 或 --key value）")
        try:
            obj = json.loads(raw)
        except Exception as exc:
            raise ActionParametersError(f"--params 不是合法 JSON：{exc}") from exc
        if not isinstance(obj, dict):
            raise ActionParametersError("--params 必须是 JSON 对象")
        params.update(obj)
    return params, _auto_install_arg(auto_install), _auto_download_arg(auto_download)


def _safe_json_default(obj: Any) -> Any:
    return _jsonify(obj)


def _jsonify(value: Any, _depth: int = 0) -> Any:
    if _depth > 12:
        return "<max-depth>"
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except Exception:
            return repr(value)
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "isoformat") and callable(getattr(value, "isoformat", None)):
        try:
            return value.isoformat()
        except Exception:
            pass
    if isinstance(value, dict):
        return {str(k): _jsonify(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonify(v, _depth + 1) for v in value]
    mod = type(value).__module__
    name = type(value).__name__
    # numpy scalar / ndarray
    if mod.startswith("numpy"):
        if hasattr(value, "tolist"):
            try:
                return _jsonify(value.tolist(), _depth + 1)
            except Exception:
                pass
        if hasattr(value, "item"):
            try:
                return _jsonify(value.item(), _depth + 1)
            except Exception:
                pass
    # pandas DataFrame / Series
    if mod.startswith("pandas"):
        if name == "DataFrame" and hasattr(value, "to_dict"):
            try:
                recs = value.to_dict(orient="records")
                return _jsonify(recs, _depth + 1)
            except Exception:
                pass
        if name == "Series" and hasattr(value, "to_dict"):
            try:
                return _jsonify(value.to_dict(), _depth + 1)
            except Exception:
                pass
    # matplotlib Figure
    if mod.startswith("matplotlib") and hasattr(value, "savefig"):
        return {"type": f"{mod}.{name}", "note": "figure object; savefig inside action for files"}
    try:
        text = repr(value)
    except Exception:
        text = f"<{mod}.{name}>"
    return text if len(text) <= 4000 else text[:4000] + "…"


def _print_json(payload: dict[str, Any]) -> None:
    """stdout 始终写 UTF-8 JSON（Windows 管道/重定向也稳定）。"""
    text = json.dumps(payload, ensure_ascii=False, default=_safe_json_default)
    stream = getattr(sys.stdout, "buffer", None)
    if stream is not None:
        stream.write((text + "\n").encode("utf-8"))
        stream.flush()
    else:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()


def _workflow_scripts(meta: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for item in meta.get("scripts") or []:
        if isinstance(item, str):
            out.append({"path": item, "language": _script_language(item)})
        elif isinstance(item, dict):
            d = dict(item)
            d.setdefault("language", _script_language(str(d.get("path") or "")))
            out.append(d)
    return out


def _script_language(path: str) -> str:
    ext = Path(path).suffix.lower()
    return {".py": "python", ".r": "R", ".ps1": "powershell", ".sh": "bash"}.get(ext, ext.lstrip(".") or "unknown")


def _workflow_cli(action: str, meta: dict[str, Any], argv: list[str]) -> int:
    scripts = _workflow_scripts(meta)
    by_rel = {}
    for item in scripts:
        rel = str(item.get("path") or "").replace("\\", "/")
        by_rel[rel] = item
        by_rel.setdefault(Path(rel).name, item)
    if not argv or argv[0] in ("--schema", "--list", "--help", "-h"):
        payload = _schema_payload(action, meta)
        if not argv:
            payload["message"] = "多脚本工作流：用 --script 指定入口，脚本参数放在 -- 之后"
        _print_json(payload)
        return 0
    script = None
    passthrough: list[str] = []
    timeout = int(os.environ.get("MEMOMICS_WORKFLOW_TIMEOUT") or 1800)
    dry_run = False
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            passthrough = argv[i + 1:]
            break
        if tok == "--script":
            if i + 1 >= len(argv):
                _print_json({"ok": False, "action": action, "error_type": "InvalidArguments",
                             "error": "--script 缺少脚本路径"})
                return 2
            script = argv[i + 1]
            i += 2
            continue
        if tok.startswith("--script="):
            script = tok.split("=", 1)[1]
            i += 1
            continue
        if tok in ("--dry-run", "--print-command"):
            dry_run = True
            i += 1
            continue
        if tok == "--timeout":
            if i + 1 >= len(argv):
                _print_json({"ok": False, "action": action, "error_type": "InvalidArguments", "error": "--timeout 缺少秒数"})
                return 2
            try:
                timeout = int(float(argv[i + 1]))
            except Exception:
                _print_json({"ok": False, "action": action, "error_type": "InvalidArguments", "error": "timeout 非法"})
                return 2
            i += 2
            continue
        # 未用 -- 分隔的参数原样透传给脚本
        passthrough = argv[i:]
        break
    if not script:
        _print_json({
            "ok": False, "action": action, "error_type": "ScriptRequired",
            "error": "请用 --script 选择工作流脚本（或先跑 --list 查看）",
            "scripts": scripts,
        })
        return 2
    key = str(script).replace("\\", "/").lstrip("./")
    item = by_rel.get(key) or by_rel.get(Path(key).name)
    if not item:
        _print_json({
            "ok": False, "action": action, "error_type": "UnknownScript",
            "error": f"脚本不在 {action} 的可执行清单：{script}",
            "scripts": scripts,
        })
        return 2
    skill_root = _skill_dir(meta)
    rel = str(item.get("path") or "").replace("\\", "/")
    script_path = (skill_root / rel).resolve()
    if not script_path.is_file():
        _print_json({"ok": False, "action": action, "error_type": "MissingScript",
                     "error": f"脚本文件不存在：{script_path}", "script": rel})
        return 2
    ext = script_path.suffix.lower()
    if ext == ".py":
        cmd = [sys.executable, str(script_path)]
    elif ext in (".r",):
        rscript = os.environ.get("MEMOMICS_RSCRIPT") or shutil.which("Rscript")
        if not rscript:
            _print_json({"ok": False, "action": action, "error_type": "MissingExecutable",
                         "error": "本机找不到 Rscript；请安装 R 或在 environment.json 配置 paths.r",
                         "script": rel})
            return 2
        cmd = [rscript, str(script_path)]
    elif ext == ".ps1":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        cmd = [shell or "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path)]
    elif ext == ".sh":
        bash = shutil.which("bash")
        if not bash:
            _print_json({"ok": False, "action": action, "error_type": "MissingExecutable",
                         "error": "本机找不到 bash", "script": rel})
            return 2
        cmd = [bash, str(script_path)]
    else:
        _print_json({"ok": False, "action": action, "error_type": "UnsupportedScript",
                     "error": f"不支持的脚本类型：{ext}", "script": rel})
        return 2
    cmd += passthrough
    payload = {"ok": True, "action": action, "kind": "workflow", "script": rel,
               "command": cmd, "passthrough": passthrough, "cwd": str(skill_root)}
    if dry_run:
        payload["dry_run"] = True
        _print_json(payload)
        return 0
    started = time.time()
    try:
        proc = subprocess.run(
            cmd, cwd=str(skill_root), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
        payload.update({
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": (proc.stdout or "")[-30000:],
            "stderr": (proc.stderr or "")[-12000:],
            "duration_s": round(time.time() - started, 2),
        })
        if proc.returncode != 0:
            payload["error_type"] = "WorkflowScriptFailed"
            payload["error"] = f"脚本退出码 {proc.returncode}"
        _print_json(payload)
        return 0 if proc.returncode == 0 else (proc.returncode if 0 < proc.returncode < 125 else 1)
    except subprocess.TimeoutExpired:
        payload.update({"ok": False, "error_type": "Timeout", "error": f"脚本超时（>{timeout}s）",
                        "duration_s": round(time.time() - started, 2)})
        _print_json(payload)
        return 124
    except Exception as exc:
        payload.update({"ok": False, "error_type": type(exc).__name__, "error": str(exc),
                        "duration_s": round(time.time() - started, 2)})
        _print_json(payload)
        return 1


def _skill_dir(meta: dict[str, Any]) -> Path:
    rel = str(meta.get("skill_dir") or "")
    if not rel:
        raise ValueError("manifest 缺 skill_dir")
    # <repo>/memomics/bio_tools/biomni_actions.py → <repo>
    return _PACKAGE_DIR.parents[1] / "memomics_home" / "skills" / rel


def cli_main(action: str, argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        meta = get_action_meta(action)
    except KeyError as exc:
        _print_json({"ok": False, "action": action, "error_type": "UnknownAction", "error": str(exc)})
        return 2
    if meta.get("kind") == "workflow":
        return _workflow_cli(action, meta, argv)
    try:
        params, auto_install, auto_download = _parse_function_cli(action, meta, argv)
        if any(tok in ("--schema", "--help", "-h") for tok in argv):
            _print_json(_schema_payload(action, meta))
            return 0
        params, _data_res = _prepare_data_params(action, meta, params, auto_download=auto_download)
        _validate_params(action, meta, params)
        result = _invoke_function(action, meta, params, auto_install=auto_install)
        _print_json({"ok": True, "action": action, "result": _jsonify(result)})
        return 0
    except ActionParametersError as exc:
        _print_json({"ok": False, "action": action, "error_type": "InvalidParameters", "error": str(exc)})
        return 2
    except ActionDependencyError as exc:
        payload = {"ok": False, "action": action, "error_type": exc.error_type,
                   "error": str(exc), **exc.result}
        _print_json(payload)
        return exc.exit_code
    except Exception as exc:
        _print_json({"ok": False, "action": action, "error_type": type(exc).__name__,
                     "error": str(exc), "env": ondemand.env_identity()})
        return 1


__all__ = [
    "ActionDependencyError", "ActionParametersError", "MANIFEST_PATH", "VENDOR_ROOT",
    "cli_main", "get_action_meta", "invoke_action", "list_actions", "load_manifest",
]
