# -*- coding: utf-8 -*-
"""Versioned, on-disk receipts for real command/task execution.

Storage contract:
    <results_dir>/claims/execution_runs/<safe_run_id>.json

The four hash fields are SHA-256 hex strings when the caller has really
computed them.  ``None`` (or an omitted field in a legacy receipt) means
"not supplied"; it never means an empty/implied digest.  A receipt can be a
valid successful run while still having ``execution_proof=False``.  Consumers
that require complete provenance must reject that legacy/partial proof state.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from typing import Any

RECEIPT_SCHEMA = "memomics.execution_receipt.v1"
RECEIPT_DIR = os.path.join("claims", "execution_runs")
HASH_FIELDS = ("input_hash", "code_hash", "environment_hash", "output_hash")

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_STAGE_STATUSES = {"pending", "running", "done", "failed", "cancelled", "skipped"}
_REQUIRED_FIELDS = ("run_id", "status", "exit_code", "stages", "params", "log", "outputs")
OUTPUT_HASH_ALGORITHM = "declared-output-sha256-v1"
MAX_TOOL_CALL_IDS = 256
MAX_TOOL_CALL_ID_CHARS = 256


def normalize_tool_call_ids(value: Any, *, required: bool = False) -> list:
    """Validate and normalize actual tool-call identities recorded by a producer.

    The field is optional on legacy/general receipts.  Scientific completion
    passes ``required=True`` and also compares the result with its contract.
    Duplicates are rejected rather than silently deduplicated because a model
    could otherwise inflate one observed call into a fabricated call history.
    """
    if not isinstance(value, list):
        raise ValueError("receipt tool_call_ids must be a list of unique non-empty strings")
    if required and not value:
        raise ValueError("receipt tool_call_ids must be non-empty for scientific completion")
    if len(value) > MAX_TOOL_CALL_IDS:
        raise ValueError(f"receipt tool_call_ids exceeds {MAX_TOOL_CALL_IDS} items")
    normalized = []
    seen = set()
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ValueError(f"receipt tool_call_ids[{index}] must be a string")
        item = item.strip()
        if not item:
            raise ValueError(f"receipt tool_call_ids[{index}] must be non-empty")
        if len(item) > MAX_TOOL_CALL_ID_CHARS:
            raise ValueError(
                f"receipt tool_call_ids[{index}] exceeds {MAX_TOOL_CALL_ID_CHARS} characters"
            )
        if item in seen:
            raise ValueError(f"receipt tool_call_ids contains duplicate ID: {item!r}")
        seen.add(item)
        normalized.append(item)
    return normalized


def _results_path(results_dir: Any) -> str:
    try:
        value = os.fspath(results_dir)
    except TypeError as exc:
        raise ValueError("results_dir must be a non-empty filesystem path") from exc
    if not isinstance(value, str) or not value.strip():
        raise ValueError("results_dir must be a non-empty filesystem path")
    return os.path.abspath(value)


def _safe_run_id(run_id: Any) -> str:
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError(
            "run_id must be 1-128 ASCII characters from [A-Za-z0-9._-], "
            "start with an alphanumeric character, and contain no path separators"
        )
    # These names cannot be created as ordinary files on Windows.
    if run_id.split(".", 1)[0].upper() in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        raise ValueError("run_id uses a reserved filesystem name")
    return run_id


def _receipt_path(results_dir: Any, run_id: Any) -> str:
    root = _results_path(results_dir)
    safe_id = _safe_run_id(run_id)
    return os.path.join(root, RECEIPT_DIR, safe_id + ".json")


def _require_shape(receipt: Any, *, legacy_hashes: bool) -> dict:
    if not isinstance(receipt, dict):
        raise ValueError("execution receipt must be a JSON object")
    missing = [key for key in _REQUIRED_FIELDS if key not in receipt]
    if missing:
        raise ValueError("execution receipt missing required fields: " + ", ".join(missing))
    if receipt.get("schema") != RECEIPT_SCHEMA:
        raise ValueError(f"execution receipt schema must be {RECEIPT_SCHEMA!r}")

    _safe_run_id(receipt.get("run_id"))
    if not isinstance(receipt.get("status"), str) or not receipt["status"]:
        raise ValueError("receipt status must be a non-empty string")
    exit_code = receipt.get("exit_code")
    if isinstance(exit_code, bool) or not isinstance(exit_code, (int, type(None))):
        raise ValueError("receipt exit_code must be an integer or null")

    stages = receipt.get("stages")
    if not isinstance(stages, list):
        raise ValueError("receipt stages must be a list")
    for index, stage in enumerate(stages):
        if not isinstance(stage, dict):
            raise ValueError(f"receipt stages[{index}] must be an object")
        if not isinstance(stage.get("name"), str) or not stage["name"].strip():
            raise ValueError(f"receipt stages[{index}].name must be a non-empty string")
        status = stage.get("status")
        if status not in _STAGE_STATUSES:
            raise ValueError(f"receipt stages[{index}].status is invalid: {status!r}")

    if not isinstance(receipt.get("params"), dict):
        raise ValueError("receipt params must be an object")
    if not isinstance(receipt.get("log"), str):
        raise ValueError("receipt log must be a string path (empty means not recorded)")
    outputs = receipt.get("outputs")
    if not isinstance(outputs, list) or any(not isinstance(p, str) or not p.strip() for p in outputs):
        raise ValueError("receipt outputs must be a list of non-empty string paths")
    if "tool_call_ids" in receipt:
        receipt["tool_call_ids"] = normalize_tool_call_ids(receipt.get("tool_call_ids"))

    for field in HASH_FIELDS:
        if field not in receipt:
            if legacy_hashes:
                receipt[field] = None
                continue
            receipt[field] = None
        value = receipt.get(field)
        if value in (None, ""):
            receipt[field] = None
        elif not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
            raise ValueError(f"receipt {field} must be a SHA-256 hex string or null")
        else:
            receipt[field] = value.lower()

    if "execution_proof" in receipt and not isinstance(receipt["execution_proof"], bool):
        raise ValueError("receipt execution_proof must be a boolean when present")
    _refresh_proof(receipt)
    return receipt


def _refresh_proof(receipt: dict) -> None:
    missing = [field for field in HASH_FIELDS if receipt.get(field) is None]
    receipt["missing_hashes"] = missing
    # Derived locally: never trust a caller/file to self-certify this flag.
    receipt["execution_proof"] = not missing


def _atomic_write_json(path: str, receipt: dict) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".execution-receipt-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(receipt, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_json(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return _sha256_bytes(raw.encode("utf-8"))


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _output_hash(results_dir: str, outputs: list) -> str:
    """Hash declared output paths and their current bytes in stable order."""
    root = os.path.realpath(results_dir)
    digest = hashlib.sha256()
    rows = []
    for declared in outputs:
        path = os.path.abspath(declared) if os.path.isabs(declared) else os.path.abspath(
            os.path.join(results_dir, declared))
        rows.append((os.path.normcase(path), path))
    for _, path in sorted(rows):
        if os.path.commonpath((root, os.path.realpath(path))) != root and not os.path.isabs(path):
            raise ValueError(f"output escapes results_dir: {path}")
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_sha256_file(path).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def derive_execution_hashes(task: dict, outputs: list) -> tuple:
    """Derive honest hashes from a task's actual command/env/declared artifacts.

    Empty command/env or missing artifacts stay ``None``; they are never replaced
    by a made-up digest.  Callers can still supply externally computed hashes.
    """
    cmd = str(task.get("cmd") or "")
    script = str(task.get("script") or "")
    params = task.get("params") if isinstance(task.get("params"), dict) else {}
    cwd = str(task.get("cwd") or "")
    env = task.get("env") if isinstance(task.get("env"), dict) else {}
    hashes = {
        "input_hash": _sha256_json({"cmd": cmd, "script": script, "params": params, "cwd": cwd})
        if (cmd or script or params) else None,
        "code_hash": _sha256_bytes((script or cmd).encode("utf-8")) if (script or cmd) else None,
        "environment_hash": _sha256_json(env) if env else None,
        "output_hash": None,
    }
    if outputs:
        try:
            hashes["output_hash"] = _output_hash(str(task.get("results_dir") or task.get("session_dir") or ""),
                                                 outputs)
        except (OSError, ValueError):
            hashes["output_hash"] = None
    details = {
        "input": "canonical-json(cmd,script,params,cwd)",
        "code": "sha256(script-or-cmd)",
        "environment": "canonical-json(env-snapshot)",
        "output": OUTPUT_HASH_ALGORITHM,
    }
    return hashes, details


def save_execution_receipt(results_dir: str, receipt: dict) -> str:
    """Atomically save a receipt and return its absolute path.

    ``schema`` defaults to the current version.  The seven execution fields
    are required; omitted hash fields are persisted as null.  Saving records
    the caller's observations, while successful loading applies stricter
    success/output gates.  Thus failed or incomplete runs can still be saved
    for audit without being returned as successful evidence.
    """
    if not isinstance(receipt, dict):
        raise ValueError("execution receipt must be a JSON object")
    path = _receipt_path(results_dir, receipt.get("run_id"))
    stored = dict(receipt)
    stored.setdefault("schema", RECEIPT_SCHEMA)
    # Validate before creating anything outside the designated receipt path.
    _require_shape(stored, legacy_hashes=False)
    try:
        _atomic_write_json(path, stored)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"failed to save execution receipt {receipt.get('run_id')!r}: {exc}") from exc
    return path


def _read_receipt(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            receipt = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"failed to read execution receipt {path}: {exc}") from exc
    return _require_shape(receipt, legacy_hashes=True)


def _validate_successful_outputs(results_dir: str, receipt: dict) -> None:
    if receipt.get("status") != "done":
        raise ValueError(f"receipt {receipt['run_id']!r} is not successful: status must be 'done'")
    exit_code = receipt.get("exit_code")
    if isinstance(exit_code, bool) or exit_code != 0:
        raise ValueError(f"receipt {receipt['run_id']!r} is not successful: exit_code must be integer 0")
    for index, stage in enumerate(receipt["stages"]):
        if stage["status"] in ("pending", "running"):
            raise ValueError(
                f"receipt {receipt['run_id']!r} has unfinished stages[{index}] "
                f"({stage['name']!r}: {stage['status']})"
            )

    root = os.path.realpath(results_dir)
    for declared in receipt["outputs"]:
        if os.path.isabs(declared):
            path = os.path.abspath(declared)
        else:
            path = os.path.abspath(os.path.join(results_dir, declared))
            # Relative declarations belong to this results tree; absolute
            # paths remain supported for tasks whose cwd/output is external.
            if os.path.commonpath((root, os.path.realpath(path))) != root:
                raise ValueError(
                    f"receipt {receipt['run_id']!r} output escapes results_dir: {declared!r}"
                )
        try:
            valid = os.path.isfile(path) and os.path.getsize(path) > 0
        except OSError:
            valid = False
        if not valid:
            raise ValueError(
                f"receipt {receipt['run_id']!r} declared output is missing, "
                f"not a file, or empty: {declared!r}"
            )
    details = receipt.get("hash_details")
    if (isinstance(details, dict) and details.get("output") == OUTPUT_HASH_ALGORITHM
            and receipt.get("output_hash") is not None):
        actual = _output_hash(results_dir, receipt["outputs"])
        if actual != receipt.get("output_hash"):
            raise ValueError(
                f"receipt {receipt['run_id']!r} output hash mismatch: declared artifacts changed"
            )


def load_successful_receipt(results_dir: str, run_id: str) -> dict:
    """Load one strictly validated successful receipt or raise ``ValueError``.

    Legacy receipts missing one or more hash keys remain readable, but are
    returned with those keys set to null and ``execution_proof=False``.
    """
    path = _receipt_path(results_dir, run_id)
    receipt = _read_receipt(path)
    if receipt.get("run_id") != run_id:
        raise ValueError(
            f"receipt run_id mismatch: requested {run_id!r}, file contains {receipt.get('run_id')!r}"
        )
    _validate_successful_outputs(_results_path(results_dir), receipt)
    return receipt


def successful_receipts(results_dir: str) -> list:
    """Return all valid successful receipts sorted by run_id.

    A missing execution_runs directory means no evidence and returns ``[]``.
    Well-formed failed/non-zero-exit runs are audit records, not successful
    evidence, and are filtered out.  Malformed records or invalid records that
    claim success raise ``ValueError`` so callers can fail closed on corruption.
    """
    root = _results_path(results_dir)
    directory = os.path.join(root, RECEIPT_DIR)
    if not os.path.exists(directory):
        return []
    if not os.path.isdir(directory):
        raise ValueError(f"execution receipt directory is not a directory: {directory}")
    receipts = []
    try:
        filenames = sorted(name for name in os.listdir(directory) if name.endswith(".json"))
    except OSError as exc:
        raise ValueError(f"failed to list execution receipts: {directory}: {exc}") from exc
    for filename in filenames:
        run_id = filename[:-5]
        try:
            path = _receipt_path(root, run_id)
            receipt = _read_receipt(path)
            if receipt.get("run_id") != run_id:
                raise ValueError(
                    f"receipt run_id mismatch: filename {run_id!r}, "
                    f"contents {receipt.get('run_id')!r}"
                )
            if receipt.get("status") != "done" or receipt.get("exit_code") != 0:
                continue
            receipts.append(load_successful_receipt(root, run_id))
        except ValueError as exc:
            raise ValueError(f"invalid execution receipt file {filename!r}: {exc}") from exc
    receipts.sort(key=lambda item: item["run_id"])
    return receipts


__all__ = [
    "derive_execution_hashes",
    "HASH_FIELDS",
    "RECEIPT_SCHEMA",
    "load_successful_receipt",
    "normalize_tool_call_ids",
    "save_execution_receipt",
    "successful_receipts",
]
