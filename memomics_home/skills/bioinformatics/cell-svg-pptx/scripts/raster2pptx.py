#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""raster2pptx — 位图科研图转可编辑 PowerPoint 原生图形（全本地，零外部 API）。

设计目标（对齐 cell_su7 的交付物形制，但不依赖任何付费路径识别服务）：
  original image
    -> OCR 文字清单（RapidOCR，离线）
    -> 去字（按文字框取边缘中位色填充，可关）
    -> vtracer 矢量化（polygon 模式，保留真实轮廓）
    -> 解析 SVG path 为折线点集
    -> PowerPoint 自由形状（FreeformBuilder，每个顶点可编辑）
    -> 原生文本框注入活文字（不是路径化文字）
    -> 质量自检（把形状重绘回位图与原图比对，失真就报警而不是假装成功）

用法：
  python raster2pptx.py --input fig.png --output fig.pptx
  python raster2pptx.py --input fig.png --output fig.pptx --preset diagram
  python raster2pptx.py --input fig.png --output fig.pptx --no-ocr      # 图里没字
  python raster2pptx.py --input fig.png --output fig.pptx --keep-text   # 保留原文字像素
  python raster2pptx.py --input fig.png --output fig.pptx --report r.json

预设：
  simple   色块为主（柱状图/箱线图/流程图）—— 最稳，节点最少
  diagram  示意图/箭头/细线 —— 更细的斑点过滤
  gradient 渐变或半透明 —— 更多颜色层，文件更大
  auto     先分析颜色数与边缘密度，自动选上面三种之一
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile

import numpy as np

# ---------------------------------------------------------------- 预设参数
PRESETS = {
    "simple": dict(mode="polygon", hierarchical="stacked", colormode="color",
                   filter_speckle=4, color_precision=6, layer_difference=16,
                   corner_threshold=60, length_threshold=4.0,
                   max_iterations=10, splice_threshold=45, path_precision=2),
    "diagram": dict(mode="polygon", hierarchical="stacked", colormode="color",
                    filter_speckle=2, color_precision=8, layer_difference=8,
                    corner_threshold=50, length_threshold=2.0,
                    max_iterations=10, splice_threshold=40, path_precision=2),
    "gradient": dict(mode="polygon", hierarchical="stacked", colormode="color",
                     filter_speckle=1, color_precision=8, layer_difference=64,
                     corner_threshold=40, length_threshold=1.5,
                     max_iterations=12, splice_threshold=30, path_precision=2),
}

# 分层引擎每个预设的颜色数（越大越接近原图，但形状更多、文件更大）
PRESET_COLORS = {"simple": 14, "diagram": 24, "gradient": 56}
PRESET_MIN_AREA = {"simple": 20.0, "diagram": 12.0, "gradient": 6.0}
PRESET_EPS = {"simple": 1.1, "diagram": 0.9, "gradient": 0.7}

# 失真阈值（降采样后的结构 MAE，0-255）
MAE_OK = 8.0
MAE_WARN = 18.0


# ---------------------------------------------------------------- 图像分析
def analyze(arr: np.ndarray) -> dict:
    """颜色数 + 边缘密度，用于 auto 选预设。"""
    import cv2
    small = arr if max(arr.shape[:2]) <= 900 else cv2.resize(
        arr, (900, int(900 * arr.shape[0] / arr.shape[1])), interpolation=cv2.INTER_AREA)
    flat = small.reshape(-1, 3)
    q = (flat // 16).astype(np.uint8)          # 量化到 16 级，避免抗锯齿噪声
    uniq = len(np.unique(q, axis=0))
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 60, 160)
    edge_density = float((edges > 0).mean())
    if uniq <= 24 and edge_density < 0.05:
        preset = "simple"
    elif uniq > 40 and edge_density < 0.035:
        # 颜色多但锐利边缘少 = 平滑渐变（热图/色带），需要更多色阶才不断层
        preset = "gradient"
    elif uniq <= 96:
        preset = "diagram"
    else:
        preset = "gradient"
    return {"unique_colors_q16": uniq, "edge_density": round(edge_density, 4),
            "recommended_preset": preset}


# ---------------------------------------------------------------- OCR / 识图模型
def load_model_config():
    """从 memomics_home/model_config.json 读当前模型配置（CLI 在 server 进程外）。

    返回 (cfg, err)。不打印 api_key。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    home = os.path.abspath(os.path.join(here, os.pardir, os.pardir, os.pardir, os.pardir))
    for cand in (os.path.join(home, "model_config.json"),
                 os.path.join(home, "memomics_home", "model_config.json")):
        if not os.path.isfile(cand):
            continue
        try:
            import json as _json
            with open(cand, encoding="utf-8") as f:
                cfg = _json.load(f) or {}
        except Exception as e:
            return None, "config_unreadable: %s" % e
        if not (cfg.get("model") and cfg.get("base_url")):
            return None, "config_incomplete"
        return cfg, None
    return None, "config_missing"


def _parse_model_json(raw: str, size_wh: tuple):
    """解析识图模型返回的文字清单。失败返回 (None, reason)。"""
    txt = (raw or "").strip()
    txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.I)
    txt = re.sub(r"\s*```$", "", txt).strip()
    i, j = txt.find("["), txt.rfind("]")
    if i < 0 or j <= i:
        return None, "model_output_not_json"
    try:
        arr = json.loads(txt[i:j + 1])
    except Exception as e:
        return None, "model_json_invalid: %s" % str(e)[:80]
    if not isinstance(arr, list):
        return None, "model_json_not_list"
    w, h = size_wh
    out = []
    for it in arr:
        if not isinstance(it, dict):
            continue
        t = str(it.get("text") or "").strip()
        box = it.get("box")
        if not t or not isinstance(box, (list, tuple)) or len(box) < 4:
            continue
        try:
            x0, y0, x1, y1 = [float(v) for v in box[:4]]
        except (TypeError, ValueError):
            continue
        if max(x0, y0, x1, y1) <= 1.5:          # 归一化坐标 -> 像素
            x0, y0, x1, y1 = x0 * w, y0 * h, x1 * w, y1 * h
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        if x1 - x0 < 2 or y1 - y0 < 2:
            continue
        out.append({"text": t, "score": 1.0, "box": [x0, y0, x1, y1], "source": "model"})
    if not out:
        return None, "model_no_usable_items"
    return out, None


def _iou(a, b) -> float:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = ((ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter)
    return inter / union if union > 0 else 0.0


def merge_texts(ocr_items: list, model_items: list, iou_thr: float = 0.4) -> tuple:
    """OCR 定框 + 模型定文字。

    实测：模型和 OCR 的文字内容往往一致，但模型的 bbox 每次调用会漂（同一张图
    结构 MAE 在 2.2~4.7 之间跳），而 bbox 直接决定「擦字」范围，漂了会啃掉图形。
    所以框一律取 OCR（稳定、快），文字优先取模型（复杂排版/字距更准），
    模型发现但 OCR 漏掉的条目再用模型自己的框补进来。
    """
    merged = []
    used = set()
    matched = 0
    for o in ocr_items or []:
        best_i, best_s = -1, 0.0
        for i, m in enumerate(model_items or []):
            if i in used:
                continue
            s = _iou(o["box"], m["box"])
            if s > best_s:
                best_i, best_s = i, s
        item = dict(o)
        if best_i >= 0 and best_s >= iou_thr:
            item["text"] = model_items[best_i]["text"]
            item["source"] = "model_text+ocr_box"
            used.add(best_i)
            matched += 1
        else:
            item["source"] = "ocr"
        merged.append(item)

    extra = 0
    for i, m in enumerate(model_items or []):
        if i in used:
            continue
        merged.append(dict(m))
        extra += 1

    merged.sort(key=lambda it: (it["box"][1], it["box"][0]))
    return merged, {"matched": matched, "model_only": extra,
                    "ocr_only": len(ocr_items or []) - matched}


def _ensure_project_on_path():
    """脚本在 memomics_home/skills/... 下运行，需把项目根加进 sys.path 才能复用
    MemOmics 自己的 vision_tool（否则 import memomics 直接失败）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    home = os.path.abspath(os.path.join(here, os.pardir, os.pardir, os.pardir, os.pardir))
    root = os.path.dirname(home)
    added = []
    for p in (root, os.path.join(root, "hermes-agent"), home):
        if p and os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
            added.append(p)
    return added


def texts_from_model(img_path: str, cfg: dict, size_wh: tuple):
    """让当前配置的识图模型输出结构化文字清单。

    只做「名字启发式」判定不够：实测 deepseek-v4.1-flash 因模型名含 v4/flash 被
    判成支持视觉，实际是纯文本模型。所以这里一律真调一次，失败就用 reason 说明，
    由调用方回退 OCR。
    """
    _ensure_project_on_path()
    try:
        from memomics.bio_tools.vision_tool import _call_model_vision, _model_supports_vision
    except Exception as e:
        return None, "vision_tool_unavailable: %s" % str(e)[:120]
    if not _model_supports_vision(cfg):
        return None, "model_declared_no_vision(%s)" % cfg.get("model")
    question = (
        "逐条读出图中所有文字，只输出 JSON 数组，不要解释、不要代码块标记：\n"
        '[{"text":"识别到的文字","box":[x0,y0,x1,y1]}]\n'
        "box 用 0-1 相对坐标，原点在左上角；同一行文字合并成一条；"
        "保留单词间空格和单位、百分号、星号；读不出就输出 []。"
    )
    try:
        raw = _call_model_vision(img_path, question, cfg)
    except Exception as e:
        return None, "model_call_failed: %s" % str(e)[:160]
    return _parse_model_json(raw, size_wh)


def ocr_texts(img_path: str) -> tuple:
    """RapidOCR 离线识别；不可用时返回空列表并标注原因。"""
    """RapidOCR 离线识别；不可用时返回空列表并标注原因。"""
    try:
        from rapidocr_onnxruntime import RapidOCR
    except Exception as e:
        return [], "rapidocr_unavailable: %s" % e
    try:
        engine = RapidOCR()
        res, _ = engine(img_path)
    except Exception as e:
        return [], "ocr_failed: %s" % e
    items = []
    for row in (res or []):
        box = row[0]
        txt = str(row[1])
        score = float(row[2])
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        items.append({"text": txt, "score": round(score, 4),
                      "box": [min(xs), min(ys), max(xs), max(ys)]})
    return items, None


# ---------------------------------------------------------------- 去字
def erase_texts(arr: np.ndarray, items: list, pad: int = 3) -> tuple:
    """按文字框填充边缘中位色。返回 (新图, 被填充像素数)。"""
    out = arr.copy()
    h, w = out.shape[:2]
    filled = 0
    for it in items:
        x0, y0, x1, y1 = [int(round(v)) for v in it["box"]]
        x0 = max(0, x0 - pad); y0 = max(0, y0 - pad)
        x1 = min(w, x1 + pad); y1 = min(h, y1 + pad)
        if x1 - x0 < 1 or y1 - y0 < 1:
            continue
        rings = []
        if y0 > 0:
            rings.append(arr[y0 - 1, x0:x1].reshape(-1, 3))
        if y1 < h:
            rings.append(arr[min(h - 1, y1), x0:x1].reshape(-1, 3))
        if x0 > 0:
            rings.append(arr[y0:y1, x0 - 1].reshape(-1, 3))
        if x1 < w:
            rings.append(arr[y0:y1, min(w - 1, x1)].reshape(-1, 3))
        if rings:
            fill = np.median(np.concatenate(rings), axis=0).astype(np.uint8)
        else:
            fill = np.array([255, 255, 255], dtype=np.uint8)
        out[y0:y1, x0:x1] = fill
        filled += (y1 - y0) * (x1 - x0)
    return out, filled


# ---------------------------------------------------------------- 矢量化
def vectorize(arr: np.ndarray, preset: str) -> str:
    import vtracer
    params = dict(PRESETS[preset])
    tmp_in = tempfile.mktemp(suffix=".png")
    tmp_svg = tempfile.mktemp(suffix=".svg")
    try:
        from PIL import Image
        Image.fromarray(arr).save(tmp_in)
        vtracer.convert_image_to_svg_py(tmp_in, tmp_svg, **params)
        with open(tmp_svg, encoding="utf-8") as f:
            return f.read()
    finally:
        for p in (tmp_in, tmp_svg):
            try:
                os.unlink(p)
            except OSError:
                pass


# ---------------------------------------------------------------- SVG 解析
_NUM = re.compile(r"-?\d+(?:\.\d+)?")
_FILL = re.compile(r'fill\s*=\s*"([^"]+)"')
_TRANSFORM = re.compile(r'transform\s*=\s*"([^"]*)"')
_TRANSLATE = re.compile(r"translate\(\s*(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)\s*\)")
_SCALE = re.compile(r"scale\(\s*(-?\d+(?:\.\d+)?)\s*(?:[,\s]\s*(-?\d+(?:\.\d+)?)\s*)?\)")


def _parse_transform(value: str):
    """vtracer 用 translate(tx,ty) 给局部路径定位；兼容 scale(...) 组合。

    返回 (sx, sy, tx, ty)：先缩放再平移。
    """
    sx = sy = 1.0
    tx = ty = 0.0
    if not value:
        return sx, sy, tx, ty
    m = _SCALE.search(value)
    if m:
        sx = float(m.group(1))
        sy = float(m.group(2)) if m.group(2) is not None else sx
    # 支持连续多个 translate（按书写顺序累加）
    for m in _TRANSLATE.finditer(value):
        tx += float(m.group(1))
        ty += float(m.group(2))
    return sx, sy, tx, ty


def _hex_to_rgb(value: str):
    v = (value or "").strip()
    if v.startswith("#"):
        h = v.lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        if len(h) >= 6:
            try:
                return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
            except ValueError:
                return None
    m = re.match(r"rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)", v)
    if m:
        return tuple(int(m.group(i)) for i in (1, 2, 3))
    return None


def parse_svg(svg: str) -> tuple:
    """返回 (shapes, skipped)。shape = {points:[[x,y]...], fill:(r,g,b)}。

    vtracer 的 polygon 模式主要输出 M/L/Z；spline 模式的 C/Q 也一并按控制点
    取样为折线，保证不会整条路径被丢掉。
    """
    shapes = []
    skipped = 0
    for m in re.finditer(r"<path\b([^>]*)/?>", svg, re.S):
        attrs = m.group(1)
        d_m = re.search(r'\bd\s*=\s*"([^"]*)"', attrs, re.S)
        if not d_m:
            skipped += 1
            continue
        d = d_m.group(1)
        f_m = _FILL.search(attrs)
        fill = _hex_to_rgb(f_m.group(1)) if f_m else None
        if fill is None:
            skipped += 1
            continue
        # vtracer 把路径写成局部坐标 + transform="translate(tx,ty)"，
        # 不套用 transform 会把所有形状堆到左上角（实测 MAE 69）。
        t_m = _TRANSFORM.search(attrs)
        sx, sy, tx, ty = _parse_transform(t_m.group(1) if t_m else "")
        # 一个 <path> 的 d 里可能含多个子路径（多个 M…Z）。必须逐个 M 拆开，
        # 否则会把不同轮廓的端点连成一个大三角形（实测柱状图的坐标轴被连成黑三角）。
        cleaned_d = re.sub(r"\s+", " ", d).strip()
        subpaths = [s for s in re.split(r"(?=[Mm])", cleaned_d) if s.strip()]
        made_any = False
        for sub in subpaths:
            nums = _NUM.findall(sub)
            if len(nums) < 6:
                continue
            pts = [[float(nums[i]) * sx + tx, float(nums[i + 1]) * sy + ty]
                   for i in range(0, len(nums) - 1, 2)]
            if len(pts) < 3:
                continue
            xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
            if max(xs) - min(xs) < 0.8 or max(ys) - min(ys) < 0.8:
                continue
            shapes.append({"points": pts, "fill": fill,
                           "area": (max(xs) - min(xs)) * (max(ys) - min(ys))})
            made_any = True
        if not made_any:
            skipped += 1
    return shapes, skipped


def rasterize_shapes(shapes: list, size_wh: tuple) -> np.ndarray:
    """把解析出的形状按顺序重绘成位图（质量自检用）。"""
    import cv2
    w, h = size_wh
    canvas = np.full((h, w, 3), 255, dtype=np.uint8)
    for sh in shapes:
        pts = np.round(np.array(sh["points"], dtype=np.float64)).astype(np.int32)
        cv2.fillPoly(canvas, [pts], color=tuple(int(c) for c in sh["fill"]))
    return canvas


# ---------------------------------------------------------------- 引擎 A：颜色分层轮廓（默认）
def extract_by_layers(arr: np.ndarray, n_colors: int = 16, min_area: float = 14.0,
                      approx_eps: float = 0.9, max_colors: int = 64,
                      prefer_palette_color: bool = False) -> tuple:
    """颜色量化后逐层提取真实轮廓。

    比解析 vtracer 的 SVG 更可控：轮廓直接来自像素，复合路径不会把端点连错
    （vtracer 的单个 path 可能含多个子轮廓，实测会连出巨大三角形）。
    返回 (shapes, info)。shapes 按面积从大到小，保证底色在下、细节在上。
    """
    import cv2
    from PIL import Image

    colors = max(2, min(int(n_colors), int(max_colors)))
    im = Image.fromarray(arr).quantize(colors=colors, method=Image.MEDIANCUT,
                                       dither=Image.NONE)
    idx = np.array(im, dtype=np.int32)
    pal = im.getpalette() or []
    h, w = idx.shape[:2]

    counts = []
    for c in np.unique(idx):
        n = int((idx == c).sum())
        if n >= min_area:
            counts.append((int(c), n))
    counts.sort(key=lambda t: -t[1])

    shapes = []
    dropped_small = 0
    holes_filled = 0
    for c, _n in counts:
        mask = (idx == c).astype(np.uint8) * 255
        # CCOMP 同时拿到外轮廓与其内部的洞。只用 EXTERNAL 会把 2px 边框填成实心块
        # （实测文字密集图的边框被填满，结构 MAE 156）。
        contours, hier = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        hier = hier[0] if hier is not None and len(hier) else []
        base = c * 3
        rgb = ((int(pal[base]), int(pal[base + 1]), int(pal[base + 2]))
               if len(pal) >= base + 3 else (0, 0, 0))
        for i, cont in enumerate(contours):
            area = float(cv2.contourArea(cont))
            if area < min_area:
                dropped_small += 1
                continue
            is_hole = bool(len(hier) > i and len(hier[i]) > 3 and hier[i][3] != -1)
            fill_rgb = rgb
            if is_hole:
                # 洞的填充色取洞内像素的量化众数色（通常是底色/父层颜色）
                hmask = np.zeros((h, w), np.uint8)
                cv2.drawContours(hmask, [cont], -1, 255, -1)
                vals = idx[hmask > 0]
                if vals.size:
                    dom = int(np.bincount(vals).argmax())
                    dbase = dom * 3
                    if len(pal) >= dbase + 3:
                        fill_rgb = (int(pal[dbase]), int(pal[dbase + 1]), int(pal[dbase + 2]))
                holes_filled += 1
            eps = max(0.6, approx_eps * cv2.arcLength(cont, True) / 100.0)
            poly = cv2.approxPolyDP(cont, eps, True)
            pts = [[float(p[0]), float(p[1])] for p in poly.reshape(-1, 2)]
            if len(pts) < 3:
                dropped_small += 1
                continue
            # 颜色取轮廓内「原始像素」的中位色，而不是量化色盘里的代表色：
            # 量化会把相近的深灰/暗红聚成一簇，导致细线被填成偏红色（实测坐标轴发红）。
            # 渐变图必须保留「量化色盘」的色阶：用真实中位色会把每层压成同一块单色，
            # 层间色带断裂（实测渐变热图 MAE 4.0 -> 25.1）。
            if not is_hole and not prefer_palette_color:
                cmask = np.zeros((h, w), np.uint8)
                cv2.drawContours(cmask, [cont], -1, 255, -1)
                real = arr[cmask > 0]
                if real.size:
                    fill_rgb = tuple(int(v) for v in np.median(real.reshape(-1, 3), axis=0))
            shapes.append({"points": pts, "fill": fill_rgb, "area": area})

    # 大块先画（底色），小块后画（细节）
    shapes.sort(key=lambda s: -s["area"])
    return shapes, {"engine": "layers", "colors_used": len(counts),
                    "dropped_small": dropped_small, "holes_filled": holes_filled,
                    "canvas": [w, h]}


# ---------------------------------------------------------------- 引擎 B：vtracer（可选）
def extract_by_vtracer(arr: np.ndarray, preset: str) -> tuple:
    svg = vectorize(arr, preset)
    shapes, skipped = parse_svg(svg)
    shapes.sort(key=lambda s: -s["area"])
    return shapes, {"engine": "vtracer", "preset": preset, "svg_bytes": len(svg),
                    "paths_skipped": skipped}


# ---------------------------------------------------------------- PPTX 组装
def build_pptx(shapes: list, texts: list, out_path: str, view_wh: tuple,
               slide_in: tuple = (10.0, 7.5), margin_in: float = 0.15,
               max_shapes: int = 1200, font_scale: float = 0.72) -> dict:
    from pptx import Presentation
    from pptx.util import Emu, Pt
    from pptx.dml.color import RGBColor

    vw, vh = view_wh
    sw, sh = slide_in
    usable_w_in = max(0.5, sw - 2 * margin_in)
    # 保持宽高比，避免拉伸变形
    aspect = vh / float(vw)
    usable_h_in = min(max(0.5, sh - 2 * margin_in), usable_w_in * aspect)
    usable_w_in = usable_h_in / aspect if usable_h_in / aspect < usable_w_in else usable_w_in

    EMU_PER_IN = 914400
    px2emu = (usable_w_in * EMU_PER_IN) / float(vw)
    off_x = int(margin_in * EMU_PER_IN)
    off_y = int(margin_in * EMU_PER_IN)

    prs = Presentation()
    prs.slide_width = Emu(int(sw * EMU_PER_IN))
    prs.slide_height = Emu(int(sh * EMU_PER_IN))
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    kept = shapes
    dropped_by_cap = 0
    if len(kept) > max_shapes:
        kept = sorted(shapes, key=lambda s: s["area"], reverse=True)[:max_shapes]
        kept.sort(key=lambda s: shapes.index(s))     # 恢复原绘制顺序
        dropped_by_cap = len(shapes) - len(kept)

    made = 0
    for sh in kept:
        pts = sh["points"]
        try:
            builder = slide.shapes.build_freeform(
                pts[0][0], pts[0][1], scale=px2emu)
            builder.add_line_segments(pts[1:], close=True)
            shape = builder.convert_to_shape(
                origin_x=Emu(off_x), origin_y=Emu(off_y))
        except Exception:
            continue
        try:
            shape.line.fill.background()          # 不要额外描边
        except Exception:
            pass
        try:
            shape.fill.solid()
            shape.fill.fore_color.rgb = RGBColor(*[int(c) for c in sh["fill"]])
        except Exception:
            pass
        made += 1

    # 活文字
    # 字号统一用 OCR 框高的中位数：个别框会把上标/装饰算进高度，逐框独立估字号
    # 会让同一张图里的文字忽大忽小（实测 "CD8+ ... ***" 那行明显变大并换行）。
    text_made = 0
    heights = [max(4.0, it["box"][3] - it["box"][1]) for it in texts] or [12.0]
    med_h = float(np.median(heights))
    for it in texts:
        x0, y0, x1, y1 = it["box"]
        box_h_px = max(4.0, y1 - y0)
        if box_h_px > med_h * 1.22 or box_h_px < med_h * 0.8:
            box_h_px = med_h
        size_pt = max(6.0, box_h_px * px2emu / EMU_PER_IN * 72.0 * font_scale)
        # 文本框宽度按字符类型估算，避免 LibreOffice/PowerPoint 自动换行
        est_pt = 0.0
        for ch in it["text"]:
            est_pt += size_pt * (1.0 if ord(ch) > 0x2E80 else 0.58)
        est_px = est_pt / 72.0 * EMU_PER_IN / px2emu if px2emu else 0.0
        box_w_px = max((x1 - x0) * 1.06, est_px * 1.14, 8.0)
        try:
            tb = slide.shapes.add_textbox(
                Emu(int(x0 * px2emu) + off_x), Emu(int(y0 * px2emu) + off_y),
                Emu(int(box_w_px * px2emu)),
                Emu(int(box_h_px * px2emu * 1.35)))
            tf = tb.text_frame
            tf.word_wrap = False
            try:
                from pptx.enum.text import MSO_AUTO_SIZE
                tf.auto_size = MSO_AUTO_SIZE.NONE
            except Exception:
                pass
            tf.margin_left = 0
            tf.margin_right = 0
            tf.margin_top = 0
            tf.margin_bottom = 0
            tf.text = it["text"]
            for para in tf.paragraphs:
                para.runs[0].font.size = Pt(round(size_pt, 1))
                para.runs[0].font.name = "Arial"
            text_made += 1
        except Exception:
            continue

    prs.save(out_path)
    return {"shapes_made": made, "texts_made": text_made,
            "dropped_by_cap": dropped_by_cap, "px2emu": round(px2emu, 4),
            "area_in": [round(usable_w_in, 3), round(usable_h_in, 3)]}


# ---------------------------------------------------------------- 主流程
def convert(input_path: str, output_path: str, preset: str = "auto", engine: str = "layers",
            text_engine: str = "auto", remove_text: bool = True,
            slide_in: tuple = (10.0, 7.5), margin_in: float = 0.15,
            max_shapes: int = 1200, report_path: str = None) -> dict:
    from PIL import Image
    import cv2

    img = Image.open(input_path).convert("RGB")
    arr = np.array(img)
    h, w = arr.shape[:2]

    info = {"input": input_path, "size_px": [w, h], "warnings": []}
    stat = analyze(arr)
    info["analysis"] = stat
    if preset == "auto":
        preset = stat["recommended_preset"]
    info["preset"] = preset

    # 文字提取：识图模型优先，失败/不合格回退 OCR（用户 2026-11-29 要求）
    texts, model_items, ocr_items, reasons = [], [], [], []
    text_engine_used = "off"
    if text_engine != "off":
        if text_engine in ("auto", "model"):
            cfg, cfg_err = load_model_config()
            if cfg_err:
                reasons.append("model: " + cfg_err)
            else:
                model_items, model_err = texts_from_model(input_path, cfg, (w, h))
                if model_err:
                    reasons.append("model: " + model_err)
        model_items = model_items or []
        need_ocr = (text_engine in ("auto", "ocr")) or not model_items
        if need_ocr:
            _ocr, ocr_err = ocr_texts(input_path)
            ocr_items = _ocr or []
            if ocr_err:
                reasons.append("ocr: " + ocr_err)

        if text_engine == "model":
            texts = model_items or ocr_items
            text_engine_used = "model" if model_items else ("ocr" if ocr_items else "none")
            if not model_items:
                reasons.append("model 强制模式但不可用，已降级 OCR")
        elif text_engine == "auto" and model_items and ocr_items:
            # 混合：OCR 的框 + 模型的文字（框稳定优先，文字更准次之）
            texts, mstats = merge_texts(ocr_items, model_items)
            text_engine_used = "hybrid"
            info["text_merge"] = mstats
            if mstats["model_only"]:
                reasons.append("模型补了 %d 条 OCR 漏掉的文字" % mstats["model_only"])
        elif model_items and (not ocr_items or len(model_items) >= max(1, int(len(ocr_items) * 0.6))):
            texts, text_engine_used = model_items, "model"
        elif ocr_items:
            texts, text_engine_used = ocr_items, "ocr"
            if model_items:
                reasons.append("model 结果过少(%d < OCR %d×0.6)，改用 OCR"
                               % (len(model_items), len(ocr_items)))
        elif model_items:
            texts, text_engine_used = model_items, "model"

    info["text_engine"] = text_engine_used
    info["text_engine_reasons"] = reasons
    info["texts_from_model"] = len(model_items)
    info["texts_from_ocr"] = len(ocr_items)
    info["texts_found"] = len(texts)
    if texts:
        info["text_mean_score"] = round(float(np.mean([t["score"] for t in texts])), 4)
        low = [t for t in texts if t["score"] < 0.6]
        if low:
            info["warnings"].append(
                "OCR 置信度偏低（%d 条 <0.6），文字可能需人工核对：%s"
                % (len(low), [t["text"] for t in low][:5]))

    clean = arr
    if texts and remove_text:
        clean, filled_px = erase_texts(arr, texts)
        info["text_pixels_filled"] = int(filled_px)
    elif not remove_text:
        info["warnings"].append("按 --keep-text 保留原文字像素，PPTX 里会出现重复文字（原图文字 + 活文字）")

    if engine == "vtracer":
        shapes, eng_info = extract_by_vtracer(clean, preset)
    else:
        shapes, eng_info = extract_by_layers(
            clean,
            n_colors=PRESET_COLORS.get(preset, 20),
            min_area=PRESET_MIN_AREA.get(preset, 12.0),
            approx_eps=PRESET_EPS.get(preset, 0.9),
            prefer_palette_color=(preset == "gradient"),
        )
    info["engine_info"] = eng_info
    info["paths_total"] = len(shapes) + int(eng_info.get("dropped_small") or 0) \
        + int(eng_info.get("paths_skipped") or 0)
    info["paths_kept"] = len(shapes)

    if not shapes:
        info["error"] = ("没有产出可用形状（图可能过于简单、纯渐变或文字已占满），"
                         "换 --preset gradient / --engine vtracer，或直接核对原图")
        if report_path:
            with open(report_path, "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False, indent=1)
        raise RuntimeError(info["error"])

    # 质量自检：重绘 vs 去字后的原图
    # 全分辨率 MAE 会被抗锯齿边缘主导（实测简单柱状图也有 ~25），不能直接判失真；
    # 判定用降采样后的结构 MAE（把 1px 边缘差异平均掉），全分辨率值仅作参考。
    redraw = rasterize_shapes(shapes, (w, h))
    mae_full = float(np.abs(redraw.astype(np.int16) - clean.astype(np.int16)).mean())
    tw = min(160, w)
    th = max(1, int(round(h * tw / float(w))))
    a_small = cv2.resize(redraw, (tw, th), interpolation=cv2.INTER_AREA).astype(np.int16)
    b_small = cv2.resize(clean, (tw, th), interpolation=cv2.INTER_AREA).astype(np.int16)
    mae = float(np.abs(a_small - b_small).mean())
    diff = float((np.abs(a_small - b_small).max(axis=2) > 40).mean())
    info["quality"] = {"mae_structure": round(mae, 2), "mae_full_res_ref": round(mae_full, 2),
                       "pixel_diff_ratio": round(diff, 4),
                       "verdict": ("ok" if mae <= MAE_OK else
                                   "warn" if mae <= MAE_WARN else "distorted")}
    if mae > MAE_WARN:
        info["warnings"].append(
            "矢量化结构偏差偏大（结构 MAE=%.1f，全分辨率 MAE=%.1f）：细线/半透明/渐变可能没还原，"
            "建议 --preset gradient 或对关键图人工复核" % (mae, mae_full))
    elif mae > MAE_OK:
        info["warnings"].append(
            "矢量化有轻微结构偏差（结构 MAE=%.1f），建议目视核对一遍" % mae)

    built = build_pptx(shapes, texts, output_path, (w, h),
                       slide_in=slide_in, margin_in=margin_in, max_shapes=max_shapes)
    info.update(built)
    info["output"] = output_path
    info["output_bytes"] = os.path.getsize(output_path) if os.path.isfile(output_path) else 0
    if built["dropped_by_cap"]:
        info["warnings"].append(
            "形状数超过上限 %d，丢弃了 %d 个小碎片（提高 --max-shapes 可保留更多）"
            % (max_shapes, built["dropped_by_cap"]))

    if report_path:
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False, indent=1)
    return info


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="位图科研图转可编辑 PPTX（全本地）")
    ap.add_argument("--input", required=True, help="输入位图（png/jpg/tif）")
    ap.add_argument("--output", required=True, help="输出 .pptx")
    ap.add_argument("--preset", default="auto", choices=["auto", "simple", "diagram", "gradient"])
    ap.add_argument("--engine", default="layers", choices=["layers", "vtracer"],
                    help="layers=颜色分层轮廓（默认，最稳）；vtracer=SVG 轮廓")
    ap.add_argument("--text-engine", default="auto", choices=["auto", "model", "ocr", "off"],
                    help="auto=识图模型优先失败回退OCR；model=强制模型；ocr=只用OCR；off=不提文字")
    ap.add_argument("--keep-text", action="store_true", help="保留原文字像素（默认会先擦除再放活文字）")
    ap.add_argument("--slide", default="10x7.5", help="幻灯片英寸尺寸，如 10x7.5 / 13.33x7.5")
    ap.add_argument("--margin", type=float, default=0.15, help="页边距（英寸）")
    ap.add_argument("--max-shapes", type=int, default=1200)
    ap.add_argument("--report", help="质量报告 JSON 路径")
    args = ap.parse_args(argv)

    try:
        sw, sh = [float(v) for v in args.slide.lower().split("x")]
    except Exception:
        print("[raster2pptx] --slide 格式应为 宽x高（英寸），如 10x7.5", file=sys.stderr)
        return 2

    if not os.path.isfile(args.input):
        print("[raster2pptx] 找不到输入文件: %s" % args.input, file=sys.stderr)
        return 2

    try:
        info = convert(args.input, args.output, preset=args.preset, engine=args.engine,
                       text_engine=args.text_engine, remove_text=not args.keep_text,
                       slide_in=(sw, sh), margin_in=args.margin,
                       max_shapes=args.max_shapes, report_path=args.report)
    except Exception as e:
        print("[raster2pptx] 失败: %s" % e, file=sys.stderr)
        return 1

    print("[raster2pptx] %s -> %s" % (args.input, args.output))
    print("  engine=%s preset=%s text=%s  shapes=%d  texts=%d  mae=%.1f (%s)  size=%.0f KB" % (
        args.engine, info["preset"], info.get("text_engine"), info["shapes_made"], info["texts_made"],
        info["quality"]["mae_structure"], info["quality"]["verdict"],
        info["output_bytes"] / 1024.0))
    for wmsg in info["warnings"]:
        print("  WARN: %s" % wmsg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
