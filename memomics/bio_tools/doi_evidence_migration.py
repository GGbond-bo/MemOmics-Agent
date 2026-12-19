# -*- coding: utf-8 -*-
"""Migration for historical literature evidence promoted without DOI proof.

Under kb-evidence-v3 an L1+ claim requires ``verification.doi_resolved is True``.
Older extractions were written while DOI verification was disabled by default,
so their stored claims carry L1/L2/L3 (and summaries count them) while
``doi_resolved`` is absent or None.

This tool migrates three persisted artifacts and nothing else:

1. JSON documents with ``knowledge.biology.conclusions`` (for example
   ``papers/.pdf_index.json``): suspicious claims become L0 / unverified.
2. Knowledge-base YAML entries with ``evidence_chain.level_distribution``:
   counts for L1..L3 are moved to L0 and the original distribution is kept
   under ``pre_migration_level_distribution``.  YAML entries do not persist
   claim-level quotes, so all counted L1+ levels are downgraded.
3. Human-readable knowledge Markdown: ``- **[L1..L3]**`` lines become L0 with a
   migration note, and the per-paper distribution line is rewritten.

Default mode is a dry run.  ``--apply`` requires ``--backup-dir`` and copies
every file before its atomic replacement.  A second run is a no-op.
"""
from __future__ import annotations

import argparse
import copy
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile

try:
    import yaml
except Exception:  # pragma: no cover - PyYAML is present in the runtime
    yaml = None

MIGRATION_DATE = "2026-12-19"
MIGRATION_TAG = "doi-unverified-downgrade-" + MIGRATION_DATE
UPGRADED_LEVELS = ("L1", "L2", "L3")
_CLAIM_FIELDS = ("evidence_level", "source_verified", "verification",
                 "review_required", "kb_eligible", "evidence_status",
                 "level_cap_reason")
_MD_MATERIAL = re.compile(r"^(\s*-\s*)\*\*\[L([123])\]\*\*(.*)$")
_MD_DIST = re.compile(
    r"^>\s*本篇证据分布[：:]\s*L3×(\d+)\s*·\s*L2×(\d+)\s*·\s*L1×(\d+)\s*·\s*L0×(\d+)（最高\s*L\d+）\s*$"
)
_MD_HEADER_NOTE = (
    "> ⚠️ 历史证据等级迁移（" + MIGRATION_DATE + "）：原 L1–L3 标注未附 DOI 核实证据，"
    "已统一降为 L0 待复核。"
)


# ---------------------------------------------------------------- utilities

def _now() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_text(path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    fd, temp_path = tempfile.mkstemp(prefix=".doi-evidence-migration-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def _safe_relative(path: str, root: str) -> str:
    rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    if rel.startswith("..") or os.path.isabs(rel):
        raise ValueError(f"path escapes root: {path}")
    return rel


def _backup_file(path: str, root: str, backup_dir: str, root_index: int) -> str:
    root_name = "%02d_%s" % (root_index, os.path.basename(os.path.normpath(root)) or "root")
    target = os.path.join(os.path.abspath(backup_dir), root_name,
                          _safe_relative(path, root))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copy2(path, target)
    return target


# ---------------------------------------------------------------- claims (JSON)

def _migrate_claim(claim: dict, stats: dict) -> bool:
    """Downgrade one claim dict when DOI verification is not explicitly True."""
    if not isinstance(claim, dict):
        return False
    level = str(claim.get("evidence_level") or claim.get("level") or "").strip().upper()
    verification = claim.get("verification") if isinstance(claim.get("verification"), dict) else {}
    resolved = verification.get("doi_resolved", None)
    if resolved is True:
        return False
    verified_flag = (claim.get("source_verified") is True
                     or verification.get("verified") is True)
    level_upgraded = level in UPGRADED_LEVELS
    if not (level_upgraded or verified_flag):
        return False

    stats["json_claims_downgraded"] += 1
    old_level = level or "missing"
    before = {
        "evidence_level": claim.get("evidence_level"),
        "source_verified": claim.get("source_verified"),
        "verified": verification.get("verified"),
        "kb_eligible": claim.get("kb_eligible"),
    }
    verification = dict(verification)
    verification["verified"] = False
    verification["doi_resolved"] = resolved if resolved in (True, False) else None
    claim["verification"] = verification
    claim["evidence_level"] = "L0"
    claim["source_verified"] = False
    claim["review_required"] = True
    claim["kb_eligible"] = False
    claim["evidence_status"] = "unverified"
    reason = ("历史迁移：DOI 未核实（doi_resolved≠True），原 %s 降为 L0 待复核"
              % old_level)
    claim["level_cap_reason"] = reason
    claim["migration"] = {
        "id": MIGRATION_TAG,
        "at": _now(),
        "from": old_level,
        "to": "L0",
        "reason": "doi_resolved_not_true",
    }
    claim.setdefault("migration_history", []).append({
        "id": MIGRATION_TAG, "at": _now(), "before": before,
    })
    return True


def _recompute_chain_summary(doc: dict, stats: dict) -> bool:
    chain = doc.get("evidence_chain")
    if not isinstance(chain, dict):
        return False
    dist = chain.get("level_distribution")
    if not isinstance(dist, dict):
        return False
    if chain.get("migration_id") == MIGRATION_TAG:
        return False
    counts = {}
    for key in ("L0", "L1", "L2", "L3"):
        try:
            counts[key] = int(dist.get(key) or 0)
        except (TypeError, ValueError):
            counts[key] = 0
    if not any(counts[key] > 0 for key in UPGRADED_LEVELS):
        return False
    chain["pre_migration_level_distribution"] = copy.deepcopy(dist)
    chain["level_distribution"] = {"L0": sum(counts.values()), "L1": 0, "L2": 0, "L3": 0}
    chain["max_level"] = "L0"
    chain["needs_reverification"] = True
    chain["migration_id"] = MIGRATION_TAG
    chain["migration_note"] = ("历史证据等级在 DOI 未核实（doi_resolved≠True）的情况下记录，"
                               "已统一降为 L0 待复核；原文证据保留，需重新核验后再升级。")
    stats["json_summaries_downgraded"] += 1
    return True


def migrate_json_document(data, stats: dict) -> tuple:
    """Return (new_data, changed).  Accepts a list of records or one record."""
    changed = False

    def _visit_record(record):
        nonlocal changed
        if not isinstance(record, dict):
            return
        knowledge = record.get("knowledge")
        if isinstance(knowledge, dict):
            if _migrate_knowledge_doc(knowledge, stats):
                changed = True
        elif isinstance(record.get("biology"), (dict, list)):
            if _migrate_knowledge_doc(record, stats):
                changed = True

    if isinstance(data, list):
        for item in data:
            _visit_record(item)
    elif isinstance(data, dict):
        _visit_record(data)
    return data, changed


def _migrate_knowledge_doc(doc: dict, stats: dict) -> bool:
    changed = False
    biology = doc.get("biology")
    if isinstance(biology, dict):
        conclusions = biology.get("conclusions")
        if isinstance(conclusions, list):
            for claim in conclusions:
                if _migrate_claim(claim, stats):
                    changed = True
    if _recompute_chain_summary(doc, stats):
        changed = True
    return changed


# ---------------------------------------------------------------- YAML entries

def _yaml_loader():
    """SafeLoader that leaves ISO dates as strings so dumps stay lossless."""
    if yaml is None:
        return None

    class _Loader(yaml.SafeLoader):
        pass

    _Loader.yaml_implicit_resolvers = {
        key: [(tag, regexp) for tag, regexp in values
              if tag != "tag:yaml.org,2002:timestamp"]
        for key, values in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }
    return _Loader


def migrate_yaml_data(data: dict, stats: dict) -> tuple:
    if not isinstance(data, dict):
        return data, False
    changed = False
    chain = data.get("evidence_chain")
    if isinstance(chain, dict) and chain.get("migration_id") != MIGRATION_TAG:
        dist = chain.get("level_distribution")
        counts = {}
        for key in ("L0", "L1", "L2", "L3"):
            try:
                counts[key] = int(dist.get(key) or 0)
            except (AttributeError, TypeError, ValueError):
                counts[key] = 0
        if any(counts[key] > 0 for key in UPGRADED_LEVELS):
            chain["pre_migration_level_distribution"] = copy.deepcopy(dist)
            chain["level_distribution"] = {"L0": sum(counts.values()), "L1": 0, "L2": 0, "L3": 0}
            chain["max_level"] = "L0"
            chain["needs_reverification"] = True
            chain["migration_id"] = MIGRATION_TAG
            chain["migration_note"] = ("历史证据等级在 DOI 未核实（doi_resolved≠True）的情况下汇总，"
                                       "已统一降为 L0 待复核；该条目正文/索引中的原文证据保留，"
                                       "需重新核验后再升级。")
            stats["yaml_summaries_downgraded"] += 1
            changed = True
    content = data.get("content")
    if isinstance(content, str):
        new_content, count = _downgrade_marker_lines(content)
        if count:
            if _MD_HEADER_NOTE not in new_content:
                new_content = _MD_HEADER_NOTE + "\n\n" + new_content
            data["content"] = new_content
            stats["yaml_content_markers_downgraded"] = stats.get(
                "yaml_content_markers_downgraded", 0) + count
            changed = True
    return data, changed


def _downgrade_marker_lines(text: str) -> tuple:
    """Downgrade `- **[L1|L2|L3]**` conclusion lines to L0 with a note."""
    lines = text.splitlines()
    changed = 0
    for index, line in enumerate(lines):
        m = _MD_MATERIAL.match(line)
        if m:
            lines[index] = (
                "%s**[L0]**%s　（历史迁移：DOI 未核实，原 L%s 降为 L0 待复核）"
                % (m.group(1), m.group(3), m.group(2))
            )
            changed += 1
    return "\n".join(lines), changed


# ---------------------------------------------------------------- Markdown

def migrate_markdown_text(text: str, stats: dict) -> tuple:
    lines = text.splitlines(keepends=False)
    new_lines = []
    downgraded = 0
    dist_rewritten = False
    total_from_dist = None
    for line in lines:
        m = _MD_MATERIAL.match(line)
        if m:
            downgraded += 1
            new_lines.append(
                "%s**[L0]**%s　（历史迁移：DOI 未核实，原 L%s 降为 L0 待复核）"
                % (m.group(1), m.group(3), m.group(2))
            )
            continue
        dm = _MD_DIST.match(line)
        if dm:
            total = sum(int(dm.group(i)) for i in range(1, 5))
            total_from_dist = total
            new_lines.append("> 本篇证据分布（历史迁移后）：L3×0 · L2×0 · L1×0 · L0×%d（最高 L0）" % total)
            new_lines.append(_MD_HEADER_NOTE)
            dist_rewritten = True
            continue
        new_lines.append(line)
    if downgraded == 0 and not dist_rewritten:
        return text, False
    stats["markdown_markers_downgraded"] += downgraded
    if dist_rewritten and not any(
            line.strip() == _MD_HEADER_NOTE for line in new_lines):
        new_lines.insert(0, _MD_HEADER_NOTE)
    newline = "\r\n" if "\r\n" in text else "\n"
    out = newline.join(new_lines)
    if text.endswith(("\n", "\r\n")):
        out += newline
    return out, True


# ---------------------------------------------------------------- driver

def _empty_stats() -> dict:
    return {"json_claims_downgraded": 0, "json_summaries_downgraded": 0,
            "yaml_summaries_downgraded": 0, "yaml_content_markers_downgraded": 0,
            "markdown_markers_downgraded": 0}


def migrate_paths(roots, apply: bool = False, backup_dir: str = "") -> dict:
    """Scan roots, return a JSON-serialisable report; write only when apply=True."""
    roots = [os.path.abspath(os.fspath(root)) for root in (roots or [])]
    report = {
        "migration_id": MIGRATION_TAG,
        "applied": bool(apply),
        "started_at": _now(),
        "roots": roots,
        "backup_dir": os.path.abspath(backup_dir) if backup_dir else "",
        "stats": _empty_stats(),
        "changed_files": [],
        "backups": [],
        "skipped": [],
        "errors": [],
    }
    if apply and not backup_dir:
        raise ValueError("apply=True requires backup_dir")
    loader = _yaml_loader()

    for root_index, root in enumerate(roots):
        if not os.path.isdir(root):
            report["errors"].append({"path": root, "error": "root is not a directory"})
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames
                                 if d not in (".git", "node_modules", "__pycache__",
                                              ".pytest_cache", ".venv"))
            for filename in sorted(filenames):
                path = os.path.join(dirpath, filename)
                lower = filename.lower()
                try:
                    if lower.endswith(".json"):
                        _process_json_file(path, root, root_index, apply, backup_dir, report)
                    elif lower.endswith((".yaml", ".yml")):
                        _process_yaml_file(path, root, root_index, apply, backup_dir, report, loader)
                    elif lower.endswith(".md"):
                        _process_markdown_file(path, root, root_index, apply, backup_dir, report)
                except Exception as exc:  # never abort the whole migration on one bad file
                    report["errors"].append({"path": path, "kind": type(exc).__name__,
                                             "error": str(exc)[:500]})
    report["finished_at"] = _now()
    return report


def _process_json_file(path, root, root_index, apply, backup_dir, report):
    size = os.path.getsize(path)
    if size > 80 * 1024 * 1024:
        report["skipped"].append({"path": path, "reason": "json too large"})
        return
    with open(path, "r", encoding="utf-8") as handle:
        original = handle.read()
    try:
        data = json.loads(original)
    except json.JSONDecodeError as exc:
        report["skipped"].append({"path": path, "reason": "invalid json: %s" % exc})
        return
    stats = _empty_stats()
    data, changed = migrate_json_document(data, stats)
    if not changed:
        return
    _record_change(path, root, root_index, apply, backup_dir, report, stats,
                   lambda: _atomic_write_text(
                       path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"))


def _process_yaml_file(path, root, root_index, apply, backup_dir, report, loader):
    if yaml is None or loader is None:
        raise RuntimeError("PyYAML is required to migrate YAML entries")
    size = os.path.getsize(path)
    if size > 20 * 1024 * 1024:
        report["skipped"].append({"path": path, "reason": "yaml too large"})
        return
    with open(path, "r", encoding="utf-8") as handle:
        original = handle.read()
    if "evidence_chain" not in original:
        return
    try:
        data = yaml.load(original, Loader=loader)
    except yaml.YAMLError as exc:
        report["errors"].append({"path": path, "kind": "YAMLError", "error": str(exc)[:300]})
        return
    stats = _empty_stats()
    data, changed = migrate_yaml_data(data, stats)
    if not changed:
        return
    dumped = yaml.safe_dump(data, allow_unicode=True, sort_keys=False,
                            default_flow_style=False, width=4096)
    # round-trip guard: only write when the dumped YAML reloads to the migrated object
    if yaml.load(dumped, Loader=loader) != data:
        raise ValueError("yaml round-trip verification failed")
    _record_change(path, root, root_index, apply, backup_dir, report, stats,
                   lambda: _atomic_write_text(path, dumped))


def _process_markdown_file(path, root, root_index, apply, backup_dir, report):
    size = os.path.getsize(path)
    if size > 20 * 1024 * 1024:
        report["skipped"].append({"path": path, "reason": "markdown too large"})
        return
    with open(path, "r", encoding="utf-8") as handle:
        original = handle.read()
    if not re.search(r"\*\*\[L[123]\]\*\*", original) and "本篇证据分布" not in original:
        return
    if "【历史迁移】" in original:
        return
    stats = _empty_stats()
    migrated, changed = migrate_markdown_text(original, stats)
    if not changed:
        return
    _record_change(path, root, root_index, apply, backup_dir, report, stats,
                   lambda: _atomic_write_text(path, migrated))


def _record_change(path, root, root_index, apply, backup_dir, report, stats, writer):
    entry = {
        "path": path,
        "bytes": os.path.getsize(path),
        "sha256_before": _sha256_bytes(open(path, "rb").read()),
        **{key: value for key, value in stats.items() if value},
    }
    if apply:
        backup = _backup_file(path, root, backup_dir, root_index)
        writer()
        entry["backup"] = backup
        entry["sha256_after"] = _sha256_bytes(open(path, "rb").read())
        report["backups"].append(backup)
    report["changed_files"].append(entry)
    target = report["stats"]
    for key, value in stats.items():
        target[key] += value


def default_roots(repo_root: str = "") -> list:
    root = os.path.abspath(repo_root or os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))
    candidates = [os.path.join(root, "memomics", "knowledge_base"),
                  os.path.join(root, "memomics_home", "papers")]
    return [os.path.abspath(path) for path in candidates if os.path.isdir(path)]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Migrate unverified DOI evidence levels (kb-evidence-v3)")
    parser.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    parser.add_argument("--root", action="append", default=[], help="directory to scan (repeatable)")
    parser.add_argument("--backup-dir", default="", help="backup directory (required with --apply)")
    parser.add_argument("--report", default="", help="write JSON report to this path")
    args = parser.parse_args(argv)
    roots = args.root or default_roots()
    try:
        report = migrate_paths(roots, apply=args.apply, backup_dir=args.backup_dir)
    except ValueError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True) if os.path.dirname(os.path.abspath(args.report)) else None
        with open(args.report, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    print(text)
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
