# -*- coding: utf-8 -*-
"""Cluster execution bridge for the scientific ExecutionRun proof chain.

The bridge turns a real ``remote_cluster`` submission into a verifiable
``ResearchRuntime`` run:

    push inputs -> submit -> poll terminal state -> logs/exit-code check
    -> pull declared outputs -> complete_run -> execution receipt

Key honesty rules:

* A run is completed only after the cluster status reaches a successful
  terminal state **and** the remote job log carries ``[memomics] exit=0``.
* A failed/cancelled/timeout job marks the ExecutionRun ``failed`` and raises
  :class:`ClusterExecutionError`; no successful receipt is produced.
* ``run.params`` / ``run.env`` contain only deterministic submission facts
  (command, resources, input hashes, node, scheduler) so two independent
  submissions of the same deterministic analysis produce identical
  input/code/environment/output hashes (usable as C1 rerun proof).
* Volatile remote job evidence (job_id, submit/status payloads, state
  timeline, pulled sha256s) lives in ``run.metadata['cluster_job']`` and a
  per-run ``cluster_job_<run_id>.json`` record; it is NOT part of the
  scientific output hash, which covers only the declared pulled artifacts.

The handler is injectable for offline tests (``handler=``); by default the
real ``remote_cluster.remote_cluster_handler`` is used.  Real runs need the
cluster configuration active in the process (``HERMES_HOME`` pointing at
``memomics_home`` as done by webui/server.py).
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import posixpath
import re
import time
from datetime import datetime, timezone

from memomics.bio_tools import research_runtime

WORKFLOW_SCHEMA = "memomics.cluster_execution.v1"
JOB_RECORD_SCHEMA = "memomics.cluster_execution.job.v1"
TOOL_NAME = "cluster_execution"
STAGE_NAMES = ("push_inputs", "submit", "run", "collect_logs", "pull_artifacts")
DEFAULT_POLL_INTERVAL = 2.0
DEFAULT_TIMEOUT = 900.0
DEFAULT_LOG_LINES = 2000
MAX_STATUS_ERRORS = 3

_EXIT_MARKER_RE = re.compile(r"\[memomics\]\s*exit=(\d+)")
_STATE_EXIT_RE = re.compile(r"exit[=:]\s*(\d+)", re.IGNORECASE)
_SUBMIT_TIMEOUT_HINT_RE = re.compile(r"(exit=124|timed out|timeout|超时)", re.IGNORECASE)
_FAILED_TOKENS = ("FAILED", "CANCELLED", "CANCELED", "TIMEOUT", "OUT_OF_MEMORY",
                  "NODE_FAIL", "PREEMPTED", "ERROR")
_AMBIGUOUS_HINTS = ("队列与 scontrol 都没记录", "ACCOUNTING STORAGE IS DISABLED",
                    "UNKNOWN(进程已结束", "NOT_RUNNING")


class ClusterExecutionError(RuntimeError):
    """Raised when the remote job or its evidence cannot prove success."""

    def __init__(self, message, *, run_id="", job_id="", state="",
                 exit_code=None, details=None):
        super().__init__(message)
        self.run_id = run_id
        self.job_id = job_id
        self.state = state
        self.exit_code = exit_code
        self.details = details or {}


# ------------------------------------------------------------------ helpers

def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_json(value) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()


def _default_handler():
    from memomics.bio_tools.remote_cluster import remote_cluster_handler
    return remote_cluster_handler


def _rpc(handler, args: dict) -> dict:
    try:
        raw = handler(dict(args))
    except Exception as exc:
        raise ClusterExecutionError(
            f"remote_cluster handler 异常 ({args.get('action')}): {exc}",
            details={"action": args.get("action"), "exception": type(exc).__name__},
        ) from exc
    if isinstance(raw, dict):
        data = dict(raw)
    elif isinstance(raw, str):
        try:
            data = json.loads(raw)
        except Exception as exc:
            raise ClusterExecutionError(
                f"remote_cluster 返回非 JSON ({args.get('action')}): {raw[:200]!r}"
            ) from exc
    else:
        raise ClusterExecutionError(
            f"remote_cluster 返回类型非法 ({args.get('action')}): {type(raw).__name__}"
        )
    if not isinstance(data, dict):
        raise ClusterExecutionError(
            f"remote_cluster 返回必须是 JSON object ({args.get('action')})"
        )
    return data


def _response_error(resp: dict) -> str:
    if not isinstance(resp, dict):
        return "响应不是对象"
    if resp.get("status") == "error":
        return str(resp.get("error") or "unknown error")
    if resp.get("error") and resp.get("status") not in ("ok", "submitted", "partial"):
        return str(resp.get("error"))
    return ""


def _safe_relative(path: str, field: str = "outputs") -> str:
    if not isinstance(path, str) or not path.strip():
        raise ValueError(f"{field} 本地路径必须是非空相对路径")
    text = path.strip().replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text) or os.path.isabs(path):
        raise ValueError(f"{field} 本地路径必须在 results_dir 内（禁止绝对路径）: {path!r}")
    normal = posixpath.normpath(text)
    if normal in ("", ".", "..") or normal.startswith("../"):
        raise ValueError(f"{field} 本地路径禁止逃逸 results_dir: {path!r}")
    return normal


def _resolve_remote(remote_path: str, remote_cwd: str, field: str) -> str:
    if not isinstance(remote_path, str) or not remote_path.strip():
        raise ValueError(f"{field} 远端路径不能为空")
    text = remote_path.strip()
    if text.startswith("/"):
        return posixpath.normpath(text)
    if not remote_cwd:
        raise ValueError(f"{field} 相对远端路径需要 remote_cwd/绝对远端路径: {remote_path!r}")
    return posixpath.normpath(posixpath.join(remote_cwd, text))


def _normalize_inputs(input_files, remote_cwd: str) -> list:
    if input_files is None:
        return []
    if isinstance(input_files, dict):
        pairs = list(input_files.items())
    elif isinstance(input_files, (list, tuple)):
        pairs = []
        for item in input_files:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError("input_files 列表项必须是 (local_path, remote_path)")
            pairs.append((item[0], item[1]))
    else:
        raise ValueError("input_files 必须是 {local_path: remote_path} 或 (local, remote) 列表")
    rows = []
    seen_remote = set()
    for local, remote in pairs:
        local_path = os.path.abspath(os.fspath(local))
        if not os.path.isfile(local_path):
            raise FileNotFoundError(f"input_files 本地文件不存在: {local_path}")
        remote_abs = _resolve_remote(remote, remote_cwd, "input_files")
        if remote_abs in seen_remote:
            raise ValueError(f"input_files 远端目标重复: {remote_abs}")
        seen_remote.add(remote_abs)
        rows.append({
            "local_path": local_path,
            "remote_path": remote_abs,
            "sha256": _sha256_file(local_path),
            "bytes": os.path.getsize(local_path),
        })
    return rows


def _normalize_outputs(outputs, remote_cwd: str) -> list:
    if outputs is None:
        raise ValueError("outputs 至少需要一个远端产物路径")
    pairs = []
    if isinstance(outputs, dict):
        pairs = list(outputs.items())
    elif isinstance(outputs, (list, tuple)):
        for item in outputs:
            if isinstance(item, str):
                name = posixpath.basename(item.rstrip("/"))
                if not name:
                    raise ValueError(f"outputs 无法从远端路径推导本地文件名: {item!r}")
                pairs.append((item, name))
            elif isinstance(item, dict) and item.get("remote") and item.get("local"):
                pairs.append((item["remote"], item["local"]))
            else:
                raise ValueError("outputs 列表项必须是远端路径字符串或 {'remote':..,'local':..}")
    else:
        raise ValueError("outputs 必须是 {remote_path: local_rel_path}、远端路径列表或对象列表")
    if not pairs:
        raise ValueError("outputs 至少需要一个远端产物路径")
    rows = []
    seen_remote, seen_local = set(), set()
    for remote, local in pairs:
        remote_abs = _resolve_remote(remote, remote_cwd, "outputs")
        local_rel = _safe_relative(local, "outputs")
        if remote_abs in seen_remote:
            raise ValueError(f"outputs 远端路径重复: {remote_abs}")
        if local_rel in seen_local:
            raise ValueError(f"outputs 本地路径重复: {local_rel}")
        seen_remote.add(remote_abs)
        seen_local.add(local_rel)
        rows.append({"remote_path": remote_abs, "local_rel": local_rel})
    return sorted(rows, key=lambda row: row["local_rel"])


def _log_exit_code(text: str):
    matches = _EXIT_MARKER_RE.findall(text or "")
    return int(matches[-1]) if matches else None


def _state_exit_code(state: str):
    match = _STATE_EXIT_RE.search(state or "")
    return int(match.group(1)) if match else None


def classify_cluster_state(state: str, scheduler: str = "") -> str:
    """Map remote_cluster status ``state`` text to success/failed/pending/ambiguous."""
    raw = str(state or "").strip()
    upper = raw.upper()
    sched = str(scheduler or "").lower()
    if not upper:
        return "pending"
    if upper.startswith("COMPLETED") or upper.startswith("DONE"):
        return "success"
    if sched == "pbs" and upper == "C":
        # PBS reports completion without an exit code; the log exit marker is
        # still required by the caller before accepting success.
        return "success"
    if (any(hint in raw for hint in _AMBIGUOUS_HINTS)
            or "UNKNOWN(队列" in raw):
        return "ambiguous"
    for token in _FAILED_TOKENS:
        if token in upper:
            return "failed"
    if sched == "pbs":
        if upper in ("R", "E", "B"):
            return "pending"
        if upper in ("Q", "H", "W", "T", "S"):
            return "pending"
    if upper.startswith(("PENDING", "RUNNING", "COMPLETING", "CONFIGURING",
                         "SUSPENDED", "SUBMITTED", "QUEUED", "UNKNOWN")):
        return "pending"
    return "pending"


def _record_submit_response(resp: dict) -> dict:
    """Keep only JSON-safe evidence from a submit/jobs response."""
    keys = ("status", "scheduler", "job_id", "node", "name", "script_remote",
            "stdout", "stderr", "submit_output", "error", "hint", "output",
            "ts", "workdir")
    return {key: resp.get(key) for key in keys if key in resp}


def _node_args(node: str, cluster: str = "") -> dict:
    args = {}
    if node:
        args["node"] = node
    if cluster:
        args["cluster"] = cluster
    return args


def _write_run_record(results_dir: str, run_id: str, cluster_job: dict) -> str:
    filename = f"cluster_job_{run_id}.json"
    record = dict(cluster_job)
    record["schema"] = JOB_RECORD_SCHEMA
    record["run_id"] = run_id
    path = os.path.join(results_dir, filename)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(record, handle, ensure_ascii=False, indent=2, sort_keys=True, default=str)
        handle.write("\n")
    return filename


def _fail_stages(run, failed_stage: str = "") -> None:
    """Mark done stages as-is, one stage failed, the rest skipped."""
    pending = [stage for stage in run.stages if stage["status"] != "done"]
    failed = False
    for stage in run.stages:
        if stage["status"] == "done":
            continue
        if failed_stage and stage["name"] == failed_stage:
            stage["status"] = "failed"
            failed = True
        elif not failed_stage and not failed and stage is (pending[0] if pending else None):
            stage["status"] = "failed"
            failed = True
        else:
            stage["status"] = "skipped"


def _recover_submit_from_jobs(handler, job_name: str, remote_cwd: str,
                              node_args: dict):
    """Recover a job that actually started when submit reported a timeout."""
    try:
        jobs = _rpc(handler, {"action": "jobs", **node_args})
    except ClusterExecutionError as exc:
        return None, {"status": "error", "error": str(exc)}
    if _response_error(jobs):
        return None, jobs
    records = jobs.get("local_records") if isinstance(jobs.get("local_records"), list) else []
    wanted_cwd = posixpath.normpath(remote_cwd) if remote_cwd else ""
    matches = []
    for rec in reversed(records):
        if not isinstance(rec, dict):
            continue
        job_id = str(rec.get("job_id") or "").strip()
        name = str(rec.get("name") or "")
        if not job_id or not name.startswith(job_name):
            continue
        if wanted_cwd and rec.get("workdir"):
            if posixpath.normpath(str(rec.get("workdir"))) != wanted_cwd:
                continue
        matches.append(rec)
    if not matches:
        return None, jobs
    rec = matches[0]
    return {
        "status": "submitted",
        "job_id": str(rec.get("job_id") or ""),
        "scheduler": str(rec.get("scheduler") or ""),
        "node": str(rec.get("node") or node_args.get("node") or ""),
        "name": str(rec.get("name") or ""),
        "workdir": str(rec.get("workdir") or ""),
        "submit_output": "recovered from jobs ledger after submit timeout",
    }, jobs


# ------------------------------------------------------------------ main API

def run_cluster_job(
        results_dir: str,
        command: str,
        *,
        outputs,
        input_files=None,
        remote_cwd: str = "",
        node: str = "",
        cluster: str = "",
        job_name: str = "memomics",
        method: str = "cluster_job",
        cpus=None,
        mem_gb=None,
        walltime: str = "",
        partition: str = "",
        queue: str = "",
        gpu: str = "",
        modules=None,
        envs=None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        timeout: float = DEFAULT_TIMEOUT,
        log_lines: int = DEFAULT_LOG_LINES,
        tool_call_ids=None,
        metadata=None,
        allow_large_outputs: bool = False,
        max_output_mb=None,
        handler=None,
        sleep=time.sleep) -> dict:
    """Submit a real cluster job and register its verifiable ExecutionRun.

    Returns a result summary on verified success.  On any failure after the
    run is registered, the run is marked ``failed`` with a failed receipt and
    :class:`ClusterExecutionError` is raised.
    """
    command = str(command or "").strip()
    if not command:
        raise ValueError("command 不能为空")
    results_dir = os.path.abspath(os.fspath(results_dir))
    remote_cwd = str(remote_cwd or "").strip()
    if remote_cwd:
        remote_cwd = posixpath.normpath(remote_cwd)
    job_name = str(job_name or "").strip() or "memomics"
    method = str(method or "").strip()
    if not method:
        raise ValueError("method 不能为空（写入回执 params.method）")
    if isinstance(poll_interval, bool) or not isinstance(poll_interval, (int, float)) \
            or poll_interval <= 0:
        raise ValueError("poll_interval 必须大于 0")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("timeout 必须大于 0")
    if isinstance(log_lines, bool) or not isinstance(log_lines, int) or log_lines < 1:
        raise ValueError("log_lines 必须是正整数")
    if modules is not None and not isinstance(modules, (list, tuple)):
        raise ValueError("modules 必须是字符串列表")
    if envs is not None and not isinstance(envs, dict):
        raise ValueError("envs 必须是对象")

    inputs = _normalize_inputs(input_files, remote_cwd)
    output_rows = _normalize_outputs(outputs, remote_cwd)
    os.makedirs(results_dir, exist_ok=True)

    handler = handler or _default_handler()
    calls = [str(item).strip() for item in (
        tool_call_ids or ["cluster.push", "cluster.submit", "cluster.status",
                          "cluster.logs", "cluster.pull"])]
    if not calls or any(not item for item in calls):
        raise ValueError("tool_call_ids 必须是非空字符串列表")

    resources = {}
    for key, value in (("cpus", cpus), ("mem_gb", mem_gb), ("walltime", walltime),
                       ("partition", partition), ("queue", queue), ("gpu", gpu),
                       ("modules", list(modules) if modules is not None else None),
                       ("envs", dict(envs) if envs is not None else None)):
        if value not in (None, "", [], {}):
            resources[key] = value
    deterministic_inputs = [
        {"remote_path": row["remote_path"], "sha256": row["sha256"], "bytes": row["bytes"]}
        for row in inputs
    ]
    params = {
        "workflow": WORKFLOW_SCHEMA,
        "method": method,
        "command": command,
        "remote_cwd": remote_cwd,
        "node": node or "",
        "cluster": cluster or "",
        "resources": resources,
        "inputs": deterministic_inputs,
        "outputs": [{"remote_path": row["remote_path"], "local_rel": row["local_rel"]}
                    for row in output_rows],
    }
    params["input_digest"] = _sha256_json({
        "command": command, "remote_cwd": remote_cwd, "resources": resources,
        "inputs": deterministic_inputs,
        "outputs": [row["remote_path"] for row in output_rows],
        "method": method,
    })
    artifacts = [row["local_rel"] for row in output_rows]

    runtime = research_runtime.ResearchRuntime(results_dir)
    # Different inputs writing the same local artifact paths would invalidate
    # already-completed receipts in this results_dir.  Identical-input reruns
    # (C1) remain allowed; use new local output paths for other jobs.
    for existing in runtime.runs.values():
        if existing.status != "completed":
            continue
        if existing.params.get("workflow") != WORKFLOW_SCHEMA:
            continue
        if existing.params.get("input_digest") != params["input_digest"] \
                and set(existing.artifacts) & set(artifacts):
            raise ValueError(
                "results_dir 已有不同输入但共享产物路径的完成回执；"
                "请改用新的 results_dir 或不同的 outputs 本地路径以保留审计链")
    task = runtime.create_task(
        title=f"集群科研作业: {job_name}",
        objective=f"remote_cluster job [{method}] {command[:160]}")
    step = runtime.create_step(
        task_id=task.task_id, step_id=f"step-{task.task_id}",
        name="push -> submit -> poll -> logs -> pull")
    env = {
        "client": {"python": platform.python_version(), "platform": platform.system()},
        "cluster": {"node": node or "", "scheduler": ""},
    }
    run_metadata = {"cluster_job": {
        "schema": JOB_RECORD_SCHEMA,
        "job_name": job_name,
        "cluster": cluster or "",
        "requested_node": node or "",
        "submitted_at": _utc_now(),
        "state_history": [],
    }}
    if metadata:
        run_metadata["caller"] = dict(metadata)
    run = runtime.create_run(
        step_id=step.step_id, tool=TOOL_NAME, tool_version="1.0",
        command=command, cwd=remote_cwd, params=params, env=env,
        artifacts=artifacts, tool_call_ids=calls, timeout=float(timeout),
        input_schema={"cluster": "remote_cluster", "inputs": "push", "outputs": "pull"},
        output_schema={"cluster_job_record": JOB_RECORD_SCHEMA},
        stages=[{"name": name, "status": "pending"} for name in STAGE_NAMES],
        metadata=run_metadata,
    )

    job = run.metadata["cluster_job"]
    node_args = _node_args(node, cluster)
    submitted = False
    job_id = ""
    scheduler = ""
    exit_code = None
    status_history = []

    def _stage(name, status):
        for stage in run.stages:
            if stage["name"] == name:
                stage["status"] = status
                break

    try:
        # 1) push inputs
        push_rows = []
        for row in inputs:
            resp = _rpc(handler, {
                "action": "push", "local_path": row["local_path"],
                "remote_path": row["remote_path"], **node_args})
            err = _response_error(resp)
            if err:
                raise ClusterExecutionError(
                    f"集群输入上传失败 ({os.path.basename(row['local_path'])}): {err}",
                    details={"response": resp})
            push_rows.append({
                "local": os.path.basename(row["local_path"]),
                "remote_path": row["remote_path"], "sha256": row["sha256"],
                "bytes": row["bytes"], "response": _record_submit_response(resp),
            })
        job["pushes"] = push_rows
        _stage("push_inputs", "done")

        # 2) submit
        submit_args = {"action": "submit", "command": command, "job_name": job_name}
        submit_args.update(node_args)
        if remote_cwd:
            submit_args["cwd"] = remote_cwd
        for key in ("cpus", "mem_gb", "walltime", "partition", "queue", "gpu"):
            if resources.get(key) not in (None, ""):
                submit_args[key] = resources[key]
        if resources.get("modules"):
            submit_args["modules"] = resources["modules"]
        if resources.get("envs"):
            submit_args["envs"] = resources["envs"]
        submit_resp = _rpc(handler, submit_args)
        submit_err = _response_error(submit_resp)
        recovered = False
        if submit_err:
            if _SUBMIT_TIMEOUT_HINT_RE.search(submit_err):
                rec, jobs_resp = _recover_submit_from_jobs(handler, job_name, remote_cwd, node_args)
                job["submit_timeout_response"] = _record_submit_response(submit_resp)
                job["jobs_after_timeout"] = {
                    "status": jobs_resp.get("status"),
                    "local_records": jobs_resp.get("local_records"),
                    "error": jobs_resp.get("error"),
                }
                if rec is not None:
                    submit_resp = rec
                    recovered = True
                else:
                    raise ClusterExecutionError(
                        f"集群提交超时且作业账本未找到对应记录: {submit_err}",
                        details={"submit": submit_resp, "jobs": jobs_resp})
            else:
                raise ClusterExecutionError(f"集群提交失败: {submit_err}",
                                            details={"submit": submit_resp})
        if str(submit_resp.get("status") or "") != "submitted":
            raise ClusterExecutionError(
                f"集群提交返回意外状态: {submit_resp.get('status')!r}",
                details={"submit": submit_resp})
        job_id = str(submit_resp.get("job_id") or "").strip()
        if not job_id:
            raise ClusterExecutionError("集群提交响应缺少 job_id", details={"submit": submit_resp})
        scheduler = str(submit_resp.get("scheduler") or "").strip().lower()
        job_node = str(submit_resp.get("node") or node or "").strip()
        job.update({
            "submitted_at": job.get("submitted_at") or _utc_now(),
            "submit_response": _record_submit_response(submit_resp),
            "recovered_from_timeout": recovered,
            "job_id": job_id,
            "scheduler": scheduler,
            "node": job_node,
            "script_remote": submit_resp.get("script_remote") or "",
            "remote_stdout": submit_resp.get("stdout") or "",
            "remote_stderr": submit_resp.get("stderr") or "",
        })
        run.env["cluster"] = {"node": job_node, "scheduler": scheduler}
        # Subsequent status/logs/cancel calls should follow the resolved node
        # (when the caller relied on a default node).
        if job_node:
            node_args = _node_args(job_node, cluster)
        submitted = True
        _stage("submit", "done")
        _stage("run", "running")
        runtime.start_run(run)

        # 3) poll
        deadline = time.monotonic() + float(timeout)
        last_state = ""
        status_errors = 0
        logs_prefetched = None
        final_status = {}
        terminal_kind = ""
        while True:
            try:
                status_resp = _rpc(handler, {
                    "action": "status", "job_id": job_id, **node_args})
            except ClusterExecutionError as exc:
                status_resp = {"status": "error", "error": str(exc)}
            status_err = _response_error(status_resp)
            if status_err:
                status_errors += 1
                status_history.append({"at": _utc_now(), "kind": "status_error",
                                       "error": status_err[:300]})
                if status_errors >= MAX_STATUS_ERRORS:
                    raise ClusterExecutionError(
                        f"集群状态查询连续失败 {status_errors} 次: {status_err}",
                        job_id=job_id, state=last_state,
                        details={"status": status_resp, "state_history": status_history})
            else:
                status_errors = 0
                state = str(status_resp.get("state") or "").strip()
                if not scheduler:
                    scheduler = str(status_resp.get("scheduler") or "").strip().lower()
                    job["scheduler"] = scheduler
                    run.env["cluster"]["scheduler"] = scheduler
                if state != last_state:
                    last_state = state
                    status_history.append({"at": _utc_now(), "state": state})
                    job["state_history"] = list(status_history)
                    job["last_state"] = state
                final_status = status_resp
                kind = classify_cluster_state(state, scheduler)
                if kind == "ambiguous":
                    probe = _rpc(handler, {
                        "action": "logs", "job_id": job_id,
                        "lines": min(max(20, log_lines), 300), **node_args})
                    if not _response_error(probe):
                        code = _log_exit_code(probe.get("output") or "")
                        if code == 0:
                            kind = "success"
                            logs_prefetched = probe
                        elif code is not None:
                            exit_code = code
                            logs_prefetched = probe
                            raise ClusterExecutionError(
                                f"集群作业退出码非零 (exit={code})", job_id=job_id,
                                state=state, exit_code=code,
                                details={"status": status_resp, "logs": probe.get("output")})
                    if kind == "ambiguous":
                        upper = state.upper()
                        if "进程已结束" in state or "NOT_RUNNING" in upper:
                            raise ClusterExecutionError(
                                f"集群作业进程已结束但无法从日志确认退出码: {state}",
                                job_id=job_id, state=state,
                                details={"status": status_resp})
                        kind = "pending"
                if kind == "success":
                    terminal_kind = "success"
                    break
                if kind == "failed":
                    exit_code = _state_exit_code(state)
                    logs_resp = None
                    try:
                        logs_resp = _rpc(handler, {
                            "action": "logs", "job_id": job_id,
                            "lines": min(max(20, log_lines), 300), **node_args})
                    except ClusterExecutionError:
                        logs_resp = None
                    if isinstance(logs_resp, dict) and not _response_error(logs_resp):
                        code = _log_exit_code(logs_resp.get("output") or "")
                        if code is not None:
                            exit_code = code
                        job["failure_log_tail"] = (logs_resp.get("output") or "")[-2000:]
                    raise ClusterExecutionError(
                        f"集群作业失败: state={state}", job_id=job_id, state=state,
                        exit_code=exit_code,
                        details={"status": status_resp, "state_history": status_history})
            # still pending
            if time.monotonic() >= deadline:
                cancel_resp = None
                try:
                    cancel_resp = _rpc(handler, {
                        "action": "cancel", "job_id": job_id, **node_args})
                except ClusterExecutionError as exc:
                    cancel_resp = {"status": "error", "error": str(exc)}
                job["cancel_response"] = _record_submit_response(cancel_resp or {})
                raise ClusterExecutionError(
                    f"集群作业等待超时 ({float(timeout):g}s): job_id={job_id} state={last_state or 'unknown'}",
                    job_id=job_id, state=last_state,
                    details={"status": final_status, "cancel": cancel_resp,
                             "state_history": status_history})
            sleep(poll_interval)

        # 4) final status & logs
        job["final_status"] = {key: final_status.get(key) for key in
                               ("job_id", "scheduler", "name", "node", "state",
                                "stdout", "stderr", "output", "error")
                               if key in final_status}
        job["final_state"] = last_state
        _stage("run", "done")

        logs_resp = logs_prefetched
        if logs_resp is None:
            logs_resp = _rpc(handler, {
                "action": "logs", "job_id": job_id, "lines": log_lines, **node_args})
            logs_err = _response_error(logs_resp)
            if logs_err:
                raise ClusterExecutionError(
                    f"集群日志读取失败: {logs_err}", job_id=job_id, state=last_state,
                    details={"logs": logs_resp})
        log_text = str(logs_resp.get("output") or "")
        job["logs"] = {"path": logs_resp.get("path") or "",
                       "exit_code": logs_resp.get("exit_code"),
                       "chars": len(log_text)}
        code = _log_exit_code(log_text)
        if code is None:
            raise ClusterExecutionError(
                "集群作业终态成功但日志缺少 [memomics] exit= 退出标记，不能确认退出码",
                job_id=job_id, state=last_state)
        if code != 0:
            exit_code = code
            raise ClusterExecutionError(
                f"集群作业日志退出码非零 (exit={code})", job_id=job_id,
                state=last_state, exit_code=code)
        log_rel = "run.log"
        with open(os.path.join(results_dir, log_rel), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(log_text if log_text.endswith("\n") else log_text + "\n")
        job["log_file"] = log_rel
        _stage("collect_logs", "done")

        # 5) pull declared outputs
        results_root = os.path.realpath(results_dir)
        pulled = []
        for row in output_rows:
            target = os.path.join(results_dir, row["local_rel"])
            parent = os.path.dirname(target)
            if parent:
                os.makedirs(parent, exist_ok=True)
            pull_args = {
                "action": "pull", "remote_path": row["remote_path"],
                "local_path": target, "overwrite": True, **node_args,
            }
            if allow_large_outputs:
                pull_args["allow_large"] = True
            elif max_output_mb is not None:
                pull_args["max_mb"] = float(max_output_mb)
            resp = _rpc(handler, pull_args)
            pull_err = _response_error(resp)
            if pull_err:
                raise ClusterExecutionError(
                    f"集群产物拉取失败 ({row['remote_path']}): {pull_err}",
                    job_id=job_id, state=last_state, details={"pull": resp})
            pull_status = str(resp.get("status") or "")
            if pull_status != "ok":
                raise ClusterExecutionError(
                    f"集群产物拉取未完成 ({row['remote_path']}): status={pull_status!r}",
                    job_id=job_id, state=last_state, details={"pull": resp})
            if not os.path.isfile(target):
                raise ClusterExecutionError(
                    f"集群产物拉取后本地文件不存在: {row['local_rel']}",
                    job_id=job_id, state=last_state, details={"pull": resp})
            real_target = os.path.realpath(target)
            try:
                inside = os.path.commonpath((results_root, real_target)) == results_root
            except ValueError:
                inside = False
            if not inside:
                raise ClusterExecutionError(
                    f"拉取产物逃逸 results_dir: {row['local_rel']}",
                    job_id=job_id, state=last_state)
            size = os.path.getsize(target)
            if size <= 0:
                raise ClusterExecutionError(
                    f"拉回的产物为空文件: {row['local_rel']}",
                    job_id=job_id, state=last_state)
            pulled.append({
                "remote_path": row["remote_path"], "local_path": row["local_rel"],
                "bytes": size, "sha256": _sha256_file(target),
            })
        _stage("pull_artifacts", "done")
        job.update({
            "status": "completed",
            "completed_at": _utc_now(),
            "outputs": pulled,
        })
        job["record_file"] = _write_run_record(results_dir, run.run_id, job)
        run.exit_code = 0
        completed = runtime.complete_run(run)
        return {
            "run_id": completed.run_id,
            "task_id": task.task_id,
            "step_id": step.step_id,
            "receipt_path": completed.receipt_path,
            "execution_proof": completed.has_complete_hashes,
            "input_hash": completed.input_hash,
            "code_hash": completed.code_hash,
            "environment_hash": completed.environment_hash,
            "output_hash": completed.output_hash,
            "job_id": job_id,
            "scheduler": scheduler,
            "node": job.get("node") or "",
            "state": last_state,
            "status_history": status_history,
            "outputs": {row["local_path"]: {
                "local_path": os.path.join(results_dir, row["local_path"]),
                "remote_path": row["remote_path"], "sha256": row["sha256"],
                "bytes": row["bytes"]} for row in pulled},
            "local_outputs": [row["local_path"] for row in pulled],
            "log_path": os.path.join(results_dir, log_rel),
            "record_path": os.path.join(results_dir, job["record_file"]),
            "cluster_job": job,
        }
    except ClusterExecutionError as exc:
        if run.status in ("pending", "running"):
            _fail_stages(run)
            job["status"] = "failed"
            job["error"] = str(exc)[:2000]
            job["failed_at"] = _utc_now()
            job["state_history"] = list(status_history) or job.get("state_history") or []
            try:
                job["record_file"] = _write_run_record(results_dir, run.run_id, job)
            except Exception:
                pass
            try:
                runtime.fail_run(run, error=str(exc), exit_code=exit_code)
            except Exception:
                pass
            exc.run_id = exc.run_id or run.run_id
        raise
    except Exception as exc:
        wrapped = ClusterExecutionError(
            f"集群执行桥内部异常: {type(exc).__name__}: {exc}",
            job_id=job_id, state=last_state if "last_state" in locals() else "")
        if run.status in ("pending", "running"):
            _fail_stages(run)
            job["status"] = "failed"
            job["error"] = str(wrapped)[:2000]
            try:
                job["record_file"] = _write_run_record(results_dir, run.run_id, job)
            except Exception:
                pass
            try:
                runtime.fail_run(run, error=str(wrapped), exit_code=exit_code)
            except Exception:
                pass
        wrapped.run_id = wrapped.run_id or run.run_id
        raise wrapped from exc


__all__ = [
    "ClusterExecutionError",
    "JOB_RECORD_SCHEMA",
    "STAGE_NAMES",
    "TOOL_NAME",
    "WORKFLOW_SCHEMA",
    "classify_cluster_state",
    "run_cluster_job",
]
