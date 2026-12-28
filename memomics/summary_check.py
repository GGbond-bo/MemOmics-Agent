"""Check the exported bytes of a group-count table without exposing its labels."""
import csv
import io
import re

from .study_table import MAX_ROWS, StudyInputError, _key, _MISSING

# JSON counts must survive transport to JavaScript without loss of precision.
_MAX_COUNT = 2**53 - 1


def _label(value):
    return (isinstance(value, str) and 0 < len(value) <= 128 and value.isprintable()
            and value == value.strip() and _key(value) not in _MISSING)


def _positive_int(value):
    return type(value) is int and 0 < value <= _MAX_COUNT


def _expected(settings):
    total = settings.get("expected_total")
    if "expected_total" in settings and not _positive_int(total):
        raise StudyInputError("请提供独立核对过的正整数总人数。")
    if "expected_counts" not in settings:
        return total, None
    items = settings["expected_counts"]
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise StudyInputError("请提供完整的预期组别与人数清单，限 1 到 100 组。")
    counts, seen = {}, set()
    for item in items:
        if (not isinstance(item, dict) or set(item) != {"group", "count"}
                or not _label(item["group"]) or not _positive_int(item["count"])
                or _key(item["group"]) in seen):
            raise StudyInputError("请核对预期清单中组别是否唯一、人数是否为正整数。")
        seen.add(_key(item["group"]))
        counts[item["group"]] = item["count"]
    if total is not None and sum(counts.values()) != total:
        raise StudyInputError("预期清单与预期总人数不符，请先核对独立来源。")
    return total, counts


def _read_count(raw, line, *, part=False):
    if not re.fullmatch(r"0|[1-9][0-9]{0,15}", raw) or int(raw) > _MAX_COUNT or (not part and raw == "0"):
        if part:
            raise StudyInputError(f"第 {line} 行分项应为非负整数，不可将缺失当成零。")
        raise StudyInputError(f"第 {line} 行人数应为正整数。请检查是否误取分组名称或存在缺失。")
    return int(raw)


def verify_summary(data, *, delimiter, settings):
    """Require exact group labels, integer counts and any independently supplied constraints.

    All rows are checked, but neither values nor column names are copied into
    diagnostics. A match says nothing about the origin of the supplied counts.
    """
    required = {"group_col", "count_col"}
    if (not required <= set(settings)
            or set(settings) - required - {"part_cols", "expected_total", "expected_counts"}):
        raise StudyInputError("请指定分组列和人数列，仅可另加分项列、预期总人数与预期清单。")
    parts = settings.get("part_cols", [])
    if "part_cols" in settings and (not isinstance(parts, list) or not 2 <= len(parts) <= 62):
        raise StudyInputError("请指定至少两个互斥且覆盖全部人数的分项列，或省略该选项。")
    columns = [settings["group_col"], settings["count_col"], *parts]
    if not all(_label(c) for c in columns) or len(set(map(_key, columns))) != len(columns):
        raise StudyInputError("分组、人数与各分项必须对应不同的有效列。")
    expected_total, expected_counts = _expected(settings)

    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), delimiter=delimiter, strict=True)
    header = next(reader, [])
    if (not 2 <= len(header) <= 64 or reader.line_num != 1 or not all(_label(c) for c in header)
            or len(set(map(_key, header))) != len(header) or not set(columns) <= set(header)):
        raise StudyInputError("请核对表头及列名，避免缺列、重复或有歧义的列名。")
    group_idx, count_idx, *part_idx = [header.index(c) for c in columns]
    seen = set()
    total = 0
    for line, row in enumerate(reader, 2):
        if line > MAX_ROWS + 1:
            raise StudyInputError(f"最多复核 {MAX_ROWS} 行，不可抽样代替全表。")
        if reader.line_num != line or len(row) != len(header):
            raise StudyInputError(f"第 {line} 行有空行、跨行字段或列数不符。")
        group = row[group_idx]
        if not _label(group) or _key(group) in seen:
            raise StudyInputError(f"第 {line} 行组别缺失、格式无效或重复。每组仅保留一行汇总。")
        seen.add(_key(group))
        count = _read_count(row[count_idx], line)
        if parts and sum(_read_count(row[i], line, part=True) for i in part_idx) != count:
            raise StudyInputError(f"第 {line} 行分项合计与人数不符。请核对分类是否互斥且穷尽。")
        if expected_counts is not None and expected_counts.get(group) != count:
            raise StudyInputError(f"第 {line} 行组别或人数与预期清单不符，请核对来源和分母。")
        total += count
    if not _positive_int(total):
        raise StudyInputError("汇总表为空或总人数超出安全整数范围。")
    if expected_counts is not None and len(seen) != len(expected_counts):
        raise StudyInputError("汇总表缺少预期组别。请检查是否漏行。")
    if expected_total is not None and total != expected_total:
        raise StudyInputError("全表合计与预期总人数不符，请核对来源和分母。")

    external = expected_total is not None or expected_counts is not None
    return {
        "status": "matched" if external else "consistent",
        "result": {"groups": len(seen), "total": total},
        "checks": {"parts": bool(parts), "expected_total": expected_total is not None,
                   "expected_counts": expected_counts is not None},
        "summary": "人数表符合所给约束。" if external else "仅通过人数表内部一致性检查，未提供外部预期值。",
        "limitations": "未验证原始个体是否重复、分类是否互斥穷尽、预期值来源或其他统计量。请单独核对。",
        "provenance": {"schema": "memomics.summary-check.v1"},
    }
