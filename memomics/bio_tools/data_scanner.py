"""Data scanner tool — scans bioinformatics data files and returns metadata.

批 C（2026-08-15）：元数据落库 — 每次扫描后把结果持久化到
results/<sid>/datasets/<name>.meta.json 并更新 index.json（数据清单），
含 sha256/mtime → 支撑数据溯源与版本追踪。
"""
import hashlib
import json
import os
import logging
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime

logger = logging.getLogger(__name__)

_HASH_MAX_BYTES = 500 * 1024 * 1024  # 超过 500MB 跳过全文件哈希
_ROWS_MAX_BYTES = 50 * 1024 * 1024   # 超过 50MB 不逐行计数
_INDEX_MAX_BYTES = 4_000_000
_INDEX_MUTEX = threading.Lock()

SCHEMA = {
    "name": "scan_data",
    "description": (
        "Scan a bioinformatics data file (h5ad/h5/rds/csv/tsv) and return "
        "metadata: format, estimated cell count, species, tissue, annotation "
        "status, obs columns, available metadata. Use this BEFORE any analysis "
        "to understand the data. 每次扫描都会把元数据落库（sha256+维度+时间戳），"
        "action=inventory 可列出全部已登记数据。已登记的本地两组单项连续指标 CSV/TSV 可用 "
        "review_design 检查独立对象和设计，compare 在检查通过后用 SciPy 做未校正均值差的双侧检验。"
        "两者均需列名 unit_col、group_col、value_col，明确 reference、comparison、design，"
        "有批次列还要给 batch_col。A 是参照，B 是比较，均值差为 B−A。不适用于原始计数或多指标筛选。"
        "交付分组人数表前先扫描导出文件，再用 verify_summary 指定 group_col 和 count_col，"
        "可核对穷尽且互斥的 part_cols 及独立来源的 expected_total 或完整 expected_counts。"
        "不传预期值只检查内部一致性，不得从待核对表反推预期值。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Path to one local file (h5ad, h5, rds, csv, tsv). Directories are unsupported."
            },
            "action": {
                "type": "string",
                "enum": ["scan", "inventory", "review_design", "compare", "verify_summary"],
                "description": "Scan first. review_design checks design, compare tests a contrast, verify_summary checks exported group counts."
            },
            "unit_col": {"type": "string", "description": "Independent subject ID, not cell or row ID"},
            "group_col": {"type": "string"},
            "count_col": {"type": "string", "description": "Positive integer count per unique group"},
            "part_cols": {
                "type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 62,
                "description": "Optional mutually exclusive, exhaustive count columns summing to each row's count"
            },
            "expected_total": {"type": "integer", "minimum": 1, "description": "Independently established total"},
            "expected_counts": {
                "type": "array", "minItems": 1, "maxItems": 100,
                "description": "Optional complete independent list. Non-sensitive group labels only, never individual IDs.",
                "items": {"type": "object", "properties": {
                    "group": {"type": "string"}, "count": {"type": "integer", "minimum": 1}
                }, "required": ["group", "count"], "additionalProperties": False}
            },
            "value_col": {"type": "string", "description": "One preselected continuous outcome"},
            "batch_col": {"type": "string"},
            "reference": {"type": "string", "description": "Reference A label"},
            "comparison": {"type": "string", "description": "Comparison B label"},
            "design": {"type": "string", "enum": ["independent", "paired"]}
        },
        "required": ["file_path"]
    }
}


def _scan_h5ad(path):
    """Scan .h5ad file using anndata."""
    try:
        import anndata as ad
        adata = ad.read_h5ad(path, backed='r')
        n_cells = adata.n_obs
        n_genes = adata.n_vars
        obs_cols = list(adata.obs.columns)
        # Detect species from obs columns
        species = "unknown"
        for col in obs_cols:
            col_lower = col.lower()
            if 'species' in col_lower or 'organism' in col_lower:
                vals = adata.obs[col].unique()[:3]
                species = str(vals[0]) if len(vals) > 0 else "unknown"
                break
        # Detect annotation status
        annotated = any(kw in ' '.join(obs_cols).lower() for kw in
                        ['cell_type', 'celltype', 'cluster', 'annotation', 'label', 'identity'])
        # Detect age/condition groups
        group_cols = [c for c in obs_cols if any(kw in c.lower() for kw in
                        ['age', 'condition', 'group', 'sample', 'batch', 'donor', 'stage'])]
        adata.file.close()
        return {
            "format": "h5ad",
            "n_cells": int(n_cells),
            "n_genes": int(n_genes),
            "species": species,
            "obs_columns": obs_cols,
            "annotated": annotated,
            "group_columns": group_cols,
        }
    except Exception as e:
        logger.exception("h5ad scan failed")
        return {"format": "h5ad", "error": str(e)}


def _scan_file(path):
    """Generic file scanner."""
    ext = os.path.splitext(path)[1].lower()
    size_bytes = os.path.getsize(path)
    size_mb = size_bytes / (1024 * 1024)
    result = {"file_path": path, "file_size_mb": round(size_mb, 1), "extension": ext}

    if ext == '.h5ad':
        result.update(_scan_h5ad(path))
    elif ext in ('.h5', '.rds', '.rdata'):
        result["format"] = ext.lstrip('.')
        result["note"] = "Use R/Python to read this file for detailed metadata"
    elif ext in ('.csv', '.tsv', '.txt'):
        result["format"] = ext.lstrip('.')
        _scan_table_dims(path, size_bytes, result)
    else:
        result["format"] = "unknown"

    # 溯源字段：sha256 + 修改时间
    result["mtime"] = datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S")
    if size_bytes <= _HASH_MAX_BYTES:
        result["sha256"] = _sha256_of(path)
    else:
        result["sha256"] = "skipped (file > 500MB)"
    return result


def _sha256_of(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
    except Exception:
        return ""
    return h.hexdigest()


def _scan_table_dims(path, size_bytes, result):
    """csv/tsv: 读取表头与行列数（大文件跳行计数）。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            header = f.readline().rstrip("\n")
            sep = "\t" if path.lower().endswith(".tsv") else ","
            result["columns"] = header.split(sep)[:50]
            if size_bytes <= _ROWS_MAX_BYTES:
                n_rows = sum(1 for _ in f)
                result["n_rows"] = n_rows
            else:
                result["n_rows"] = "not counted (file > 50MB)"
    except Exception as e:
        result["note"] = f"table dims read failed: {str(e)[:120]}"


def _path_key(path):
    return os.path.normcase(os.path.abspath(path))


@contextmanager
def _index_lock(directory):
    # Lock a stable neighbouring file. Replacing index.json changes its inode.
    import portalocker
    mutex = directory / ".index.lock"
    if mutex.resolve() != mutex:
        raise ValueError("Invalid inventory location")
    try:
        with _INDEX_MUTEX, portalocker.Lock(str(mutex), mode="a", timeout=10, check_interval=0.02):
            yield
    except portalocker.exceptions.LockException as exc:
        raise OSError("Inventory is busy") from exc


def _read_index(index_file):
    if index_file.resolve() != index_file:
        raise ValueError("Invalid inventory location")
    try:
        with index_file.open("rb") as stream:
            raw = stream.read(_INDEX_MAX_BYTES + 1)
    except FileNotFoundError:
        return []
    if len(raw) > _INDEX_MAX_BYTES:
        raise ValueError("Inventory exceeds the review limit")
    rows = json.loads(raw)
    if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("file_path"), str)
            or not row["file_path"].strip() for row in rows):
        raise ValueError("Invalid inventory entries")
    return rows


def _atomic_bytes(target, data):
    # Stage on the destination volume, then publish a complete file in one step.
    tmp = tempfile.NamedTemporaryFile(dir=target.parent, prefix=".scan-", delete=False)
    try:
        with tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, target)
    except BaseException:
        Path(tmp.name).unlink(missing_ok=True)
        raise


def _persist_metadata(file_path, result, *, scanned_stat=None):
    """Update only the current path. The index replacement commits the scan."""
    try:
        from memomics.bio_tools.debate_analysis import get_session_results_dir
        rd = get_session_results_dir()
        base_dir = os.path.join(rd, "datasets") if rd else ""
        if not base_dir:
            hh = os.environ.get("MEMOMICS_HOME")
            base_dir = os.path.join(hh, "datasets") if hh else ""
        if not base_dir:
            return {"registered": False, "error": "no results dir"}
        if not result.get("sha256") or result.get("error"):
            return {"registered": False, "error": "未能确认文件指纹或元数据，请检查文件并重新扫描。"}
        directory = Path(os.path.abspath(base_dir))
        directory.mkdir(parents=True, exist_ok=True)
        file_path = os.path.abspath(file_path)
        key = _path_key(file_path)
        index_file = directory / "index.json"
        with _index_lock(directory):
            index = _read_index(index_file)
            if scanned_stat is not None:
                current = os.stat(file_path)
                if any(getattr(current, attr) != getattr(scanned_stat, attr)
                       for attr in ("st_dev", "st_ino", "st_size", "st_mtime_ns")):
                    return {"registered": False, "error": "扫描期间源文件已变化，请重新扫描。"}
            # Distinct paths may have the same basename or identical contents.
            # A failed commit must never alter the previous fingerprint's metadata.
            meta = dict(result, file_path=file_path, scanned_at=datetime.now().isoformat(timespec="seconds"))
            identity = json.dumps([key, meta["sha256"], meta.get("mtime")]).encode()
            meta_file = directory / (hashlib.sha256(identity).hexdigest() + ".meta.json")
            index = [row for row in index if _path_key(row["file_path"]) != key]
            item = {k: meta.get(k) for k in
                    ("file_path", "format", "file_size_mb", "sha256", "mtime",
                     "n_cells", "n_genes", "species", "scanned_at")}
            index.append(dict(item, meta_file=meta_file.name))
            encoded = json.dumps(index, ensure_ascii=False, indent=2, allow_nan=False).encode()
            if len(encoded) > _INDEX_MAX_BYTES:
                raise ValueError("Inventory exceeds the review limit")
            _atomic_bytes(meta_file, json.dumps(meta, ensure_ascii=False, indent=2, allow_nan=False).encode())
            _atomic_bytes(index_file, encoded)
        return {"registered": True, "datasets_dir": str(directory),
                "meta_file": str(meta_file), "index_file": str(index_file),
                "inventory_count": len(index)}
    except Exception as e:
        logger.warning("metadata persist failed: %s", type(e).__name__)
        return {"registered": False, "error": "登记失败，原清单已保留。请检查数据清单、磁盘权限及锁状态。"}


def _inventory():
    """列出已登记的数据清单。"""
    out = []
    try:
        from memomics.bio_tools.debate_analysis import get_session_results_dir
        rd = get_session_results_dir()
        candidates = [os.path.join(rd, "datasets")] if rd else []
        hh = os.environ.get("MEMOMICS_HOME")
        if hh:
            candidates.append(os.path.join(hh, "datasets"))
        for d in candidates:
            if d and os.path.isdir(d):
                idx = os.path.join(d, "index.json")
                if os.path.isfile(idx):
                    try:
                        index = Path(os.path.abspath(idx))
                        with _index_lock(index.parent):
                            out.append({"datasets_dir": d, "count": len(_read_index(index))})
                    except Exception:
                        out.append({"datasets_dir": d, "error": "清单暂不可用，请核对索引后重试。"})
    except Exception:
        pass
    return out


def _study_action(file_path, action, settings):
    """Only use a previously scanned, unchanged local table in this session."""
    import csv
    from memomics.bio_tools.debate_analysis import get_session_results_dir, get_session_sid
    from memomics.study_table import StudyInputError, review_table

    def stop(message):
        return json.dumps(dict(success=False, status="blocked", result=None, error=message), ensure_ascii=False)

    def read_local(path, limit):
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > limit:
            raise ValueError
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError
        return data

    try:
        root = get_session_results_dir()
        if (not root or not get_session_sid() or not isinstance(file_path, str)
                or not file_path or file_path.startswith(("\\", "//"))):
            return stop("需要本会话中已登记的本地 CSV 或 TSV。请先用 scan_data 扫描。")
        path = Path(os.path.abspath(file_path))
        if (path.drive.startswith("\\") or path.suffix.casefold() not in (".csv", ".tsv")
                or any(":" in part for part in path.parts[1:])):
            return stop("仅支持本地 CSV 或 TSV。")
        index = Path(root).absolute() / "datasets" / "index.json"
        if not index.is_file():
            return stop("请先在本会话直接扫描此表，再复核。")
        with _index_lock(index.parent):
            registered = _read_index(index)
        trusted = [r.get("sha256") for r in registered if os.path.isabs(r["file_path"])
                   and _path_key(r["file_path"]) == _path_key(path)]
        if len(trusted) != 1:
            return stop("需要唯一的本会话扫描记录，请重新扫描此表。")
        data = read_local(path, 2_000_000)
        digest = hashlib.sha256(data).hexdigest()
        if digest != trusted[0]:
            return stop("源表与本会话的扫描记录不同。请重新扫描并确认分析范围。")
        delimiter = "\t" if path.suffix.casefold() == ".tsv" else ","
        if action == "verify_summary":
            from memomics.summary_check import verify_summary
            report = verify_summary(data, delimiter=delimiter, settings=settings)
        else:
            report = review_table(data, delimiter=delimiter, settings=settings, design_only=action == "review_design")
        report["success"] = report["status"] != "blocked"
        report["provenance"]["source_sha256"] = digest
        return json.dumps(report, ensure_ascii=False, allow_nan=False)
    except StudyInputError as exc:
        return stop(str(exc))
    except (OSError, ImportError, ArithmeticError, ValueError, TypeError, RecursionError, csv.Error, RuntimeError):
        return stop("无法复核。请检查本会话扫描记录、UTF-8 表格格式和有限数值。限 2 MB、2000 行。")


def scan_data(file_path: str = "", action: str = "scan", **settings) -> str:
    """Scan data file and return JSON metadata. scan 会落库，inventory 列出清单。"""
    if action == "inventory":
        return json.dumps({"success": True, "inventory": _inventory()}, ensure_ascii=False, indent=2)
    if action in ("review_design", "compare", "verify_summary"):
        return _study_action(file_path, action, settings)
    if action != "scan" or settings:
        return json.dumps({"success": False, "error": "Check scan_data action and fields."})
    if not os.path.exists(file_path):
        return json.dumps({"success": False, "error": f"File not found: {file_path}"}, ensure_ascii=False)

    if not os.path.isfile(file_path):
        return json.dumps({"success": False, "error": "Please select one data file, not a directory."})

    try:
        file_path = os.path.abspath(file_path)
        scanned_stat = os.stat(file_path)
        result = _scan_file(file_path)
        result["persisted"] = _persist_metadata(file_path, result, scanned_stat=scanned_stat)
        result["success"] = result["persisted"]["registered"]
        if not result["success"]:
            result.setdefault("error", result["persisted"]["error"])
        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


def _register():
    try:
        from tools.registry import registry
    except ImportError:
        return  # 非 MemOmics 运行时跳过注册
    registry.register(
        name="scan_data",
        toolset="memomics",
        schema=SCHEMA,
        handler=lambda args, **kw: scan_data(**args),
        emoji="🔬",
        max_result_size_chars=50_000,
    )

_register()
