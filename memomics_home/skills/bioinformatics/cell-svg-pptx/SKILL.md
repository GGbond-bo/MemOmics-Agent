---
name: cell-svg-pptx
description: "把 PNG/JPG/TIFF 图片或论文配图截图转成可编辑的 PowerPoint 原生图形：颜色分层提取真实轮廓生成可拖节点的自由形状，OCR 把文字以原生文本框放回。全本地运行，不需要付费路径识别服务或外部 token。"
when_to_use: "把图片、截图、论文配图、柱状图/流程图/示意图/热图转成可编辑的 PPT（形状能拖节点、文字能直接改），或先位图转矢量再落 PowerPoint/Illustrator；要的不是贴图而是原生图形。"
trigger_keywords: ["位图转", "转矢量", "矢量", "图片转PPT", "截图转PPT", "可编辑", "原生图形", "矢量还原", "配图重绘", "文字可编辑", "文字去掉", "raster2pptx", "illustration", "图形矢量化", "cell_su7", "cell_su8"]
trigger_level: YEL 讨论触发
---

# cell-svg-pptx — 位图科研图 → 可编辑 PPTX（本地版）

## 定位

把**已经画好的位图科研图**重建成 PowerPoint 里能继续改的图形。交付物的判定标准只有一条：
**打开 PPTX 后，形状能拖节点、颜色能改，文字能直接编辑**——不是把原图贴进去，也不是把文字变成曲线。

与 `cell_su7` / `cell_su8` 的关系：它们的形制（OCR 文字清单 → 去字 → 路径识别 → 恢复活文字 → PPTX/AI）
在这里完整保留，但**路径识别改用本地算法**（颜色分层 + OpenCV 轮廓），因此不需要小喵 API、
不需要额度、不需要联网。代价是复杂渐变/半透明不如专用服务细腻，见下文「局限」。

不适用：从数据从零画图（用 `nature-figure` / `scientific-figure-export`）、
有矢量源文件时直接改源文件、照片类图像、需要像素级还原的位图编辑。

## 依赖

| 依赖 | 用途 | 当前环境 |
|---|---|---|
| 识图模型（可选） | 读文字，保留空格与复杂排版 | 复用 MemOmics 当前模型配置 |
| `rapidocr_onnxruntime` | 离线 OCR 取文字与位置 | 已装 |
| `opencv-python` (`cv2`) | 颜色分层、轮廓提取、几何简化 | 已装 |
| `Pillow` | 读写图、颜色量化 | 已装 |
| `python-pptx` | 生成原生自由形状与文本框 | 已装 |
| `vtracer`（可选） | `--engine vtracer` 的 SVG 轮廓引擎 | 已装 0.6.15 |

缺任何一个都会在启动时报出具体模块名，不会静默降级。

## 文字提取：识图模型优先，OCR 兜底

`--text-engine auto|model|ocr|off`，默认 `auto`。

`auto` 的实际行为是**混合**：**框用 OCR，文字优先用识图模型**。

理由来自实测（2026-11-29）：同一张图上模型与 OCR 的文字内容往往一致，但模型的 bbox
每次调用会漂（结构 MAE 在 2.2~4.7 之间跳），而 bbox 直接决定「擦字」范围——框漂了会啃掉图形。
反过来 OCR 的框稳定精确，但会丢空格。所以：框取 OCR，文字取模型，按 IoU≥0.4 配对；
模型发现而 OCR 漏掉的条目，用它自己的框补进来（实测渐变图补回 2 条 OCR 漏掉的色条标签）。

模型不可用、返回空、JSON 解析失败，或结果明显少于 OCR 时，自动回退纯 OCR，
并把原因写进 `report.text_engine_reasons`。**实测同一模型会间歇性返回空内容**，
所以不能假设「模型可用」就等于「每次都能用」。

`model` 强制走模型（失败才降级），`ocr` 只用 OCR，`off` 不提取文字。

报告里会记 `text_engine`（model / hybrid / ocr / none）、`texts_from_model`、
`texts_from_ocr`、`text_merge{match, model_only, ocr_only}` 和回退原因——出问题时先看这几个字段。

## 用法

```bash
PY=.venv/Scripts/python.exe          # Windows；其他平台用对应解释器
$PY scripts/raster2pptx.py --input fig.png --output fig.pptx
$PY scripts/raster2pptx.py --input fig.png --output fig.pptx --preset diagram
$PY scripts/raster2pptx.py --input fig.png --output fig.pptx --text-engine ocr   # 强制只用 OCR
$PY scripts/raster2pptx.py --input fig.png --output fig.pptx --text-engine off   # 图里没文字
$PY scripts/raster2pptx.py --input fig.png --output fig.pptx --keep-text         # 保留原文字像素
$PY scripts/raster2pptx.py --input fig.png --output fig.pptx --report r.json
$PY scripts/raster2pptx.py --input fig.png --output fig.pptx --engine vtracer
```

常用参数：

- `--text-engine auto|model|ocr|off`：文字提取策略，见上一节。`auto` = OCR 定框 + 模型定文字。
- `--preset auto|simple|diagram|gradient`：控制颜色层数与简化强度。`auto` 先分析颜色数和边缘密度再选。
- `--slide 10x7.5` / `--margin 0.15`：幻灯片英寸尺寸与页边距；图形按原图宽高比等比放入，不拉伸。
- `--max-shapes 1200`：形状上限。超出时按面积保留大块，并在报告里写明丢弃数量。
- `--engine layers|vtracer`：`layers`（默认）＝颜色分层轮廓，最稳；`vtracer`＝解析 SVG 轮廓，边缘更平滑但复合路径易出错。

## 流程与判据

1. **OCR**：RapidOCR 拿文字与框；平均置信度 < 0.6 的文字会在报告里点名，需人工核对。
2. **擦字**：按框向外扩 3px，取框外一圈的**中位色**填充，避免把底色擦出白块。
3. **分层轮廓**：颜色量化后逐层 `findContours(RETR_CCOMP)`，**洞也单独成形状**并用洞内众数色回填——
   只用外轮廓会把 2px 边框填成实心块（实测结构 MAE 156）。
4. **填色**：纯色图用轮廓内**原始像素中位色**（量化的代表色会把深灰细线填成偏红）；
   渐变图保留量化色阶，否则每层被压成同色、色带断裂（实测 MAE 4 → 25）。
5. **活文字**：字号取所有 OCR 框高的**中位数**（个别框含上标会让那行突然变大）；
   文本框宽度按字符类型估算并关掉自动换行，避免 "G1" 被拆成两行。
6. **质量门禁**：把生成的形状重绘回位图，与擦字后的原图比**降采样结构 MAE**
   （全分辨率 MAE 被抗锯齿边缘主导，不能用来判失真）。

| 结构 MAE | 判定 | 含义 |
|---|---|---|
| ≤ 8 | ok | 结构与配色可接受 |
| 8–18 | warn | 有轻微偏差，建议目视核对 |
| > 18 | distorted | 细线/半透明/渐变没还原，换 `--preset gradient` 或人工复核 |

**失真时必须如实报告**，不要把 `distorted` 说成完成。

## 局限（先跟用户讲清楚再动手）

- 复杂渐变、半透明叠加、极细（<1px）抗锯齿线条只能近似；判定为 `distorted` 时以原图为准。
- 照片类、显微原图、需要保留像素纹理的图不适合转矢量。
- **OCR 会丢空格**：实测标题 "scRNA-seq pipeline" 会变成 "scRNA-seqpipeline"。交付后必须
  通读一遍文本框，把被吞掉的空格和断行补回去（数值、单位、基因名尤其要核对）。
- 中文长文本的 OCR 断行可能与原图不同，落成文本框后需人工断行。
- 去水印只做「框内底色填充」，不是模型重绘。原图文字压在图形上时，擦除会破坏图形，
  这种情况应改用带图像编辑模型的路线（MemOmics `edit_image`，需配置图像渠道）。

## 验收清单

- [ ] PPTX 里形状是**自由形状**（能拖节点），不是一张图片
- [ ] 文字是**原生文本框**（能直接改字），不是曲线
- [ ] 报告 `quality.verdict` 为 `ok` 或已就 `warn/distorted` 向用户说明
- [ ] `warnings` 里的 OCR 低置信项已人工核对
- [ ] 关键数值（百分比、P 值、样本量）逐字核对过——OCR 可能把 `8` 认成 `B`

## Proven Scripts

> Auto-generated from actual analysis runs. Each row records a successful execution.

| 物种 | 组织 | 方向 | 日期 | 脚本 | auto | user | ✔ |
|------|------|------|------|------|------|------|----|
| - | figure | figure_rebuild | 2026-12-03 | build_organoid_slide.py + build_organoid_pptx.py | - | - |  |
