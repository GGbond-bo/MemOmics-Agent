# -*- coding: utf-8 -*-
"""Versioned scientific validation reports and executable rerun comparison.

Reports are JSON documents inside one results directory.  Claim ledgers should
load them through :func:`load_validation_evidence` instead of trusting inline
``passed``/``checks`` dictionaries supplied by a caller.

The generic loader also understands ``memomics.validator_report.v1`` so completion
gates can reuse this module without changing their existing on-disk protocol.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import tempfile
from datetime import datetime, timezone
from numbers import Real
from typing import Any


REPORT_SCHEMAS = {
    "comparison": "memomics.comparison_report.v1",
    "statistical_gate": "memomics.statistical_gate_report.v1",
    "holdout": "memomics.holdout_report.v1",
    "validator": "memomics.validator_report.v1",
}
DEFAULT_REPORT_PATHS = {
    "comparison": os.path.join("claims", "validation", "comparison_report.v1.json"),
    "statistical_gate": os.path.join("claims", "validation", "statistical_gate_report.v1.json"),
    "holdout": os.path.join("claims", "validation", "holdout_report.v1.json"),
    "validator": os.path.join("claims", "validator_report.json"),
}
REQUIRED_CHECKS = {
    "comparison": ("outputs_compared",),
    "statistical_gate": ("fdr", "multiple_testing", "effect_size", "direction_consistent"),
    "holdout": ("dataset_distinct", "direction_consistent"),
    "validator": (),
}
_COMPARISON_CONSISTENCY_CHECKS = {
    "exact_output_hash", "numeric_consistent", "direction_consistent",
}


def _results_root(results_dir: Any) -> str:
    try:
        value = os.fspath(results_dir)
    except TypeError as exc:
        raise ValueError("results_dir must be a non-empty filesystem path") from exc
    if not isinstance(value, str) or not value.strip():
        raise ValueError("results_dir must be a non-empty filesystem path")
    return os.path.abspath(value)


def _kind_for_schema(schema: Any) -> str:
    for kind, expected in REPORT_SCHEMAS.items():
        if schema == expected:
            return kind
    return ""


def _report_location(results_dir: Any, report_path: Any = "", kind: str = "") -> tuple:
    root = _results_root(results_dir)
    if not report_path:
        if kind not in DEFAULT_REPORT_PATHS:
            raise ValueError("report_path is required when report kind is not specified")
        report_path = DEFAULT_REPORT_PATHS[kind]
    try:
        value = os.fspath(report_path)
    except TypeError as exc:
        raise ValueError("validation report path must be a filesystem path") from exc
    if not isinstance(value, str) or not value.strip():
        raise ValueError("validation report path must be non-empty")
    candidate = value if os.path.isabs(value) else os.path.join(root, value)
    absolute = os.path.abspath(candidate)
    real_root = os.path.realpath(root)
    real_path = os.path.realpath(absolute)
    try:
        inside = os.path.commonpath((real_root, real_path)) == real_root
    except ValueError:
        inside = False
    if not inside:
        raise ValueError("validation report must be inside results_dir")
    relative = os.path.relpath(absolute, root).replace("\\", "/")
    return absolute, relative


def _run_ids(value: Any, *, field: str = "run_ids") -> list:
    if not isinstance(value, list) or not value:
        raise ValueError(f"validation report {field} must be a non-empty list")
    if any(not isinstance(item, str) or not item.strip() or item != item.strip() for item in value):
        raise ValueError(f"validation report {field} must contain trimmed non-empty strings")
    if len(set(value)) != len(value):
        raise ValueError(f"validation report {field} must not contain duplicates")
    return list(value)


def _same_run_ids(actual: Any, expected: Any, *, field: str = "run_ids") -> None:
    left = _run_ids(actual, field=field)
    right = _run_ids(expected, field=f"expected {field}")
    if len(left) != len(right) or set(left) != set(right):
        raise ValueError(
            f"validation report {field} do not match execution receipts: "
            f"report={left!r}, expected={right!r}"
        )


def _check_ok(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, dict) and isinstance(value.get("ok"), bool):
        return value["ok"]
    return False


def _validate_checks(report: dict, kind: str, required_checks: tuple, require_passed: bool) -> None:
    checks = report.get("checks")
    if not isinstance(checks, dict) or not checks:
        raise ValueError("validation report checks must be a non-empty object")
    for name, value in checks.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("validation report check names must be non-empty strings")
        if not isinstance(value, bool) and not (
                isinstance(value, dict) and isinstance(value.get("ok"), bool)):
            raise ValueError(f"validation report check {name!r} must be boolean or {{'ok': boolean}}")
        if require_passed and not _check_ok(value):
            raise ValueError(f"validation report check {name!r} did not pass")
    required = tuple(required_checks) + tuple(
        name for name in REQUIRED_CHECKS.get(kind, ()) if name not in required_checks
    )
    missing = [name for name in required if name not in checks]
    if missing:
        raise ValueError("validation report missing required checks: " + ", ".join(missing))
    if kind == "comparison" and require_passed:
        if not any(_check_ok(checks.get(name)) for name in _COMPARISON_CONSISTENCY_CHECKS):
            raise ValueError(
                "comparison report requires exact_output_hash, numeric_consistent, "
                "or direction_consistent"
            )


def _validate_report_shape(
        report: Any,
        *,
        kind: str,
        expected_schema: str = "",
        expected_run_ids: Any = None,
        required_checks: tuple = (),
        require_passed: bool) -> None:
    if not isinstance(report, dict):
        raise ValueError("validation report must be a JSON object")
    schema = report.get("schema")
    inferred = _kind_for_schema(schema)
    if not inferred:
        raise ValueError(f"unsupported validation report schema: {schema!r}")
    if kind and inferred != kind:
        raise ValueError(f"validation report schema {schema!r} does not match kind {kind!r}")
    kind = kind or inferred
    if expected_schema and schema != expected_schema:
        raise ValueError(f"validation report schema must be {expected_schema!r}")
    if not isinstance(report.get("passed"), bool):
        raise ValueError("validation report passed must be a boolean")
    if require_passed and report.get("passed") is not True:
        raise ValueError("validation report did not pass")

    if kind == "validator" and "run_ids" not in report:
        run_id = report.get("run_id")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("validator report run_id must be a non-empty string")
        if expected_run_ids is not None:
            _same_run_ids([run_id], expected_run_ids, field="run_id")
    else:
        _run_ids(report.get("run_ids"))
        if expected_run_ids is not None:
            _same_run_ids(report.get("run_ids"), expected_run_ids)
    _validate_checks(report, kind, tuple(required_checks), require_passed)


def _read_report(results_dir: Any, report_path: Any, kind: str) -> tuple:
    absolute, relative = _report_location(results_dir, report_path, kind)
    try:
        with open(absolute, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        raise ValueError(f"failed to read validation report {relative}: {exc}") from exc
    try:
        report = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid validation report JSON {relative}: {exc}") from exc
    reference = {
        "path": relative,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "schema": report.get("schema") if isinstance(report, dict) else None,
    }
    if isinstance(report, dict):
        if isinstance(report.get("run_ids"), list):
            reference["run_ids"] = list(report["run_ids"])
        elif report.get("run_id"):
            reference["run_id"] = report.get("run_id")
    return report, reference


def load_validation_evidence(
        results_dir: str,
        report_path: str = "",
        *,
        kind: str = "",
        expected_schema: str = "",
        expected_run_ids: list = None,
        required_checks: tuple = (),
        require_passed: bool = True) -> tuple:
    """Load and validate one report, returning ``(report, immutable-reference)``.

    The reference contains the results-relative path and SHA-256 of the exact
    bytes validated.  Scientific reports require versioned schemas, run IDs and
    structured checks; an inline caller dictionary is never accepted here.
    """
    if kind and kind not in REPORT_SCHEMAS:
        raise ValueError(f"unknown validation report kind: {kind!r}")
    if expected_schema:
        inferred = _kind_for_schema(expected_schema)
        if not inferred or (kind and inferred != kind):
            raise ValueError(f"unexpected validation report schema: {expected_schema!r}")
        kind = kind or inferred
    report, reference = _read_report(results_dir, report_path, kind)
    inferred = _kind_for_schema(report.get("schema") if isinstance(report, dict) else None)
    if kind and inferred != kind:
        raise ValueError(f"validation report schema does not match {kind!r}")
    kind = kind or inferred
    _validate_report_shape(
        report,
        kind=kind,
        expected_schema=expected_schema,
        expected_run_ids=expected_run_ids,
        required_checks=required_checks,
        require_passed=require_passed,
    )
    reference["passed"] = report["passed"]
    return report, reference


def load_validation_report(results_dir: str, report_path: str = "", **kwargs) -> dict:
    """Public dictionary-only wrapper around :func:`load_validation_evidence`."""
    report, _ = load_validation_evidence(results_dir, report_path, **kwargs)
    return report


def save_validation_report(
        results_dir: str,
        report: dict,
        report_path: str = "",
        *,
        kind: str = "") -> str:
    """Validate and atomically persist a report; return its absolute path.

    Failed reports may be saved for audit.  Consumers use ``require_passed=True``
    by default and therefore cannot use them as upgrade evidence.
    """
    if not isinstance(report, dict):
        raise ValueError("validation report must be a JSON object")
    inferred = _kind_for_schema(report.get("schema"))
    if not inferred:
        raise ValueError(f"unsupported validation report schema: {report.get('schema')!r}")
    if kind and kind != inferred:
        raise ValueError("report kind and schema disagree")
    kind = inferred
    _validate_report_shape(
        report,
        kind=kind,
        required_checks=(),
        require_passed=False,
    )
    absolute, _ = _report_location(results_dir, report_path, kind)
    directory = os.path.dirname(absolute)
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".scientific-report-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, absolute)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"failed to save validation report: {exc}") from exc
    finally:
        if os.path.exists(temporary):
            try:
                os.unlink(temporary)
            except OSError:
                pass
    return absolute


def _metric_map(receipt: dict) -> dict:
    params = receipt.get("params") if isinstance(receipt.get("params"), dict) else {}
    for container in (receipt.get("metrics"), params.get("metrics"), params.get("results")):
        if isinstance(container, dict):
            return {
                str(key): value for key, value in container.items()
                if isinstance(value, Real) and not isinstance(value, bool)
                and math.isfinite(float(value))
            }
    return {}


def compare_execution_receipts(
        results_dir: str,
        run_ids: list,
        report_path: str = "",
        *,
        metrics: list = None,
        relative_tolerance: float = 1e-9,
        absolute_tolerance: float = 0.0) -> dict:
    """Generate a comparison report from real receipts and recorded numeric metrics.

    Identical output hashes pass directly.  Different hashes require common
    finite numeric metrics in each receipt's ``metrics`` or ``params.metrics``;
    either tolerance-based numeric agreement or a common non-zero direction can
    pass.  Missing metrics produce an auditable failed report, never an implied
    agreement.
    """
    from memomics.bio_tools.execution_receipts import load_successful_receipt

    ids = _run_ids(run_ids, field="run_ids")
    if len(ids) < 2:
        raise ValueError("comparison requires at least two distinct run_ids")
    if not math.isfinite(relative_tolerance) or relative_tolerance < 0:
        raise ValueError("relative_tolerance must be finite and non-negative")
    if not math.isfinite(absolute_tolerance) or absolute_tolerance < 0:
        raise ValueError("absolute_tolerance must be finite and non-negative")
    receipts = [load_successful_receipt(results_dir, run_id) for run_id in ids]
    if any(receipt.get("execution_proof") is not True for receipt in receipts):
        raise ValueError("comparison receipts require complete execution hashes")

    hashes = {receipt["run_id"]: receipt["output_hash"] for receipt in receipts}
    exact = len(set(hashes.values())) == 1
    maps = {receipt["run_id"]: _metric_map(receipt) for receipt in receipts}
    if metrics is not None and (
            not isinstance(metrics, list)
            or any(not isinstance(name, str) or not name.strip() for name in metrics)):
        raise ValueError("metrics must be a list of non-empty names")
    names = list(dict.fromkeys(metrics or []))
    if not names:
        common = set.intersection(*(set(values) for values in maps.values())) if maps else set()
        names = sorted(common)
    missing = {
        run_id: [name for name in names if name not in maps[run_id]]
        for run_id in ids if any(name not in maps[run_id] for name in names)
    }
    if missing:
        raise ValueError(f"comparison metrics missing from receipts: {missing!r}")

    numeric_ok = bool(names)
    direction_ok = bool(names)
    for name in names:
        values = [float(maps[run_id][name]) for run_id in ids]
        numeric_ok = numeric_ok and all(
            math.isclose(value, values[0], rel_tol=relative_tolerance, abs_tol=absolute_tolerance)
            for value in values[1:]
        )
        direction_ok = direction_ok and (all(value > 0 for value in values)
                                         or all(value < 0 for value in values))
    passed = exact or numeric_ok or direction_ok
    checks = {"outputs_compared": True}
    if exact:
        checks["exact_output_hash"] = True
    elif passed:
        # Only successful assertions belong in a passing report's checks.
        if numeric_ok:
            checks["numeric_consistent"] = True
        if direction_ok:
            checks["direction_consistent"] = True
    else:
        checks.update({"numeric_consistent": False, "direction_consistent": False})
    report = {
        "schema": REPORT_SCHEMAS["comparison"],
        "run_ids": ids,
        "passed": passed,
        "checks": checks,
        "output_hashes": hashes,
        "comparison": {
            "metrics": {run_id: {name: maps[run_id][name] for name in names} for run_id in ids},
            "relative_tolerance": relative_tolerance,
            "absolute_tolerance": absolute_tolerance,
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    absolute, _ = _report_location(results_dir, report_path, "comparison")
    report["report_path"] = os.path.relpath(absolute, _results_root(results_dir)).replace("\\", "/")
    save_validation_report(results_dir, report, report_path, kind="comparison")
    return report


def main(argv=None) -> int:
    """CLI for executable comparisons and independent report validation."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    compare = subparsers.add_parser("compare", help="compare real execution receipts")
    compare.add_argument("--results-dir", required=True)
    compare.add_argument("--run-ids", nargs="+", required=True)
    compare.add_argument("--report-path", default="")
    compare.add_argument("--metric", action="append", dest="metrics")
    compare.add_argument("--relative-tolerance", type=float, default=1e-9)
    compare.add_argument("--absolute-tolerance", type=float, default=0.0)
    validate = subparsers.add_parser("validate", help="validate a versioned report")
    validate.add_argument("--results-dir", required=True)
    validate.add_argument("--report-path", required=True)
    validate.add_argument("--kind", choices=sorted(REPORT_SCHEMAS), required=True)
    validate.add_argument("--run-ids", nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.command == "compare":
            report = compare_execution_receipts(
                args.results_dir,
                args.run_ids,
                args.report_path,
                metrics=args.metrics,
                relative_tolerance=args.relative_tolerance,
                absolute_tolerance=args.absolute_tolerance,
            )
            print(json.dumps({"ok": report["passed"], "report": report}, ensure_ascii=False, indent=2))
            return 0 if report["passed"] else 2
        report, reference = load_validation_evidence(
            args.results_dir,
            args.report_path,
            kind=args.kind,
            expected_run_ids=args.run_ids,
        )
        print(json.dumps({"ok": True, "report": report, "reference": reference},
                         ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2


__all__ = [
    "DEFAULT_REPORT_PATHS",
    "REPORT_SCHEMAS",
    "REQUIRED_CHECKS",
    "compare_execution_receipts",
    "load_validation_evidence",
    "load_validation_report",
    "save_validation_report",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
