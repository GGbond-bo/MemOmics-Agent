# -*- coding: utf-8 -*-
"""Evidence helpers for long-running data I/O tasks.

CPU and byte counters alone are not a reliable liveness signal during buffered
compression/serialization.  This module adds phase detection, output-file growth,
process-tree deltas and RSS/operation-count evidence while keeping all operations
read-only and bounded.
"""
from __future__ import annotations

import os
import re

_WRITE_RE = re.compile(
    r"(?i)\b(?:saveRDS|save\.image|fwrite|qsave|write_h5ad|h5write|write\.table|"
    r"write\.csv|write_csv|writeBin|writeLines|write|write_bytes|write_text|"
    r"to_csv|to_parquet|to_pickle|to_excel|to_hdf|savez_compressed|savez|"
    r"torch\.save|joblib\.dump|pickle\.dump|np\.save|numpy\.save|save)\s*\(")
_READ_RE = re.compile(
    r"(?i)\b(?:readRDS|fread|qread|read_h5ad|h5read|read\.table|read\.csv|read_csv|"
    r"read_parquet|read_pickle|read_excel|read_feather|read_hdf|read\.delim|"
    r"torch\.load|joblib\.load|pickle\.load|np\.load|"
    r"numpy\.load|load)\s*\(")
_TRANSFER_RE = re.compile(
    r"(?i)(?:\b(?:scp|rsync|gzip|gunzip|zip|unzip|tar)\b|\bfile\.copy\s*\(|"
    r"\bshutil\.(?:copy|copy2|copytree|move)\s*\()")
_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|/)[^'\"\n\r<>|]*?\."
    r"(?:rds|rda|rdata|qs|h5ad|h5|hdf5|csv|tsv|txt|parquet|feather|arrow|json|"
    r"npy|npz|pkl|pickle|xlsx|xls|sqlite|db|gz|zip|tmp|dat|mtx|loom)",
    re.I)
_SKIP_DIRS = {".git", "node_modules", "__pycache__", "software_control", ".venv", "venv"}


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _strings(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _strings(child)


def classify_io_phase(tool_name, args) -> str:
    """Return write/read/transfer when the current tool is explicitly doing data I/O."""
    if tool_name not in ("execute_r", "execute_python", "execute_code", "terminal", "run_script"):
        return ""
    text = "\n".join(_strings(args))
    if not text:
        return ""
    if _WRITE_RE.search(text):
        return "write"
    if _READ_RE.search(text):
        return "read"
    if _TRANSFER_RE.search(text):
        return "transfer"
    return ""


def output_paths(args, limit: int = 32) -> list:
    paths = []
    for text in _strings(args):
        for match in _PATH_RE.finditer(text):
            path = match.group(0).strip()
            # JSON/Python/R escaped Windows paths may reach us with doubled slashes.
            if "\\\\" in path:
                path = path.replace("\\\\", "\\")
            if path not in paths:
                paths.append(path)
            if len(paths) >= limit:
                return paths
    return paths


def output_snapshot(results_dir: str, args=None, max_files: int = 4000) -> dict:
    """Return {path: (size, mtime_ns)} for session outputs and explicit data targets."""
    out = {}

    def add(path):
        if len(out) >= max_files or not path:
            return
        try:
            st = os.stat(path)
            if os.path.isfile(path):
                out[os.path.abspath(path)] = (int(st.st_size), int(st.st_mtime_ns))
        except Exception:
            pass

    for path in output_paths(args or {}):
        add(os.path.expanduser(path))
    root = str(results_dir or "")
    if root and os.path.isdir(root):
        for cur, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            for name in files:
                add(os.path.join(cur, name))
                if len(out) >= max_files:
                    break
            if len(out) >= max_files:
                break
    return out


def output_changes(before: dict, after: dict, limit: int = 5) -> list:
    """Files created, grown, replaced or touched between two read-only snapshots."""
    changed = []
    for path, stat in (after or {}).items():
        if (before or {}).get(path) != stat:
            changed.append(path)
            if len(changed) >= limit:
                break
    return changed


def _sample_parts(sample):
    pid = int(sample[0])
    cpu = float(sample[1] or 0.0)
    io_bytes = int(sample[2] or 0)
    rss = int(sample[3] or 0)
    io_ops = int(sample[4] or 0) if len(sample) > 4 else 0
    status = str(sample[5] or "") if len(sample) > 5 else ""
    return pid, cpu, io_bytes, rss, io_ops, status


def history_metrics(history, now: float) -> dict:
    """Summarize per-PID deltas, including children that appear after the first tick."""
    first = {}
    last = {}
    first_ts = {}
    counts = {}
    for ts, samples in (history or []):
        for sample in samples or []:
            try:
                pid, cpu, io_bytes, rss, io_ops, status = _sample_parts(sample)
            except Exception:
                continue
            normalized = (pid, cpu, io_bytes, rss, io_ops, status)
            if pid not in first:
                first[pid] = normalized
                first_ts[pid] = float(ts)
                counts[pid] = 0
            counts[pid] += 1
            last[pid] = normalized
    metrics = {"cpu_delta": 0.0, "io_delta": 0, "ops_delta": 0,
               "rss_delta": 0, "rss_mb": 0.0, "window": 0, "pids": sorted(last),
               "disk_sleep": False, "single_sample_pids": []}
    for pid, current in last.items():
        previous = first[pid]
        metrics["rss_mb"] = max(metrics["rss_mb"], current[3] / 1048576.0)
        metrics["window"] = max(metrics["window"], int(now - first_ts.get(pid, now)))
        if str(current[5]).lower() in ("disk-sleep", "disk_sleep", "uninterruptible_disk_sleep"):
            metrics["disk_sleep"] = True
        if counts.get(pid, 0) < 2:
            metrics["single_sample_pids"].append(pid)
            continue
        metrics["cpu_delta"] = max(metrics["cpu_delta"], current[1] - previous[1])
        metrics["io_delta"] = max(metrics["io_delta"], current[2] - previous[2])
        metrics["ops_delta"] = max(metrics["ops_delta"], current[4] - previous[4])
        metrics["rss_delta"] = max(metrics["rss_delta"], current[3] - previous[3])
    return metrics
