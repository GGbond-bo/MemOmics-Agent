# -*- coding: utf-8 -*-
"""Executable two-group differential-expression workflow (Python reference).

This is a transparent Python reference implementation (Welch t-test +
Mann-Whitney U on log2(count+1)), **not** a DESeq2/edgeR replacement.

Steps:
  1. Parse counts CSV (rows = genes, columns = samples) and metadata CSV
     (sample, group; optional batch column recorded).
  2. Validate the design: sample sets align 1:1, exactly two groups, every
     group has >= min_replicates, counts are finite and non-negative.
  3. Per gene: log2(count+1), log2FC = mean(case) - mean(control);
     method 1 = Welch t-test (Cohen's d), method 2 = Mann-Whitney U
     (rank-biserial effect size); Benjamini-Hochberg FDR within each method.
  4. Emit ``deg_results.csv`` and ``statistical_report.json`` (deterministic),
     register one completed ExecutionRun per method (params.method records
     the method so the claim ledger can verify >=2 distinct methods), and
     write ``claims/validation/statistical_gate_report.v1.json`` bound to
     both run_ids.

Caveats recorded in the report: no normalization/library-size correction
beyond log2(count+1), no covariate modelling, and small-n rank tests are
conservative.  Use this as an auditable reference, not a production DE suite.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import platform

WORKFLOW_SCHEMA = "memomics.differential_expression_workflow.v1"
REPORT_SCHEMA = "memomics.differential_expression_report.v1"
GATE_SCHEMA = "memomics.statistical_gate_report.v1"
GATE_REPORT_REL = os.path.join("claims", "validation", "statistical_gate_report.v1.json")
CSV_NAME = "deg_results.csv"
REPORT_NAME = "statistical_report.json"
ARTIFACTS = (CSV_NAME, REPORT_NAME)
METHODS = ("welch_t_test", "mann_whitney_u")
_SAMPLE_COLS = ("sample", "sample_id", "sampleid", "sample id")
_GROUP_COLS = ("group", "condition", "label", "arm")
_BATCH_COLS = ("batch", "lane", "donor")
_CSV_COLUMNS = (
    "gene", "mean_control_log2", "mean_case_log2", "log2_fold_change",
    "welch_t", "welch_p", "welch_padj", "welch_cohens_d",
    "mwu_u", "mwu_p", "mwu_padj", "mwu_rank_biserial",
    "direction", "significant_welch", "significant_mwu", "concordant",
)


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fmt(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return format(value, ".10g")
    return str(value)


def _parse_counts(path: str):
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    if len(rows) < 2:
        raise ValueError("counts CSV 至少需要表头和一行基因数据")
    header = [cell.strip() for cell in rows[0]]
    if len(header) < 3:
        raise ValueError("counts CSV 至少需要 2 个样本列")
    samples = header[1:]
    if any(not name for name in samples):
        raise ValueError("counts CSV 存在空样本名")
    if len(set(samples)) != len(samples):
        raise ValueError("counts CSV 样本名重复")
    genes = []
    matrix = []
    seen = set()
    for line_no, row in enumerate(rows[1:], 2):
        if not row or all(not cell.strip() for cell in row):
            continue
        if len(row) != len(header):
            raise ValueError(f"counts CSV 第 {line_no} 行列数与表头不一致")
        gene = row[0].strip()
        if not gene:
            raise ValueError(f"counts CSV 第 {line_no} 行基因名为空")
        if gene in seen:
            raise ValueError(f"counts CSV 基因名重复: {gene}")
        seen.add(gene)
        values = []
        for cell in row[1:]:
            try:
                value = float(cell)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"counts CSV 第 {line_no} 行存在非数值: {cell!r}") from exc
            if not math.isfinite(value):
                raise ValueError(f"counts CSV 第 {line_no} 行存在非有限数值: {cell!r}")
            if value < 0:
                raise ValueError(f"counts CSV 第 {line_no} 行存在负数 counts: {cell!r}")
            values.append(value)
        genes.append(gene)
        matrix.append(values)
    if not genes:
        raise ValueError("counts CSV 没有基因数据行")
    return samples, genes, matrix


def _column(header, aliases, label):
    lookup = {name.strip().casefold(): idx for idx, name in enumerate(header)}
    for alias in aliases:
        idx = lookup.get(alias)
        if idx is not None:
            return idx
    raise ValueError(f"metadata CSV 缺少 {label} 列（可接受列名: {', '.join(aliases)}）")


def _parse_metadata(path: str, samples: list, min_replicates: int):
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    if len(rows) < 2:
        raise ValueError("metadata CSV 至少需要表头和一行样本")
    header = [cell.strip() for cell in rows[0]]
    sample_idx = _column(header, _SAMPLE_COLS, "sample")
    group_idx = _column(header, _GROUP_COLS, "group")
    batch_idx = None
    for alias in _BATCH_COLS:
        if any(name.casefold() == alias for name in header):
            batch_idx = [name.casefold() for name in header].index(alias)
            break
    meta = {}
    batches = {}
    for line_no, row in enumerate(rows[1:], 2):
        if not row or all(not cell.strip() for cell in row):
            continue
        if len(row) != len(header):
            raise ValueError(f"metadata CSV 第 {line_no} 行列数与表头不一致")
        sample = row[sample_idx].strip()
        group = row[group_idx].strip()
        if not sample:
            raise ValueError(f"metadata CSV 第 {line_no} 行 sample 为空")
        if not group:
            raise ValueError(f"metadata CSV 第 {line_no} 行 group 为空")
        if sample in meta:
            raise ValueError(f"metadata CSV sample 重复: {sample}")
        meta[sample] = group
        if batch_idx is not None:
            batches[sample] = row[batch_idx].strip()

    counts_set = set(samples)
    meta_set = set(meta)
    if counts_set != meta_set:
        missing = sorted(counts_set - meta_set)
        extra = sorted(meta_set - counts_set)
        raise ValueError(f"counts 与 metadata 的样本集合不一致: missing={missing}, extra={extra}")

    # First-seen order over the counts header: first group is the comparator
    # ("control"), second group is the perturbed arm ("case").
    groups = []
    for sample in samples:
        value = meta[sample]
        if value not in groups:
            groups.append(value)
    if len(groups) != 2:
        raise ValueError(f"仅支持两组比较，当前 group 数={len(groups)}: {groups}")
    sizes = {group: sum(1 for sample in samples if meta[sample] == group) for group in groups}
    for group, size in sizes.items():
        if size < min_replicates:
            raise ValueError(f"每组至少需要 {min_replicates} 个重复；group {group!r} 只有 {size} 个")
    control, case = groups[0], groups[1]
    return {
        "meta": meta, "groups": groups, "sizes": sizes,
        "control": control, "case": case,
        "batches": batches if batch_idx is not None else None,
    }


def _benjamini_hochberg(pvalues: list) -> list:
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: (pvalues[i], i))
    adjusted = [1.0] * m
    running = 1.0
    for position in range(m - 1, -1, -1):
        idx = order[position]
        rank = position + 1
        value = min(running, pvalues[idx] * m / rank, 1.0)
        running = value
        adjusted[idx] = max(0.0, value)
    return adjusted


def _mean(values):
    return sum(values) / len(values)


def _variance(values):
    mean = _mean(values)
    return sum((value - mean) ** 2 for value in values) / (len(values) - 1)


def _welch(case, control):
    from scipy import stats
    result = stats.ttest_ind(case, control, equal_var=False)
    p = float(result.pvalue)
    t = float(result.statistic)
    if not math.isfinite(p):
        p = 1.0
    if not math.isfinite(t):
        t = 0.0
    n1, n0 = len(case), len(control)
    var1, var0 = _variance(case), _variance(control)
    pooled = math.sqrt(((n1 - 1) * var1 + (n0 - 1) * var0) / (n1 + n0 - 2))
    diff = _mean(case) - _mean(control)
    effect = diff / max(pooled, 1e-12)
    if not math.isfinite(effect):
        effect = 0.0
    return t, p, effect


def _mwu(case, control):
    from scipy import stats
    result = stats.mannwhitneyu(case, control, alternative="two-sided")
    p = float(result.pvalue)
    u = float(result.statistic)
    if not math.isfinite(p):
        p = 1.0
    if not math.isfinite(u):
        u = len(case) * len(control) / 2.0
    effect = (2.0 * u) / (len(case) * len(control)) - 1.0
    return u, p, max(-1.0, min(1.0, effect))


def run_differential_expression_workflow(
        counts_csv: str, metadata_csv: str, results_dir: str, *,
        fdr_threshold: float = 0.05, effect_threshold: float = 1.0,
        min_replicates: int = 2, tool_call_ids=None) -> dict:
    counts_csv = os.path.abspath(os.fspath(counts_csv))
    metadata_csv = os.path.abspath(os.fspath(metadata_csv))
    results_dir = os.path.abspath(os.fspath(results_dir))
    if not os.path.isfile(counts_csv):
        raise FileNotFoundError(f"counts CSV 不存在: {counts_csv}")
    if not os.path.isfile(metadata_csv):
        raise FileNotFoundError(f"metadata CSV 不存在: {metadata_csv}")
    if isinstance(fdr_threshold, bool) or not isinstance(fdr_threshold, (int, float)) \
            or not (0 < float(fdr_threshold) <= 1):
        raise ValueError("fdr_threshold 必须在 (0, 1] 内")
    if isinstance(effect_threshold, bool) or not isinstance(effect_threshold, (int, float)) \
            or float(effect_threshold) < 0:
        raise ValueError("effect_threshold 必须是非负数")
    if isinstance(min_replicates, bool) or not isinstance(min_replicates, int) or min_replicates < 2:
        raise ValueError("min_replicates 必须是 >=2 的整数")
    fdr_threshold = float(fdr_threshold)
    effect_threshold = float(effect_threshold)

    samples, genes, matrix = _parse_counts(counts_csv)
    design = _parse_metadata(metadata_csv, samples, min_replicates)
    meta = design["meta"]
    case_idx = [i for i, sample in enumerate(samples) if meta[sample] == design["case"]]
    control_idx = [i for i, sample in enumerate(samples) if meta[sample] == design["control"]]

    transformed = [[math.log2(value + 1.0) for value in row] for row in matrix]
    rows = []
    for gene, raw, logs in zip(genes, matrix, transformed):
        case = [logs[i] for i in case_idx]
        control = [logs[i] for i in control_idx]
        mean_case = _mean(case)
        mean_control = _mean(control)
        log2fc = mean_case - mean_control
        welch_t, welch_p, cohens_d = _welch(case, control)
        mwu_u, mwu_p, rank_biserial = _mwu(case, control)
        direction = "up" if log2fc > 0 else ("down" if log2fc < 0 else "flat")
        rows.append({
            "gene": gene, "mean_control_log2": mean_control, "mean_case_log2": mean_case,
            "log2_fold_change": log2fc, "welch_t": welch_t, "welch_p": welch_p,
            "welch_cohens_d": cohens_d, "mwu_u": mwu_u, "mwu_p": mwu_p,
            "mwu_rank_biserial": rank_biserial, "direction": direction,
        })

    welch_padj = _benjamini_hochberg([row["welch_p"] for row in rows])
    mwu_padj = _benjamini_hochberg([row["mwu_p"] for row in rows])
    for row, wp, mp in zip(rows, welch_padj, mwu_padj):
        row["welch_padj"] = wp
        row["mwu_padj"] = mp
        row["significant_welch"] = bool(
            wp < fdr_threshold and abs(row["log2_fold_change"]) >= effect_threshold)
        row["significant_mwu"] = bool(
            mp < fdr_threshold and abs(row["log2_fold_change"]) >= effect_threshold)
        row["concordant"] = bool(
            row["significant_welch"] and row["significant_mwu"]
            and row["direction"] == ("up" if row["log2_fold_change"] > 0 else "down"))

    concordant = sum(1 for row in rows if row["concordant"])
    conflicts = sum(1 for row in rows if row["significant_welch"] != row["significant_mwu"])
    welch_sig = sum(1 for row in rows if row["significant_welch"])
    mwu_sig = sum(1 for row in rows if row["significant_mwu"])
    up = sum(1 for row in rows if row["concordant"] and row["direction"] == "up")
    down = sum(1 for row in rows if row["concordant"] and row["direction"] == "down")

    def _padj_ok(p_list, padj_list):
        return all(
            0.0 <= adj <= 1.0 and math.isfinite(adj) and adj + 1e-12 >= p
            for p, adj in zip(p_list, padj_list))

    checks = {
        "design_and_qc": True,
        "fdr": _padj_ok([row["welch_p"] for row in rows], welch_padj)
               and _padj_ok([row["mwu_p"] for row in rows], mwu_padj),
        "multiple_testing": True,  # BH applied independently to both full p-value vectors
        "effect_size": all(math.isfinite(row["welch_cohens_d"])
                           and -1.0 <= row["mwu_rank_biserial"] <= 1.0 for row in rows),
        "direction_consistent": conflicts == 0,
        "concordant_signal": concordant >= 1,
    }
    passed = all(checks.values())

    from scipy import __version__ as scipy_version
    import numpy as _numpy
    counts_sha = _sha256_file(counts_csv)
    metadata_sha = _sha256_file(metadata_csv)
    input_digest = hashlib.sha256(json.dumps({
        "workflow": WORKFLOW_SCHEMA, "counts_sha256": counts_sha,
        "metadata_sha256": metadata_sha, "fdr_threshold": fdr_threshold,
        "effect_threshold": effect_threshold, "min_replicates": min_replicates,
    }, sort_keys=True).encode("utf-8")).hexdigest()

    report = {
        "schema": REPORT_SCHEMA,
        "workflow": WORKFLOW_SCHEMA,
        "inputs": {"counts_sha256": counts_sha, "metadata_sha256": metadata_sha,
                   "genes": len(rows), "samples": len(samples)},
        "design": {
            "control": design["control"], "case": design["case"],
            "groups": {group: [s for s in samples if meta[s] == group]
                       for group in design["groups"]},
            "group_sizes": design["sizes"],
            "design_matrix": {"columns": ["intercept", "group_case"], "rank": 2,
                              "full_rank": True,
                              "rows": [[1, 1 if meta[s] == design["case"] else 0] for s in samples]},
            "batches": design["batches"],
        },
        "parameters": {
            "fdr_threshold": fdr_threshold, "effect_threshold": effect_threshold,
            "min_replicates": min_replicates, "pseudocount": 1.0,
            "transformation": "log2(count + 1)",
            "fold_change": "mean(log2(case+1)) - mean(log2(control+1))",
            "fdr_method": "benjamini_hochberg",
            "methods": list(METHODS),
        },
        "qc": {
            "sample_metadata_aligned": True, "samples": len(samples), "genes": len(rows),
            "non_negative_counts": True, "finite_counts": True,
            "min_replicates_ok": True, "group_sizes": design["sizes"],
        },
        "summary": {
            "genes": len(rows), "welch_significant": welch_sig, "mwu_significant": mwu_sig,
            "concordant_methods": concordant, "method_conflicts": conflicts,
            "concordant_up": up, "concordant_down": down,
        },
        "checks": checks,
        "passed": passed,
        "implementation_note": (
            "Python 参考实现（Welch t-test + Mann-Whitney U，BH-FDR），"
            "非 DESeq2/edgeR；未做文库大小归一化与协变量建模，小样本秩检验偏保守。"),
    }

    os.makedirs(results_dir, exist_ok=True)
    from memomics.bio_tools import research_runtime
    runtime = research_runtime.ResearchRuntime(results_dir)
    for existing in runtime.runs.values():
        if existing.status == "completed" and existing.params.get("workflow") == WORKFLOW_SCHEMA:
            if existing.params.get("input_digest") != input_digest:
                raise ValueError(
                    "results_dir 已有不同输入的完成回执；请改用新的 results_dir 以保留审计链")

    # deterministic CSV + report
    csv_path = os.path.join(results_dir, CSV_NAME)
    with open(csv_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(_CSV_COLUMNS)
        for row in rows:
            writer.writerow([_fmt(row[name]) for name in _CSV_COLUMNS])
    report_path = os.path.join(results_dir, REPORT_NAME)
    with open(report_path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        handle.write("\n")

    calls = [str(x).strip() for x in (tool_call_ids or (
        "deg-load-design", "deg-compute-welch", "deg-compute-mwu"))]
    if not calls or any(not item for item in calls):
        raise ValueError("tool_call_ids 必须是非空字符串列表")
    env = {"python": platform.python_version(), "scipy": scipy_version,
           "numpy": _numpy.__version__}
    base_params = {
        "workflow": WORKFLOW_SCHEMA, "input_digest": input_digest,
        "genes": len(rows), "samples": len(samples),
        "fdr_threshold": fdr_threshold, "effect_threshold": effect_threshold,
        "control": design["control"], "case": design["case"],
    }
    run_ids = []
    receipts = []
    for method in METHODS:
        task = runtime.create_task(
            title=f"两组差异表达（{method}）",
            objective="检查设计矩阵并用两种统计方法检验组间差异，BH-FDR 控制")
        step = runtime.create_step(task_id=task.task_id, step_id=f"step-{task.task_id}",
                                   name="统计检验与汇总")
        params = dict(base_params, method=method)
        run = runtime.create_run(
            step_id=step.step_id, tool="differential_expression_workflow",
            tool_version="1.0",
            command=f"differential_expression_workflow {method}: log2(count+1) + BH-FDR",
            params=params, env=env, exit_code=0, artifacts=list(ARTIFACTS),
            tool_call_ids=calls,
            input_schema={"counts": "csv[gene,samples...]",
                          "metadata": "csv[sample,group,batch?]"},
            output_schema={"csv": CSV_NAME, "report": REPORT_SCHEMA})
        runtime.start_run(run)
        completed = runtime.complete_run(run)
        run_ids.append(completed.run_id)
        receipts.append(completed.receipt_path)

    gate_checks = {
        "fdr": bool(checks["fdr"]),
        "multiple_testing": bool(checks["multiple_testing"]),
        "effect_size": bool(checks["effect_size"]),
        "direction_consistent": bool(checks["direction_consistent"]),
    }
    gate_report = {
        "schema": GATE_SCHEMA,
        "workflow": WORKFLOW_SCHEMA,
        "run_ids": list(run_ids),
        "methods": list(METHODS),
        "passed": bool(passed),
        "checks": gate_checks,
        "evidence": {
            "statistical_report": REPORT_NAME,
            "statistical_report_sha256": _sha256_file(report_path),
            "fdr_method": "benjamini_hochberg",
            "fdr_threshold": fdr_threshold,
            "effect_threshold": effect_threshold,
            "concordant_methods": concordant,
            "method_conflicts": conflicts,
            "signal_present": bool(checks["concordant_signal"]),
        },
    }
    gate_abs = os.path.join(results_dir, GATE_REPORT_REL)
    os.makedirs(os.path.dirname(gate_abs), exist_ok=True)
    with open(gate_abs, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(gate_report, handle, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        handle.write("\n")

    return {
        "run_ids": run_ids,
        "receipts": receipts,
        "results_csv": csv_path,
        "report_path": report_path,
        "gate_report_path": gate_abs,
        "gate_report_rel": GATE_REPORT_REL.replace(os.sep, "/"),
        "gate_passed": passed,
        "summary": report["summary"],
        "report": report,
        "gate_report": gate_report,
        "input_digest": input_digest,
    }


__all__ = [
    "run_differential_expression_workflow", "WORKFLOW_SCHEMA", "REPORT_SCHEMA",
    "GATE_SCHEMA", "ARTIFACTS", "METHODS", "GATE_REPORT_REL",
]
