# -*- coding: utf-8 -*-
"""生成 4 张不同复杂度的测试图，覆盖 simple / diagram / gradient / 文字密集。"""
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFont

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_svg_pptx_fixtures")
os.makedirs(OUT, exist_ok=True)


def font(size):
    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


# ---------- 1. simple：柱状图（色块 + 轴 + 少数文字）----------
def make_bar():
    W, H = 720, 460
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    d.line([(90, 390), (660, 390)], fill=(25, 25, 25), width=3)
    d.line([(90, 390), (90, 70)], fill=(25, 25, 25), width=3)
    bars = [(0.55, (66, 133, 244)), (0.80, (219, 68, 55)), (0.68, (15, 157, 88)),
            (0.42, (255, 152, 0))]
    for i, (frac, col) in enumerate(bars):
        x0 = 130 + i * 125
        top = int(390 - frac * 300)
        d.rectangle([x0, top, x0 + 85, 390], fill=col, outline=(15, 15, 15), width=2)
        d.text((x0 + 22, 400), "G%d" % (i + 1), fill=(20, 20, 20), font=font(18))
    d.text((300, 30), "Expression by group", fill=(20, 20, 20), font=font(22))
    d.text((12, 210), "TPM", fill=(20, 20, 20), font=font(18))
    p = os.path.join(OUT, "01_bar_simple.png")
    img.save(p)
    return p


# ---------- 2. diagram：流程示意（框 + 箭头 + 细线）----------
def make_flow():
    W, H = 820, 420
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    boxes = [("Sample", 40, 170, (222, 235, 247)),
             ("QC", 240, 170, (255, 242, 204)),
             ("Cluster", 440, 170, (213, 232, 212)),
             ("Annotate", 640, 170, (252, 228, 214))]
    for label, x, y, col in boxes:
        d.rectangle([x, y, x + 140, y + 80], fill=col, outline=(60, 60, 60), width=2)
        d.text((x + 18, y + 30), label, fill=(20, 20, 20), font=font(20))
    for i in range(len(boxes) - 1):
        x0 = boxes[i][1] + 140
        x1 = boxes[i + 1][1]
        y = 210
        d.line([(x0 + 6, y), (x1 - 14, y)], fill=(90, 90, 90), width=3)
        d.polygon([(x1 - 14, y - 8), (x1 - 2, y), (x1 - 14, y + 8)], fill=(90, 90, 90))
    d.text((40, 30), "scRNA-seq pipeline", fill=(20, 20, 20), font=font(22))
    p = os.path.join(OUT, "02_flow_diagram.png")
    img.save(p)
    return p


# ---------- 3. gradient：连续渐变热图 + 色条 ----------
def make_gradient():
    W, H = 640, 460
    img = Image.new("RGB", (W, H), "white")
    # 用 numpy 造斜向渐变（模拟热图）
    yy, xx = np.mgrid[0:320, 0:480]
    val = (np.sin(xx / 60.0) + np.cos(yy / 45.0)) / 2.0
    val = (val - val.min()) / (val.max() - val.min())
    # 蓝-白-红 三段渐变
    r = np.clip(val * 2, 0, 1) * 255
    b = np.clip((1 - val) * 2, 0, 1) * 255
    g = (1 - np.abs(val - 0.5) * 2) * 160
    heat = np.dstack([r, g, b]).astype(np.uint8)
    arr = np.array(img)
    arr[60:380, 60:540] = heat
    img = Image.fromarray(arr)
    d = ImageDraw.Draw(img)
    d.rectangle([60, 60, 540, 380], outline=(40, 40, 40), width=2)
    d.text((60, 24), "Gradient heatmap", fill=(20, 20, 20), font=font(22))
    # 色条
    for i in range(40):
        v = i / 39.0
        col = (int(np.clip(v * 2, 0, 1) * 255), int((1 - abs(v - 0.5) * 2) * 160), int(np.clip((1 - v) * 2, 0, 1) * 255))
        d.rectangle([565, 60 + i * 8, 590, 60 + i * 8 + 8], fill=col)
    d.text((560, 40), "high", fill=(20, 20, 20), font=font(14))
    d.text((560, 388), "low", fill=(20, 20, 20), font=font(14))
    p = os.path.join(OUT, "03_gradient_heatmap.png")
    img.save(p)
    return p


# ---------- 4. text-heavy：标注密集（OCR 压力）----------
def make_texty():
    W, H = 860, 520
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    d.rectangle([30, 60, 830, 490], outline=(50, 50, 50), width=2)
    lines = [
        "CD3+ T cells: 42.1% (n=8)",
        "CD8+ cytotoxic: 18.6%***",
        "CD4+ memory: 12.3%",
        "NK cells: 7.9% (ns)",
        "B cells: 5.4%",
        "Monocytes: 8.2%*",
        "Dendritic: 3.1%",
        "P values vs control",
    ]
    for i, t in enumerate(lines):
        d.text((50, 80 + i * 48), t, fill=(20, 20, 20), font=font(20))
    d.text((30, 22), "Cell composition summary", fill=(20, 20, 20), font=font(24))
    p = os.path.join(OUT, "04_text_heavy.png")
    img.save(p)
    return p


if __name__ == "__main__":
    paths = [make_bar(), make_flow(), make_gradient(), make_texty()]
    for p in paths:
        from PIL import Image as I
        im = I.open(p)
        print("%-46s %s %s %.1f KB" % (p, im.size, im.mode, os.path.getsize(p) / 1024))
