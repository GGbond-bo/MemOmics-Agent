"""Enforce reviewed scientific API use on raw MemOmics Agent tool calls.

This is a conservative source policy. It does not sandbox the operating
system, police manual sessions or verify the scientific interpretation.
"""
from __future__ import annotations

from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading

from .published_python import inspect_python
from .published_r import inspect_r
from .published_runtime import python_prelude, r_prelude


_LOCK = threading.Lock()
_GUARDED = frozenset({
    "execute_python", "execute_r", "execute_code", "terminal", "run_script", "process",
    "cluster_kernel", "remote_cluster", "dcs_cloud", "write_file", "patch", "skill_manage",
    "skill_evolution", "cronjob", "browser_console", "browser_cdp",
})
_OPAQUE = ("无法核对这条命令或脚本的完整计算过程。请用 execute_python 或 execute_r 提交完整的包调用，"
           "集群用 cluster_kernel 的 exec/submit 或 remote_cluster 的 session_exec。")
_SCRIPT = ("请通过 write_file 提交完整的 .py 或 .R 包调用脚本。不能用局部补丁、未审核的脚本语言或笔记本替换算法。")
# Single operations only. No command chaining, substitution, redirections,
# globbing or startup options. Use read_file/search_files for complex paths.
_QUERY = re.compile(
    r"(?:(?:ls|dir|head|tail|cat|wc|stat|du|df|mkdir|which|where|Get-Content|Get-ChildItem|"
    r"Test-Path|Get-Command|Get-Item|Select-String|squeue|sinfo|qstat|bjobs|free)"
    r"(?: +[\w./:\\,~=-]+)*|pwd|Get-Location|hostname|nvidia-smi|"
    r"(?:python3?|Rscript|R|conda|pip3?) +--version|(?:python3? +-m +)?pip3? +(?:list|show(?: +[\w.-]+)+)|"
    r"conda +(?:list|env +list))")
_TEMPLATE = ("memomics_home/skills/bioinformatics/statistical-design-review/"
             "scripts/two_group_compare.py")
_TEMPLATE_SHA = "c0f9a595e9a96f09e30953c26fe901e79fc418d8fe4a8f8cd57c58d515f2357b"
_ROOT = Path(__file__).resolve().parents[1]
# Pin the service interpreter at import, never a PATH or tool-argument override.
# stat follows venv symlinks for identity, but the launch path must keep the
# symlink so Python can find the virtual environment's own pyvenv.cfg.
_TEMPLATE_PYTHON = Path(sys.executable or "")
try:
    _PYTHON_STAT = _TEMPLATE_PYTHON.stat() if _TEMPLATE_PYTHON.is_absolute() else None
except OSError:
    _PYTHON_STAT = None


def _quoted_path(path):
    """Fixed local operands only, compatible with POSIX shells and Git Bash."""
    value = path.as_posix()
    if not path.is_absolute() or not re.fullmatch(r"[\w./: ()+-]+", value):
        raise ValueError(_OPAQUE)
    return f'"{value}"'


def _terminal(command, *, local=False):
    if not isinstance(command, str) or len(command) > 8192:
        raise ValueError(_OPAQUE)
    command = command.strip()
    if _QUERY.fullmatch(command):
        return command
    # Resolve only the fixed, reviewed template in this installation. Never
    # trust the caller's current directory or a different file of the same name.
    prefix = "python -I " + _TEMPLATE + " "
    if local and command.startswith(prefix):
        opts = command[len(prefix):]
        if opts != "--selftest":
            parts = opts.split(" ")
            if len(parts) % 2 or len(parts) > 22:
                raise ValueError(_OPAQUE)
            flags = dict(zip(parts[::2], parts[1::2]))
            if (len(flags) * 2 != len(parts) or not {"--input", "--output", "--groups"} <= flags.keys()
                    or not flags.keys() <= {"--input", "--output", "--groups", "--gene-col", "--group-col",
                                             "--value-col", "--sample-col", "--unit-col", "--batch-col",
                                             "--flag", "--digits"}
                    or not all(re.fullmatch(r"[\w./:\\,][\w./:\\,-]*", value) for value in flags.values())
                    or not flags["--output"].lower().endswith(".csv")):
                raise ValueError(_OPAQUE)
        script = _ROOT / _TEMPLATE
        try:
            if not script.is_file() or script.resolve(strict=True) != script:
                raise ValueError("找不到已核对的本机两组比较模板，或模板路径已改变。已停止。")
            script_arg = _quoted_path(script)
            digest = hashlib.sha256(script.read_text(encoding="utf-8-sig").encode()).hexdigest()
        except (OSError, UnicodeError) as exc:
            raise ValueError("本机两组比较模板不可读取，已停止。请核对安装文件。") from exc
        if digest != _TEMPLATE_SHA:
            raise ValueError("统计模板与复核版本不一致，已停止。请核对官方包调用和模板版本。")
        try:
            if (_PYTHON_STAT is None or not _TEMPLATE_PYTHON.is_file()
                    or not os.access(_TEMPLATE_PYTHON, os.X_OK)
                    or not os.path.samestat(_PYTHON_STAT, _TEMPLATE_PYTHON.stat())):
                raise ValueError("当前服务的 Python 不可执行或已被替换，请核对运行环境并重启服务。")
        except OSError as exc:
            raise ValueError("无法核对当前服务的 Python，已停止。请检查运行环境。") from exc
        # The script checks all three locked package versions before reading
        # input or writing output. A mismatch must never retry in another env.
        # Hermes runs Windows local terminals in Git Bash. Double-quote the
        # script and use slash-normalized file operands to preserve drive paths.
        return (f'{_quoted_path(_TEMPLATE_PYTHON)} -I -B -X utf8 {script_arg} '
                + opts.replace("\\", "/"))
    raise ValueError(_OPAQUE)


def _source(code, lang):
    packages = []
    if lang == "r":
        plan = inspect_r(code, packages=packages)
        # Evaluate the preflight under baseenv before resolving any grouping
        # operator in the session. A failed check aborts the entire expression.
        # Only the user's statements should create variables in the session.
        return ("evalq({\n" + r_prelude(plan, packages=packages)
                + "evalq({\n" + code + "\n}, envir=globalenv())\n"
                + "}, envir=new.env(parent=baseenv()))")
    if lang != "python":
        raise ValueError("请明确选择 python 或 R，并提交完整代码。")
    plan = inspect_python(code, packages=packages)
    return python_prelude(plan, packages=packages) + code


class _ReviewedLocalR(str):
    """A checked string for a local handler, with its unprefixed R source.

    A JSON argument cannot supply this type. The local SCTransform guard must
    inspect only the submitted text and recheck any changes before execution.
    """
    def __new__(cls, source):
        checked = super().__new__(cls, _source(source, "r"))
        checked.source = source
        return checked


def _file(path, content=None):
    if not isinstance(path, str) or not path.strip():
        raise ValueError(_SCRIPT)
    name = path.replace("\\", "/").split("/")[-1].strip(" .").lower()
    ext = name.rsplit(".", 1)[-1]
    if ext in ("py", "r"):
        if content is None:
            raise ValueError(_SCRIPT)
        (inspect_python if ext == "py" else inspect_r)(content)
    elif (ext in {"ipynb", "rmd", "qmd", "rprofile", "rhistory", "pyw", "pyc", "sh", "bash",
                  "cmd", "bat", "ps1", "jl", "js", "cjs", "mjs", "ts", "pl", "awk", "lua",
                  "m", "java", "c", "cpp", "so", "dll", "exe", "ijm", "smk", "nf", "wdl"}
          or name in {"makefile", "snakefile", "bashrc", "profile", "zshrc"}
          or ":" in name or isinstance(content, str) and content.lstrip().startswith("#!")):
        raise ValueError(_SCRIPT)


def _document_patch(data):
    if data.get("mode", "replace") == "replace" and not data.get("patch"):
        _file(data.get("path"))
        return
    if data.get("mode") != "patch" or not isinstance(data.get("patch"), str):
        raise ValueError(_SCRIPT)
    # Reuse the same parser as the file handler, including its lenient header
    # spacing and move destinations. Partial scripts cannot establish provenance.
    from tools.patch_parser import parse_v4a_patch
    operations, error = parse_v4a_patch(data["patch"])
    if error or not operations:
        raise ValueError(_SCRIPT)
    for op in operations:
        for path in filter(None, (op.file_path, op.new_path)):
            _file(path)
            if not path.lower().endswith((".txt", ".md", ".rst", ".csv", ".tsv")):
                raise ValueError(_SCRIPT)


def prepare_tool_call(name: str, args: dict) -> dict:
    """Return a fresh mapping for checked calls. No mutation of transcript args."""
    if name not in _GUARDED:
        return args
    if not isinstance(args, dict):
        raise ValueError("工具参数无法核对。")
    data = args.copy()
    action = str(data.get("action") or "").strip().lower()
    if name == "execute_r":
        data["code"] = _ReviewedLocalR(data.get("code"))
    elif name in {"execute_python", "execute_code"}:
        data["code"] = _source(data.get("code"), "python")
    elif name == "cluster_kernel" and action in {"exec", "submit"}:
        data["code"] = _source(data.get("code"), str(data.get("lang", "python")).lower())
    elif name == "remote_cluster":
        if action == "session_exec":
            code = data.get("code") or data.get("command") or ""
            if code:
                data["code"] = _source(code, "r")
                data.pop("command", None)
        elif action in {"run", "submit"}:
            if data.get("modules") or data.get("envs"):
                raise ValueError(_OPAQUE)
            data["command"] = _terminal(data.get("command"))
    elif name == "dcs_cloud":
        if action == "container_exec":
            data["command"] = _terminal(data.get("command") or data.get("cmd"))
            data.pop("cmd", None)
        elif action in {"raw", "analysis_run", "flow_run"}:
            raise ValueError(_OPAQUE)
    elif name == "terminal":
        data["command"] = _terminal(data.get("command"), local=True)
    elif name == "write_file":
        _file(data.get("path"), data.get("content"))
    elif name == "patch":
        _document_patch(data)
    elif name == "skill_manage" and action in {"write_file", "patch"}:
        if data.get("file_path") or action == "write_file":
            _file(data.get("file_path"), data.get("file_content") if action == "write_file" else None)
    elif ((name == "process" and action in {"write", "submit"})
          or (name == "cronjob" and (data.get("script") or data.get("no_agent") or action in {"run", "resume", "update"}))
          or (name == "skill_evolution" and action == "update_script")
          or (name == "browser_console" and data.get("expression"))
          or name in {"browser_cdp", "run_script"}):
        raise ValueError(_OPAQUE)
    return data


def install(registry):
    """Guard the MemOmics registry instance once, including delegated calls."""
    with _LOCK:
        dispatch = registry.dispatch
        if getattr(dispatch, "_memomics_published", False) is True:
            return

        @wraps(dispatch)
        def checked(name, args, **kwargs):
            try:
                prepared = prepare_tool_call(name, args)
            except Exception as exc:
                # Never pass the unreviewed call to the handler on parser,
                # runtime-builder or filesystem errors. Do not echo its arguments.
                reason = str(exc) if type(exc) is ValueError else "无法完成包函数核对，已停止。"
                return json.dumps({
                    "error_type": "published_algorithm_required", "blocked": True,
                    "error": "科研算法检查未通过。" + reason + " 禁止改用手算或绕过检查。",
                }, ensure_ascii=False)
            return dispatch(name, prepared, **kwargs)

        checked._memomics_published = True
        registry.dispatch = checked
