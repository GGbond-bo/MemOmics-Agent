# -*- coding: utf-8 -*-
"""Optional layout review for text-heavy delivered figures.

Runs after rail_review(post), only when labels/legend/panels/annotations make
layout defects plausible. Uses local RapidOCR boxes; never rewrites analysis data.
"""
import json
import os
import re


SCHEMA = {
    "name": "layout_review",
    "description": (
        "Optional layout review after rail_review(post). Checks only text-heavy figures "
        "for overlapping labels, clipping, legend-region collisions and unreadably small text. "
        "Simple plots are skipped. Uses OCR first, then an optional session-vision review when OCR is inconclusive. "
        "Suggestions only change plotting layout, never data or analysis parameters."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "output_dir": {"type": "string", "description": "Directory containing delivered PNG/JPG/TIFF figures"},
            "code_executed": {"type": "string", "description": "Plotting code, used only to infer candidacy and legend presence"},
            "labels": {"type": "array", "items": {"type": "string"}, "description": "Optional actual category/legend labels"},
            "label_count": {"type": "integer", "default": 0, "description": "Optional displayed category count"},
            "panel_count": {"type": "integer", "default": 0, "description": "Optional panel count; >=2 triggers review"},
            "legend_items": {"type": "integer", "default": 0, "description": "Optional legend item count; >=10 triggers review"},
            "text_annotations": {"type": "integer", "default": 0, "description": "Optional text annotation count; >=12 triggers review"},
            "check_all": {"type": "boolean", "default": False, "description": "Force OCR layout review even without candidate metadata"},
            "max_files": {"type": "integer", "default": 6, "description": "Maximum newest figures to inspect (1-20)"},
        },
        "required": ["output_dir"],
    },
}

_SUPPORTED = (".png", ".jpg", ".jpeg", ".tif", ".tiff")
_PATH_LIKE = re.compile(r"(?:^[a-z]:[\\/]|^/|^https?://|\.(?:png|jpe?g|tiff?|pdf|rds|h5ad|csv|tsv|py|r|R)$)", re.I)
_GENERIC_TEXT = {
    "ggplot", "ggplot2", "seurat", "scanpy", "cellchat", "matplotlib", "legend", "right",
    "left", "center", "bottom", "top", "true", "false", "white", "black", "red", "blue",
}


def _text_width(text):
    """Approximate display width: CJK is usually wider than ASCII."""
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in str(text or ""))


def _code_labels(code):
    labels = []
    # Only explicit display-label contexts, not arbitrary long code strings.
    for match in re.finditer(r"(?:labels?|xticklabels?|yticklabels?|labs?)\s*=\s*c\(([^)]*)\)", str(code or ""), re.I):
        for value in re.finditer(r"[\"']([^\"'\n]{2,120})[\"']", match.group(1)):
            labels.append(value.group(1).strip())
    if labels:
        return labels
    for match in re.finditer(r"(?:legend\(|title\(|labs\(|xlab\(|ylab\(|set_title\()[^\"'\n]{0,120}[\"']([^\"'\n]{2,120})[\"']", str(code or ""), re.I):
        text = match.group(1).strip()
        if not text or _PATH_LIKE.search(text) or text.lower() in _GENERIC_TEXT:
            continue
        if re.fullmatch(r"[A-Za-z_][\w.]*(?:\([^)]*\))?", text):
            continue
        if " " not in text and not re.search(r"[^\x00-\x7f]", text) and len(text) < 12:
            continue
        labels.append(text)
    return labels


def _candidate_metadata(code_executed, labels, label_count, panel_count, legend_items, text_annotations):
    code = str(code_executed or "")
    actual = [str(x) for x in (labels or []) if str(x).strip()]
    inferred = actual or _code_labels(code)
    if not label_count and inferred:
        label_count = len(inferred)
    max_chars = max((_text_width(x) for x in inferred), default=0)
    if not panel_count:
        panel_count = 2 if re.search(r"facet_(?:wrap|grid)|plot_grid|subplot_mosaic|plt\.subplot|GridSpec|patchwork", code, re.I) else 0
        subplot = re.search(r"subplots?\s*\(\s*(\d+)\s*,\s*(\d+)", code, re.I)
        if subplot:
            panel_count = max(panel_count, int(subplot.group(1)) * int(subplot.group(2)))
    if not legend_items and re.search(r"legend|guides|scale_(?:color|fill)", code, re.I):
        legend_items = label_count
    if not text_annotations:
        annotations = re.findall(r"geom_(?:text|label)|(?:ax|plt)\.text\b|\bannotate\s*\(", code, re.I)
        text_annotations = 12 if annotations and re.search(r"\bfor\b|\bapply\s*\(|\bmap\s*\(", code) else len(annotations)
    return {
        "label_count": max(0, int(label_count or 0)),
        "max_label_chars": max_chars,
        "panel_count": max(0, int(panel_count or 0)),
        "legend_items": max(0, int(legend_items or 0)),
        "text_annotations": max(0, int(text_annotations or 0)),
        "has_legend": bool(re.search(r"legend|guides|scale_(?:color|fill)", code, re.I)) or int(legend_items or 0) > 0,
        "legend_position": "right" if re.search(r"legend\s*\([^)]*right|position\s*=\s*[\"']right", code, re.I) else "",    }


def _candidacy(meta, check_all):
    if check_all:
        return True, ["手动指定检查全部图片"]
    reasons = []
    if meta["max_label_chars"] >= 12:
        reasons.append("存在长文本标签")
    if meta["label_count"] >= 20:
        reasons.append("类别/刻度较多")
    if meta["panel_count"] >= 2:
        reasons.append("多面板")
    if meta["legend_items"] >= 10:
        reasons.append("图例项较多")
    if meta["text_annotations"] >= 12:
        reasons.append("文字注释较多")
    return bool(reasons), reasons


def _box_area(box):
    return max(0, box["x2"] - box["x"]) * max(0, box["y2"] - box["y"])


def _check_text_boxes(texts, width, height, has_legend, legend_position=""):
    issues = []
    warnings = []
    suggestions = []
    for box in texts:
        label = box.get("text") or "(未识别文字)"
        if box["x"] < 0 or box["y"] < 0 or box["x2"] > width or box["y2"] > height:
            issues.append({"code": "LABEL_OUT_OF_BOUNDS", "text": label[:80],
                           "suggestion": "增加画布边距，图例放到绘图区外，并重新渲染。"})
            suggestions.append("增加画布和边距；不要裁切标签。")
        elif box["x"] <= 1 or box["y"] <= 1 or box["x2"] >= width - 1 or box["y2"] >= height - 1:
            warnings.append({"code": "LABEL_CLIPPED_RISK", "text": label[:80],
                             "suggestion": "标签贴近边缘，检查是否被裁切，适当增加边距。"})
        if 0 < box["y2"] - box["y"] < 8:
            warnings.append({"code": "TEXT_TOO_SMALL", "text": label[:80],
                             "suggestion": "增大实际字号或调整输出尺寸，不要继续缩小字体。"})
            suggestions.append("提高实际字号，避免用过小文字容纳长标签。")

    for index, left in enumerate(texts):
        for right in texts[index + 1:]:
            x_overlap = max(0, min(left["x2"], right["x2"]) - max(left["x"], right["x"]))
            y_overlap = max(0, min(left["y2"], right["y2"]) - max(left["y"], right["y"]))
            if x_overlap < 2 or y_overlap < 2:
                continue
            intersection = x_overlap * y_overlap
            ratio = intersection / max(1, min(_box_area(left), _box_area(right)))
            if ratio < 0.15:
                continue
            legend = (has_legend and legend_position == "right" and min(left["x"], right["x"]) >= width * 0.65)
            code = "LEGEND_OCCLUSION" if legend else "TEXT_OVERLAP"
            issues.append({
                "code": code,
                "texts": [(left.get("text") or "")[:60], (right.get("text") or "")[:60]],
                "overlap_ratio": round(ratio, 3),
                "suggestion": ("图例与文字相互遮挡：把图例移到绘图区外，增加右边距。"
                               if legend else
                               "文字相互重叠：旋转/换行标签、加宽画布或改横向图；必要时分页。"),
            })
            suggestions.append("只调整标签角度、换行、画布和图例位置；不要改数据或分析参数。")
    return issues[:20], warnings[:20], list(dict.fromkeys(suggestions))


def _figure_files(output_dir, max_files):
    files = []
    for root, _dirs, names in os.walk(output_dir):
        for name in names:
            if name.lower().endswith(_SUPPORTED):
                path = os.path.join(root, name)
                try:
                    files.append((os.path.getmtime(path), path))
                except OSError:
                    continue
    return [path for _mtime, path in sorted(files, reverse=True)]


def _default_ocr_reader(path):
    from PIL import Image
    from . import vision_tool
    with Image.open(path) as img:
        img.load()
        width, height = img.size
        texts = vision_tool._ocr_text(img)
    return {"width": width, "height": height, "texts": texts}


def _model_layout_review(path):
    """OCR cannot prove readability: ask the session vision model for a verdict."""
    from .vision_tool import vision_describe
    result = json.loads(vision_describe(
        image_path=path, mode="model",
        question=(
            "只检查这张科学图表的文字布局，不评价数据或科学结论。逐项判断："
            "1) 文字是否实际重叠或已读不清；2) 文字是否出界/被裁切；"
            "3) 图例是否遮挡文字/数据；4) 字号是否明显影响阅读。"
            "普通坐标轴间距、文字框投影重叠但真实文字未重叠，不算问题。"
            "有明确问题时逐项给出位置、现象和最小布局修复建议；"
            "能正常阅读就明确说未发现布局问题；无法可靠判断就明确说无法判断。")))
    if not result.get("ok"):
        return {"status": "unverified", "error": result.get("error") or "视觉模型不可用"}
    text = str(result.get("describe_text") or "")
    uncertain = bool(re.search(r"无法判断|不能判断|不确定|难以判断|无法确认|不清楚", text))
    # Remove complete negated findings before looking for positive problem words.
    safe = re.sub(
        r"(?:没有|无|未见|不存在|未发现|未出现|没有检测到|未见明显|文字未)[^，。；;,.]{0,24}?(?:重叠|遮挡|出界|裁切|过小|读不清|看不清|布局问题)",
        "", text)
    affirmative = any(word in text for word in ("未发现布局问题", "没有布局问题", "清晰可读", "易于阅读", "不影响阅读"))
    readable = bool(re.search(r"(?<!不可)(?<!难)(?<!不)可读", safe))
    negative = any(word in safe for word in ("重叠", "遮挡", "出界", "裁切", "过小", "读不清", "看不清", "不可读", "难以阅读"))
    negated_finding = safe != text
    status = "unverified" if uncertain else (
        "fail" if negative else ("pass" if affirmative or readable or negated_finding else "unverified"))
    return {"status": status, "text": text}


def _evaluate_figure(path, reader, vision, meta):
    """Return one figure verdict without letting one channel confirm another."""
    issues, warnings, suggestions = [], [], []
    visual_reviewed = False
    try:
        result = reader(path)
        texts = [dict(item) for item in result.get("texts") or []]
        new_issues, new_warnings, new_suggestions = _check_text_boxes(
            texts, int(result["width"]), int(result["height"]), meta["has_legend"], meta["legend_position"])
        issues.extend(issue for issue in new_issues
                      if issue["code"] not in ("TEXT_OVERLAP", "LEGEND_OCCLUSION"))
        warnings.extend(new_warnings)
        suggestions.extend(new_suggestions)
        needs_vision = not texts or any(issue["code"] in ("TEXT_OVERLAP", "LEGEND_OCCLUSION") for issue in new_issues) or any(
            warning["code"] == "TEXT_TOO_SMALL" for warning in new_warnings)
    except Exception:
        new_issues, needs_vision = [], True

    if issues:
        status = "fail"
    elif needs_vision:
        try:
            visual = vision(path)
            visual_status = visual.get("status")
            if visual_status in ("pass", "fail"):
                visual_reviewed = True
            if visual_status == "pass":
                status = "pass"
            elif visual_status == "fail":
                status = "fail"
                issues.append({"code": "VISUAL_LAYOUT_ISSUE", "file": os.path.basename(path),
                               "review": visual.get("text", "")})
                warnings.append({"code": "MODEL_LAYOUT_REVIEW", "file": os.path.basename(path),
                                 "review": visual.get("text", "")})
            else:
                status = "unverified"
        except Exception:
            status = "unverified"
    else:
        status = "pass"

    if status == "unverified":
        warnings.append({"code": "LAYOUT_UNVERIFIED", "file": os.path.basename(path),
                         "suggestion": "OCR/视觉未形成明确结论，需要人工确认，不据此判定通过。"})
    for issue in issues:
        issue["file"] = os.path.basename(path)
    for warning in warnings:
        warning["file"] = os.path.basename(path)
    return {"status": status, "issues": issues, "warnings": warnings, "suggestions": suggestions,
            "visual_reviewed": visual_reviewed}


def layout_review(output_dir="", code_executed="", labels=None, label_count=0,
                  panel_count=0, legend_items=0, text_annotations=0,
                  check_all=False, max_files=6, ocr_reader=None, visual_fallback=None):
    """Review text-heavy figures; return layout-only, actionable findings."""
    output_dir = str(output_dir or "").strip()
    if not output_dir or not os.path.isdir(output_dir):
        return json.dumps({"status": "fail", "passed": False,
                           "issues": [{"code": "OUTPUT_NOT_FOUND", "text": output_dir}],
                           "warnings": [], "suggestions": []}, ensure_ascii=False, indent=2)
    try:
        max_files = max(1, min(20, int(max_files)))
    except (TypeError, ValueError):
        max_files = 6
    meta = _candidate_metadata(code_executed, labels, label_count,
                               panel_count, legend_items, text_annotations)
    candidate, reasons = _candidacy(meta, bool(check_all))
    base = {"layout_only": True, "candidate_reasons": reasons, "metadata": meta}
    if not candidate:
        return json.dumps({**base, "status": "skipped", "passed": True,
                           "issues": [], "warnings": [], "suggestions": [],
                           "checked_files": 0}, ensure_ascii=False, indent=2)

    all_files = _figure_files(output_dir, max_files)
    files = all_files[:max_files]
    if not files:
        return json.dumps({**base, "status": "skipped", "passed": True,
                           "issues": [], "warnings": [], "suggestions": [],
                           "checked_files": 0}, ensure_ascii=False, indent=2)

    reader = ocr_reader or _default_ocr_reader
    vision = _model_layout_review if visual_fallback is None else visual_fallback
    issues, warnings, suggestions = [], [], []
    checked = 0
    visual_reviewed = 0
    unverified = []
    for path in files:
        verdict = _evaluate_figure(path, reader, vision, meta)
        if verdict["status"] in ("pass", "fail"):
            checked += 1
        if verdict.get("visual_reviewed"):
            visual_reviewed += 1
        if verdict["status"] == "unverified":
            unverified.append(os.path.basename(path))
        issues.extend(verdict["issues"])
        warnings.extend(verdict["warnings"])
        suggestions.extend(verdict["suggestions"])

    if unverified:
        warnings.append({"code": "LAYOUT_UNVERIFIED", "files": unverified,
                         "suggestion": "OCR 与视觉复核均无法判断时，布局未核实；不要据此认定通过。"})
    truncated = len(all_files) > len(files)
    if truncated:
        warnings.append({"code": "LAYOUT_TRUNCATED", "total_candidate_files": len(all_files),
                         "candidate_files": len(files),
                         "suggestion": "本次仅审查部分候选图，未检查的图片不计入通过结论。"})
    if issues:
        status = "fail"
    elif unverified or truncated:
        status = "unverified"
    else:
        status = "pass"
    passed = False if status == "fail" else (None if status == "unverified" else True)
    return json.dumps({
        **base,
        "status": status,
        "passed": passed,
        "issues": issues,
        "warnings": warnings,
        "suggestions": list(dict.fromkeys(suggestions)),
        "checked_files": checked,
        "visual_reviewed_files": visual_reviewed,
        "candidate_files": len(files),
        "total_candidate_files": len(all_files),
        "truncated": truncated,
    }, ensure_ascii=False, indent=2)


def _register():
    from tools.registry import registry
    registry.register(
        name="layout_review",
        toolset="memomics",
        schema=SCHEMA,
        handler=lambda args, **kw: layout_review(
            args.get("output_dir", ""),
            args.get("code_executed", ""),
            args.get("labels"),
            args.get("label_count", 0),
            args.get("panel_count", 0),
            args.get("legend_items", 0),
            args.get("text_annotations", 0),
            args.get("check_all", False),
            args.get("max_files", 6),
        ),
        emoji="📐",
        max_result_size_chars=20_000,
    )


_register()
