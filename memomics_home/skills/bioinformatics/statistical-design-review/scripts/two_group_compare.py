#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""两组比较（小样本）→ 固定表头 CSV：Welch 双侧 t + Hedges' g + BH-FDR。

核心计算使用 SciPy、statsmodels 和 NumPy 的公开函数。缺包或版本不符时停止。
项目参考版本见 requirements-lock.txt。运行时的包版本和函数名在标准错误流中输出。

输入：长表 CSV，默认列名 sample,donor,group,gene,expr。每个独立对象每个指标恰有一行。
      样本和独立对象 ID 必须分列。可另含 batch，以核对批次混杂。组名由 --groups 指定。
输出：每基因一行的 CSV，表头固定
      gene,mean_<A>,mean_<B>,pvalue,effect_size,qvalue,test_method,differential
      只新建文件。均值和概率默认保留 6 位小数，极小非零概率用科学计数法。
      effect_size = Hedges' g（正 = B 组高）；differential 默认按未舍入的 BH q 判定。

用法：
  python two_group_compare.py --input expr.csv --output out.csv --groups Aging,T2D
  python two_group_compare.py --selftest        # 自证：与 2026-10-18 实测产物逐位核对

仅适用于两组独立观测。Welch 统计量方向为 A-B，效应量方向为 B-A。
功效规划按等样本量、等方差两独立组模型给出 Cohen's d，不等于 Welch 检验的实际功效。
"""
import argparse
import csv
import os
import re
import sys
import unicodedata
from importlib.metadata import version
from pathlib import Path

# This template is distributed with the project's lock file. A release update
# needs both the API regression tests and the corresponding lock update.
RELEASES = {"numpy": "2.4.6", "scipy": "1.18.0", "statsmodels": "0.14.6"}
try:
    import numpy as np
    import scipy
    import statsmodels
    from scipy import stats
    from statsmodels.stats import meta_analysis, multitest, power as sm_power
    for package in (np, scipy, statsmodels):
        name = package.__name__
        if package.__version__ != RELEASES[name] or version(name) != RELEASES[name]:
            raise ImportError(f"{name} 要求 {RELEASES[name]}，实际导入 {package.__version__}")
except (ImportError, AttributeError, OSError, ValueError) as exc:
    raise ImportError(
        "统计依赖不可用，请核对 requirements-lock.txt 并使用兼容的已发布环境。"
        f"已停止计算，无手写替代。{exc}"
    ) from exc


def show_methods():
    print(f"[packages] numpy={np.__version__} scipy={scipy.__version__} "
          f"statsmodels={statsmodels.__version__}", file=sys.stderr)
    print("[methods] numpy.mean, numpy.std(ddof=1), "
          "scipy.stats.ttest_ind(equal_var=False, alternative=two-sided), "
          "statsmodels.stats.meta_analysis.effectsize_smd(B,A), "
          "statsmodels.stats.multitest.multipletests(method=fdr_bh), "
          "statsmodels.stats.power.TTestIndPower.solve_power (balanced design only)",
          file=sys.stderr)


def _observations(values):
    values = np.asarray(values, dtype=float)
    if values.ndim != 1 or values.size < 2 or not np.isfinite(values).all():
        raise ValueError("每组至少需要两个有限数值，不自动删除缺失观测")
    return values


def welch_ttest(x1, x2):
    """Return the legacy (t for A-B, df, two-sided p) tuple."""
    result = stats.ttest_ind(_observations(x1), _observations(x2), equal_var=False,
                             alternative="two-sided", nan_policy="raise")
    values = (result.statistic, result.df, result.pvalue)
    if not np.isfinite(values).all():
        raise ValueError("Welch 检验不可估计，请检查组内变异与数值精度")
    if result.pvalue == 0:
        raise ValueError("SciPy 双侧 Welch 检验的 P 值发生数值下溢，已停止。请复核输入与数值精度，不能报告 P=0。")
    return tuple(map(float, values))


def hedges_g(x1, x2):
    """Bias-corrected standardized mean difference, positive for B > A."""
    a, b = _observations(x1), _observations(x2)
    g, _ = meta_analysis.effectsize_smd(
        np.mean(b), np.std(b, ddof=1), b.size,
        np.mean(a), np.std(a, ddof=1), a.size,
    )
    if not np.isfinite(g):
        raise ValueError("Hedges' g 不可估计，请检查组内变异")
    return float(g)


def bh_fdr(pvals):
    values = np.asarray(pvals, dtype=float)
    if (values.ndim != 1 or not np.isfinite(values).all()
            or np.any(values < 0) or np.any(values > 1)):
        raise ValueError("BH 校正要求有限的 [0, 1] 概率")
    if not values.size:
        return []
    return multitest.multipletests(values, method="fdr_bh")[1].tolist()


def mde_two_sample(n, alpha=0.05, power=0.80):
    """Minimum detectable |Cohen's d| under an equal-variance, balanced design."""
    if type(n) is not int or n < 2 or not 0 < alpha < power < 1:
        raise ValueError("请提供每组 n >= 2 和 0 < alpha < power < 1")
    value = sm_power.TTestIndPower().solve_power(
        effect_size=None, nobs1=n, ratio=1, alpha=alpha, power=power, alternative="two-sided",
    )
    if not np.isfinite(value) or value <= 0:
        raise ValueError("未能求解最小可检测效应")
    return float(value)


# ---------------- 主流程 ----------------


def _aliases(*roots):
    return {root + suffix for root in roots for suffix in ("", "id", "no", "号", "编号")}


_SAMPLES = _aliases("sample", "样本")
_UNITS = _aliases("donor", "patient", "subject", "individual", "participant", "person",
                  "animal", "pair", "paired", "供者", "供体", "患者", "受试者", "个体",
                  "参与者", "病人", "配对", "对象")
_BATCHES = _aliases("batch", "lane", "批次")
_SUBUNITS = _aliases("cell", "barcode", "cellbarcode", "nucleus", "row", "library", "spot", "index",
                     "细胞", "细胞核", "条形码", "行", "文库")
_MISSING = {"", "na", "n/a", "n.a.", "nan", "null", "none", "<na>", ".", "missing",
            "未知", "未填", "-", "undefined", "缺失"}


def _normalized(value):
    return unicodedata.normalize("NFKC", value.strip()).casefold()


def _key(name):
    return re.sub(r"[.\s_-]", "", _normalized(name))


def _column(names, label, explicit=None, aliases=(), required=True):
    candidates = [i for i, key in enumerate(names) if key in aliases]
    if explicit is not None:
        key = _key(explicit)
        if key not in names:
            raise ValueError(f"缺少指定的 {label} 列")
        candidates = sorted(set(candidates) | {names.index(key)})
    if len(candidates) > 1:
        raise ValueError(f"存在多个 {label} 候选列，请先核实对应关系并统一列名")
    if not candidates and required:
        raise ValueError(f"缺少 {label} 列，不能按行数推断独立样本数")
    return candidates[0] if candidates else None


def load_long(path, gene_col, group_col, value_col, groups, *,
              sample_col=None, unit_col=None, batch_col=None):
    """Validate a complete sample × endpoint grid before invoking any test."""
    if (len(groups) != 2 or len({_normalized(s) for s in groups}) != 2
            or any(_normalized(s) in _MISSING for s in groups)):
        raise ValueError("必须指定两个非空、不同的组名")
    samples, units, batches, metrics = {}, {}, {}, {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, strict=True)
        names = [_key(v) for v in next(reader, [])]
        if not names or "" in names or len(set(names)) != len(names):
            raise ValueError("输入为空或表头有空列名、重复列名")
        if unit_col is not None and _key(unit_col) in _SAMPLES:
            raise ValueError("不能把 sample 样本列当作独立对象列，请用户核对并提供真实的供者或受试者 ID")
        sample = _column(names, "sample", sample_col, _SAMPLES)
        unit = _column(names, "donor/subject/patient", unit_col, _UNITS, required=False)
        batch = _column(names, "batch", batch_col, _BATCHES, required=False)
        gene = _column(names, "gene", gene_col)
        group = _column(names, "group", group_col)
        value = _column(names, "expr", value_col)
        cols = [i for i in (sample, unit, batch, gene, group, value) if i is not None]
        if len(set(cols)) != len(cols):
            raise ValueError("样本、独立对象、批次、指标、分组和数值请使用不同列")
        if (names[sample] in _SUBUNITS or (unit is not None and names[unit] in _SUBUNITS)
                or (_SUBUNITS.intersection(names) and (unit is None or names[unit] not in _UNITS))):
            raise ValueError("不能用行号、细胞或文库作为独立对象，请提供真实的样本和独立对象列")
        if unit is None:
            raise ValueError("缺少独立对象列，请用户核对并提供真实的供者或受试者 ID。不能复制或改名 sample 列。")
        spellings = {}
        for row in reader:
            where = f"CSV 第 {reader.line_num} 行"
            if len(row) != len(names):
                raise ValueError(f"{where}列数与表头不符")
            if any(i is not None and row[i] != row[i].strip() for i in (sample, unit, batch)):
                raise ValueError(f"{where}ID 或批次有首尾空格，请先核对原表")
            row = [v.strip() for v in row]
            if any(_normalized(row[i]) in _MISSING or not row[i].isprintable() for i in cols):
                raise ValueError(f"{where}有缺失的 ID、分组、批次、指标或数值，不自动删除")
            for i in (sample, unit, batch):
                if i is not None and spellings.setdefault((i, _normalized(row[i])), row[i]) != row[i]:
                    raise ValueError(f"{where}样本、对象 ID 或批次存在大小写或全半角歧义，请先核对原表")
            sid, grp, metric = row[sample], row[group], row[gene]
            uid = row[unit]
            block = row[batch] if batch is not None else None
            if grp not in groups:
                raise ValueError(f"{where}分组不在指定的两组中，请核对比较范围")
            try:
                val = float(row[value])
            except ValueError:
                raise ValueError(f"{where}数值格式无效") from None
            if not np.isfinite(val):
                raise ValueError(f"{where}存在非有限数值")
            if samples.setdefault(sid, (grp, uid, block)) != (grp, uid, block):
                raise ValueError(f"{where}同一样本的分组、独立对象或批次不一致")
            if units.setdefault(uid, sid) != sid:
                raise ValueError(f"{where}同一独立对象对应多个样本，请核对配对或重复采样设计")
            bucket = metrics.setdefault(metric, {})
            if sid in bucket:
                raise ValueError(f"{where}同一样本同一指标重复，不能作为独立观测")
            bucket[sid] = val
            if block is not None:
                batches.setdefault(grp, set()).add(block)

    if not metrics:
        raise ValueError("输入没有数据行")
    if all(_normalized(sid) == _normalized(meta[1]) for sid, meta in samples.items()):
        raise ValueError("独立对象列与样本列完全相同，无法核验独立性。请用户提供原始对象标识，不能复制或改名样本列。")
    by_group = {grp: sorted(sid for sid, meta in samples.items() if meta[0] == grp)
                for grp in groups}
    if any(len(ids) < 2 for ids in by_group.values()):
        raise ValueError("Welch 检验每组至少需要两个独立对象")
    if any(len(values) != len(samples) for values in metrics.values()):
        raise ValueError("各指标的样本集合不完整，请核对缺失数据及预设检验族")
    if batches and batches[groups[0]].isdisjoint(batches[groups[1]]):
        raise ValueError("组别与批次完全混杂，无法区分组别差异和批次差异")
    if len(set().union(*batches.values())) > 1:
        print("[设计] 多个批次，当前独立组比较未校正批次，请另行复核。", file=sys.stderr)
    if batch is None:
        print("[设计] 未提供批次列，无法排查批次混杂。", file=sys.stderr)
    print(f"[设计] 两组独立对象数（按 --groups 顺序）{len(by_group[groups[0]])}、"
          f"{len(by_group[groups[1]])}，完整检验族 {len(metrics)} 项。", file=sys.stderr)
    data = {metric: {grp: [values[sid] for sid in ids] for grp, ids in by_group.items()}
            for metric, values in metrics.items()}
    return data, list(metrics)


def _validate_digits(digits):
    if type(digits) is not int or not 1 <= digits <= 15:
        raise ValueError("--digits 必须是 1 到 15 之间的整数")


def compare(data, order, groups, alpha=0.05, flag="q", digits=6):
    _validate_digits(digits)
    if not order or set(order) != set(data) or len(order) != len(data):
        raise ValueError("检验族为空、重复或不完整")
    rows, pvals = [], []
    for g in order:
        x1, x2 = data[g].get(groups[0], []), data[g].get(groups[1], [])
        if len(x1) < 2 or len(x2) < 2:
            raise ValueError(f"{g}: 每组至少需两个观测，已停止以免改变检验族")
        _, _, p = welch_ttest(x1, x2)
        rows.append({"gene": g,
                     f"mean_{groups[0]}": float(np.mean(x1)),
                     f"mean_{groups[1]}": float(np.mean(x2)),
                     "pvalue": p,
                     "effect_size": hedges_g(x1, x2),
                     "n1": len(x1), "n2": len(x2)})
        pvals.append(p)
    qs = bh_fdr(pvals) if pvals else []
    for r, q in zip(rows, qs):
        r["qvalue"] = q
        crit = r["pvalue"] if flag == "p" else q
        r["differential"] = "yes" if crit < alpha else "no"
        r["test_method"] = f"Welch t-test (two-sided)"
    return rows


_OUTPUT_EXISTS = "输出路径已存在文件、目录或链接，请换用新的输出文件名。"


def _check_output(path):
    target = Path(path)
    if os.name == "nt" and ":" in os.path.splitdrive(str(target))[1]:
        raise ValueError("输出路径不能使用 Windows 备用数据流，请换用新的输出文件名。")
    if os.path.lexists(target):
        raise ValueError(_OUTPUT_EXISTS)
    if not target.parent.is_dir():
        raise ValueError("输出目录不存在，请先选择已有目录。")
    if any(p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
           for p in target.absolute().parents):
        raise ValueError("输出目录含符号链接或目录联接，请使用实际目录。")


def _probability(value, digits):
    if 0 < value < 10 ** -digits:
        return f"{value:.{digits}e}"
    return f"{value:.{digits}f}"


def write_csv(rows, groups, path, digits=6):
    _validate_digits(digits)
    _check_output(path)
    header = ["gene", f"mean_{groups[0]}", f"mean_{groups[1]}",
              "pvalue", "effect_size", "qvalue", "test_method", "differential"]
    # Preflight is advisory. Never truncate a file that appeared during analysis.
    try:
        stream = open(path, "x", encoding="utf-8", newline="")
    except FileExistsError as exc:
        raise ValueError(_OUTPUT_EXISTS) from exc
    with stream as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow([r["gene"],
                        f"{r[header[1]]:.{digits}f}",
                        f"{r[header[2]]:.{digits}f}",
                        _probability(r["pvalue"], digits),
                        f"{r['effect_size']:.4f}",
                        _probability(r["qvalue"], digits),
                        r["test_method"],
                        r["differential"]])
    return path


def report(rows, groups, flag):
    """打印表格 + 自动点出边界行（p<α 但 q>=α）。"""
    print(f"{'gene':8s}{'mean_' + groups[0]:>12s}{'mean_' + groups[1]:>12s}"
          f"{'pvalue':>12s}{'g':>10s}{'qvalue':>12s}  diff")
    for r in rows:
        print(f"{r['gene']:8s}{r[f'mean_{groups[0]}']:12.4f}{r[f'mean_{groups[1]}']:12.4f}"
              f" {_probability(r['pvalue'], 6):>11s}{r['effect_size']:10.4f}"
              f" {_probability(r['qvalue'], 6):>11s}  {r['differential']}")
    print(f"\n[flag] differential 判据 = {flag} < 0.05；另一口径的结果可能不同，回复里必须声明")
    border = [r["gene"] for r in rows if r["pvalue"] < 0.05 <= r["qvalue"]]
    if border:
        print(f"[边界行] p<0.05 但 q>=0.05（校正后不再显著，务必在回复里点出）: {', '.join(border)}")
    sizes = {(r["n1"], r["n2"]) for r in rows}
    if len(sizes) == 1 and rows[0]["n1"] == rows[0]["n2"]:
        n = rows[0]["n1"]
        print(f"[规划参考] 每组 n={n}，等方差双侧 t 检验，α=0.05，目标功效 80%，"
              f"最小可检测 |Cohen's d| = {mde_two_sample(n):.3f}。"
              "该值不代表实际 Welch 检验功效，也不能与 Hedges' g 直接比较。")
    else:
        print("[规划参考] 组别或指标样本量不同，未套用平衡设计的功效估计。")
    print("[局限] 不显著不能证明无差异。请核对独立重复、异常值、配对与混杂因素。")


# ---------------- 自证（与 2026-10-18 实测产物核对） ----------------

SELFTEST_X1 = [11.204, 10.136, 11.745, 10.403, 9.844, 10.396]          # Aging / GENE1
SELFTEST_X2 = [12.931, 13.032, 11.965, 13.947, 12.205, 12.495]          # T2D   / GENE1
SELFTEST_P = [0.00039433936510108435, 0.77589731051136, 0.027086822406778018,
              0.12494514746328732, 0.700847977551006, 0.11897473902969302]
SELFTEST_Q = [0.002366036190606506, 0.7758973105113599, 0.08126046722033406,
              0.18741772119493097, 0.7758973105113599, 0.18741772119493097]


def selftest():
    ok = True
    t, df, p = welch_ttest(SELFTEST_X1, SELFTEST_X2)
    g = hedges_g(SELFTEST_X1, SELFTEST_X2)
    checks = [("Welch df ≈ n1+n2-2 = 10", abs(df - 10.0) < 1e-3, df),
              ("Welch p = 0.000394", abs(p - 0.000394) < 5e-7, p),
              ("Hedges' g = 2.7777", abs(g - 2.7777) < 1e-3, g),
              ("t 符号（负 = 第一组低）", t < 0, t)]
    for name, good, val in checks:
        ok &= good
        tag = "  ok  " if good else "  FAIL"
        det = f"  (got {val:.6f})" if isinstance(val, float) else ""
        print(f"{tag} {name}{det}")
    q = bh_fdr(SELFTEST_P)
    for i, (got, want) in enumerate(zip(q, SELFTEST_Q)):
        good = abs(got - want) < 1e-9
        ok &= good
        print(("  ok  " if good else "  FAIL") + f" BH q[{i}] = {want:.6f} (got {got:.6f})")
    print("\nSELFTEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description="两组比较 → 固定表头 CSV（Welch + Hedges' g + BH）")
    ap.add_argument("--input", help="长表 CSV")
    ap.add_argument("--output", help="新建 CSV 文件，拒绝覆盖已有文件及链接")
    ap.add_argument("--groups", help="两组名，逗号分隔，如 Aging,T2D（顺序 = 输出列顺序）")
    ap.add_argument("--gene-col", default="gene")
    ap.add_argument("--group-col", default="group")
    ap.add_argument("--value-col", default="expr")
    ap.add_argument("--sample-col", help="样本 ID 列，默认识别 sample 或 sample_id")
    ap.add_argument("--unit-col", help="必需的真实独立对象列，默认识别 donor、patient、subject 等，不能复制样本列")
    ap.add_argument("--batch-col", help="批次列，默认识别 batch 或 batch_id")
    ap.add_argument("--flag", choices=["p", "q"], default="q",
                    help="differential 判据：BH 校正 q（默认）或原始 p")
    ap.add_argument("--digits", type=int, default=6, help="均值和概率的小数位数（1–15，默认 6）")
    ap.add_argument("--selftest", action="store_true", help="跑内置自证（不需输入文件）")
    a = ap.parse_args()

    show_methods()
    if a.selftest:
        return selftest()
    if not (a.input and a.output and a.groups):
        ap.error("需要 --input / --output / --groups（或 --selftest）")
    _validate_digits(a.digits)
    _check_output(a.output)
    groups = [s.strip() for s in a.groups.split(",")]
    data, order = load_long(a.input, a.gene_col, a.group_col, a.value_col, groups,
                            sample_col=a.sample_col, unit_col=a.unit_col, batch_col=a.batch_col)
    rows = compare(data, order, groups, flag=a.flag, digits=a.digits)
    report(rows, groups, a.flag)
    write_csv(rows, groups, a.output, digits=a.digits)
    print(f"\n[out] {a.output}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, csv.Error, OSError) as exc:
        sys.exit(f"[error] {exc}")
