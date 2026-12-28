"""Design checks and a one-endpoint, unadjusted mean contrast.

The WebUI and the model tool call the same pure function. No file access,
network, model, persistence, row identifiers or selection of a "best" test.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from decimal import Decimal

MAX_ROWS = 2000
TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}")
NUMBER = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
SCHEMA = "memomics.contrast.v1"


class ProbabilityUnderflow(ArithmeticError):
    """A finite t statistic has a strictly positive two-sided tail."""


def _number(raw):
    if not isinstance(raw, str) or len(raw) > 64 or not NUMBER.fullmatch(raw):
        raise ValueError
    value = float(raw)
    if not math.isfinite(value) or abs(value) > 1e100 or (value and abs(value) < 1e-100):
        raise ValueError
    if not value and Decimal(raw) != 0:
        raise ValueError
    return value


def _validate(payload):
    if not isinstance(payload, dict) or set(payload) != {"design", "rows"}:
        raise ValueError
    paired = payload["design"] == "paired"
    rows = payload["rows"]
    if payload["design"] not in ("independent", "paired") or not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError
    parsed = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"unit", "arm", "batch", "value"}:
            raise ValueError
        unit, arm, batch = row["unit"], row["arm"], row["batch"]
        if (not isinstance(unit, str) or not TOKEN.fullmatch(unit) or arm not in ("A", "B") or
                not isinstance(batch, str) or (batch and not TOKEN.fullmatch(batch))):
            raise ValueError
        parsed.append((unit, arm, batch, _number(row["value"])))
    return paired, sorted(parsed)


def _compute(a, b, paired, packages, functions):
    import numpy as np
    import scipy
    from scipy import stats

    packages.update(numpy=np.__version__, scipy=scipy.__version__)
    # A repeated-measures analysis is aligned by unit, never by input order.
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)

    def require_spread(values):
        # Explicitly check variation at floating-point resolution. A single
        # degenerate Welch arm or near-constant paired differences are unsafe.
        # Do not mutate Python's process-wide warnings policy in worker threads.
        if np.isclose(np.min(values), np.max(values), rtol=32 * np.finfo(float).eps, atol=0):
            raise ValueError

    with np.errstate(all="raise"):
        if paired:
            deltas = np.subtract(b, a)
            require_spread(deltas)
            test = stats.ttest_rel(b, a, alternative="two-sided", nan_policy="raise")
            effect = np.mean(deltas)
            variants = [np.mean(np.delete(deltas, i)) for i in range(len(deltas))]
        else:
            require_spread(a)
            require_spread(b)
            test = stats.ttest_ind(b, a, equal_var=False, alternative="two-sided", nan_policy="raise")
            effect = np.subtract(np.mean(b), np.mean(a))
            variants = [np.subtract(np.mean(b), np.mean(np.delete(a, i))) for i in range(len(a))]
            variants += [np.subtract(np.mean(np.delete(b, i)), np.mean(a)) for i in range(len(b))]
        if test.pvalue == 0 and np.isfinite(test.statistic):
            raise ProbabilityUnderflow
        ci = test.confidence_interval(confidence_level=0.95)
        if (not np.isfinite([effect, test.statistic, test.pvalue, test.df, ci.low, ci.high, *variants]).all()
                or not 0 <= test.pvalue <= 1 or not ci.low < ci.high or not ci.low <= effect <= ci.high):
            raise ValueError
        functions.extend(["scipy.stats.ttest_rel" if paired else "scipy.stats.ttest_ind",
                          "TtestResult.confidence_interval", "numpy.mean", "numpy.subtract",
                          "numpy.delete", "numpy.sign", "numpy.count_nonzero", "numpy.min", "numpy.max"])
        return dict(method="Paired t" if paired else "Welch", mean_a=float(np.mean(a)), mean_b=float(np.mean(b)),
                    difference=float(effect), ci_low=float(ci.low), ci_high=float(ci.high),
                    p_value=float(test.pvalue), df=float(test.df),
                    sensitivity=dict(tested=len(variants), min=float(np.min(variants)), max=float(np.max(variants)),
                                     changed=int(np.count_nonzero(np.sign(variants) != np.sign(effect)))))


def review(payload, *, design_only=False):
    """Malformed input raises a generic ValueError. Study defects get coded reasons."""
    paired, parsed = _validate(payload)
    groups = {"A": {}, "B": {}}
    seen = Counter()
    batches = defaultdict(set)
    for unit, arm, batch, value in parsed:
        seen[unit, arm] += 1
        groups[arm][unit] = (value, batch)
        batches[batch].add(arm)
    a, b = groups["A"], groups["B"]
    shared = a.keys() & b.keys()
    units = a.keys() | b.keys()
    info = dict(rows=len(parsed), units=len(units), A=len(a), B=len(b), pairs=len(shared),
                batches=len(batches.keys() - {""}))
    issues = []
    functions, packages = [], {}
    digest = hashlib.sha256(json.dumps([SCHEMA, payload["design"], parsed], separators=(",", ":")).encode()).hexdigest()
    report = dict(status="blocked", summary="", design=payload["design"], counts=info,
                  issues=issues, result=None,
                  provenance=dict(schema=SCHEMA, sha256=digest, packages=packages, functions=functions,
                                  contrast="B - A", confidence=0.95, alternative="two-sided",
                                  endpoints=1, adjustment="none", mode="design" if design_only else "compare"))

    def note(code, zh, en, level="stop"):
        issues.append(dict(level=level, code=code, message=zh, english=en))

    if not a or not b:
        note("missing_arm", "需要参照组 A 和比较组 B 两组观测。", "Both reference A and comparison B are required.")
    if any(n > 1 for n in seen.values()):
        note("repeated_unit", "同一对象在同一组出现多次。请先核对独立对象和重复测量设计，不能按行增加样本量。",
             "A unit occurs more than once in an arm. Resolve replication before comparing.")
    if paired and a.keys() != b.keys():
        note("incomplete_pairs", "两组的对象不能一一配对。请核对缺失和对象编号，不会自动删除未配对记录。",
             "The paired arms have different units. No unmatched observations were dropped.")
    if not paired and shared:
        note("overlapping_units", "两组含相同对象。请核对配对关系或重复采样，不能按两组独立样本检验。",
             "The arms share units. Check for pairing or repeated measures before using independent groups.")
    if min(len(a), len(b)) < 2:
        note("insufficient_units", "每组至少需要两个独立对象才能估计组内变异。此下限不保证统计功效。",
             "A minimum of two units per arm is needed to estimate variation. This does not ensure power.")
    if "" in batches and len(batches) > 1:
        note("missing_batch", "部分批次为空，请补齐后再检查。", "Some batch identifiers are missing.")
    elif "" in batches:
        note("batch_unchecked", "未提供批次，无法排除批次与分组混杂。", "Batch was not supplied. Confounding is unassessed.", "warning")
    elif len(batches) > 1:
        if not any(len(arms) == 2 for arms in batches.values()):
            note("batch_confounded", "没有同一批次包含两组，无法区分组别差异与批次影响。请复核设计。",
                 "No batch contains both arms. Group and batch cannot be separated.")
        elif paired and any(a[u][1] != b[u][1] for u in shared):
            note("pair_batch_shift", "部分配对跨批次。请评估批次影响，本工具不会直接进行配对检验。",
                 "Some pairs span batches. Assess batch effects before paired testing.")
        elif not paired:
            note("batch_unadjusted", "存在多个批次。只能查看未校正的探索性比较，正式推断需复核批次分布与协变量。",
                 "This exploratory contrast is unadjusted for multiple batches. Review covariates before inference.", "warning")
    if any(item["level"] == "stop" for item in issues):
        report["summary"] = next(item["message"] for item in issues if item["level"] == "stop")
        return report
    if min(len(a), len(b)) < 5:
        note("small_n", "每组不足 5 个对象，少数观测就可能影响结果。请核对原始点和分布。此提醒不代表功效判定。",
             "Fewer than five units per arm. Inspect observations and assumptions. This is not a power assessment.", "warning")
    if design_only:
        report.update(status="review" if issues else "complete",
                      summary="已核对对象、分组和配对关系。仅检查设计，未做统计检验。")
        return report

    try:
        result = _compute([a[u][0] for u in sorted(a)], [b[u][0] for u in sorted(b)], paired, packages, functions)
    except (ImportError, AttributeError, OSError, TypeError):
        note("package_unavailable", "缺少兼容的 NumPy 或 SciPy 公开接口，已停止计算。",
             "A compatible NumPy or SciPy API is unavailable. No fallback was used.")
    except ProbabilityUnderflow:
        note("probability_underflow", "P 值过小，已超出当前计算精度，不能把它报告为零。请核对数值尺度及设计后另行复核。",
             "The p-value underflowed. It must not be reported as zero. Review scale and design.")
    except (ArithmeticError, ValueError, RuntimeWarning):
        note("not_estimable", "数据缺少变异或数值精度不足，无法可靠估计区间。请核对数值和单位。",
             "Insufficient variation or precision for a reliable interval. Check values and units.")
    if any(item["level"] == "stop" for item in issues):
        report["summary"] = issues[-1]["message"]
        return report
    if result["sensitivity"]["changed"]:
        note("direction_sensitive", "逐一排除对象后，至少一次均值差改变方向或在零与非零之间变化。应核对单个对象的影响。",
             "Leaving one unit out changes the sign or moves the estimate to or from zero.", "warning")
    effect = result["difference"]
    effect_text = "两组均值相同" if not effect else f"B 组均值比 A 组{'高' if effect > 0 else '低'} {abs(effect):.4g}"
    interval = "范围包括零，目前不能确定差异方向，也不能据此判定两组等同。" if result["ci_low"] <= 0 <= result["ci_high"] else "区间不含零。需结合设计与效应大小判断实际意义，不能直接推断因果。"
    report.update(status="review" if issues else "complete", result=result,
                  summary=f"{effect_text}。B − A 的 95% 置信区间为 [{result['ci_low']:.4g}, {result['ci_high']:.4g}]。{interval}")
    return report
