"""Map a small UTF-8 study table to anonymous rows without retaining source labels."""
import csv
import io
import re
import unicodedata

from .study_review import MAX_ROWS, review

_UNIT = {"donor", "patient", "subject", "individual", "participant", "person",
         "animal", "pair", "paired", "供者", "供体", "患者", "受试者", "个体",
         "参与者", "病人", "配对", "对象"}
_BATCH = {"batch", "lane", "批次"}
_SUBUNIT = {"cell", "barcode", "cellbarcode", "nucleus", "row", "library", "spot", "index",
            "细胞", "细胞核", "条形码", "行", "文库"}
_MISSING = {"", "na", "n/a", "n.a.", "nan", "null", "none", "<na>", ".", "missing",
            "未知", "未填", "-", "undefined", "缺失"}


class StudyInputError(ValueError):
    """Messages are fixed instructions or line numbers. Never echo table values."""


def _key(value):
    return unicodedata.normalize("NFKC", value.strip()).casefold()


def _name(value):
    return re.sub(r"[.\s_-]", "", _key(value))


def _class(name, aliases):
    return any(name == alias + suffix for alias in aliases for suffix in ("", "id", "no", "号", "编号"))


def review_table(data, *, delimiter, settings, design_only):
    required = {"unit_col", "group_col", "value_col", "reference", "comparison", "design"}
    if (not required <= set(settings) or set(settings) - required - {"batch_col"} or
            any(not isinstance(v, str) or len(v) > 128 or not v.isprintable() for v in settings.values()) or
            any(_key(settings[k]) in _MISSING for k in required) or settings["design"] not in ("paired", "independent")):
        raise StudyInputError("请明确列名、组别、参照组及独立或配对设计。")
    reference, comparison = settings["reference"].strip(), settings["comparison"].strip()
    if _key(reference) == _key(comparison):
        raise StudyInputError("参照组与比较组必须是两个明确不同的组别。")
    fields = ["unit_col", "group_col", "value_col"]
    if settings.get("batch_col"):
        fields.append("batch_col")
    mapping = [_name(settings[f]) for f in fields]
    if len(set(mapping)) != len(fields):
        raise StudyInputError("各角色必须对应不同的列。")
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), delimiter=delimiter, strict=True)
    header = [_name(name) for name in next(reader, [])]
    if (not 3 <= len(header) <= 64 or "" in header or len(set(header)) != len(header)
            or not set(mapping) <= set(header)):
        raise StudyInputError("请检查缺失、重复或有歧义的表头，以及所选列是否存在。")
    recognized_unit = _class(mapping[0], _UNIT)
    if (any(_class(h, _UNIT) and h != mapping[0] for h in header) or
            (not recognized_unit and any(_class(h, _SUBUNIT) for h in header))):
        raise StudyInputError("请明确唯一的独立对象列，不能按样本、细胞、文库或行号代替供者计数。")
    if any(_class(h, _BATCH) and h != _name(settings.get("batch_col", "")) for h in header):
        raise StudyInputError("检测到批次信息，请明确指定批次列并消除歧义。")
    indexes = [header.index(k) for k in mapping]
    rows, units, batches = [], {}, {}

    def label(table, raw):
        key = _key(raw)
        if raw != table.setdefault(key, raw):
            raise StudyInputError("ID 或批次存在大小写或格式歧义。请先核对原表。")
        return raw

    def codes(table, prefix):
        # Match JavaScript Array.sort's UTF-16 ordering, including non-BMP IDs.
        # Consistent codes make replays independent of the file's row order.
        ordered = sorted(table.values(), key=lambda s: s.encode("utf-16-be"))
        return {raw: f"{prefix}{i}" for i, raw in enumerate(ordered, 1)}

    for line, record in enumerate(reader, 2):
        if line > MAX_ROWS + 1:
            raise StudyInputError(f"最多接收 {MAX_ROWS} 行。请勿抽取部分行替代全表分析。")
        if len(record) != len(header) or reader.line_num != line:
            raise StudyInputError(f"第 {line} 行有缺列、空行或跨行字段。")
        if any(record[i] != record[i].strip() for i in (indexes[0], *indexes[3:])):
            raise StudyInputError(f"第 {line} 行对象 ID 或批次有首尾空格，请先核对原表。")
        values = [record[i].strip() for i in indexes]
        if any(_key(v) in _MISSING or len(v) > 128 or not v.isprintable() for v in values):
            raise StudyInputError(f"第 {line} 行有缺失值或无效字段。未自动删除。")
        unit, group, value, *batch = values
        if group not in {reference, comparison}:
            raise StudyInputError(f"第 {line} 行不在指定的两组中。请核对预设比较范围。")
        rows.append(dict(unit=label(units, unit), arm="A" if group == reference else "B",
                         value=value, batch=label(batches, batch[0]) if batch else ""))
    if not rows:
        raise StudyInputError("数据表为空。")
    unit_ids, batch_ids = codes(units, "u"), codes(batches, "b")
    for row in rows:
        row["unit"] = unit_ids[row["unit"]]
        if row["batch"]:
            row["batch"] = batch_ids[row["batch"]]
    # A unique specimen ID alone does not establish biological independence.
    report = review({"design": settings["design"], "rows": rows}, design_only=design_only or not recognized_unit)
    if not recognized_unit:
        message = ("未做统计检验。请本人核对原始记录，确认每个编号都对应一个独立对象，"
                   "同一对象的多次采样共用同一编号。核实后可在网页中手动确认。")
        report["issues"].append(dict(code="unit_unconfirmed", level="warning" if design_only else "stop",
                                    message=message,
                                    english="No test ran. Personally verify that IDs identify independent subjects "
                                            "and repeated samples share the same subject ID before confirming in the UI."))
        if not design_only or report["status"] != "blocked":
            report.update(status="review" if design_only else "blocked", summary=message)
    return report
