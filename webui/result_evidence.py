"""Read-only projection of an authorized session's claim ledger and manifest.

Only the two metadata files are read. Referenced outputs are checked for
existence, never opened. An association may be auto-filled by the ledger and
does not imply that the output supports the claim.
"""

from __future__ import annotations

import json
import math
import re
import stat
from pathlib import Path


_MAX_BYTES = 2 * 1024 * 1024
_MAX_CLAIMS = 50
_MAX_FILES = 24
_EXTENSIONS = {
    "table": {".csv", ".tsv", ".xlsx", ".xls", ".parquet", ".feather"},
    "figure": {".png", ".jpg", ".jpeg", ".pdf", ".svg", ".tif", ".tiff", ".webp"},
    "script": {".r", ".rmd", ".py", ".ipynb", ".jl", ".sh", ".ps1", ".qmd"},
    "other": {".h5ad", ".h5", ".loom", ".rds", ".rdata", ".mtx", ".h5mu"},
}
_SENSITIVE = re.compile(
    r"password|passwd|secret|token|credential|api[ _.-]?key|private[ _.-]?key|"
    r"bearer|authorization|cookie|\bsk[-_]|gh[pousr]_|github_pat_|AKIA[A-Z0-9]{16}|"
    r"[a-zA-Z0-9_-]{36,}", re.I,
)
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\.|$)", re.I)
_PARAMS = {
    "padj", "padj_threshold", "pvalue", "p_value", "pval", "p_cutoff",
    "alpha", "fdr", "fdr_cutoff", "fdr_threshold", "p_adjust_method", "correction",
    "logfc", "log2fc", "logfc_threshold", "log2fc_threshold", "min_pct", "min_cells",
    "n_samples", "n_donors", "n_cells", "n_replicates", "n_pcs", "n_neighbors",
    "seed", "resolution", "normalization", "test", "paired", "pseudobulk",
}
_PACKAGES = {
    "python", "r", "r-base", "numpy", "scipy", "pandas", "matplotlib", "scanpy",
    "anndata", "scvi-tools", "scglue", "seurat", "signac", "archr", "deseq2",
    "edger", "limma", "sctransform", "bioconductor-deseq2", "bioconductor-edger",
    "bioconductor-limma", "r-seurat", "r-signac", "scikit-learn", "pytorch", "torch",
}


def _obj(value):
    return value if isinstance(value, dict) else {}


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _local_file(root, rel):
    """Reject links in every component, including Windows junctions."""
    path = root
    for component in rel.split("/"):
        path = path / component
        info = path.lstat()
        if _linked(info):
            raise ValueError("link")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise ValueError("not an independent regular file")
    path.resolve(strict=True).relative_to(root)
    return path


def _read(root, rel, label, result):
    try:
        path = _local_file(root, rel)
        with path.open("rb") as stream:
            data = stream.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            result["truncated"] = True
            result["warnings"].append(f"{label}过大，已跳过。")
            return None
        record = json.loads(data.decode("utf-8-sig"))
        if not isinstance(record, dict):
            raise ValueError("invalid record")
        return record
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RuntimeError, OverflowError):
        result["warnings"].append(f"{label}无法安全读取或格式错误，已跳过。")
        return None


def _file(root, rel):
    if not isinstance(rel, str) or len(rel) > 300 or _SENSITIVE.search(rel):
        return None
    rel = rel.replace("\\", "/")
    parts = rel.split("/")
    if len(parts) > 12 or any(
        not p or p.startswith(".") or p.endswith((" ", ".")) or _RESERVED.match(p)
        or p.lower() in {"logs", "claims", "secrets", "credentials", "__pycache__"}
        or re.search(r'[\x00-\x1f\x7f<>:"|?*%\ud800-\udfff]', p)
        for p in parts
    ):
        return None
    suffix = Path(rel).suffix.lower()
    kind = next((k for k, extensions in _EXTENSIONS.items() if suffix in extensions), None)
    if not kind:
        return None
    try:
        path = _local_file(root, rel)
    except FileNotFoundError:
        return {"kind": kind, "rel": rel, "exists": False}
    except (OSError, ValueError, RuntimeError):
        return None
    return {"kind": kind, "rel": rel, "exists": True, "path": str(path)}


def _label(value):
    if not isinstance(value, str) or _SENSITIVE.search(value):
        return ""
    return value.strip() if re.fullmatch(r"[\w .,+()（）²%-]{1,80}", value) else ""


def _scalar(value):
    if isinstance(value, str):
        return _label(value) or None
    if isinstance(value, (float, int)) and abs(value) <= 1e100 and math.isfinite(value):
        return value
    return None


def _project(root, evidence, record, result):
    params = _obj(evidence.get("params"))
    method = params.get("method") or params.get("methods") or record.get("methods") or record.get("method")
    methods = method[:8] if isinstance(method, list) else [method]
    if isinstance(method, list) and len(method) > len(methods):
        result["truncated"] = True
    unit = next((v for src in (params, record)
                 for key in ("sample_unit", "experimental_unit", "replicate_unit", "statistical_unit")
                 if (v := _label(src.get(key)))), "")
    files = {}
    for key in ("data", "code", "artifacts"):
        items = evidence.get(key)
        if not isinstance(items, list):
            continue
        if len(items) > _MAX_FILES:
            result["truncated"] = True
        for item in items[:_MAX_FILES]:
            if len(files) == _MAX_FILES:
                result["truncated"] = True
                break
            file = _file(root, item.get("path") if isinstance(item, dict) else item)
            if file:
                files[file["rel"]] = file
    return {
        "method": "、".join(filter(None, map(_label, methods))),
        "sample_unit": unit,
        "params": {k: v for k, raw in params.items()
                   if k.lower() in _PARAMS and (v := _scalar(raw)) is not None},
        "files": list(files.values()),
    }


def _manifest(root, record, result):
    provenance = _obj(record.get("provenance"))
    git = _obj(provenance.get("git"))
    packages = _obj(_obj(provenance.get("env")).get("packages"))
    version, commit, dirty = record.get("version"), git.get("commit"), git.get("dirty")
    return {
        **_project(root, record, record, result),
        "version": version if type(version) is int and 0 < version < 10**9 else None,
        "git": {
            "commit": commit if isinstance(commit, str) and re.fullmatch(r"[0-9a-fA-F]{7,64}", commit) else "",
            "dirty": dirty if isinstance(dirty, bool) else None,
        },
        "packages": {k: v for k, v in packages.items()
                     if k.lower() in _PACKAGES and isinstance(v, str)
                     and re.fullmatch(r"[0-9][a-zA-Z0-9.+_-]{0,30}", v) and not _SENSITIVE.search(v)},
    }


def list_evidence(absolute_results_dir):
    """Project the current ledger. Caller must authorize the session root first."""
    result = {"claims": [], "manifest": None, "warnings": [], "truncated": False}
    if not absolute_results_dir:
        return result
    try:
        root = Path(absolute_results_dir)
        if not root.is_absolute() or _linked(root.lstat()) or not root.is_dir():
            return result
        root = root.resolve(strict=True)
    except (TypeError, OSError, ValueError, RuntimeError):
        return result

    index = _read(root, "claims/index.json", "结论台账", result)
    manifest = _read(root, "analysis_manifest.json", "分析清单", result)
    if manifest:
        result["manifest"] = _manifest(root, manifest, result)
    if index is None and manifest and isinstance(manifest.get("claims"), list) and manifest["claims"]:
        result["warnings"].append("当前台账不可用，以下结论来自分析清单快照，可能已过期。")
        records = manifest["claims"]
        pairs = (("", item) for item in reversed(records))
        if type(manifest.get("claim_count")) is int and manifest["claim_count"] > len(records):
            result["truncated"] = True
    else:
        records = index or {}
        pairs = reversed(records.items())
    if len(records) > _MAX_CLAIMS:
        result["truncated"] = True
    skipped = False
    for i, (key, raw) in enumerate(pairs):
        if i >= _MAX_CLAIMS:
            break
        record = _obj(raw)
        cid = record.get("claim_id") or key
        statement = record.get("statement")
        if (not isinstance(cid, str) or not re.fullmatch(r"[\w.-]{1,64}", cid)
                or _SENSITIVE.search(cid) or not isinstance(statement, str) or not statement.strip()
                or _SENSITIVE.search(statement) or re.search(r"[\ud800-\udfff]", statement)):
            skipped = True
            continue
        if len(statement) > 1600:
            statement = statement[:1600] + "…"
            result["truncated"] = True
        status = record.get("status")
        level = record.get("level")
        result["claims"].append({
            "id": cid, "statement": statement,
            "level": level if level in ("C0", "C1", "C2", "C3", "C4") else "",
            "status": status if status in ("draft", "confirmed", "refuted", "needs_more_evidence", "superseded") else "",
            **_project(root, _obj(record.get("evidence")), record, result),
        })
    if skipped:
        result["warnings"].append("已略过格式异常或可能包含敏感信息的结论。")
    return result
