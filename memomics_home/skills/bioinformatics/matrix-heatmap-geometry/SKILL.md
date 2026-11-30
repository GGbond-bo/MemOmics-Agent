---
name: matrix-heatmap-geometry
description: >-
  R 矩阵热图的几何与版式控制（base graphics / pheatmap / ComplexHeatmap / ggplot2）：按目标纸宽反解色块尺寸、
  边距与画布联动、行列标签对齐、色标与分组色条的绘制顺序、可编辑矢量导出、以及「哪些行/哪根轴该上图」的口径决策。
  触发：热图版式 / 边距 / 标签对齐 / 期刊尺寸 / CNS 热图 / 热图导出 SVG / 色块被裁 / 分组色条没出来 /
  多面板不一致 / 脚注压标签 / 注记位置跑了 / colorbar 崩 / 色标 NaN /
  基因名压进热图 / module 色块看不到 / 图例太小 / 图例一点小圆圈 / 图特别乱 / 伪时间热图 / 单细胞热图分箱 /
  图太小 / 底部被截断 / 行标签只剩半截 / 图例整块不见 / 54 行热图 / 转置热图 / 行多列少 /
  两版颜色不一样 / 真的是一个代码吗 / 图例压字 / 图例和文字重叠 / 重绘对照原图 / 口径不一致 / 去趋势热图 /
  亚群顺序 / 列序从左到右 / 图例被切 / 图例标题太长 / 图例文字残缺。
when_to_use: >-
  出或改**矩阵型热图**（基因集×亚群、基因×样本、GO 词条×亚群、效应值×亚群）并关心版式、期刊尺寸、矢量导出或口径取舍时。
  纯 UMAP/Violin/DotPlot 不需要；调色板选择不需要。
version: 1.0.0
author: MemOmics
license: MIT
platforms: [windows, linux, macos]
metadata:
  memomics:
    tags: [visualization, heatmap, R, base-graphics, publication, geometry, pheatmap]
    difficulty: intermediate
    language: R
    category: bioinformatics
---

# 矩阵热图几何与版式控制

矩阵热图的"难看"几乎从不是配色问题，而是**几何问题**：色块尺寸、边距、画布、标签锚点、绘制顺序。
本 skill 把反复踩过的几何坑固化成铁律 + 核验流程。

## 何时用

- 出/改矩阵型热图：基因集×亚群、基因×样本、通路×亚群、效应值×亚群
- 用户说：热图版式 / 边距 / 标签没对齐 / 期刊尺寸 / CNS 热图 / 出 SVG / 色块没出来 / 分组色条不见了
- 无第三方包（ComplexHeatmap 不可用）需要手绘出版级热图时 → 走 base graphics 路线

## 四条几何铁律（都踩过 ≥2 次）

### 1. 按目标纸宽**反解**色块边长，不要先定色块

```r
CELL <- (TARGET_MM / 25.4 - mai_left - mai_right) / XMAX   # 未知 → 反解
W    <- XMAX * CELL + mai_left + mai_right
H    <- NTOP * CELL + mai_bottom + mai_top
```

- Nature 双栏 = **183 mm**；单栏 89 mm；Cell 同理。总宽必须精确落在栏宽上，审稿人/排版会量。
- 只改边距时：`Δ画布宽 = Δ左右边距`，否则画布不变而绘图区被挤压 → **热图本体变形（用户会当场发现）**。
- 想要"绝对可控"还可锁 `cellwidth`（pheatmap 单位是**磅 pt 不是 cm**），并在 `pdf(NULL)` 里量尺反推画布。

### 2. 全图只用**一个坐标系**——绝不 `par(fig=..., new=TRUE)` 重置

```r
# ❌ 反例：色标内部重置坐标系 → 其后所有 rect 落在画布外被裁
par(fig = c(0.93, 0.95, 0.22, 0.80), new = TRUE); plot.new(); plot.window(c(0,1), c(-2,2))
# ✅ 正解：色标画在同一数据坐标系内（x 超出 XMAX，xpd = NA）
x0 <- XMAX + 0.42; x1 <- XMAX + 0.66; rect(x0, y0, x1, y1, col = ...)
```

这条是"**分组色条/行注释条整条消失**"的唯一根因（症状：成图只有热图本体，`.R` 里明明写了 `rect()`）。
顺序补救法（把 metadata 画在 colorbar 之前）也能用，但**同坐标系是结构性免疫**，优先选它。
👉 推论：任何"主图 + 内嵌小图"的画法都要警惕坐标系重置；能放进同一坐标系就别开 `par(fig)`。

### 3. 标签锚定**行/列中心**，`axis(line=)` 必须实测标定

```r
axis(2, at = NROW - seq_len(NROW) + 0.5, labels = labels, las = 1, tick = FALSE, line = 0.40)
#        ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ 行中心
# ❌ NROW - 1 - i 是单元格【底边】 → 整列标签偏下半格
```

`axis(line=)` 实测（`ps=9`，cairo 设备）：

| line | 标签右缘距绘图区 | 结果 |
|------|-----------------|------|
| 1.30 | **0.67 in** | 左侧一大片死白（图看着"散"） |
| 0.40 | ≈ 0.21 in | 恰好贴住左侧注释条（推荐） |

改完 `line` 要**同步收紧 `mai` 左边距**（1.30 → 1.00 in），省下的宽度会让色块变大（0.285 → 0.306 in）。

### 4. 色标范围必须**贴合数据实际范围**，否则一侧颜色整体塌陷

```python
# ❌ 反例：固定对称 ±0.5，而数据只有 −0.152 ~ +0.451
norm = TwoSlopeNorm(vmin=-0.5, vcenter=0.0, vmax=0.5)
#   → 负值端最大只用到色标 30% → 该侧色块接近白色，"下降"看不见
#   → 红蓝不对称：正值 90% 饱和红，负值 30% 惨白蓝
# ✅ 正解：按 max|值| 定对称边界（两侧量纲不同时也可按需非对称）
M0 = float(np.max(np.abs(M)))
norm = TwoSlopeNorm(vmin=-M0, vcenter=0.0, vmax=M0)
```

**出图前一行判据**：`util = max|值| / 色标边界`。任一侧 < 0.5 → 该侧塌陷，必须收紧。

`TwoSlopeNorm` 的 `vcenter` 把 0 恒映射到色带中点（白），**收紧边界不改变 0 的颜色**，只放大两侧对比
—— 所以收紧是安全、无副作用的。⚠️ 但收紧后**刻度要同步改**（±0.5 的五档改成贴合边界的三到五档），
否则刻度落在数据范围外，看起来像空轴。

> 这条为什么排进铁律：症状是"用户说图不合格 / 看不出变化"，而几何审计全过（0 越界、0 重叠、格数齐全）。
> 排掉几何后剩下的头号嫌疑就是**色标与数据不匹配** —— 它让全图主结论在视觉上塌掉一半。

## CNS 版式清单（默认照做）

| 元素 | 做法 |
|------|------|
| 单元格分隔 | `rect(..., border = "white", lwd = 0.45)` —— 期刊热图惯例，顺带消掉抗锯齿缝 |
| 顶部组色条 | 每个成员一格 `rect(colx[g], NSUB+0.10, colx[g]+1, NSUB+0.34, col = axis_color)`；组名 `text(mean(span), NSUB+0.46, adj=c(0.5,0), font=2, col=axis_color)` |
| 轴间间隔 | 组间留 `GAPX ≈ 0.22` 数据单位（列连续、组间断开） |
| 行注释条 | 左侧负数据单位处 `rect(-0.34, ..., -0.16, ...)` + 类型名 `srt = 90`；颜色用中性族（如 `#3F3F3F / #B0B0B0 / #C98A3C`），避免与组色族撞色 |
| 色标 | 竖放右缘、同坐标系绘制、刻度 ±2、`srt=90` 的 `row z-score` 标签 |
| 字号 | `ps = 9` 为基准，`cex = X / 9`：标签 5.5–6.3 pt、轴名 6.3 pt 粗体、标题 7.5 pt 粗体 |
| 标题 | 期刊正文通常无需标题（图注承担），保留时压到 7.5 pt 并留 `TITLE <- ""` 开关 |
| 数值标度 | 对称两斜率：`TwoSlopeNorm(-2, 0, 2)` 等价实现 + `RdBu_r` 分档 LUT（**同一项目内与其他图逐字节同色**） |

## 导出与字体

```r
png  = function(f) png(f, width=W, height=H, units="in", res=300, bg="white", type="cairo", family=FAM)
pdf  = function(f) cairo_pdf(f, width=W, height=H, bg="white", family=FAM)
svg  = function(f) if (requireNamespace("svglite", quietly=TRUE)) svglite::svglite(f, W, H, bg="white")
                   else svg(f, width=W, height=H, bg="white", family=FAM)
tiff = function(f) tiff(f, width=W, height=H, units="in", res=300, bg="white", compression="lzw", type="cairo", family=FAM)
```

- **用户本机偏好：所有出图默认 300 dpi + 必附 SVG**（别用 150 dpi）。
- **SVG 必须走 svglite**：cairo 的 `svg()` 会把文字转成 glyph 路径（后期不可编辑，且 hex 值 grep 不到颜色）。
- 字体探测别硬编码：`fam_ok <- function(f) tryCatch({pdf(NULL); par(family=f); dev.off(); TRUE}, error=function(e) FALSE, warning=function(w) FALSE)`，失败回退 `"sans"`。

## 核验三件套（必做，都很便宜）

1. **SVG 色值计数**（svglite SVG 可 grep hex）：每个分组色的命中数应 = 该组**成员数**（组名用同色文字时 +1）。
   实测：Metabolism 5 = 4 成员 + 1 组名文字；类型注释条 4/4/2 = 各型行数。数目对不上就是没画出来或画错组。
   ⚠️ **cairo 生成的 SVG 做同一件事会全假阴性**（颜色写成 `rgb(%)`、文字转 glyph）——不要据此断言"色块没渲染"。
2. **OCR / 图像核验**（`vision_describe` 本地管道）：查标签**数量**、**行距是否恒定**（= 是否按行中心对齐）、**是否被裁**。
   实测判据：行距 91 px 恒定（色块 0.306 in × 300 dpi = 92 px）→ 对齐正确；标签全在画布内 → 无裁切。
   逐张单发容易触发循环检测 → **同一轮并行发多张**，或把机器判据收敛成一个脚本（见 `scripts/verify_heatmap_export.R`）。
3. **几何审计（matplotlib `get_window_extent` 两两比对）的重叠阈值必须 > 2 px，且只报 top-N。**
   本次实测：阈值写成 `ix > 0.5 and iy > 0.5` → 报出 **190 个"重叠"，全部是 1×1 px**，
   真重叠 0 个 —— 相邻文字 bounding box **边界刚好相接**被误判，噪声把真信号淹了。
   改用 `ix > 2 and iy > 2`（或字号的 ~10%），并且只输出最大的几对。
   报告一行写清阈值与三个数字，便于下一轮/用户直接判读：
   `canvas px = 510x550 | text objects = 93 | OUT-OF-CANVAS = 0 | OVERLAPPING(>2px) = 0`

**但阈值只是次要问题 —— 对象级审计本身会给出假的 PASS。**（2026-10-01 实测，代价是被用户连怼两轮）
- `plt.close(fig)` 之后取 `get_window_extent()` → 刻度标签退化成 **1×1 px** → 一次审计同时报出
  「190 个重叠（全是 1×1 px，= 20 个文字两两组合 C(20,2)）」**和**「标签↔色块 max = 1227.5 px」两个假数字。
- `transData.transform()`（100 dpi canvas）与 `get_window_extent()`（导出 300 dpi）**dpi 不一致时数值不可比**。
- 后果（本次真实事故）：对象级自检修完报 PASS，而图里**每个行标签都偏了半个行高 60.5 px / 5.08 mm**，
  用户一眼看出「字体跟自己的色块不对齐」，我却拿假数字回了「我量过，偏差 0.5 px」。**报告口径错了比不报告更糟。**

> **铁律：任何「标签与色块是否对齐」的判定，必须对最终导出的 PNG 做像素测量。**
> 对象级数字只能当线索，不能当结论。汇报必须给**逐项 Δ 数值 + 容差**，不能只说「已对齐」。
> 完整检测配方与自校准修法（含 band/质心/行高口径与全部实测数字）→

**第二层假 PASS：把自检从对象级换成像素级之后，它依然会骗你。**（2026-10-01 二次实测，代价是用户第二次说同一句话）
自校准脚本（量 PNG 色带中心 → `transData.inverted()` → `set_y()`）跑完后，内置自检报
「亚群名 ↔ 行色块 max = 0.5 / 3.3 px，容差 6 px → **PASS**」，用户照旧说「字体跟自己的色块不对齐」。
换一条**独立读数**（对同一张成品 PNG 跑 `vision_describe` OCR，取左侧亚群名与**格内数值**的 y）后才看见真信号：
**标签 pitch 与行高都是 120 px，但整列标签比它那一行的格内数值恒偏 ≈59 px = 半个行高。**

- 根因不是数值精度，是**同源**：自检与绘图共用同一套「行中心在哪」的假设（band 起点 + (k+0.5)×pitch）。
  假设错了，两边一起错，Δ 自然恒等于 0。**共源的自检不是证据，是同义反复。**
- 判据升级：当**用户说错位、自检说对齐**时，你手里其实还没有测量结果 —— 先跑独立读数再回话。
  不要在 `ask_user` 的提问文本里先写「我量过，没量出错位」（本次这么写，用户只能重复同一句抱怨）。
- 独立读数配方 + 本次全部实测数字 + 「同一仪器差分比较」口径 →

## 多面板（panel set）一致性核验 —— 同一脚本的多张图必须量到同一组数字

同一脚本出的多面板图（面板**行数不同**、但色块物理尺寸相同）**必须逐面板量同一组几何数字并要求相等**。
否则"每张单看都对"，并排一看版式乱。（2026-10-03 实测：一张 11 行 / 一张 4 行 / 一张 2 行，
脚注相对定位导致两张的脚注跑到轴名上方、一张在下方。）

最便宜的一次测量 —— **导出 PNG 底部的墨迹带**（一条命令：`scripts/verify_panel_geometry_bands.py`）：

| 量什么 | 取法 | 合格判据（本次实测三面板） |
|--------|------|--------------------------|
| **旋转 X 标签带高度** | 底部区域的连续非白行段（倒数第二条带） | 183 / 183 / 184 px —— **必须相同**（同一转角度 ⇒ 同一带高） |
| **脚注带高度** | 最后一条带 | 32 / 32 / 32 px —— 必须相同（一行 7.5 pt ≈ 31 px @300 dpi） |
| **标签底 → 脚注顶间隙** | 两带之间的空行数 | 77 / 77 / 77 px —— 必须相同。**间隙 0（两带合并成一条）＝脚注压在标签上**，是相对定位踩坑的指纹 |
| **底边是否被裁** | 最后 1 行的墨迹量 | 0 —— 必须为 0 |

- **判据写进汇报**（给数字和容差，不说"已对齐"）；脚本会把四列数字与 PASS/FAIL 直接打印出来。
- 修法与根因见坑表第一行（改 `offset points` 绝对偏移）；改完**必须重跑这张核验**，
  而不是重看一遍图 —— 偏移量只改了几个 pt，肉眼分辨不出，数字能。
- ⚠️ 反例警戒：**不要**用"图看起来差不多"作为通过依据。相对定位的偏移量随轴高连续缩放，
  2 行面板与 11 行面板的差可以是 200+ px，而每张图单看都"没问题"。"把活干漂亮"）

1. **多选确认表单里"顺手勾选"的项 ≠ 完整任务授权**。表单返回多个勾选项时，**用户当下正在说的主题才是主线程**；
   一个被顺手勾上的图不要扩成「补丁 → 重跑 → 像素审计 → rail_review → 辩论 → 量化」的长链。
   2026-10-01 真实事故：用户在同一张 `ask_user` 表单里勾了「47 热图：亚群名 vs 左侧色块」**和**「43 桑基图：标签 vs 节点色块」，
   主线程是 MEF2C；我把桑基图当成主任务连做了十几轮（含像素审计、L1 辩论、带宽量化），被用户直接打断：
   「**关桑基图什么事情？不是要做 MEF2C 和 MEF2C-AS1 吗？**」
   → 勾选项与主线程无关时，先把主线程交付掉；要动第二项，先一句话确认它是不是也在这一轮要做的。
2. **承诺了"只改你点的那项，其余不动"就真的不要顺手改**：不加图注句/声明、不改字体/配色/文案。
   即使辩论裁决要求"图注必须声明该折中"也一样 —— **先 `ask_user`，再动**。
3. **自己量不出 ≠ 用户看错**（见上节三层假 PASS）。禁止在 `ask_user` 的提问文本里先写"我量过，没量出错位"——
   那会让用户只能重复同一句抱怨。改成给"我量了哪几项 / 数值 / 容差"，再请他指认。
4. **改完把产出路径给全**：绝对路径 + WebUI「分析结果 → 🖼️ 图片」面板 + 直链
   `/api/results/<sid>/figure?path=<相对路径>`。别只在正文写 markdown 图片语法当交付手段。
5. **引用路径前 `search_files` 核实真名**：本次把 `47_..._10subclusters.png` 写成不带后缀的名字 → 用户"看不到"。

## 口径决策：哪些行 / 哪根轴该上图

矩阵热图常被要求"删掉某某打分"，别只凭生物学印象，用两个数字说话：

1. **别用"与 QC 复杂度相关高"判定技术伪影**。AUCell 类打分随检出基因数上升是**方法学通用性质**（实测大基因集 rho ≈ 0.4–0.57，小基因集 ≈ 0.14–0.23）。必须拿**合法程序做对照**：rho 不高于对照就不构成伪影证据（实测某"疑似伪影"程序 0.548 < 对照 OxPhos 0.555，percent.mt 关联 0.185 < 0.392 → 伪影说法被推翻）。
2. **用跨亚群（或跨样本）动态范围决定能否上图**。行内 z-score 能吸收全局复杂度效应，但动态范围极小时 z 化会把噪声放大成图案：实测某程序 0.122–0.145（相对幅度 **15%**）vs OxPhos 0.149–0.241（**55%**）→ 前者不宜单列成轴。
3. 结论写进图注：**行内 z-score 只反映行内相对差异，不代表绝对水平**（辩论裁决强制项）。

## 版本化交付（用户点名归档版本时）

用户可能点名一个**归档**文件名（如 `..._pre_v3.png`）。此时：

1. `search_files` 定位 + `vision_describe` **读它的分组标签/程序数**，确认口径（本例：归档 = 18 程序/6 组含灰轴，现行 = 17 程序/5 轴）。
2. **不要猜**。把 `draw_one(axes, progs, base)` 写成**参数化函数**，同一脚本并行出两套（主图 + 归档口径对照），并在汇报里点名哪套建议作主图。
3. 出图前 grep 是否还有旧的未修 bug（标签底边约定、色块调用顺序）——**同一 bug 常散落在多个版本脚本里**。

## 单细胞伪时间热图：**必须先分箱**，否则标签必然压进图内

> 触发症状（用户原话）：「这些图怎么特别乱呢？要么基因在图里面，要么就是看不到 module 的色块」
> 「这张图 legend 就一点小圆圈，怎么看得到呢？」。本节是这类抱怨的根因与配方（50 基因 × 15810 细胞，monocle2 实测）。

### 铁律 5：列数 ≫ 画布容量 → 先降列数，再谈字号

`pheatmap` / ComplexHeatmap 画的是**逐格**矩阵。50 行 × 15810 列塞进 13×13 in，每列只有
`13/15810 ≈ 0.0008 in`。后果是连锁的，而且**调字号救不了**：

| 症状 | 机制 |
|---|---|
| 基因名压在热图本体上 | 行标签栏按比例分配宽度，被列数挤到 ≈0 → `fontsize_row = 9` 形同虚设 |
| module/分组色块看不到 | 注释条宽固定占比，被压成发丝宽；图例同时被顶出画布 |
| 图例「就一点小圆圈」 | 图例符号尺寸随画布缩放，高 dpi 下缩成像素点 |

**唯一正确的修法：把细胞按伪时间分箱（40–80 箱）→ 矩阵变成 50×60。**

```r
bin_mat <- function(m, nbins = 60) {          # m: genes × cells（列已按伪时间排序）
  n <- ncol(m); g <- cut(seq_len(n), breaks = nbins, labels = FALSE)
  idx <- split(seq_len(n), g)
  b <- vapply(idx, function(ii) rowMeans(m[, ii, drop = FALSE], na.rm = TRUE), numeric(nrow(m)))
  rownames(b) <- rownames(m); colnames(b) <- as.character(seq_along(idx)); b
}
```

- 模块划分（聚类 + `cutree`）仍用**全细胞**平滑曲线算，只把**显示**降采样 → 模块结论不受分箱影响。
- 列名必须关掉（`show_column_names = FALSE`），否则 1 万多个细胞条码全打上去。

### 铁律 6：module 用 `row_split` 分组块，不要塞进 `annotation_row`

```r
left_ha <- rowAnnotation(
  `Module` = anno_block(gp = gpar(fill = unname(mcols)), labels = paste0("M", mods),
                        labels_gp = gpar(col = "white", fontsize = 13, fontface = "bold"),
                        labels_rot = 0),
  width = unit(9, "mm"))
ht <- Heatmap(bm, row_split = factor(cl, levels = mods), cluster_row_slices = FALSE,
              row_title = "Module %s", row_title_rot = 0,      # 每组自动带标题
              row_names_side = "right", row_names_gp = gpar(fontsize = 9),
              left_annotation = left_ha, rect_gp = gpar(col = NA))
draw(ht, annotation_legend_list = list(
  Legend(labels = sprintf("Module %d (n=%d, peak PT~%.1f)", mods, ns, med_peak),
         title = "Modules (1 = earliest)", pch = 15, legend_gp = gpar(col = unname(mcols)),
         labels_gp = gpar(fontsize = 10.5),
         grid_height = unit(5, "mm"), grid_width = unit(5, "mm"))))
```

- `row_split` + `anno_block` 得到的是 **9 mm 实色块 + 组标题**，不是发丝注释条；`row_names_side = "right"` 保证基因名在热图外。
- 图例一律显式 `Legend()`（`title_gp` / `labels_gp` / `grid_*`），不要依赖默认尺寸。

### 铁律 7：类别编号必须自带可解释排序

用户会直接问「这里的 1,2,3,4 是什么」。别让编号由聚类树随机决定——**按峰值伪时间重排，1 = 最早峰**：

```r
lv <- names(sort(tapply(peak_pseudotime, cl_raw, median)))
cl <- match(cl_raw, lv); names(cl) <- names(cl_raw)
```

编号规则要同时写进**图内标题**（`module numbering: 1 = earliest peak`）与图例标题，
并把「基因 → 模块」对照表落盘（`*_module_genes.csv` + `*_module_summary.csv`），否则用户无法复核。

### 铁律 8：设备尺寸必须等于内容尺寸（mm 固定时内容会被居中）

`heatmap_height = unit(185, "mm")` 是**固定值**；设备比它大时 ComplexHeatmap 把整体**居中**。
实测 9.2×12.5 in 设备装 185 mm 热图 → 上下各留 ≈65 mm 空白（图看着像只占了上半张）。

- 反解：`H_in ≈ (heatmap_height_mm + 标题 ~15 mm + padding 8 mm) / 25.4`
- 实测可用组合：50 行 × 185 mm → 设备 **8.35 × 8.45 in**；配 `heatmap_width = unit(145, "mm")`
  （`heatmap_width` 含左注释 + 行名 + 本体，本体约 105 mm；写 105 时本体只剩 ~60 mm）。
- 改完用 `vision_describe` 的 **ASCII 亮度图**看上下/左右留白比例，不要靠缩略图肉眼判断。

- 完整配方、代码骨架、模块生物学解读与核验数字 → `references/pseudotime-heatmap-binning-and-modules.md`

### 铁律 9：行数 ≫ 列数（50+ 行 × 少数列）→ 先决定「竖版加高还是转置」，别死磕竖版

> 触发症状（用户原话，2026-11-18 实测）：「这两个图**太小了，底部都看不见了，直接被截断，你自己看一下啊**」
> 场景：54 个基因模块 × 6 个分组（pheatmap 竖版 10.5×11 in）。

裁底部 18% 逐字核验后的真实缺陷：最底一行只剩 `M…le 1` 残字，**色标图例整块丢失**。
根因是几何：54 行塞进 11 in ⇒ 每行 0.20 in，标签栏与图例区被挤出画布。
⚠️ **调小 `fontsize_row` 无效**——它只让字变小，不会把已经超出的画布还回来。

两种正解，**同一矩阵各出一版让用户挑**（用户偏好「多出几个我自己挑」）：

| 版式 | 反解 | 实测（54×6） |
|---|---|---|
| **竖版加高** | `fig_h = max(11, 0.235*nrow + 3.2)` in；`ax.yaxis.tick_right()` 把行标签放右侧；`fig.subplots_adjust(right=0.80)` 给标签+色标留位；`bottom=0.055` 留住底部列名 | 15.9 in 高 → **2280×4767 px**，M48–M54 与 6 个列名完整 |
| **转置** | 6 行 × 54 列，`figsize=(max(13, 0.26*ncol+4), 4.6)`；模块标签在底部 `rotation=90, fontsize=6.8` | **3900×1380 px**，横向铺开不挤 |

**选版判据**：`nrow/ncol > 5` ⇒ **默认先出转置版**再出竖版。转置后原行标签变成底部 90° 标签，
天然不受行高限制；竖版只在与下游图（如伪时间热图）需要同向对照时才必须。

⚠️ **核验必须裁带 OCR，不能用整图 OCR**：整图 OCR 有条数上限（实测 84 条就截断到 M31），
**不能据「整图只读到 M31」断言下半张没画**（这是本会话差点误判的点）。
正确做法：裁 `h*0.82 ~ h` 单独 OCR，确认末行标签（M48–M54）与底部列名都在；
转置版再裁 `h*0.65 ~ h` 确认末列标签。判据写进汇报（给出末行标签名，不只说"没截断"）。

### 铁律 10：重绘既有图 —— 先锁定原图的**统计量 / 排序 / 色标**，再谈版式

> 触发症状（用户原话，2026-11-18）：「`M3_14_..._v2_vertical` 和 `M3_14_...` **颜色都不一样，真的是一个代码吗**？」

「修版式」和「换图」是两件事。**重绘图不是造型任务，是口径复现任务**：先把原脚本的四个字段读回来逐项对齐，
再动版式；任何一项悄悄变了，用户并排一看就会发现（本次代价：整轮返工）。

| 字段 | 原图（pheatmap） | 错误的重绘 | 后果 |
|---|---|---|---|
| 统计量 | `scale="column"`，而底表**本身已是行 z** ⇒ 双重标准化 | 直接画行 z | 同一格数值相关仅 **0.51** |
| 排序 | `cluster_rows/cols=TRUE` + `ward.D2` | 不重排（模块编号顺序） | 行图案整体错位 |
| 色标 | `colorRampPalette(c("#2166AC","white","#B2182B"))(100)`，端点取数据 `min..max` | `RdBu_r`（两端 `#053061`/`#67001F`）+ `TwoSlopeNorm` | 饱和端更深、中间色位置不同 |
| 版式 | `cellwidth=34, cellheight=26`（**磅 pt**）× 54 行塞 6.8 in | 已修 | 原图只见约 18/54 行 |

**判据（两种情况分开处理）**

- **目的是复刻/与旧图对照** → 端点用 `min..max` + 原三点锚色标 + 同聚类方法
  （`scipy linkage(method="ward")` 实测与 R `hclust("ward.D2")` **同序**）+ 同方向标准化。
- **目的是让自己的图更好读** → 可用铁律 4 的对称 `TwoSlopeNorm`，但**必须声明「与原图口径不同」**。

**不要靠记忆判断原图用了哪个口径** —— 只有旧 PNG 时直接做像素反推（把格子颜色解码成 u∈[0,1]，
与候选矩阵比 Pearson r，列序未知就对列做全排列）：本次列 z **r=0.9999**、行 z 仅 **0.96**，一锤定音。
完整取证代码、等价对照表、四边裁切判据、双栏标签/色标布局 → `references/figure-redraw-statistic-and-palette-parity.md`

> 复刻不到的部分要**单独声明**：本次 R 的 8 种 `hclust` 方法都对不上旧图行序 ⇒ 只声称「统计量与色标已验证」，
> 并明说「行序按标准 ward.D2 重算」，不能混成一句「已与原图一致」。

### 铁律 11：轴顺序 = 聚类叶序，**不是**生物学顺序 —— 用户一定会问「这是按什么排的」

> 触发症状（用户原话，2026-11-18）：「`GrpC_Post, GrpB_Pre, GrpC_Pre, GrpB_Post, GrpA_Post, GrpA_Pre` 这个顺序是按照什么来排的？」

答案只有一个：**`cluster_rows` / `cluster_cols = TRUE` 的层次聚类叶序**（pheatmap 默认 `ward.D2`）。
它是一条「谁跟谁像」的相似度轴，**不含实验设计顺序、不含分组先后**。
不写进图注，用户就会把它当分组逻辑读——本次用户直接追问，且第一次解释时我自己也被转置版读反了。

**第一步永远是纠正读图方向，再解释排序：**

| 载体 | 轴序来源 | 读法 |
|---|---|---|
| `*_ordered_matrix.csv`（导出矩阵） | **权威**，就是绘图真正用的那串 | `list(df.columns)` 直接取 |
| 竖版热图 | 同矩阵列名 | 左 → 右，照抄 |
| **转置版**（如 6 行 × 54 列） | 同矩阵列名 | **自上而下**；用户从上往下读**常读反**（本次把 `GrpA_Pre/GrpA_Post` 读成相反方向） |

⛔ **判据：一切关于轴序的问题，读 `*_ordered_matrix.csv` 的列名回答，不从 PNG 读、不从转置版读。**
导出的排序矩阵就是口径底稿，把它当唯一事实源能一次消掉「到底哪个在前」的来回。

**「叶序不稳」的硬证据（同一脚本、同一数据，只差标准化口径）：**

| 图 | rowz 版列序 | colz 版列序 |
|---|---|---|
| M3_13（annotation_L3，54 行 × 6 列） | lpMuSC, dMuSC, cluster3, CCND2+MuSC, cluster1, cluster2 | CCND2+MuSC, lpMuSC, dMuSC, cluster3, cluster1, cluster2 |
| M3_14（type，54 行 × 6 列） | GrpC_Post, GrpB_Pre, GrpC_Pre, GrpB_Post, GrpA_Pre, GrpA_Post | **完全相同** |

⇒ 同一矩阵**只因列 z 化后重聚类就换位**。6 列这种小规模聚类，叶序既不能当结论也不能当语义；
两张同源图列序不同是**预期现象**，不是 bug（用户会拿这个质疑"真的是一个代码吗"）。

**解释轴的含义要用列间相关，不要用直觉**（同一 54 模块矩阵，Pearson）：

| 组对 | r | 读法 |
|---|---|---|
| GrpA_Pre ~ GrpA_Post | +0.734 | 最像 ⇒ 同端 |
| GrpB_Pre ~ GrpC_Pre | +0.518 | 次像 |
| **GrpA_Pre ~ GrpC_Post** | **−0.764** | 最强负 ⇒ GrpC_Post 被顶到另一端 |
| GrpB_Post ~ GrpC_Pre | −0.695 | GrpB_Post 是离群列（与 GrpA_Post 仅 +0.010） |

**处置（交付口径）**：
1. 展示图**固定成生物学顺序**（如 `GrpA_Pre → GrpA_Post → GrpB_Pre → GrpB_Post → GrpC_Pre → GrpC_Post`），读者不用猜；
2. 「哪两组像」**另出一张小聚类图**或正文一句话（带相关系数），不要靠热图列序暗示；
3. 已经交付过聚类版的，保留旧图对照并说明「两版只差列序」；
4. 图注一行写死：`column order = ward.D2 leaf order on module profiles`，或（改固定序后）`column order fixed by experimental design`。

📄 完整实测数字、列间相关表、转置版读法陷阱 → `references/axis-order-leaf-vs-biological-order.md`

### 铁律 12：改成固定列序的**落地配方**（用户说「固定成生物学顺序」之后）

> 触发（2026-11-18 用户原话，紧接铁律 11 的追问之后）：「**1. 热图固定成生物学顺序 GrpA_Pre → GrpA_Post → GrpB_Pre → GrpB_Post → GrpC_Pre → GrpC_Post**」
> 铁律 11 只回答了「应该改」，这一条是「怎么改才不返工」。

**只换列序，行序一律保留聚类** —— 这是最容易搞错的一步：

| 轴 | 含义 | 处置 |
|---|---|---|
| **行**（模块 / 基因集） | 身份，聚类有意义 | ✅ **保留** ward.D2（同功能模块相邻，读者能看出块结构） |
| **列**（分组 / 亚群） | 实验设计，聚类无意义且不稳（铁律 11 实测叶序会换位） | ❌ **停用列聚类**，改固定序 |

**三道硬断言（少一道就会静默画错顺序）**

```python
missing = [c for c in FIXED if c not in df.columns]          # ① 缺列 → 报错
if missing: raise ValueError("%s 缺固定列: %s" % (csv, missing))
extra   = [c for c in df.columns if c not in FIXED]          # ② 多出未纳入顺序的列 → 报错
if extra:   raise ValueError("%s 有未纳入固定顺序的列: %s" % (csv, extra))
df = df.loc[:, FIXED]                                        # ③ 按固定序重排
ro = leaves_list(linkage(M, method="ward"))                  # ④ 行仍聚类
Mo = M[np.ix_(ro, np.arange(len(FIXED)))]                    #    列取 0..n-1，不再取叶序
```

- ⛔ **不要用 `sort_index(axis=1)` / `sorted()` 代替**：字母序会把 `OD_*` 排到 `O_*` 前面，出来的既不是设计序也不是聚类序，而且**看起来"排过了"**，最难被发现。
- ⛔ **每种矩阵各有一份固定序，不要套用同一个**：`type` 用 `多组 × Pre/Post`；`annotation_L3`（亚群）**没有 多组 维度**，按谱系/分化顺序另定（本项目：`lpMuSC → CCND2+MuSC → dMuSC → cluster1 → cluster2 → cluster3`）。套错表会撞断言 ①。

**两处文字必须同步改，否则读者仍当聚类读**

- 图例标题：`group` → **`group (fixed order)`**
- 图内副标题：`ward.D2 clustering` → **`rows ward.D2 · columns FIXED biological order`**

**四条验收判据（机器判据，不许"看着还行"）**

| 判据 | 取法 | 本次实测（54×6，4 张图） |
|---|---|---|
| 四边无损 | 四边 2% 带内非白像素数 | **全 0**（top/bottom/left/right） |
| 末行标签在框内 | 裁 `h*0.90~h` 单独 OCR | M3_14 → `M18`、M3_13 → `M44`，完整无截断 |
| 列序真按固定序 | 读**写盘矩阵列名** + 底部列标签 OCR | 两处一致：`GrpA_Pre, GrpA_Post, GrpB_Pre, GrpB_Post, GrpC_Pre, GrpC_Post` |
| 每格等距不拥挤 | 热图主体宽 / 6 | **226.8 px/格**（主体 1361 px），六格齐全 |

⚠️ **图例条目不能靠整图 OCR 数**：本次上部裁带只读到前 3 条（`GrpA_Pre/GrpA_Post/GrpB_Pre`），照此会误判"图例缺 3 条"（同铁律 9 的截断陷阱）。图例要**单独裁右侧 block**（`x 0.70~1.0, y 0~0.32`）再读——本次确认 6 条按序完整、与色块无重叠。

**产出命名与留档**：`<stem>_v4_fixedorder_{colz,rowz}.png|pdf` + `*_v4_fixedorder_*_matrix.csv`（排序后矩阵，供逐值核对）+ 自检表 `*_fixedorder_verify.csv`（列序/尺寸/四边墨迹）。**旧聚类版不要删**，两版只差列序，留作"哪两组最像"的对照（铁律 11 处置第 3 条）。

**不要回找原 R 脚本**：展示层改动一律从**本地底表**（`*_agg_matrix_*.csv`）重建，一轮出齐；本轮全程本地、未动集群。

📄 完整代码骨架、两套固定序、四条验收的数字与切图参数 → `references/fixed-biological-column-order-implementation.md`

### 铁律 13：亚群/分组的固定序**由用户拍板**，不要替他按谱系或伪时间推断

> 触发（2026-11-18）：我在铁律 12 里按谱系自定了亚群序 `lpMuSC → CCND2+MuSC → dMuSC → cluster1 → cluster2 → cluster3`，
> 用户下一条消息直接给出他的顺序：**`cluster2 → cluster1 → cluster3 → CCND2+MuSC → lpMuSC → dMuSC`**。

| 轴 | 顺序有唯一正解吗 | 处置 |
|---|---|---|
| 组别（`多组 × Pre/Post`） | **有**（实验设计本身） | 可自行固定，无需问 |
| 亚群 / 细胞类型 | **没有**：谱系序、伪时间序、用户语义三者互不相同 | **先问用户**，或按用户明示执行 |

本项目同一批亚群三套序各不相同，正好说明为什么不能替他猜：

| 口径 | 顺序 |
|---|---|
| 谱系/分化（我原来自定） | lpMuSC → CCND2+MuSC → dMuSC → cluster1 → cluster2 → cluster3 |
| 伪时间中位数（Monocle2） | dMuSC 6.78 < cluster2 7.47 < cluster1 / CCND2+ 7.85 < lpMuSC |
| **用户指定（现行定稿）** | **cluster2 → cluster1 → cluster3 → CCND2+MuSC → lpMuSC → dMuSC** |

- 落地仍走铁律 12 的三道断言；**行序一律保留 ward.D2**，只换列序。
- 产出另立版本目录（`*_v5_userorder_*`），**旧版不删**，两版只差列序便于对照。
- 交付时主动提示一句：这串序**不是伪时间序**，图注写 `columns FIXED order`，正文别写成「沿分化先后排列」。
- 若用户想要「同时体现由早到晚」→ 另出一版按伪时间重排（`dMuSC → cluster2 → cluster1 → CCND2+MuSC → lpMuSC`）供对照，不要偷偷换掉他点的顺序。

### 铁律 14：图例标题过长会把**图例文字顶出画布右缘**（自检抓得到，肉眼容易漏）

> 触发（2026-11-18）：把图例标题从 `group (fixed order)` 改成 `subtype (user-defined order)` 之后。

**判据（两条独立的机器证据，同时出现才算确诊）**

| 证据 | 读数 |
|---|---|
| 四边 2% 带非白像素 | 右缘 **531**（同一脚本上一版为 0）—— 自检直接报 `trimmed=True` |
| 图例区单独裁块 OCR | 标题被读成 `subtype (user-defined orde`，**末尾 `r)` 被画布切掉** |

**根因**：`ax.legend` 的 title **不自动换行**；图例放在 axes 外（`bbox_to_anchor=(1.14, 1.0)`）时，标题宽度 + 条目宽度可超过画布宽。

**三条一起改才收敛（只改一条仍会贴边）**

```python
ax.legend(..., bbox_to_anchor=(1.10, 1.0),      # ① 从 1.14 收到 1.10
          title="subtype")                       # ② 标题压到单词级，别用长句
cb = fig.colorbar(im, ax=ax, fraction=0.030, pad=0.06, aspect=30)   # ③ 0.10 → 0.06，色标内收给图例腾位
```

改完复测：四边非白像素 **全 0**、`trimmed=False`；图例单独裁块（`x 0.55~1.0, y 0~0.16`）OCR 读到完整标题 + 6 条目。

⚠️ **列标签在底部，不在顶部**：`imshow` 的 `xticklabels` 默认画在 x 轴下方。核验「列序是否正确」要裁**底部**带（`y 0.90~1.0`）读，裁顶部只能读到标题与色条（本轮先裁顶部白跑了一次）。底部带同时能确认末行标签（如 `M44`）没被切。

## 坑表

| 现象 | 根因 | 处置 |
|------|------|------|
| **多面板图的注记/脚注在各面板间上下顺序颠倒**（同一脚本、同一行代码，只是面板行数不同） | 注记用 `transAxes` / `axes fraction` **相对**定位（`text(0, -0.34, transform=ax.transAxes)`）⇒ 偏移量随**轴高**缩放：11 行面板偏 −337 px、4 行面板只偏 −122 px，于是落到旋转刻度标签的不同侧（实测三图里两张是「标签→脚注→轴名」、一张是「标签→轴名→脚注」） | 改**绝对偏移**：`ax.annotate(..., xy=(0.5, 0), xycoords="axes fraction", xytext=(0, -70), textcoords="offset points")` —— `offset points` 与轴高无关 ⇒ 各面板版式自动一致；同步加大 `fig_h` 预留，多余空白由 `bbox_inches="tight"` 裁掉。判定靠量不靠看 → 见「多面板一致性核验」节 |
| colorbar 创建 / `tight_layout()` 时抛 `ValueError: cannot convert float NaN to integer` | 统一色标上界对**含 NaN（缺格）的矩阵**用了 `.max()` —— NaN 传播 ⇒ `M0 = nan` ⇒ colorbar 刻度全是 NaN ⇒ `format_ticks` 里 `log10(loc_range)` 得 NaN | 一律 `np.nanmax(np.abs(M))`（多矩阵：`max(np.nanmax(np.abs(m)) for m in mats)`）。**缺格矩阵必踩这条**，且报错发生在 `tight_layout` 里、看着像布局问题 |
| **图例文字右侧被切半截（`orne d)` 这种残字）** | `legend(title=...)` **不换行**；图例在 axes 外（`bbox_to_anchor=1.14`）时标题+条目总宽超画布宽 | 铁律 14：标题压到单词级 + `bbox_to_anchor` 1.14→1.10 + `colorbar pad` 0.10→0.06；判据=右缘 2% 带非白像素必须为 0（本次修复前 531）且图例单独裁块 OCR 读到完整标题 |
| **核验列序时裁顶部读不到列名** | `imshow` 的 `xticklabels` 在**底部**（除非显式 `tick_top()`） | 裁 `y 0.90~1.0` 底部带读列序，顺带确认末行标签未截断 |
| 分组色条/行注释条整条消失 | 色标 `par(fig)+plot.window` 重置坐标系，其后数据坐标 `rect` 落在画布外 | 铁律 2：同坐标系画色标 |
| 行标签整体偏半格 | `at = N - 1 - i`（单元格底边） | `at = N - seq_len(N) + 0.5`（行中心） |
| 左侧大片死白 | `axis(line=1.30)` 把标签推离 0.67 in | `line = 0.40` + 同步收紧 `mai` 左边距 |
| 改边距后热图本体变形/被裁 | 画布宽没跟着边距变 | `Δ画布宽 = Δ左右边距`；或按纸宽反解色块 |
| SVG 里 grep 不到分组色 | cairo 颜色写成 `rgb(%)`、文字转 glyph | 改用 svglite 生成 SVG；或改看栅格层像素计数 |
| pheatmap 几何不可控 | `cellwidth/cellheight` 单位是**磅 pt**；不传则矩阵宽随画布 npc 缩放 | 显式传 cellwidth/cellheight，并在 `pdf(NULL)` 里量尺反推画布 |
| `par(xaxs/yaxs)` 默认 "r" | 默认外扩 4% → 色块被压缩约 7% | 显式 `par(xaxs="i", yaxs="i")` |
| 色表取整整体偏一档 | 索引写成 `floor(b*256)` | `PAL[floor(b*256)+1]`（255 档 → 索引 256） |
| 行标签整体偏**半个行高**，名字落在两行之间的格线上 | 假定行中心在 data y = 0..9；实际渲染在 **0.517…9.517**（恒差 0.5 行 = 60.5 px = 5.08 mm） | 别去"推" ylim —— 对导出 PNG 量出每行色带中心 → `transData.inverted()` 反算 → `set_y()` 直接钉上去（自校准） |
| 自检报「标签已对齐」而用户看图仍说错位 | 审计量的是 matplotlib 对象：`plt.close` 后 bbox 退化 1×1 px、canvas(100 dpi) 与导出(300 dpi) 坐标系混用 → 假数字 | 改为**对导出 PNG 做像素测量**；汇报必须给逐项 Δ + 容差，禁止只说「已对齐」 |
| **换成像素级自检后仍报 PASS，用户仍说错位** | 自检与绘图**同源**：共用「行中心 = band 起点 + (k+0.5)×行高」假设 → 假设错则两边同错，Δ 恒等于 0 | 跑**独立读数**：对成品 PNG 做 `vision_describe` OCR，比较「亚群名 y」与**该行格内数值 y**（数值不经标签布局路径，是图内基准尺）；本次实测 ≈59 px = 半行高 |
| 逐行统计标签时数目对不上（10 个名数成 12/13） | 按 y 连通分组：名称里的括号/下延字符留 1 px 空隙被拆成两组 | 改为**逐行开窗取墨迹质心**（±0.4 行高窗口），不依赖分组 |
| **整列色块发白、该侧看不出变化** | 色标边界远大于数据范围（±0.5 vs ±0.15 → 该侧只用 30%） | 铁律 4：按 `max\|值\|` 收紧边界 + 同步改刻度 |
| 审计报大量"重叠"但肉眼无异常 | 重叠阈值设成 `> 0.5 px`，相邻 bbox 边界相接被误判（190 个 1×1 px 假阳性） | 阈值提到 `> 2 px`，只输出 top-N |
| 用户打断"这跟刚才那件事什么关系？" | 把 `ask_user` 多选表单里顺手勾选的第二项当成了任务授权，扩成长链（补丁→重跑→审计→辩论→量化） | 主线程优先；勾选项与主线程无关时先交付主线程，要动第二项先确认（见上节边界纪律 1） |
| 用户说"看不到图" | 引用了不存在的文件名（漏后缀）；或只在正文写 markdown 图片语法当交付手段 | 报路径前 `search_files` 核实真名与大小；给绝对路径 + WebUI「结果→🖼️ 图片」面板 + 直链 |
| **基因名压在热图色块上** | 列数 ≫ 画布容量（50×15810 → 每列 0.0008 in），行标签栏被压到 ≈0 | 铁律 5：细胞按伪时间分箱 40–80 箱；`row_names_side = "right"` |
| **module/分组色块看不见（发丝条）** | 列数把 `annotation_row` 条宽压成几像素，图例被顶出画布 | 铁律 6：改 `row_split` + `anno_block`（9 mm 实色块 + `Module %s` 组标题） |
| **图是好的但上下各空一大片** | `heatmap_height` 是固定 mm，设备更大 → ComplexHeatmap 把内容**居中**（实测上下各 ≈65 mm） | 铁律 8：反解设备尺寸（50 行 × 185 mm → 8.35×8.45 in） |
| `Heatmap()` 报 `formal argument "column_title_gp" matched by multiple actual arguments` | 同时用了 `column_split`（切片标题要 `column_title_gp`）又手写了一个 `column_title_gp` | 只保留一个；切片标题用 `column_title_gp`，整图标题另用 `column_title` + 同一 gp |
| 用户问"图上的 1,2,3,4 是什么"答不上来 | 类别编号由聚类树顺序决定，且图例无标题 | 铁律 7：按峰值伪时间重排编号 + 编号规则写进图内标题 + 落盘基因→模块对照表 |
| **图底部行标签只剩半截字 + 色标图例整块不见** | 行数 ≫ 画布高度（54 行塞 11 in ⇒ 每行 0.20 in），标签栏与图例区被挤出画布；**调小 fontsize_row 无效**（只缩字、不还画布） | 铁律 9：竖版 `fig_h = max(11, 0.235*nrow+3.2)` + `yaxis.tick_right()` + `subplots_adjust(right≈0.80)`；`nrow/ncol > 5` 时优先出**转置版**（6×54，标签在底部 90°） |
| 整图 OCR 只读到前 30 行标签，据此以为下半张空白 | **OCR 有条数上限**（实测 84 条截断），不是图缺内容 | 裁底部 15–20% 单独 OCR 再判（铁律 9 核验条）；汇报给末行标签名（如 M48–M54）而非"没截断" |
| **重绘后用户问「颜色都不一样，真的是一个代码吗」** | 重绘时换了统计量或排序：`pheatmap(scale="column")` 被换成行 z、聚类重排被去掉、三点锚 `colorRampPalette` 被换成 `RdBu_r` | 铁律 10：回读原脚本四字段逐项对齐；用像素反推验证（本次列 z r=0.9999 / 行 z 仅 0.96） |
| **色标/图例压在行标签文字上** | 行标签与色标放同一侧（`ax.yaxis.tick_right()` + `fig.colorbar(ax=ax)` 都在右），`pad` 调多大都只是推得更远地重叠 | 两栏行标签统一 `tick_left()`、色标右置、`wspace` 0.30→0.52；量 bbox 确认（色标 x1689–1730 vs 图例 x1755–1808） |
| **标题或长旋转列名在边缘被切** | `set_title` 居中 + 单行 74 字符溢出左边界；`bottom=0.045` 不够 40° 旋转标签 | `loc="left"` + 压到 ≤63 字符；`bottom` 提到 0.085；**四边各查 25 px 墨迹量必须为 0** |
| **热图每行都是「左低右高」，看不出模块差别** | 行 z-score 只做行内标准化，**不消除跨行共同趋势**（实测模块与全局相关中位 0.944、42/54 >0.8、均值 z −0.309→+2.871） | `Zd = Z - Z.mean(0)` 去共同趋势后再按行 z；**A/B 两栏并列**（A 原统计量证明问题、B 去趋势给结论）；两口径同一格相关仅 0.51 |
| 峰位全挤在最后一箱，据此以为「程序没有先后」 | 平台区 `np.argmax` 边界堆积（实测 45/54 模块挤 bin30）；平滑后也只铺开到 14/30 箱 | 峰位只作探索性描述，不写时序结论；报告里给「使用箱数 / 最大堆积数」两个数 |
| **用户问「这个顺序是按什么排的」/ 转置版轴序读反** | 轴序是层次聚类叶序（相似度轴），不含生物学含义；转置版是自上而下读，与竖版方向相反 | 铁律 11：读 `*_ordered_matrix.csv` 列名作答，不从 PNG/转置版读；用列间相关解释轴含义（本次 `GrpA_Pre~GrpC_Post r=−0.764` 才是 GrpC_Post 在最左的原因）；展示图改固定生物学序 |

## 配套文件

- 桑基图/冲积图（非矩阵型）的节点布局、最小节点高度与带宽保真度 → skill **`sankey-alluvial-layout`**
- `references/pseudotime-heatmap-binning-and-modules.md` — **单细胞伪时间热图（铁律 5–8）完整配方**：分箱代码、ComplexHeatmap 模块分组块、编号重排、画布反解、实测尺寸，以及「模块编号到底代表什么」的生物学解读口径（核糖体/线粒体技术轴如何冒充发育程序）
- `references/many-row-heatmap-layout-and-truncation-verification.md` — **行多列少热图（铁律 9）**：54 行竖版被裁 + 图例整块消失的实测形态、竖版加高与转置两套反解代码与像素尺寸、**裁带 OCR 核验法**（为何整图 OCR 会误判）、以及「改展示层先从本地底表重建、不必回找原 R 脚本」的工作流判据
- `references/figure-redraw-statistic-and-palette-parity.md` — **重绘既有图的口径锁定与像素取证（铁律 10）**：原图四字段回读清单、`pheatmap` ↔ `matplotlib` 等价对照表（三点锚 `colorRampPalette` vs `RdBu_r`、`min..max` vs `TwoSlopeNorm`、`ward.D2` 同序验证）、把旧 PNG 格子颜色解码成 u 再对候选统计量做全排列相关比对的完整代码（列 z r=0.9999 / 行 z 0.96）、双栏标签与色标同侧冲突的修法、四边 25 px 墨迹裁切判据、以及「行 z-score 不消除共同趋势」的去趋势写法
- `references/axis-order-leaf-vs-biological-order.md` — **轴序判读（铁律 11）**：叶序 ≠ 生物学顺序的完整实测表格、`*_ordered_matrix.csv` 作为唯一事实源、转置版读反的陷阱、rowz/colz 叶序分歧的逐项列序对照、用列间相关解释相似度轴、以及「改固定顺序 vs 保留聚类版」的交付措辞
- `references/fixed-biological-column-order-implementation.md` — **固定生物学列序落地（铁律 12）**：三道硬断言代码（缺列/多列都报错）、两套固定序（`type` 与亚群各一份）、四条验收（四边墨迹=0 / 末行标签 / 列序双读 / 每格 px）、图例必须**单独裁块**核验（整图 OCR 会截断）、产出命名与两口径色标范围表、6 条踩坑
- `scripts/verify_heatmap_export.R` — 出图后一键核验：PNG 尺寸/DPI（解析 IHDR + pHYs）、四格式文件大小、svglite SVG 的分组色计数、并按"命中数=成员数"给判定
- `scripts/verify_panel_geometry_bands.py` — **多面板一致性核验**（纯 Pillow+numpy，可直接跑）：量导出 PNG 底部的墨迹带 —— 末带高（脚注）/ 次末带高（旋转标签）/ 两带间隙 / 底边墨迹，跨面板要求同一组数字，自动打印 PASS/FAIL。判据数字见「多面板一致性核验」节

## Proven Scripts

> Auto-generated from actual analysis runs. Each row records a successful execution.

| 物种 | 组织 | 方向 | 日期 | 脚本 | auto | user | ✔ |
|------|------|------|------|------|------|------|----|
| human | example_tissue | aging | 2026-09-25 | fig_A3_CNS_v5.R | - | - |  |
| human | example_tissue | aging | 2026-09-25 | get_official_aucell_doc.sh | - | - |  |
| human | example_tissue | aging | 2026-09-25 | parse_aucell_vignette.py | - | - |  |
| human | example_tissue | aging | 2026-10-04 | hsp_direction_by_subcluster.py | - | - |  |
| - | - | - | 2026-11-18 | - | - | - |  |
| - | - | - | 2026-11-18 | - | - | - |  |
| - | - | - | 2026-11-18 | - | - | - |  |
| - | - | - | 2026-11-18 | - | - | - |  |
| - | - | - | 2026-11-18 | monocle3_v7g_heatmap_fixed_colorder.py | - | - |  |
| - | - | - | 2026-11-18 | monocle3_v7g_heatmap_fixed_colorder.py | - | - |  |
