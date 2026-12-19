# -*- coding: utf-8 -*-
"""Fail-closed migration for historical claims with unresolved DOIs.

The old evidence gate treated ``doi_resolved=None`` (including an omitted
value) as compatible with a verified source.  This tool repairs only claims
that still show that historical promotion: L1+ and/or verified/eligible flags.
Claims already at L0 with no promoted flags, and claims whose DOI resolution is
true, are left byte-for-byte alone.

Supported storage is deliberately narrow:

* JSON/YAML documents with top-level ``claims`` or ``biology.conclusions``;
* a single structured claim, or a list of structured claims;
* Markdown YAML front matter containing one of those structures.

Markdown bodies and legacy free-text YAML ``content`` are never scanned or
rewritten.  The default mode is dry-run.  ``--apply`` requires a caller-chosen
``--backup-dir``; each changed file is backed up under its root-relative path
before an atomic same-directory replacement.
"""
from __future__ import annotations

import argparse
import codecs
import copy
import json
import math
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from memomics.bio_tools import evidence_chain as ec  # noqa: E402

DEFAULT_ROOT = REPO_ROOT / "memomics" / "knowledge_base"
SUPPORTED_SUFFIXES = {".json", ".yaml", ".yml", ".md"}
GATE_FIELDS = (
    "evidence_level",
    "evidence_status",
    "status_reason",
    "source_verified",
    "verification",
    "review_required",
    "kb_eligible",
    "level_cap_reason",
)
REPORT_SCHEMA = "memomics.doi_gate_migration.v1"


class SkipFile(ValueError):
    """A file has no safely writable structured representation."""


class SkipRecord(ValueError):
    """One structured item is not safe to normalize."""


def _is_within(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _newline_for(text: str) -> str:
    if "\r\n" in text and text.count("\n") == text.count("\r\n"):
        return "\r\n"
    return "\n"


def _with_newline(text: str, newline: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return normalized.replace("\n", newline) if newline != "\n" else normalized


def _reject_json_constant(value: str):
    raise ValueError(f"non-finite JSON number: {value}")


def _markdown_parts(text: str) -> dict:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n").rstrip() != "---":
        raise SkipFile("markdown_without_front_matter")
    closing = None
    for index in range(1, len(lines)):
        if lines[index].rstrip("\r\n").rstrip() in ("---", "..."):
            closing = index
            break
    if closing is None:
        raise SkipFile("invalid_markdown_front_matter")
    front = "".join(lines[1:closing])
    try:
        data = yaml.safe_load(front)
    except Exception as exc:
        raise SkipFile(f"invalid_markdown_front_matter: {exc}") from exc
    return {
        "data": {} if data is None else data,
        "opening": lines[0],
        "closing": lines[closing],
        "body": "".join(lines[closing + 1:]),
    }


def _parse_file(path: Path) -> tuple[dict, bytes]:
    raw = path.read_bytes()
    bom = raw.startswith(codecs.BOM_UTF8)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SkipFile(f"invalid_utf8: {exc}") from exc
    parsed = {
        "format": path.suffix.lower(),
        "newline": _newline_for(text),
        "had_final_newline": text.endswith(("\n", "\r")),
        "bom": bom,
    }
    try:
        if parsed["format"] == ".json":
            parsed["data"] = json.loads(text, parse_constant=_reject_json_constant)
        elif parsed["format"] in (".yaml", ".yml"):
            parsed["data"] = yaml.safe_load(text)
        elif parsed["format"] == ".md":
            parsed["markdown"] = _markdown_parts(text)
            parsed["data"] = parsed["markdown"]["data"]
        else:
            raise SkipFile("unsupported_extension")
    except SkipFile:
        raise
    except Exception as exc:
        reason = "invalid_json" if parsed["format"] == ".json" else "invalid_yaml"
        raise SkipFile(f"{reason}: {exc}") from exc
    return parsed, raw


def _render_file(parsed: dict, data) -> bytes:
    fmt = parsed["format"]
    if fmt == ".json":
        rendered = json.dumps(data, ensure_ascii=False, indent=2,
                              allow_nan=False) + "\n"
        json.loads(rendered, parse_constant=_reject_json_constant)
    elif fmt in (".yaml", ".yml"):
        rendered = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        if yaml.safe_load(rendered) != data:
            raise ValueError("YAML round-trip validation failed")
    elif fmt == ".md":
        front = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        if yaml.safe_load(front) != data:
            raise ValueError("Markdown front-matter round-trip validation failed")
        md = parsed["markdown"]
        front = _with_newline(front, parsed["newline"])
        rendered = md["opening"] + front + md["closing"] + md["body"]
        # The body, delimiters, and their original newlines remain untouched.
        encoded = rendered.encode("utf-8")
        return (codecs.BOM_UTF8 if parsed["bom"] else b"") + encoded
    else:
        raise ValueError(f"unsupported render format: {fmt}")

    rendered = _with_newline(rendered, parsed["newline"])
    if not parsed["had_final_newline"]:
        rendered = rendered.rstrip("\r\n")
    encoded = rendered.encode("utf-8")
    return (codecs.BOM_UTF8 if parsed["bom"] else b"") + encoded


def _looks_like_claim(raw) -> bool:
    if not isinstance(raw, dict):
        return False
    if any(key in raw for key in (
            "source_verified", "verification", "kb_eligible", "evidence_status")):
        return True
    return (any(key in raw for key in ("evidence_level", "level"))
            and any(key in raw for key in ("source", "text", "claim", "conclusion")))


def _doi_state(raw: dict):
    verification = raw.get("verification")
    if verification is None:
        verification = {}
    if not isinstance(verification, dict):
        raise SkipRecord("unsupported_verification")
    if "doi_resolved" not in verification:
        return "missing"
    value = verification.get("doi_resolved")
    if ec._is_true(value):
        return None
    if value is not None and not isinstance(value, (bool, str, int, float)):
        raise SkipRecord("invalid_doi_resolved")
    return "none" if value is None else "false"


def _has_historical_promotion(raw: dict) -> bool:
    verification = raw.get("verification")
    if not isinstance(verification, dict):
        verification = {}
    promoted_level = any(
        ec.normalize_level(raw.get(key)) != "L0"
        for key in ("evidence_level", "level") if raw.get(key) is not None
    )
    return bool(
        promoted_level
        or ec._is_true(raw.get("source_verified"))
        or ec._is_true(verification.get("verified"))
        or ec._is_true(raw.get("kb_eligible"))
    )


def _report_value(value):
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    return repr(value)[:200]


def _claim_snapshot(raw: dict) -> dict:
    verification = raw.get("verification")
    if not isinstance(verification, dict):
        verification = {}
    return {
        "evidence_level": _report_value(
            raw.get("evidence_level", raw.get("level"))),
        "source_verified": _report_value(raw.get("source_verified")),
        "verification_verified": _report_value(verification.get("verified")),
        "doi_resolved": _report_value(verification.get("doi_resolved")),
        "kb_eligible": _report_value(raw.get("kb_eligible")),
        "review_required": _report_value(raw.get("review_required")),
        "evidence_status": _report_value(raw.get("evidence_status")),
    }


def _transform_claim(raw: dict, location: str):
    if not _looks_like_claim(raw):
        return None, None
    state = _doi_state(raw)
    if state is None or not _has_historical_promotion(raw):
        return None, None

    normalized = ec.normalize_conclusion(copy.deepcopy(raw))
    if not (
            normalized["source_verified"] is False
            and normalized["verification"]["verified"] is False
            and normalized["verification"]["doi_resolved"] in (None, False)
            and normalized["evidence_level"] == "L0"
            and normalized["kb_eligible"] is False):
        raise SkipRecord("normalize_gate_invariant_failed")

    updated = copy.deepcopy(raw)
    for key in GATE_FIELDS:
        updated[key] = copy.deepcopy(normalized[key])
    if "level" in updated:
        updated["level"] = "L0"
    detail = {
        "location": location,
        "id": _report_value(raw.get("id")),
        "doi_resolved_state": state,
        "before": _claim_snapshot(raw),
        "after": _claim_snapshot(updated),
    }
    return updated, detail


def _transform_claim_list(items: list, prefix: str, changes: list,
                          skipped_records: list) -> bool:
    changed = False
    for index, raw in enumerate(items):
        location = f"{prefix}[{index}]"
        if not isinstance(raw, dict):
            skipped_records.append({"location": location,
                                    "reason": "non_object_claim"})
            continue
        try:
            updated, detail = _transform_claim(raw, location)
        except SkipRecord as exc:
            skipped_records.append({"location": location, "reason": str(exc)})
            continue
        if updated is not None:
            items[index] = updated
            changes.append(detail)
            changed = True
    return changed


def _refresh_evidence_chain(document) -> None:
    if not isinstance(document, dict) or not isinstance(document.get("evidence_chain"), dict):
        return
    biology = None
    if isinstance(document.get("claims"), list):
        biology = {
            "conclusions": document["claims"],
            "markers": document.get("markers") or [],
            "wet_lab": document.get("wet_lab") or [],
            "organoids": document.get("organoids") or [],
        }
    elif isinstance(document.get("biology"), dict) \
            and isinstance(document["biology"].get("conclusions"), list):
        biology = document["biology"]
    if biology is None:
        return
    stats = ec.evidence_chain_stats({"biology": biology})
    chain = copy.deepcopy(document["evidence_chain"])
    chain.update(stats)
    document["evidence_chain"] = chain


def _transform_document(data):
    document = copy.deepcopy(data)
    changes, skipped_records = [], []
    records_scanned = 0

    if isinstance(document, list):
        records_scanned = len(document)
        _transform_claim_list(document, "$", changes, skipped_records)
    elif isinstance(document, dict):
        if "claims" in document:
            if not isinstance(document["claims"], list):
                raise SkipFile("invalid_claims_container")
            records_scanned += len(document["claims"])
            _transform_claim_list(document["claims"], "claims", changes,
                                  skipped_records)
        biology = document.get("biology")
        if isinstance(biology, dict) and "conclusions" in biology:
            if not isinstance(biology["conclusions"], list):
                raise SkipFile("invalid_conclusions_container")
            records_scanned += len(biology["conclusions"])
            _transform_claim_list(biology["conclusions"], "biology.conclusions",
                                  changes, skipped_records)
        if _looks_like_claim(document):
            try:
                updated, detail = _transform_claim(document, "$")
            except SkipRecord as exc:
                skipped_records.append({"location": "$", "reason": str(exc)})
            else:
                records_scanned += 1
                if updated is not None:
                    document = updated
                    changes.append(detail)
    else:
        raise SkipFile("unsupported_document_root")

    if changes:
        _refresh_evidence_chain(document)
    return document, changes, records_scanned, skipped_records


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                     dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _backup_file(path: Path, backup_path: Path, original: bytes) -> None:
    if backup_path.exists():
        if backup_path.is_file() and backup_path.read_bytes() == original:
            return
        raise FileExistsError("backup exists with different content")
    _atomic_write(backup_path, original)
    try:
        shutil.copystat(path, backup_path)
    except OSError:
        # The byte-for-byte backup is already complete; metadata is best-effort.
        pass


def _iter_files(root: Path, excluded_dirs: list[Path], excluded_files: set[Path]):
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(directory)
        kept = []
        for name in sorted(dirnames):
            candidate = current / name
            if candidate.is_symlink():
                continue
            resolved = candidate.resolve()
            if any(_is_within(resolved, excluded) for excluded in excluded_dirs):
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            path = current / name
            if path.resolve() in excluded_files:
                continue
            yield path


def migrate(root, apply: bool = False, backup_dir=None, report_path=None) -> dict:
    """Scan *root* and return a JSON-serializable migration report."""
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"root is not a directory: {root}")
    backup = Path(backup_dir).expanduser().resolve() if backup_dir else None
    if apply and backup is None:
        raise ValueError("--apply requires --backup-dir")
    if backup is not None and _is_within(root, backup):
        raise ValueError("backup_dir must not contain the migration root")
    if backup is not None and backup.exists() and not backup.is_dir():
        raise ValueError(f"backup_dir is not a directory: {backup}")

    report_path = Path(report_path).expanduser().resolve() if report_path else None
    excluded_dirs = [backup] if backup is not None and _is_within(backup, root) else []
    excluded_files = {report_path} if report_path is not None else set()
    report = {
        "schema": REPORT_SCHEMA,
        "mode": "apply" if apply else "dry-run",
        "root": str(root),
        "backup_dir": str(backup) if backup is not None else None,
        "summary": {
            "files_seen": 0,
            "supported_files": 0,
            "unchanged_files": 0,
            "skipped_files": 0,
            "targeted_files": 0,
            "targeted_records": 0,
            "applied_files": 0,
            "applied_records": 0,
            "records_scanned": 0,
            "records_skipped": 0,
            "errors": 0,
        },
        "changes": [],
        "skipped": [],
        "skipped_records": [],
    }
    summary = report["summary"]

    def skip(path: Path, reason: str, error: bool = False) -> None:
        summary["skipped_files"] += 1
        if error:
            summary["errors"] += 1
        item = {"path": str(path), "reason": reason}
        try:
            item["relative_path"] = path.relative_to(root).as_posix()
        except ValueError:
            pass
        report["skipped"].append(item)

    for path in _iter_files(root, excluded_dirs, excluded_files):
        summary["files_seen"] += 1
        if path.is_symlink():
            skip(path, "symlink_file")
            continue
        if path.suffix.lower() not in SUPPORTED_SUFFIXES:
            skip(path, "unsupported_extension")
            continue
        try:
            parsed, original = _parse_file(path)
            transformed, changes, scanned, record_skips = _transform_document(parsed["data"])
            rendered = _render_file(parsed, transformed) if changes else original
        except (OSError, ValueError) as exc:
            skip(path, str(exc))
            continue

        summary["supported_files"] += 1
        summary["records_scanned"] += scanned
        summary["records_skipped"] += len(record_skips)
        for item in record_skips:
            report["skipped_records"].append({"path": str(path), **item})
        if not changes:
            summary["unchanged_files"] += 1
            continue

        relative = path.relative_to(root)
        summary["targeted_files"] += 1
        summary["targeted_records"] += len(changes)
        change = {
            "path": str(path),
            "relative_path": relative.as_posix(),
            "status": "would_change",
            "records": changes,
        }
        report["changes"].append(change)
        if not apply:
            continue

        backup_path = backup / relative
        try:
            # Optimistic checks avoid replacing a file changed after it was read.
            if path.read_bytes() != original:
                raise RuntimeError("concurrent_modification_before_backup")
            _backup_file(path, backup_path, original)
            change["backup"] = str(backup_path)
            if path.read_bytes() != original:
                raise RuntimeError("concurrent_modification_before_write")
            _atomic_write(path, rendered)
        except (OSError, RuntimeError, ValueError) as exc:
            change["status"] = "error"
            change["error"] = str(exc)
            skip(path, f"apply_failed: {exc}", error=True)
            continue
        change["status"] = "applied"
        summary["applied_files"] += 1
        summary["applied_records"] += len(changes)

    if report_path is not None:
        payload = json.dumps(report, ensure_ascii=False, indent=2,
                             allow_nan=False) + "\n"
        _atomic_write(report_path, payload.encode("utf-8"))
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(DEFAULT_ROOT),
                        help="directory to scan (default: memomics/knowledge_base)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true",
                      help="write changes; requires --backup-dir")
    mode.add_argument("--dry-run", action="store_true",
                      help="report only (the default)")
    parser.add_argument("--backup-dir",
                        help="caller-chosen backup root; required with --apply")
    parser.add_argument("--report", help="write the full JSON report to this path")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.apply and not args.backup_dir:
        parser.error("--apply requires --backup-dir")
    try:
        report = migrate(args.root, apply=args.apply,
                         backup_dir=args.backup_dir, report_path=args.report)
    except ValueError as exc:
        parser.error(str(exc))
    except OSError as exc:
        print(f"migration report/write error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if report["summary"]["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
