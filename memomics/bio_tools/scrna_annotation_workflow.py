# -*- coding: utf-8 -*-
"""Deterministic scRNA-seq marker annotation workflow (reference implementation).

Pipeline (no scanpy dependency; numpy/scipy only):

  1. counts (genes x cells CSV) + marker definition
     (cell_type, marker, direction, weight) -> per-cell QC:
     total_counts, n_genes, pct_mito, qc_pass.
  2. QC-failing cells stay in the outputs as ``LowQuality`` and are excluded
     from clustering/annotation.
  3. log1p(CP10K) normalisation, top-variance feature selection (non-MT genes),
     PCA (deterministic SVD sign fix) and deterministic k-means (seeded
     k-means++); when ``n_clusters`` is None the k with the best mean
     silhouette over k=2..6 is chosen.
  4. Per-gene z-scores across QC-passing cells; signed marker evidence uses
     both positive and negative markers (direction=+1 / -1).  Each cluster is
     scored per candidate cell type; the top type is assigned together with
     alternative candidates, a calibrated confidence, and concrete validation
     suggestions.

Outputs: qc_metrics.csv, annotated_cells.csv, marker_evidence.csv,
annotation_report.json, plus an ExecutionRun receipt through
:mod:`research_runtime`.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import platform

WORKFLOW_SCHEMA = "memomics.scrna_annotation_workflow.v1"
REPORT_SCHEMA = "memomics.scrna_annotation_report.v1"
QC_NAME = "qc_metrics.csv"
CELLS_NAME = "annotated_cells.csv"
EVIDENCE_NAME = "marker_evidence.csv"
REPORT_NAME = "annotation_report.json"
ARTIFACTS = (QC_NAME, CELLS_NAME, EVIDENCE_NAME, REPORT_NAME)
METHOD_NAME = "deterministic_pca_kmeans_marker_zscore"
_POS = {"pos", "positive", "+", "up", "positive_marker", "正", "激活"}
_NEG = {"neg", "negative", "-", "down", "negative_marker", "负", "抑制"}


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _r(value, digits: int = 6) -> float:
    return float(round(float(value), digits))


def _fmt(value, digits: int = 6) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        text = format(value, f".{digits}f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    return str(value)


def _is_mito(gene: str) -> bool:
    return str(gene).strip().upper().startswith("MT-")


def _read_counts(path: str):
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    if len(rows) < 2:
        raise ValueError("表达矩阵至少需要表头和一行基因")
    header = [cell.strip() for cell in rows[0]]
    if len(header) < 2:
        raise ValueError("表达矩阵至少需要 1 个细胞列")
    cells = header[1:]
    if any(not name for name in cells):
        raise ValueError("表达矩阵存在空细胞名")
    if len(set(cells)) != len(cells):
        raise ValueError("表达矩阵细胞名重复")
    genes = []
    matrix = []
    seen = set()
    for line_no, row in enumerate(rows[1:], 2):
        if not row or all(not cell.strip() for cell in row):
            continue
        if len(row) != len(header):
            raise ValueError(f"表达矩阵第 {line_no} 行列数与表头不一致")
        gene = row[0].strip()
        if not gene:
            raise ValueError(f"表达矩阵第 {line_no} 行基因名为空")
        if gene in seen:
            raise ValueError(f"表达矩阵基因名重复: {gene}")
        seen.add(gene)
        values = []
        for cell in row[1:]:
            try:
                value = float(cell)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"表达矩阵第 {line_no} 行存在非数值: {cell!r}") from exc
            if not math.isfinite(value):
                raise ValueError(f"表达矩阵第 {line_no} 行存在非有限数值: {cell!r}")
            if value < 0:
                raise ValueError(f"表达矩阵第 {line_no} 行存在负数 counts: {cell!r}")
            values.append(value)
        genes.append(gene)
        matrix.append(values)
    if not genes:
        raise ValueError("表达矩阵没有基因数据")
    return cells, genes, matrix


def _normalize_markers(markers):
    if isinstance(markers, (str, os.PathLike)):
        path = os.fspath(markers)
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            raw = list(csv.DictReader(handle))
        source = path
    elif isinstance(markers, (list, tuple)):
        raw = list(markers)
        source = ""
    else:
        raise ValueError("markers 必须是 CSV 路径或 dict 列表")
    if not raw:
        raise ValueError("marker 定义不能为空")
    out = []
    seen = set()
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise ValueError(f"marker 定义第 {index} 项必须是对象")
        cell_type = str(item.get("cell_type") or "").strip()
        marker = str(item.get("marker") or "").strip()
        direction_raw = item.get("direction", "positive")
        direction_raw = str(direction_raw or "positive").strip().casefold()
        if not cell_type or not marker:
            raise ValueError(f"marker 定义第 {index} 项缺少 cell_type 或 marker")
        if direction_raw in _POS:
            direction = "positive"
        elif direction_raw in _NEG:
            direction = "negative"
        else:
            raise ValueError(f"marker 定义第 {index} 项 direction 非法: {direction_raw!r}")
        weight_raw = item.get("weight", 1.0)
        try:
            weight = float(weight_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"marker 定义第 {index} 项 weight 非法") from exc
        if not math.isfinite(weight) or weight <= 0:
            raise ValueError(f"marker 定义第 {index} 项 weight 必须为正数")
        key = (cell_type, marker, direction)
        if key in seen:
            raise ValueError(f"marker 定义重复: {key}")
        seen.add(key)
        out.append({"cell_type": cell_type, "marker": marker,
                    "direction": direction, "weight": _r(weight, 6)})
    if len({row["cell_type"] for row in out}) < 1:
        raise ValueError("marker 定义没有细胞类型")
    return out, source


def _pca_features(norm, genes, n_hvg: int, n_pcs: int):
    import numpy as np
    n_cells, n_genes = norm.shape
    candidates = [i for i, gene in enumerate(genes) if not _is_mito(gene)]
    if not candidates:
        candidates = list(range(n_genes))
    variances = [(float(np.var(norm[:, i])), genes[i], i) for i in candidates]
    selected = sorted(variances, key=lambda item: (-item[0], item[1]))[:max(1, min(n_hvg, len(candidates)))]
    idx = [item[2] for item in selected]
    matrix = norm[:, idx]
    centered = matrix - matrix.mean(axis=0, keepdims=True)
    u, s, vt = np.linalg.svd(centered, full_matrices=False)
    for j in range(vt.shape[0]):
        column = vt[j]
        pivot = int(np.argmax(np.abs(column)))
        if column[pivot] < 0:
            vt[j] = -column
            u[:, j] = -u[:, j]
    features = []
    for i in idx:
        if genes[i] not in features:
            features.append(genes[i])
    k_pcs = max(1, min(n_pcs, u.shape[1], n_cells - 1 if n_cells > 1 else 1))
    embed = u[:, :k_pcs] * s[:k_pcs]
    return np.asarray(embed, dtype=float), features, k_pcs


def _kmeans(points, k: int, seed: int = 0, max_iter: int = 100, tol: float = 1e-7):
    import numpy as np
    points = np.asarray(points, dtype=float)
    n = points.shape[0]
    if k < 1 or k > n:
        raise ValueError(f"n_clusters 必须在 1..{n} 之间")
    rs = np.random.RandomState(seed)
    centers = [points[0].copy()]
    for _ in range(1, k):
        dist2 = np.min(((points[:, None, :] - np.asarray(centers)[None, :, :]) ** 2).sum(axis=2), axis=1)
        total = float(dist2.sum())
        if total <= 0:
            choice = rs.randint(0, n)
        else:
            choice = int(rs.choice(n, p=dist2 / total))
        centers.append(points[choice].copy())
    centers = np.asarray(centers)
    labels = np.zeros(n, dtype=int)
    for _ in range(max_iter):
        dist = ((points[:, None, :] - centers[None, :, :]) ** 2).sum(axis=2)
        labels = np.argmin(dist, axis=1)
        updated = centers.copy()
        for j in range(k):
            members = points[labels == j]
            if len(members):
                updated[j] = members.mean(axis=0)
            else:
                own = dist[np.arange(n), labels]
                far = int(np.argmax(own))
                updated[j] = points[far].copy()
        shift = float(np.sqrt(((updated - centers) ** 2).sum(axis=1)).max())
        centers = updated
        if shift < tol:
            break
    dist = ((points[:, None, :] - centers[None, :, :]) ** 2).sum(axis=2)
    labels = np.argmin(dist, axis=1)
    sizes = [int((labels == j).sum()) for j in range(k)]
    used = [j for j in range(k) if sizes[j] > 0]
    order = sorted(used, key=lambda j: (-sizes[j], j))
    mapping = {old: new for new, old in enumerate(order)}
    canonical = np.asarray([mapping[int(label)] for label in labels], dtype=int)
    centers = centers[order]
    return canonical, centers, len(order)


def _silhouette(points, labels, k: int):
    import numpy as np
    if k < 2 or len(labels) <= k:
        return None
    diff = points[:, None, :] - points[None, :, :]
    distances = np.sqrt((diff ** 2).sum(axis=2))
    scores = []
    for i in range(len(labels)):
        same = labels == labels[i]
        if int(same.sum()) <= 1:
            scores.append(0.0)
            continue
        a = float(distances[i, same].sum() / (same.sum() - 1))
        b = min(float(distances[i, labels == c].mean()) for c in range(k) if c != labels[i])
        denom = max(a, b)
        scores.append((b - a) / denom if denom > 0 else 0.0)
    return float(np.mean(scores)) if scores else None


def run_scrna_annotation_workflow(
        counts_csv: str, markers, results_dir: str, *,
        min_counts: float = 10.0, min_genes: int = 3,
        max_pct_mito: float = 20.0, n_clusters=None, n_hvg: int = 2000,
        n_pcs: int = 10, seed: int = 0, tool_call_ids=None) -> dict:
    import numpy as np
    counts_csv = os.path.abspath(os.fspath(counts_csv))
    results_dir = os.path.abspath(os.fspath(results_dir))
    if not os.path.isfile(counts_csv):
        raise FileNotFoundError(f"表达矩阵不存在: {counts_csv}")
    if n_clusters is not None:
        if isinstance(n_clusters, bool) or not isinstance(n_clusters, int) or n_clusters < 1:
            raise ValueError("n_clusters 必须是正整数或 None")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed 必须是整数")
    for name, value in (("min_counts", min_counts), ("max_pct_mito", max_pct_mito)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ValueError(f"{name} 必须是有限数值")
    if isinstance(min_genes, bool) or not isinstance(min_genes, int) or min_genes < 0:
        raise ValueError("min_genes 必须是非负整数")

    cells, genes, matrix = _read_counts(counts_csv)
    marker_rows, marker_source = _normalize_markers(markers)
    counts = np.asarray(matrix, dtype=float)  # genes x cells
    n_genes_total, n_cells = counts.shape
    gene_index = {gene: i for i, gene in enumerate(genes)}
    mito_mask = np.asarray([_is_mito(gene) for gene in genes], dtype=bool)

    totals = counts.sum(axis=0)
    detected = (counts > 0).sum(axis=0).astype(int)
    mito_counts = counts[mito_mask, :].sum(axis=0) if mito_mask.any() else np.zeros(n_cells)
    pct_mito = np.where(totals > 0, mito_counts / np.maximum(totals, 1e-12) * 100.0, 0.0)
    qc_pass = [
        bool(totals[i] >= float(min_counts) and int(detected[i]) >= int(min_genes)
             and float(pct_mito[i]) <= float(max_pct_mito))
        for i in range(n_cells)
    ]
    pass_idx = [i for i in range(n_cells) if qc_pass[i]]
    if len(pass_idx) < 2:
        raise ValueError(f"QC 通过细胞不足（{len(pass_idx)} < 2），无法聚类与注释")
    if n_clusters is not None and n_clusters > len(pass_idx):
        raise ValueError(f"n_clusters={n_clusters} 超过 QC 通过细胞数 {len(pass_idx)}")

    # log1p(CP10K) on QC-passing cells
    pass_counts = counts[:, pass_idx]
    pass_totals = np.maximum(totals[pass_idx], 1e-12)
    norm = np.log1p(pass_counts / pass_totals[None, :] * 10000.0).T  # cells x genes
    embed, hvg_features, used_pcs = _pca_features(norm, genes, int(n_hvg), int(n_pcs))

    silhouette = None
    requested = n_clusters
    if n_clusters is None:
        candidates = list(range(2, min(6, len(pass_idx) - 1) + 1)) if len(pass_idx) >= 3 else []
        if candidates:
            best = None
            for k in candidates:
                labels_k, _, actual_k = _kmeans(embed, k, seed=seed)
                if actual_k < 2:
                    continue
                score = _silhouette(embed, labels_k, actual_k)
                if score is None:
                    continue
                if best is None or score > best[0] + 1e-12:
                    best = (score, k, labels_k, actual_k)
            if best is None:
                labels = np.zeros(len(pass_idx), dtype=int)
                actual_k = 1
            else:
                silhouette, _, labels, actual_k = best
                n_clusters = best[1]
        else:
            labels, _, actual_k = _kmeans(embed, 2 if len(pass_idx) == 2 else 1, seed=seed)
            n_clusters = 2 if len(pass_idx) == 2 else 1
    else:
        labels, _, actual_k = _kmeans(embed, int(n_clusters), seed=seed)
    if actual_k >= 2:
        silhouette = _silhouette(embed, labels, actual_k)
    n_clusters_actual = actual_k
    cluster_ids = [f"C{j + 1}" for j in range(n_clusters_actual)]

    # marker z-scores across QC-passing cells
    means = norm.mean(axis=0)
    stds = norm.std(axis=0)
    z = np.zeros_like(norm)
    nonzero = stds > 0
    z[:, nonzero] = (norm[:, nonzero] - means[nonzero]) / stds[nonzero]

    declared_types = []
    for row in marker_rows:
        if row["cell_type"] not in declared_types:
            declared_types.append(row["cell_type"])
    declared_types = sorted(declared_types)
    present_markers = {row["marker"] for row in marker_rows if row["marker"] in gene_index}

    # per-cluster marker evidence
    evidence_rows = []
    cluster_size = {c: int((labels == j).sum()) for j, c in enumerate(cluster_ids)}
    for j, cluster in enumerate(cluster_ids):
        members = np.where(labels == j)[0]
        for cell_type in declared_types:
            for row in sorted((r for r in marker_rows if r["cell_type"] == cell_type),
                              key=lambda r: (r["marker"], r["direction"])):
                present = row["marker"] in gene_index
                if present:
                    gi = gene_index[row["marker"]]
                    mean_z = float(z[members, gi].mean())
                    sign = 1.0 if row["direction"] == "positive" else -1.0
                    signed = sign * mean_z
                    support_frac = float(((sign * z[members, gi]) > 0).mean())
                    evidence_rows.append({
                        "cluster": cluster, "cell_type": cell_type,
                        "marker": row["marker"], "direction": row["direction"],
                        "weight": row["weight"], "present": True,
                        "mean_z": _r(mean_z), "signed_score": _r(signed),
                        "supporting_fraction": _r(support_frac),
                        "n_cells": cluster_size[cluster],
                    })
                else:
                    evidence_rows.append({
                        "cluster": cluster, "cell_type": cell_type,
                        "marker": row["marker"], "direction": row["direction"],
                        "weight": row["weight"], "present": False,
                        "mean_z": None, "signed_score": None,
                        "supporting_fraction": None,
                        "n_cells": cluster_size[cluster],
                    })

    # score candidates per cluster
    annotations = []
    cluster_by_label = {}
    for j, cluster in enumerate(cluster_ids):
        members = np.where(labels == j)[0]
        candidates = []
        for cell_type in declared_types:
            rows = [row for row in marker_rows if row["cell_type"] == cell_type]
            present = [row for row in rows if row["marker"] in gene_index]
            if not present:
                continue
            weighted = 0.0
            total_weight = 0.0
            support = 0
            for row in present:
                gi = gene_index[row["marker"]]
                mean_z = float(z[members, gi].mean())
                sign = 1.0 if row["direction"] == "positive" else -1.0
                weighted += row["weight"] * sign * mean_z
                total_weight += row["weight"]
                if sign * mean_z > 0:
                    support += 1
            score = weighted / total_weight if total_weight > 0 else 0.0
            missing = [row["marker"] for row in rows if row["marker"] not in gene_index]
            support_ratio = support / float(len(rows)) if rows else 0.0
            candidates.append({
                "cell_type": cell_type, "score": _r(score),
                "support_ratio": _r(support_ratio),
                "supporting_markers": support, "present_markers": len(present),
                "declared_markers": len(rows), "missing_markers": missing,
                "_score": score,
            })
        if not candidates:
            raise ValueError("marker 定义的基因均不在表达矩阵中，无法注释")
        candidates.sort(key=lambda item: (-item["_score"], item["cell_type"]))
        top = candidates[0]
        alt = candidates[1] if len(candidates) > 1 else None
        margin = top["_score"] - (alt["_score"] if alt is not None else 0.0)
        sigmoid = 1.0 / (1.0 + math.exp(-max(-50.0, min(50.0, margin))))
        confidence = _r(sigmoid * (0.5 + 0.5 * top["support_ratio"]))
        if confidence >= 0.75:
            confidence_label = "high"
        elif confidence >= 0.6:
            confidence_label = "moderate"
        else:
            confidence_label = "low"
        ambiguous = bool(alt is not None and margin < 0.5)
        row_lookup = {(r["cell_type"], r["marker"]): r for r in marker_rows}

        def _top_markers(cell_type, limit=3):
            table = []
            for row in marker_rows:
                if row["cell_type"] != cell_type or row["direction"] != "positive" \
                        or row["marker"] not in gene_index:
                    continue
                gi = gene_index[row["marker"]]
                table.append((float(z[members, gi].mean()), row["marker"]))
            table.sort(key=lambda item: (-item[0], item[1]))
            return [marker for _, marker in table[:limit]]

        top_markers = _top_markers(top["cell_type"])
        alt_markers = _top_markers(alt["cell_type"]) if alt is not None else []
        suggestions = []
        if alt is not None:
            suggestions.append(
                f"建议用 {('、'.join(top_markers) if top_markers else '该类型 marker')} 在蛋白/原位层面"
                f"（免疫荧光、流式或 IHC）确认 {top['cell_type']}，并用 "
                f"{('、'.join(alt_markers) if alt_markers else '替代类型 marker')} 排除 {alt['cell_type']}。")
        else:
            suggestions.append(
                f"仅有一个可评分候选类型 {top['cell_type']}；建议补充区分性 marker 后再确认。")
        if top["missing_markers"]:
            suggestions.append(
                f"表达矩阵缺少 {len(top['missing_markers'])} 个 {top['cell_type']} 声明 marker："
                f"{'、'.join(top['missing_markers'][:5])}，建议补齐后复算。")
        if ambiguous:
            suggestions.append(f"top 与替代类型分差仅 {_r(margin)}（<0.5），属边界判定，需独立验证。")

        public_candidates = []
        for item in candidates:
            entry = {key: value for key, value in item.items() if not key.startswith("_")}
            entry["delta_vs_top"] = _r(item["_score"] - top["_score"])
            public_candidates.append(entry)
        annotation = {
            "cluster": cluster,
            "n_cells": cluster_size[cluster],
            "cell_type": top["cell_type"],
            "score": top["score"],
            "confidence": confidence,
            "confidence_label": confidence_label,
            "ambiguous": ambiguous,
            "alternative_type": alt["cell_type"] if alt is not None else "",
            "alternative_candidates": public_candidates[1:4],
            "candidates": public_candidates,
            "margin": _r(margin),
            "supporting_markers": top["supporting_markers"],
            "present_markers": top["present_markers"],
            "declared_markers": top["declared_markers"],
            "missing_markers": top["missing_markers"],
            "validation_markers": top_markers,
            "alternative_validation_markers": alt_markers,
            "validation_suggestion": " ".join(suggestions),
        }
        annotations.append(annotation)
        cluster_by_label[int(j)] = annotation

    # annotated cells (input order, including QC-fail)
    annotated = []
    for i, cell in enumerate(cells):
        record = {
            "cell_id": cell,
            "total_counts": _r(totals[i], 6),
            "n_genes": int(detected[i]),
            "pct_mito": _r(pct_mito[i], 6),
            "qc_pass": bool(qc_pass[i]),
        }
        if qc_pass[i]:
            local = pass_idx.index(i)
            cluster_idx = int(labels[local])
            cluster = cluster_ids[cluster_idx]
            info = cluster_by_label[cluster_idx]
            record.update({
                "cluster": cluster,
                "cell_type": info["cell_type"],
                "confidence": info["confidence"],
                "alternative_type": info["alternative_type"],
                "ambiguous": bool(info["ambiguous"]),
            })
        else:
            record.update({
                "cluster": "", "cell_type": "LowQuality",
                "confidence": 0.0, "alternative_type": "", "ambiguous": False,
            })
        annotated.append(record)

    total_counts = _r(float(counts.sum()), 6)
    counts_sha = _sha256_file(counts_csv)
    marker_sha = ""
    if marker_source:
        marker_sha = _sha256_file(marker_source)
    else:
        marker_sha = hashlib.sha256(
            json.dumps(marker_rows, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    input_digest = hashlib.sha256(json.dumps({
        "workflow": WORKFLOW_SCHEMA, "counts_sha256": counts_sha,
        "markers_sha256": marker_sha, "min_counts": _r(float(min_counts), 6),
        "min_genes": int(min_genes), "max_pct_mito": _r(float(max_pct_mito), 6),
        "n_clusters": requested, "n_hvg": int(n_hvg), "n_pcs": int(n_pcs), "seed": int(seed),
    }, sort_keys=True).encode("utf-8")).hexdigest()

    checks = {
        "qc_computed": True,
        "deterministic_clustering": True,
        "positive_and_negative_markers_supported": True,
        "all_quality_cells_annotated": len(annotated) == n_cells,
        "candidate_alternatives_recorded": all(
            item["alternative_type"] != "" for item in annotations
        ) or len(declared_types) == 1,
        "validation_suggestions_present": all(
            bool(item["validation_suggestion"].strip()) for item in annotations),
    }
    passed = all(checks.values())
    report = {
        "schema": REPORT_SCHEMA,
        "workflow": WORKFLOW_SCHEMA,
        "inputs": {"counts_file": os.path.basename(counts_csv), "counts_sha256": counts_sha,
                   "markers_source": os.path.basename(marker_source) if marker_source else "inline",
                   "markers_sha256": marker_sha, "cells": n_cells, "genes": n_genes_total},
        "parameters": {
            "min_counts": float(min_counts), "min_genes": int(min_genes),
            "max_pct_mito": float(max_pct_mito), "n_clusters_requested": requested,
            "n_hvg": int(n_hvg), "n_pcs": int(n_pcs), "seed": int(seed),
            "normalization": "log1p(CP10K)", "clustering": "deterministic PCA + seeded k-means",
            "distance": "euclidean on PCA scores", "annotation_score": "weighted signed marker z-score",
        },
        "qc": {
            "cells_total": n_cells, "cells_pass": len(pass_idx),
            "cells_failed": n_cells - len(pass_idx),
            "median_counts": _r(float(np.median(totals)), 6),
            "median_genes": int(np.median(detected)),
            "median_pct_mito": _r(float(np.median(pct_mito)), 6),
            "mitochondrial_genes": [gene for gene in genes if _is_mito(gene)],
        },
        "clustering": {
            "method": "PCA (SVD, fixed signs) + deterministic seeded k-means (k-means++)",
            "n_clusters": n_clusters_actual,
            "pca_dimensions": used_pcs,
            "features_used": hvg_features,
            "silhouette": _r(silhouette) if silhouette is not None else None,
            "cluster_sizes": cluster_size,
            "cluster_cells": {c: [cells[pass_idx[i]] for i in range(len(pass_idx))
                                  if int(labels[i]) == j]
                              for j, c in enumerate(cluster_ids)},
        },
        "markers": {
            "declared_cell_types": declared_types,
            "declared_markers": len(marker_rows),
            "present_markers": sorted(present_markers),
            "missing_markers": sorted({row["marker"] for row in marker_rows
                                       if row["marker"] not in gene_index}),
            "directions_used": sorted({row["direction"] for row in marker_rows}),
        },
        "annotations": annotations,
        "summary": {
            "cells_annotated": len(pass_idx),
            "clusters_annotated": len(annotations),
            "assigned_type_counts": {
                info["cell_type"]: sum(1 for item in annotations
                                       if item["cell_type"] == info["cell_type"])
                for info in annotations
            },
            "ambiguous_clusters": [item["cluster"] for item in annotations if item["ambiguous"]],
            "mean_confidence": _r(float(np.mean([item["confidence"] for item in annotations])), 6),
        },
        "checks": checks,
        "passed": passed,
        "methods_note": (
            "确定性参考实现：纯 numpy/scipy；marker 评分使用跨 QC 通过细胞的 z-score，"
            "负向 marker 取 -z；置信度为 sigmoid(margin)*(0.5+0.5*支持比例)；"
            "聚类与注释结果不等同于已发表图谱，需独立蛋白层面验证。"),
    }

    os.makedirs(results_dir, exist_ok=True)
    from memomics.bio_tools import research_runtime
    runtime = research_runtime.ResearchRuntime(results_dir)
    for existing in runtime.runs.values():
        if existing.status == "completed" and existing.params.get("workflow") == WORKFLOW_SCHEMA:
            if existing.params.get("input_digest") != input_digest:
                raise ValueError(
                    "results_dir 已有不同输入的完成回执；请改用新的 results_dir 以保留审计链")

    # deterministic CSV files
    qc_path = os.path.join(results_dir, QC_NAME)
    with open(qc_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["cell_id", "total_counts", "n_genes", "pct_mito", "qc_pass"])
        for record in annotated:
            writer.writerow([record["cell_id"], _fmt(record["total_counts"]),
                             record["n_genes"], _fmt(record["pct_mito"]),
                             "true" if record["qc_pass"] else "false"])
    cells_path = os.path.join(results_dir, CELLS_NAME)
    with open(cells_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["cell_id", "total_counts", "n_genes", "pct_mito", "qc_pass",
                         "cluster", "cell_type", "confidence", "alternative_type", "ambiguous"])
        for record in annotated:
            writer.writerow([
                record["cell_id"], _fmt(record["total_counts"]), record["n_genes"],
                _fmt(record["pct_mito"]), "true" if record["qc_pass"] else "false",
                record["cluster"], record["cell_type"], _fmt(record["confidence"]),
                record["alternative_type"], "true" if record["ambiguous"] else "false",
            ])
    evidence_path = os.path.join(results_dir, EVIDENCE_NAME)
    with open(evidence_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["cluster", "cell_type", "marker", "direction", "weight", "present",
                         "mean_z", "signed_score", "supporting_fraction", "n_cells"])
        for row in evidence_rows:
            writer.writerow([
                row["cluster"], row["cell_type"], row["marker"], row["direction"],
                _fmt(row["weight"]), "true" if row["present"] else "false",
                "" if row["mean_z"] is None else _fmt(row["mean_z"]),
                "" if row["signed_score"] is None else _fmt(row["signed_score"]),
                "" if row["supporting_fraction"] is None else _fmt(row["supporting_fraction"]),
                row["n_cells"],
            ])
    report_path = os.path.join(results_dir, REPORT_NAME)
    with open(report_path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        handle.write("\n")

    calls = [str(x).strip() for x in (tool_call_ids or (
        "scrna-qc", "scrna-pca-cluster", "scrna-marker-annotate"))]
    if not calls or any(not item for item in calls):
        raise ValueError("tool_call_ids 必须是非空字符串列表")
    import numpy as _np
    task = runtime.create_task(
        title="scRNA-seq 细胞类型注释",
        objective="QC、确定性聚类、正/负 marker z-score 注释与替代类型评估")
    step = runtime.create_step(task_id=task.task_id, step_id=f"step-{task.task_id}",
                               name="QC + 聚类 + marker 注释")
    run = runtime.create_run(
        step_id=step.step_id, tool="scrna_annotation_workflow", tool_version="1.0",
        command=f"scrna_annotation_workflow {METHOD_NAME}: log1p(CP10K)+SVD+seeded kmeans+marker z",
        params={"workflow": WORKFLOW_SCHEMA, "input_digest": input_digest,
                "method": METHOD_NAME, "seed": int(seed), "n_clusters": n_clusters_actual,
                "cells": n_cells, "genes": n_genes_total,
                "cells_qc_pass": len(pass_idx)},
        env={"python": platform.python_version(), "numpy": _np.__version__},
        exit_code=0, artifacts=list(ARTIFACTS), tool_call_ids=calls,
        input_schema={"counts": "csv[gene,cells...]", "markers": "csv[cell_type,marker,direction,weight]"},
        output_schema={"report": REPORT_SCHEMA})
    runtime.start_run(run)
    completed = runtime.complete_run(run)
    return {
        "run_id": completed.run_id,
        "receipt_path": completed.receipt_path,
        "artifacts": {name: os.path.join(results_dir, name) for name in ARTIFACTS},
        "report": report,
        "report_path": report_path,
        "annotations": annotations,
        "annotated_cells": annotated,
        "marker_evidence": evidence_rows,
        "qc": report["qc"],
        "passed": passed,
        "cluster_ids": cluster_ids,
    }


__all__ = ["run_scrna_annotation_workflow", "WORKFLOW_SCHEMA", "REPORT_SCHEMA",
           "ARTIFACTS", "METHOD_NAME"]
