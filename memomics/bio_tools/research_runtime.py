# -*- coding: utf-8 -*-
"""Unified research task/step/run/evidence/claim runtime.

This module is an orchestration layer, not another receipt or claim store:
execution evidence remains in :mod:`execution_receipts` and scientific claims
are registered through :mod:`claim_ledger`.  ``analysis_manifest.json`` stores
only the research object graph under its ``research`` key while preserving all
legacy manifest fields.

A run is created pending, started, then completed.  Completion writes an
execution receipt and reads it back with ``load_successful_receipt``.  A run is
left failed when the receipt is not genuinely successful or any of the four
SHA-256 proof fields is missing.  Retries are new attempts linked by
``retry_of``; evidence and claims always reference the exact attempt run_id.
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from typing import Any, ClassVar, Dict, List, Optional

from memomics.bio_tools import claim_ledger
from memomics.bio_tools import execution_receipts

RESEARCH_RUNTIME_SCHEMA = "memomics.research_runtime.v1"
TASK_SCHEMA = "memomics.research_task.v1"
STEP_SCHEMA = "memomics.research_plan_step.v1"
RUN_SCHEMA = "memomics.execution_run.v1"
EVIDENCE_SCHEMA = "memomics.research_evidence.v1"
CLAIM_SCHEMA = "memomics.research_claim.v1"
MANIFEST_SCHEMA = "memomics.analysis_manifest.v1"
MANIFEST_FILENAME = "analysis_manifest.json"

RUN_STATUSES = ("pending", "running", "completed", "failed", "cancelled", "interrupted")
TASK_STATUSES = RUN_STATUSES
STEP_STATUSES = RUN_STATUSES + ("skipped",)
TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled", "interrupted")
CLAIM_STATUSES = ("draft", "confirmed", "refuted", "needs_more_evidence", "superseded")
CLAIM_LEVELS = ("C0", "C1", "C2", "C3", "C4")
EVIDENCE_VALIDATION_STATUSES = ("unverified", "verified", "failed", "contradicted")
STAGE_STATUSES = ("pending", "running", "done", "failed", "cancelled", "skipped")

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_RECEIPT_STATUS = {
    "pending": "pending",
    "running": "running",
    "completed": "done",
    "failed": "failed",
    "cancelled": "cancelled",
    "interrupted": "interrupted",
}
_FROM_RECEIPT_STATUS = {
    "pending": "pending",
    "running": "running",
    "done": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
    "interrupted": "interrupted",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def _safe_id(value: Any, name: str, *, allow_empty: bool = False) -> str:
    if allow_empty and value == "":
        return value
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(
            f"{name} must be 1-128 ASCII characters from [A-Za-z0-9._-], "
            "start with an alphanumeric character, and contain no path separators"
        )
    if value.split(".", 1)[0].upper() in _RESERVED_NAMES:
        raise ValueError(f"{name} uses a reserved filesystem name")
    return value


def _mapping(value: Any, name: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    if any(not isinstance(key, str) for key in value):
        raise ValueError(f"{name} keys must be strings")
    return value


def _string_list(value: Any, name: str, *, unique: bool = True) -> List[str]:
    if not isinstance(value, list) or any(
            not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"{name} must be a list of non-empty strings")
    if unique and len(set(value)) != len(value):
        raise ValueError(f"{name} must not contain duplicates")
    if any("\x00" in item for item in value):
        raise ValueError(f"{name} must not contain NUL characters")
    return value


def _text_fields(obj: Any, names: tuple) -> None:
    for name in names:
        if not isinstance(getattr(obj, name), str):
            raise ValueError(f"{name} must be a string")


def _optional_int(value: Any, name: str) -> None:
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise ValueError(f"{name} must be an integer or null")


def _optional_hash(value: Any, name: str) -> Optional[str]:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"{name} must be a SHA-256 hex string or null")
    return value.lower()


def _json_copy(value: Any, name: str = "payload") -> Any:
    try:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
        return json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be finite JSON data: {exc}") from exc


class _JsonModel:
    """Strict, versioned dataclass JSON serialization."""

    SCHEMA: ClassVar[str]

    def to_dict(self) -> dict:
        return _json_copy(asdict(self), type(self).__name__)

    @classmethod
    def from_dict(cls, payload: dict):
        if not isinstance(payload, dict):
            raise ValueError(f"{cls.__name__} payload must be a JSON object")
        data = dict(payload)
        schema = data.get("schema", cls.SCHEMA)
        if schema != cls.SCHEMA:
            raise ValueError(f"{cls.__name__} schema must be {cls.SCHEMA!r}")
        allowed = {item.name for item in fields(cls) if item.init}
        unknown = sorted(set(data) - allowed - {"schema"})
        if unknown:
            raise ValueError(f"{cls.__name__} has unknown fields: {', '.join(unknown)}")
        values = {key: copy.deepcopy(data[key]) for key in allowed if key in data}
        try:
            return cls(**values)
        except TypeError as exc:
            raise ValueError(f"invalid {cls.__name__} required fields: {exc}") from exc


@dataclass
class ResearchTask(_JsonModel):
    SCHEMA: ClassVar[str] = TASK_SCHEMA
    schema: str = field(init=False, default=TASK_SCHEMA)
    task_id: str = ""
    run_id: str = ""
    title: str = ""
    objective: str = ""
    status: str = "pending"
    step_ids: List[str] = field(default_factory=list)
    run_ids: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_utc_now)
    updated_at: str = field(default_factory=_utc_now)

    def __post_init__(self) -> None:
        _safe_id(self.task_id, "task_id")
        _safe_id(self.run_id, "run_id")
        if self.status not in TASK_STATUSES:
            raise ValueError(f"invalid ResearchTask status: {self.status!r}")
        _string_list(self.step_ids, "step_ids")
        _string_list(self.run_ids, "run_ids")
        for step_id in self.step_ids:
            _safe_id(step_id, "step_id")
        for run_id in self.run_ids:
            _safe_id(run_id, "run_id")
        if self.run_id not in self.run_ids:
            self.run_ids.append(self.run_id)
        _mapping(self.metadata, "metadata")
        _text_fields(self, ("title", "objective", "created_at", "updated_at"))


@dataclass
class PlanStep(_JsonModel):
    SCHEMA: ClassVar[str] = STEP_SCHEMA
    schema: str = field(init=False, default=STEP_SCHEMA)
    step_id: str = ""
    task_id: str = ""
    run_id: str = ""
    name: str = ""
    description: str = ""
    status: str = "pending"
    order: int = 0
    depends_on: List[str] = field(default_factory=list)
    run_ids: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _safe_id(self.step_id, "step_id")
        _safe_id(self.task_id, "task_id")
        _safe_id(self.run_id, "run_id")
        if self.status not in STEP_STATUSES:
            raise ValueError(f"invalid PlanStep status: {self.status!r}")
        if isinstance(self.order, bool) or not isinstance(self.order, int) or self.order < 0:
            raise ValueError("order must be a non-negative integer")
        _string_list(self.depends_on, "depends_on")
        _string_list(self.run_ids, "run_ids")
        for dependency in self.depends_on:
            _safe_id(dependency, "dependency step_id")
        for run_id in self.run_ids:
            _safe_id(run_id, "run_id")
        if self.run_id not in self.run_ids:
            self.run_ids.append(self.run_id)
        _mapping(self.metadata, "metadata")
        _text_fields(self, ("name", "description"))


@dataclass
class ExecutionRun(_JsonModel):
    SCHEMA: ClassVar[str] = RUN_SCHEMA
    schema: str = field(init=False, default=RUN_SCHEMA)
    run_id: str = ""
    task_id: str = ""
    step_id: str = ""
    tool: str = ""
    tool_version: str = ""
    input_schema: Dict[str, Any] = field(default_factory=dict)
    output_schema: Dict[str, Any] = field(default_factory=dict)
    data_accession: str = ""
    data_version: str = ""
    download_url: str = ""
    checksum: str = ""
    params: Dict[str, Any] = field(default_factory=dict)
    env: Dict[str, Any] = field(default_factory=dict)
    seed: Optional[int] = None
    log: str = ""
    artifacts: List[str] = field(default_factory=list)
    validator_report: Dict[str, Any] = field(default_factory=dict)
    cost: Dict[str, Any] = field(default_factory=dict)
    timeout: Optional[float] = None
    retry_of: Optional[str] = None
    tool_call_ids: List[str] = field(default_factory=list)
    status: str = "pending"
    exit_code: Optional[int] = None
    stages: List[Dict[str, Any]] = field(default_factory=list)
    input_hash: Optional[str] = None
    code_hash: Optional[str] = None
    environment_hash: Optional[str] = None
    output_hash: Optional[str] = None
    hash_details: Dict[str, Any] = field(default_factory=dict)
    command: str = ""
    script: str = ""
    cwd: str = ""
    error: str = ""
    receipt_path: str = ""
    receipt_error: str = ""
    created_at: str = field(default_factory=_utc_now)
    started_at: str = ""
    finished_at: str = ""
    completed_at: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _safe_id(self.run_id, "run_id")
        _safe_id(self.task_id, "task_id", allow_empty=True)
        _safe_id(self.step_id, "step_id", allow_empty=True)
        if self.retry_of is not None:
            _safe_id(self.retry_of, "retry_of")
            if self.retry_of == self.run_id:
                raise ValueError("retry_of must reference a different run_id")
        if self.status not in RUN_STATUSES:
            raise ValueError(f"invalid ExecutionRun status: {self.status!r}")
        _optional_int(self.exit_code, "exit_code")
        _optional_int(self.seed, "seed")
        if self.timeout is not None:
            if (isinstance(self.timeout, bool)
                    or not isinstance(self.timeout, (int, float))
                    or not math.isfinite(self.timeout) or self.timeout <= 0):
                raise ValueError("timeout must be a finite positive number or null")
        for name in ("input_schema", "output_schema", "params", "env",
                     "validator_report", "cost", "hash_details", "metadata"):
            _mapping(getattr(self, name), name)
        _string_list(self.artifacts, "artifacts")
        _string_list(self.tool_call_ids, "tool_call_ids")
        if not isinstance(self.stages, list):
            raise ValueError("stages must be a list")
        for index, stage in enumerate(self.stages):
            _mapping(stage, f"stages[{index}]")
            if not isinstance(stage.get("name"), str) or not stage["name"].strip():
                raise ValueError(f"stages[{index}].name must be a non-empty string")
            if stage.get("status") not in STAGE_STATUSES:
                raise ValueError(f"stages[{index}].status is invalid")
        for name in execution_receipts.HASH_FIELDS:
            setattr(self, name, _optional_hash(getattr(self, name), name))
        _text_fields(self, (
            "tool", "tool_version", "data_accession", "data_version",
            "download_url", "checksum", "log", "command", "script", "cwd",
            "error", "receipt_path", "receipt_error", "created_at",
            "started_at", "finished_at", "completed_at",
        ))

    @property
    def has_complete_hashes(self) -> bool:
        return all(getattr(self, name) is not None for name in execution_receipts.HASH_FIELDS)

    @property
    def timeout_seconds(self) -> Optional[float]:
        """Readable alias for workflow callers; serialized field is ``timeout``."""
        return self.timeout

    def to_execution_receipt(self) -> dict:
        """Convert to the existing versioned execution_receipts schema."""
        payload = self.to_dict()
        payload["research_schema"] = payload.pop("schema")
        payload["schema"] = execution_receipts.RECEIPT_SCHEMA
        payload["status"] = _RECEIPT_STATUS[self.status]
        payload["outputs"] = list(payload.pop("artifacts"))
        if self.completed_at:
            payload["finished_at"] = self.completed_at
        elif self.finished_at:
            payload["finished_at"] = self.finished_at
        return payload

    def to_receipt(self) -> dict:
        return self.to_execution_receipt()

    @classmethod
    def from_execution_receipt(cls, receipt: dict, *, task_id: str = "",
                               step_id: str = "") -> "ExecutionRun":
        """Build a run view from a receipt; runtime registration still verifies it."""
        if not isinstance(receipt, dict):
            raise ValueError("execution receipt must be a JSON object")
        if receipt.get("schema") != execution_receipts.RECEIPT_SCHEMA:
            raise ValueError(
                f"execution receipt schema must be {execution_receipts.RECEIPT_SCHEMA!r}"
            )
        research_schema = receipt.get("research_schema", RUN_SCHEMA)
        if research_schema != RUN_SCHEMA:
            raise ValueError(f"receipt research_schema must be {RUN_SCHEMA!r}")
        status = _FROM_RECEIPT_STATUS.get(receipt.get("status"))
        if status is None:
            raise ValueError(f"unsupported execution receipt status: {receipt.get('status')!r}")
        payload: Dict[str, Any] = {}
        for item in fields(cls):
            if not item.init or item.name in {"status", "task_id", "step_id", "artifacts"}:
                continue
            if item.name in receipt:
                payload[item.name] = copy.deepcopy(receipt[item.name])
        payload.update({
            "run_id": receipt.get("run_id"),
            "task_id": task_id or receipt.get("task_id", ""),
            "step_id": step_id or receipt.get("step_id", ""),
            "status": status,
            "artifacts": copy.deepcopy(receipt.get("outputs", [])),
        })
        if not payload.get("completed_at") and receipt.get("finished_at") and status == "completed":
            payload["completed_at"] = receipt["finished_at"]
        if not payload.get("finished_at") and receipt.get("finished_at"):
            payload["finished_at"] = receipt["finished_at"]
        return cls.from_dict(payload)

    @classmethod
    def from_receipt(cls, receipt: dict, *, task_id: str = "",
                     step_id: str = "") -> "ExecutionRun":
        return cls.from_execution_receipt(receipt, task_id=task_id, step_id=step_id)


@dataclass
class EvidenceItem(_JsonModel):
    SCHEMA: ClassVar[str] = EVIDENCE_SCHEMA
    schema: str = field(init=False, default=EVIDENCE_SCHEMA)
    evidence_id: str = ""
    run_id: str = ""
    kind: str = "artifact"
    source: str = ""
    locator: str = ""
    quote: str = ""
    value: Any = None
    unit: str = ""
    artifact: str = ""
    validation_status: str = "unverified"
    validator_report: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_utc_now)

    def __post_init__(self) -> None:
        _safe_id(self.evidence_id, "evidence_id", allow_empty=True)
        _safe_id(self.run_id, "run_id")
        if self.validation_status not in EVIDENCE_VALIDATION_STATUSES:
            raise ValueError(f"invalid evidence validation_status: {self.validation_status!r}")
        if not (self.quote or self.value is not None or self.artifact):
            raise ValueError("evidence requires at least one quote, value, or artifact")
        _mapping(self.validator_report, "validator_report")
        _mapping(self.metadata, "metadata")
        _text_fields(self, (
            "kind", "source", "locator", "quote", "unit", "artifact",
            "created_at",
        ))
        if self.quote is not None and not isinstance(self.quote, str):
            raise ValueError("quote must be a string")

    @property
    def verified(self) -> bool:
        return self.validation_status == "verified"


@dataclass
class ResearchClaim(_JsonModel):
    SCHEMA: ClassVar[str] = CLAIM_SCHEMA
    schema: str = field(init=False, default=CLAIM_SCHEMA)
    claim_id: str = ""
    run_id: str = ""
    statement: str = ""
    evidence_ids: List[str] = field(default_factory=list)
    run_ids: List[str] = field(default_factory=list)
    level: str = "C0"
    level_requested: str = ""
    status: str = "draft"
    kind: str = "finding"
    cost: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_utc_now)
    updated_at: str = field(default_factory=_utc_now)

    def __post_init__(self) -> None:
        _safe_id(self.claim_id, "claim_id", allow_empty=True)
        _safe_id(self.run_id, "run_id")
        if not isinstance(self.statement, str) or not self.statement.strip():
            raise ValueError("claim statement must be a non-empty string")
        _string_list(self.evidence_ids, "evidence_ids")
        _string_list(self.run_ids, "run_ids")
        if not self.evidence_ids:
            raise ValueError("claim must reference at least one evidence_id")
        for evidence_id in self.evidence_ids:
            _safe_id(evidence_id, "evidence_id")
        for run_id in self.run_ids:
            _safe_id(run_id, "run_id")
        if self.run_id not in self.run_ids:
            self.run_ids.append(self.run_id)
        if self.level not in CLAIM_LEVELS:
            raise ValueError(f"invalid claim level: {self.level!r}")
        if not self.level_requested:
            self.level_requested = self.level
        if self.level_requested not in CLAIM_LEVELS:
            raise ValueError(f"invalid claim level_requested: {self.level_requested!r}")
        if self.status not in CLAIM_STATUSES:
            raise ValueError(f"invalid claim status: {self.status!r}")
        _mapping(self.cost, "cost")
        _mapping(self.metadata, "metadata")
        _text_fields(self, ("kind", "created_at", "updated_at"))


class ResearchRuntime:
    """Manage one results directory's complete research object graph."""

    def __init__(self, results_dir: Any):
        try:
            value = os.fspath(results_dir)
        except TypeError as exc:
            raise ValueError("results_dir must be a non-empty filesystem path") from exc
        if not isinstance(value, str) or not value.strip():
            raise ValueError("results_dir must be a non-empty filesystem path")
        self.results_dir = os.path.abspath(value)
        self.manifest_path = os.path.join(self.results_dir, MANIFEST_FILENAME)
        self.tasks: Dict[str, ResearchTask] = {}
        self.steps: Dict[str, PlanStep] = {}
        self.runs: Dict[str, ExecutionRun] = {}
        self.evidence: Dict[str, EvidenceItem] = {}
        self.claims: Dict[str, ResearchClaim] = {}
        self._base_manifest: Dict[str, Any] = {}
        self._lock = threading.RLock()
        if os.path.exists(self.manifest_path):
            self._load_manifest_file()

    @classmethod
    def load(cls, results_dir: Any) -> "ResearchRuntime":
        return cls(results_dir)

    @classmethod
    def load_manifest(cls, results_dir: Any) -> "ResearchRuntime":
        return cls(results_dir)

    def _load_manifest_file(self) -> None:
        try:
            with open(self.manifest_path, "r", encoding="utf-8") as handle:
                manifest = json.load(handle)
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"failed to read analysis manifest: {exc}") from exc
        if not isinstance(manifest, dict):
            raise ValueError("analysis manifest must be a JSON object")
        research = manifest.get("research")
        self._base_manifest = {
            key: copy.deepcopy(value) for key, value in manifest.items() if key != "research"
        }
        if research is None:
            return
        if not isinstance(research, dict) or research.get("schema") != RESEARCH_RUNTIME_SCHEMA:
            raise ValueError(f"manifest research.schema must be {RESEARCH_RUNTIME_SCHEMA!r}")
        for key in ("tasks", "steps", "runs", "evidence", "claims"):
            if not isinstance(research.get(key, []), list):
                raise ValueError(f"manifest research.{key} must be a list")
        # Registration order enforces every reference and every completed proof.
        for payload in research.get("tasks", []):
            self.add_task(ResearchTask.from_dict(payload), save=False)
        for payload in research.get("steps", []):
            self.add_step(PlanStep.from_dict(payload), save=False)
        for payload in research.get("runs", []):
            self.add_run(ExecutionRun.from_dict(payload), save=False)
        for payload in research.get("evidence", []):
            self.add_evidence(EvidenceItem.from_dict(payload), save=False)
        for payload in research.get("claims", []):
            claim = ResearchClaim.from_dict(payload)
            self._validate_claim_references(claim)
            if claim.claim_id in self.claims:
                raise ValueError(f"duplicate claim_id: {claim.claim_id}")
            ledger = claim_ledger.load_claims(self.results_dir)
            if claim.claim_id not in ledger:
                raise ValueError(f"claim {claim.claim_id!r} is missing from claim_ledger")
            self.claims[claim.claim_id] = claim

    def _declared_path(self, declared: str, name: str) -> str:
        if not isinstance(declared, str) or not declared.strip() or "\x00" in declared:
            raise ValueError(f"{name} must be a non-empty filesystem path without NUL")
        if os.path.isabs(declared):
            return os.path.abspath(declared)
        root = os.path.realpath(self.results_dir)
        path = os.path.abspath(os.path.join(self.results_dir, declared))
        try:
            inside = os.path.commonpath((root, os.path.realpath(path))) == root
        except ValueError:
            inside = False
        if not inside:
            raise ValueError(f"{name} escapes results_dir: {declared!r}")
        return path

    def _validate_run_paths(self, run: ExecutionRun) -> None:
        for artifact in run.artifacts:
            self._declared_path(artifact, "artifact")
        if run.log:
            self._declared_path(run.log, "log")

    def _assert_completed_receipt(self, run: ExecutionRun) -> dict:
        if run.status != "completed":
            raise ValueError(f"run {run.run_id!r} is not completed")
        missing = [name for name in execution_receipts.HASH_FIELDS
                   if getattr(run, name) is None]
        if missing:
            raise ValueError("completed run missing execution hashes: " + ", ".join(missing))
        self._validate_run_paths(run)
        receipt = execution_receipts.load_successful_receipt(self.results_dir, run.run_id)
        if receipt.get("execution_proof") is not True:
            raise ValueError("completed run receipt lacks complete execution_proof")
        for name in execution_receipts.HASH_FIELDS:
            if str(receipt.get(name) or "").lower() != getattr(run, name):
                raise ValueError(f"run/receipt {name} mismatch for {run.run_id!r}")
        if list(receipt.get("outputs") or []) != list(run.artifacts):
            raise ValueError(f"run/receipt artifacts mismatch for {run.run_id!r}")
        for name, value in (("task_id", run.task_id), ("step_id", run.step_id)):
            if receipt.get(name) not in (None, "", value):
                raise ValueError(f"run/receipt {name} mismatch for {run.run_id!r}")
        return receipt

    def _save_or_raise(self) -> dict:
        return self.save_manifest()

    def add_task(self, task: ResearchTask, *, save: bool = True) -> ResearchTask:
        if not isinstance(task, ResearchTask):
            raise ValueError("task must be a ResearchTask")
        with self._lock:
            if task.task_id in self.tasks:
                raise ValueError(f"duplicate task_id: {task.task_id}")
            if any(task.run_id in existing.run_ids for existing in self.tasks.values()):
                raise ValueError(f"duplicate root run_id: {task.run_id}")
            self.tasks[task.task_id] = task
            if save:
                self._save_or_raise()
            return task

    register_task = add_task

    def create_task(self, task: Optional[ResearchTask] = None, **kwargs) -> ResearchTask:
        if task is not None and kwargs:
            raise ValueError("pass either task or task fields, not both")
        if task is None:
            kwargs.setdefault("task_id", _new_id("task"))
            kwargs.setdefault("run_id", _new_id("run"))
            task = ResearchTask(**kwargs)
        return self.add_task(task)

    def add_step(self, step: PlanStep, *, save: bool = True) -> PlanStep:
        if not isinstance(step, PlanStep):
            raise ValueError("step must be a PlanStep")
        with self._lock:
            if step.step_id in self.steps:
                raise ValueError(f"duplicate step_id: {step.step_id}")
            task = self.tasks.get(step.task_id)
            if task is None:
                raise ValueError(f"step references missing task_id: {step.task_id}")
            if step.run_id != task.run_id:
                raise ValueError("initial PlanStep.run_id must equal its ResearchTask.run_id")
            for dependency in step.depends_on:
                if dependency not in self.steps:
                    raise ValueError(f"step depends on missing step_id: {dependency}")
                if self.steps[dependency].task_id != step.task_id:
                    raise ValueError("step dependencies must belong to the same task")
            self.steps[step.step_id] = step
            if step.step_id not in task.step_ids:
                task.step_ids.append(step.step_id)
            task.updated_at = _utc_now()
            if save:
                self._save_or_raise()
            return step

    register_step = add_step

    def create_step(self, step: Optional[PlanStep] = None, **kwargs) -> PlanStep:
        if step is not None and kwargs:
            raise ValueError("pass either step or step fields, not both")
        if step is None:
            task_id = kwargs.get("task_id") or self._sole_task().task_id
            task = self.tasks[task_id]
            kwargs.setdefault("step_id", _new_id("step"))
            kwargs.setdefault("task_id", task_id)
            kwargs.setdefault("run_id", task.run_id)
            step = PlanStep(**kwargs)
        return self.add_step(step)

    def add_run(self, run: ExecutionRun, *, save: bool = True) -> ExecutionRun:
        if not isinstance(run, ExecutionRun):
            raise ValueError("run must be an ExecutionRun")
        with self._lock:
            if run.run_id in self.runs:
                raise ValueError(f"duplicate run_id: {run.run_id}")
            task = self.tasks.get(run.task_id)
            step = self.steps.get(run.step_id)
            if task is None or step is None:
                raise ValueError("run must reference existing task_id and step_id")
            if step.task_id != run.task_id:
                raise ValueError("run step_id belongs to a different task")
            if run.retry_of is None:
                if run.run_id != task.run_id or step.run_id != run.run_id:
                    raise ValueError("initial run_id must match its task and plan step")
            else:
                parent = self.runs.get(run.retry_of)
                if parent is None:
                    raise ValueError(f"retry_of references missing run_id: {run.retry_of}")
                if parent.task_id != run.task_id or parent.step_id != run.step_id:
                    raise ValueError("retry must retain the parent task_id and step_id")
                if parent.status not in ("failed", "cancelled", "interrupted"):
                    raise ValueError("only failed, cancelled, or interrupted runs can be retried")
            self._validate_run_paths(run)
            if run.status == "completed":
                self._assert_completed_receipt(run)
            self.runs[run.run_id] = run
            if run.run_id not in task.run_ids:
                task.run_ids.append(run.run_id)
            if run.run_id not in step.run_ids:
                step.run_ids.append(run.run_id)
            task.updated_at = _utc_now()
            if save:
                self._save_or_raise()
            return run

    register_run = add_run

    def create_run(self, run: Optional[ExecutionRun] = None, **kwargs) -> ExecutionRun:
        if run is not None and kwargs:
            raise ValueError("pass either run or run fields, not both")
        if run is None:
            step_id = kwargs.get("step_id") or self._sole_step().step_id
            step = self.steps[step_id]
            kwargs.setdefault("run_id", step.run_id)
            kwargs.setdefault("task_id", step.task_id)
            kwargs.setdefault("step_id", step_id)
            run = ExecutionRun(**kwargs)
        return self.add_run(run)

    def _sole_task(self) -> ResearchTask:
        if len(self.tasks) != 1:
            raise ValueError("task_id is required unless exactly one task exists")
        return next(iter(self.tasks.values()))

    def _sole_step(self) -> PlanStep:
        if len(self.steps) != 1:
            raise ValueError("step_id is required unless exactly one step exists")
        return next(iter(self.steps.values()))

    def get_run(self, run_id: str) -> ExecutionRun:
        try:
            return self.runs[run_id]
        except KeyError as exc:
            raise KeyError(f"unknown run_id: {run_id}") from exc

    def _resolve_run(self, run: Any) -> ExecutionRun:
        if isinstance(run, ExecutionRun):
            stored = self.get_run(run.run_id)
            if stored is not run:
                raise ValueError("run object is not the registered runtime instance")
            return stored
        return self.get_run(str(run))

    def _set_parent_running(self, run: ExecutionRun) -> None:
        task = self.tasks[run.task_id]
        step = self.steps[run.step_id]
        task.status = "running"
        step.status = "running"
        task.updated_at = _utc_now()

    def _set_parent_terminal(self, run: ExecutionRun) -> None:
        task = self.tasks[run.task_id]
        step = self.steps[run.step_id]
        step.status = run.status
        if run.status != "completed":
            task.status = run.status
        else:
            task_steps = [self.steps[item] for item in task.step_ids]
            task.status = ("completed" if task_steps
                           and all(item.status == "completed" for item in task_steps)
                           else "running")
        task.updated_at = _utc_now()

    def start_run(self, run: Any) -> ExecutionRun:
        with self._lock:
            obj = self._resolve_run(run)
            if obj.status != "pending":
                raise ValueError(f"only pending runs can start; current={obj.status!r}")
            obj.status = "running"
            obj.started_at = obj.started_at or _utc_now()
            obj.error = ""
            self._set_parent_running(obj)
            self._save_or_raise()
            return obj

    def _derive_and_check_hashes(self, run: ExecutionRun) -> None:
        hash_input = {
            "cmd": run.command,
            "script": run.script,
            "params": run.params,
            "cwd": run.cwd,
            "env": run.env,
            "results_dir": self.results_dir,
        }
        derived, details = execution_receipts.derive_execution_hashes(hash_input, run.artifacts)
        for name in execution_receipts.HASH_FIELDS:
            actual = derived.get(name)
            if actual is None:
                continue
            declared = getattr(run, name)
            if declared is not None and declared != actual:
                raise ValueError(f"{name} does not match the observed run inputs/artifacts")
            setattr(run, name, actual)
            run.hash_details[name.split("_", 1)[0]] = details[name.split("_", 1)[0]]

    def _adopt_receipt(self, run: ExecutionRun, receipt: dict) -> None:
        if not isinstance(receipt, dict):
            raise ValueError("receipt must be an execution receipt object")
        if receipt.get("run_id") != run.run_id:
            raise ValueError("receipt run_id does not match the run")
        if receipt.get("status") != "done" or receipt.get("exit_code") != 0:
            raise ValueError("completion requires a real done receipt with integer exit_code 0")
        # Validate the receipt shape through the existing conversion contract.
        ExecutionRun.from_execution_receipt(
            receipt, task_id=run.task_id, step_id=run.step_id
        )
        merged = run.to_dict()
        key_map = {"outputs": "artifacts", "finished_at": "finished_at"}
        for item in fields(ExecutionRun):
            if not item.init or item.name in {"status", "task_id", "step_id", "completed_at"}:
                continue
            receipt_key = next((key for key, value in key_map.items() if value == item.name), item.name)
            if receipt_key in receipt:
                merged[item.name] = copy.deepcopy(receipt[receipt_key])
        merged["status"] = "completed"
        converted = ExecutionRun.from_dict(merged)
        for item in fields(ExecutionRun):
            if item.init:
                setattr(run, item.name, getattr(converted, item.name))

    def complete_run(self, run: Any, receipt: Optional[dict] = None) -> ExecutionRun:
        """Persist and strictly verify a successful receipt before completing."""
        with self._lock:
            obj = self._resolve_run(run)
            if obj.status not in ("pending", "running"):
                raise ValueError(f"only pending/running runs can complete; current={obj.status!r}")
            if obj.status == "pending":
                obj.status = "running"
                obj.started_at = obj.started_at or _utc_now()
            try:
                if receipt is not None:
                    self._adopt_receipt(obj, receipt)
                self._validate_run_paths(obj)
                obj.status = "completed"
                obj.finished_at = _utc_now()
                obj.completed_at = obj.finished_at
                obj.error = ""
                obj.receipt_error = ""
                self._derive_and_check_hashes(obj)
                receipt_path = execution_receipts.save_execution_receipt(
                    self.results_dir, obj.to_execution_receipt()
                )
                loaded = execution_receipts.load_successful_receipt(
                    self.results_dir, obj.run_id
                )
                if loaded.get("execution_proof") is not True:
                    missing = loaded.get("missing_hashes") or list(execution_receipts.HASH_FIELDS)
                    raise ValueError("incomplete execution_proof; missing hashes: " + ", ".join(missing))
                self._assert_completed_receipt(obj)
                for name in execution_receipts.HASH_FIELDS:
                    setattr(obj, name, loaded[name])
                obj.receipt_path = receipt_path
                self._set_parent_terminal(obj)
                self._save_or_raise()
                return obj
            except Exception as exc:
                obj.status = "failed"
                obj.finished_at = obj.finished_at or _utc_now()
                obj.completed_at = ""
                obj.error = str(exc)[:2000]
                try:
                    obj.receipt_path = execution_receipts.save_execution_receipt(
                        self.results_dir, obj.to_execution_receipt()
                    )
                except Exception as receipt_exc:
                    obj.receipt_error = str(receipt_exc)[:1000]
                self._set_parent_terminal(obj)
                try:
                    self._save_or_raise()
                finally:
                    raise ValueError(f"run {obj.run_id!r} completion rejected: {exc}") from exc

    def _terminate_run(self, run: Any, status: str, error: str = "",
                       exit_code: Optional[int] = None) -> ExecutionRun:
        with self._lock:
            obj = self._resolve_run(run)
            if obj.status not in ("pending", "running"):
                raise ValueError(f"only pending/running runs can terminate; current={obj.status!r}")
            obj.status = status
            obj.finished_at = _utc_now()
            obj.completed_at = ""
            obj.error = str(error or "")[:2000]
            if exit_code is not None:
                _optional_int(exit_code, "exit_code")
                obj.exit_code = exit_code
            for stage in obj.stages:
                if stage.get("status") == "running":
                    stage["status"] = "failed" if status == "failed" else "cancelled"
            try:
                obj.receipt_path = execution_receipts.save_execution_receipt(
                    self.results_dir, obj.to_execution_receipt()
                )
            except Exception as exc:
                obj.receipt_error = str(exc)[:1000]
            self._set_parent_terminal(obj)
            self._save_or_raise()
            return obj

    def fail_run(self, run: Any, error: str = "", exit_code: Optional[int] = None) -> ExecutionRun:
        return self._terminate_run(run, "failed", error=error, exit_code=exit_code)

    def cancel_run(self, run: Any, error: str = "cancelled",
                   exit_code: Optional[int] = None) -> ExecutionRun:
        return self._terminate_run(run, "cancelled", error=error, exit_code=exit_code)

    def transition_run(self, run: Any, status: str, **kwargs) -> ExecutionRun:
        if status == "running":
            return self.start_run(run)
        if status == "completed":
            return self.complete_run(run, receipt=kwargs.get("receipt"))
        if status == "failed":
            return self.fail_run(run, error=kwargs.get("error", ""),
                                 exit_code=kwargs.get("exit_code"))
        if status == "cancelled":
            return self.cancel_run(run, error=kwargs.get("error", "cancelled"),
                                   exit_code=kwargs.get("exit_code"))
        raise ValueError(f"unsupported run status transition: {status!r}")

    set_run_status = transition_run

    def retry_run(self, run: Any, new_run_id: str = "") -> ExecutionRun:
        with self._lock:
            parent = self._resolve_run(run)
            if parent.status not in ("failed", "cancelled", "interrupted"):
                raise ValueError("only a terminal unsuccessful run can be retried")
            payload = parent.to_dict()
            payload.update({
                "run_id": new_run_id or _new_id("run"),
                "retry_of": parent.run_id,
                "status": "pending",
                "exit_code": None,
                "log": "",
                "artifacts": [],
                "validator_report": {},
                "cost": {},
                "tool_call_ids": [],
                "input_hash": None,
                "code_hash": None,
                "environment_hash": None,
                "output_hash": None,
                "hash_details": {},
                "error": "",
                "receipt_path": "",
                "receipt_error": "",
                "created_at": _utc_now(),
                "started_at": "",
                "finished_at": "",
                "completed_at": "",
                "stages": [{"name": stage["name"], "status": "pending"}
                           for stage in parent.stages],
            })
            child = ExecutionRun.from_dict(payload)
            self.tasks[parent.task_id].status = "pending"
            self.steps[parent.step_id].status = "pending"
            return self.add_run(child)

    retry = retry_run

    def add_evidence(self, item: EvidenceItem, *, save: bool = True) -> EvidenceItem:
        if not isinstance(item, EvidenceItem):
            raise ValueError("item must be an EvidenceItem")
        with self._lock:
            item.evidence_id = item.evidence_id or _new_id("evidence")
            _safe_id(item.evidence_id, "evidence_id")
            if item.evidence_id in self.evidence:
                raise ValueError(f"duplicate evidence_id: {item.evidence_id}")
            run = self.runs.get(item.run_id)
            if run is None:
                raise ValueError(f"evidence references missing run_id: {item.run_id}")
            if item.artifact:
                self._declared_path(item.artifact, "evidence artifact")
                if item.artifact not in run.artifacts:
                    raise ValueError("evidence artifact must be declared by its execution run")
            self.evidence[item.evidence_id] = item
            if save:
                self._save_or_raise()
            return item

    register_evidence = add_evidence

    def create_evidence(self, item: Optional[EvidenceItem] = None, **kwargs) -> EvidenceItem:
        if item is not None and kwargs:
            raise ValueError("pass either item or evidence fields, not both")
        if item is None:
            if not kwargs.get("run_id") and len(self.runs) == 1:
                kwargs["run_id"] = next(iter(self.runs))
            item = EvidenceItem(**kwargs)
        return self.add_evidence(item)

    def _validate_claim_references(self, claim: ResearchClaim) -> None:
        if claim.run_id not in claim.run_ids:
            raise ValueError("claim run_id must be included in run_ids")
        for run_id in claim.run_ids:
            run = self.runs.get(run_id)
            if run is None:
                raise ValueError(f"claim references missing run_id: {run_id}")
            self._assert_completed_receipt(run)
        for evidence_id in claim.evidence_ids:
            item = self.evidence.get(evidence_id)
            if item is None:
                raise ValueError(f"claim references missing evidence_id: {evidence_id}")
            if item.run_id not in claim.run_ids:
                raise ValueError("claim evidence belongs to a run outside claim.run_ids")
        if claim.status == "confirmed":
            unverified = [item for item in
                          (self.evidence[evidence_id] for evidence_id in claim.evidence_ids)
                          if item.validation_status != "verified"]
            if unverified:
                raise ValueError("confirmed claims require verified evidence items")

    def _ledger_evidence(self, claim: ResearchClaim) -> dict:
        runs = [self.runs[run_id] for run_id in claim.run_ids]
        items = [self.evidence[evidence_id] for evidence_id in claim.evidence_ids]
        return {
            "evidence_ids": list(claim.evidence_ids),
            "run_ids": list(claim.run_ids),
            "items": [item.to_dict() for item in items],
            "data": [{
                "run_id": run.run_id,
                "accession": run.data_accession,
                "version": run.data_version,
                "download_url": run.download_url,
                "checksum": run.checksum,
            } for run in runs if run.data_accession or run.download_url],
            "code": [{
                "run_id": run.run_id,
                "tool": run.tool,
                "version": run.tool_version,
                "code_hash": run.code_hash,
            } for run in runs],
            "params": {"runs": {run.run_id: run.to_dict()["params"] for run in runs}},
            "env": {"runs": {run.run_id: run.to_dict()["env"] for run in runs}},
            "artifacts": [artifact for run in runs for artifact in run.artifacts],
            "logs": [{"run_id": run.run_id, "path": run.log} for run in runs if run.log],
        }

    def add_claim(self, claim: ResearchClaim, *, save: bool = True) -> ResearchClaim:
        if not isinstance(claim, ResearchClaim):
            raise ValueError("claim must be a ResearchClaim")
        with self._lock:
            claim.claim_id = claim.claim_id or _new_id("claim")
            _safe_id(claim.claim_id, "claim_id")
            if claim.claim_id in self.claims or claim.claim_id in claim_ledger.load_claims(self.results_dir):
                raise ValueError(f"duplicate claim_id: {claim.claim_id}")
            self._validate_claim_references(claim)
            requested = claim.level_requested or claim.level
            ledger_claim = claim_ledger.add_claim(
                self.results_dir,
                claim.statement,
                level=requested,
                evidence=self._ledger_evidence(claim),
                verifiers=[{"kind": "research_execution", "run_ids": list(claim.run_ids)}],
                cost=claim.cost,
                status=claim.status,
                claim_id=claim.claim_id,
                kind=claim.kind,
                autofill=False,
                source="research_runtime",
            )
            claim.level = ledger_claim["level"]
            claim.level_requested = requested
            claim.cost = copy.deepcopy(ledger_claim.get("cost") or {})
            if ledger_claim.get("level_downgrade_reasons"):
                claim.metadata["level_downgrade_reasons"] = copy.deepcopy(
                    ledger_claim["level_downgrade_reasons"]
                )
            claim.updated_at = ledger_claim.get("updated_at") or _utc_now()
            self.claims[claim.claim_id] = claim
            if save:
                self._save_or_raise()
            return claim

    register_claim = add_claim

    def create_claim(self, claim: Optional[ResearchClaim] = None, **kwargs) -> ResearchClaim:
        if claim is not None and kwargs:
            raise ValueError("pass either claim or claim fields, not both")
        if claim is None:
            if not kwargs.get("run_id") and len(self.runs) == 1:
                kwargs["run_id"] = next(iter(self.runs))
            claim = ResearchClaim(**kwargs)
        return self.add_claim(claim)

    def set_claim_status(self, claim_id: str, status: str) -> ResearchClaim:
        with self._lock:
            claim = self.claims.get(claim_id)
            if claim is None:
                raise KeyError(f"unknown claim_id: {claim_id}")
            candidate = ResearchClaim.from_dict(claim.to_dict())
            candidate.status = status
            candidate.__post_init__()
            self._validate_claim_references(candidate)
            updated = claim_ledger.set_status(self.results_dir, claim_id, status)
            claim.status = updated["status"]
            claim.updated_at = updated.get("updated_at") or _utc_now()
            self._save_or_raise()
            return claim

    def build_manifest(self) -> dict:
        with self._lock:
            for run in self.runs.values():
                if run.status == "completed":
                    self._assert_completed_receipt(run)
            for claim in self.claims.values():
                self._validate_claim_references(claim)
            manifest = copy.deepcopy(self._base_manifest)
            manifest.setdefault("schema", MANIFEST_SCHEMA)
            research = {
                "schema": RESEARCH_RUNTIME_SCHEMA,
                "updated_at": _utc_now(),
                "tasks": [task.to_dict() for task in self.tasks.values()],
                "steps": [step.to_dict() for step in self.steps.values()],
                "runs": [run.to_dict() for run in self.runs.values()],
                "evidence": [item.to_dict() for item in self.evidence.values()],
                "claims": [claim.to_dict() for claim in self.claims.values()],
            }
            manifest["research"] = research
            if len(self.tasks) == 1:
                manifest.setdefault("run_id", self._sole_task().run_id)
            return _json_copy(manifest, "analysis_manifest")

    def save_manifest(self) -> dict:
        """Atomically generate/update analysis_manifest.json, preserving legacy keys."""
        with self._lock:
            # claim_ledger.add_claim() -> sync_to_manifest() and other services
            # update top-level keys (claims/claim_count/ptr_score/...) directly
            # on disk.  Merge the current disk view before writing so an older
            # in-memory snapshot cannot clobber those newer keys.
            try:
                with open(self.manifest_path, "r", encoding="utf-8") as handle:
                    disk = json.load(handle)
            except (OSError, UnicodeError, json.JSONDecodeError):
                disk = None
            if isinstance(disk, dict):
                merged_base = {
                    key: copy.deepcopy(value)
                    for key, value in disk.items() if key != "research"
                }
                for key, value in self._base_manifest.items():
                    merged_base.setdefault(key, copy.deepcopy(value))
                self._base_manifest = merged_base
            manifest = self.build_manifest()
            os.makedirs(self.results_dir, exist_ok=True)
            fd, temporary = tempfile.mkstemp(
                prefix=".analysis-manifest-", suffix=".tmp", dir=self.results_dir
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    json.dump(manifest, handle, ensure_ascii=False, indent=2, allow_nan=False)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.manifest_path)
            except (OSError, TypeError, ValueError) as exc:
                raise ValueError(f"failed to save analysis manifest: {exc}") from exc
            finally:
                if os.path.exists(temporary):
                    try:
                        os.unlink(temporary)
                    except OSError:
                        pass
            self._base_manifest = {
                key: copy.deepcopy(value) for key, value in manifest.items() if key != "research"
            }
            return manifest


__all__ = [
    "CLAIM_LEVELS",
    "CLAIM_STATUSES",
    "EVIDENCE_VALIDATION_STATUSES",
    "EvidenceItem",
    "ExecutionRun",
    "PlanStep",
    "RESEARCH_RUNTIME_SCHEMA",
    "ResearchClaim",
    "ResearchRuntime",
    "ResearchTask",
    "RUN_STATUSES",
]
