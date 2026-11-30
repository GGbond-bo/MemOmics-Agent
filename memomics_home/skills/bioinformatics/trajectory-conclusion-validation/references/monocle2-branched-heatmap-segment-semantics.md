# monocle2 分支热图三段的语义核实与标注（Pre-branch / Cell fate 1 / Cell fate 2）

回答的问题形态：**「M2_06 里 Pre-branch 和 cell fate 1,2 分别是哪两条线？怎么对应？至少标记出来，其他人才能看得懂」**

---

## 0. 两个必须先纠正的事实（旧结论错在这里）

| 旧说法（本 skill 早前版本） | 实测（2026-11-18，MuSC / DDRTree / monocle 2.30.1） |
|---|---|
| 「`DDRTree` 只有 1 个分支点 → 下游只可能 2 段，此时不是漏画」 | **错。`branch_points` 共 4 个**：Y_87 / Y_110 / Y_117 / Y_122。M2_06 只跑了 `branch_point = 1` ⇒ **确实漏了另外 3 个分支点** |
| 「`auxOrderingData` 只有 `pr_graph_cell_proj_tree`/`branch_points`，分支归属只能由终末段 State 定义」 | **不完整。`buildBranchCellDataSet()` 能给每个细胞打 `Branch` 标签**，标签就是该支的终末节点名，直接与 State 交叉制表即可定死归属 |

⛔ 两个旧结论都源自**读派生结论文件**（`conclusion_tiers_zh.md` 的 A10 条写「树结构只有 1 个分支点」）而不是读对象。
**拓扑/数量类事实一律回对象读**，派生 md 只作线索。

```r
aux <- cds@auxOrderingData[[cds@dim_reduce_type]]
length(aux$branch_points); aux$branch_points     # 真·分支点数与节点名
```

---

## 1. 热图列不是细胞（最容易把读图带偏）

`plot_genes_branched_heatmap()` 内部：

```r
BranchAB_exprs <- genSmoothCurves(new_cds, cores = cores, trend_formula = "~sm.ns(Pseudotime, df=3) * Branch")
BranchA_exprs  <- BranchAB_exprs[, 1:100];  BranchB_exprs <- BranchAB_exprs[, 101:200]
heatmap_matrix <- cbind(BranchA_exprs[, (col_gap_ind - 1):1], BranchB_exprs)   # BranchA 反向排列
```

⇒ **每条支被平滑成 100 个伪时间点，列宽不编码细胞数**。实测 833 vs 6598 细胞的两支在图上是**等宽**（各 257 px）。
所以「按像素宽度反推细胞占比 / 反推是哪条支」**必然错**（本会话踩过、已证伪）。

---

## 2. 定死 fate ↔ 终末 State 的三重证据

### A. 对象（最权威）

```r
bcds <- buildBranchCellDataSet(cds, branch_point = 1, progenitor_method = "sequential_split")
pd   <- pData(bcds)
unique(as.character(pd$Branch))    # 顺序 = [1] BranchA(Cell fate 1), [2] BranchB(Cell fate 2)
table(pd$Branch, pd$State)         # 终末 State 在两条支之间互斥
```

实测（branch_point = 1）：

| Branch | S1 | S2 | S3 | S4 | S5 | S6 | 合计 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Y_131 | 1487 | 127 | 12 | 378 | **0** | **833** | 2837 |
| Y_18 | 1487 | 127 | 12 | 378 | **6598** | **0** | 8602 |

两条判读要点：
- **终末 State 互斥**（State6 只在 Y_131、State5 只在 Y_18）→ 这就是"两条命运"。
- **祖先计数完全相同**（1487/127/12/378 = 2004）→ 这是 `progenitor_method="sequential_split"`
  按伪时间奇偶把祖先细胞分给两支的算术指纹，即 `Pre-branch` 共享段的直接证据。
  （`'duplicate'` 是复制祖先而非拆分，计数也会相同但机制不同，别混讲。）

### B. 源码（决定 fate1/fate2 标签与左右顺序）

```r
f <- getAnywhere("plot_genes_branched_heatmap"); cat(deparse(f$objs[[1]]), sep="\n")
```

- `branch_labels = c("Cell fate 1", "Cell fate 2")` —— 写死
- 注释条：`c(rep(fate1, BranchA_num), rep("Pre-branch", 2*BranchP_num), rep(fate2, BranchB_num))`
  ⇒ **左 = fate1，中 = Pre-branch，右 = fate2**
- `BranchB_num <- BranchA_num` ⇒ **两条 fate 等宽**（可用作测量自检）
- `Branch = as.factor(unique(as.character(pData(new_cds)$Branch))[1])` ⇒ BranchA 取标签出现顺序第一个

### C. 图像（能反驳"你在猜"）

```python
d = np.abs(a - np.array((239, 85, 97))).sum(axis=2)   # 图例色：fate1 #EF5561 / fate2 #7990C7 / pre #969696
m = (d < 12) & (np.arange(w)[None, :] < 2750)          # 排除右侧图例自身
ys, xs = np.where(m)
```

实测三段注释条（y 25–49）：红 x 146–402、灰 x 403–2249、蓝 x 2250–2506 ⇒ **红蓝各 257 px（等宽，吻合源码）**。

⚠️ 别把「顶部连续色块」误读成「三段文字标签」（本会话第一阶段就跑偏）；**色块用颜色定位、文字用 OCR**，两条线分开做。

---

## 3. 标注出图配方（交付形态）

### (a) 原图叠加（PIL，最直观，给"别人看"用）

```python
PAD_TOP, PAD_BOT = 300, 190
canvas = Image.new("RGB", (W, H + PAD_TOP + PAD_BOT), "white")
canvas.paste(im, (0, PAD_TOP))                       # 上方留白写标注
# 三段各画彩色小方块（x 范围 = 上一步实测的注释条区间），竖线连到注释条
# 每段三行文字：名称 / branch = 节点 -> terminal State / n = 细胞数 | 伪时间区间
# 底部 additive 说明：列是平滑点、段宽≠细胞数、branch 身份如何核验
canvas.save(png); canvas.save(pdf, "PDF", resolution=300.0)     # 图内文字一律英文
```

### (b) 轨迹图标注两条 fate

```r
pData(cds)$fate_grp <- factor(grp, levels = c("Pre-branch (State 1-4, shared)",
                                             "Cell fate 1 -> State 6",
                                             "Cell fate 2 -> State 5",
                                             "Shared trunk (State 7-9)"))
p <- plot_cell_trajectory(cds, color_by = "fate_grp", cell_size = 0.7) +
     scale_color_manual(values = COL, drop = FALSE)
node_xy <- t(reducedDimK(cds))      # rownames = 节点名（Y_87 / Y_110 …），细胞坐标用 reducedDimS(cds)
# shape=21 圈出全部 branch_points；金色实心高亮"本次实际使用的那个"
# 在三条支质心外侧 geom_label 写 "Cell fate 1 = Branch A (Y_131) / terminates in State 6 (n=833)"
```

配色**必须与热图图例一致**（`#EF5561` / `#7990C7` / `#969696`），否则读者对不上号。

---

## 4. 验收判据（不许"看着还行"）

| 项 | 判据 | 实测 |
|---|---|---|
| 色块对齐 | 三段色块主色精确命中且与注释条 x 区间逐像素一致 | 146–402 / 403–2249 / 2250–2506 ✓ |
| 着色正确 | 颜色占比 ≈ 细胞数比例 | 红 4.2% / 蓝 28.5%，比 1:6.7 ≈ 833:6598 的 1:7.9 ✓ |
| 防裁切 | 底部文字距画布下边界 > 0，且文字行块数 = 预期行数 | 距边界 51 px，3 行 ✓ |
| 文字可读 | OCR 能读到标题 / 三段名称 / 两行说明 / 图例条目 | 全部命中 ✓ |

⚠️ 红点偏少是小支的真实情形（833 细胞），**不要为"好看"把两支均等化**。

---

## 5. 本会话实例（可作回归基准）

| 项 | 值 |
|---|---|
| 对象 | `cds_ordered.rds`（50000 genes × 15810 cells，DDRTree）|
| 环境 | 集群 node1 / `envs/R4.3.3` / monocle 2.30.1 |
| branch_points | 4：Y_87 (0.19,−0.60) / Y_110 (−3.11,−0.29) / Y_117 (−2.28,−0.65) / Y_122 (−3.71,−0.16) |
| M2_06 用的 | branch_point = 1 = **Y_87** |
| Cell fate 1 | Branch A = **Y_131** → **State 6**，n=833，PT 8.31–10.34 |
| Cell fate 2 | Branch B = **Y_18** → **State 5**，n=6598，PT 8.25–18.27 |
| Pre-branch | State 1–4 共享祖先（1487+127+12+378 = 2004）|
| 图上三段 x | 红 146–402 / 灰 403–2249 / 蓝 2250–2506 |
| 产物 | `figures/monocle2/fate_annotation/{M2_06_ANNOTATED_segments, M2_06b_fate_annotation_DDRTree, M2_06c_states_DDRTree}.png|pdf` + `M2_06_segment_key.csv` |

---

## 6. 配套小坑

| 坑 | 现象 | 修法 |
|---|---|---|
| `principal_graph(cds)` | `no slot of name "principal_graph"`（CellDataSet 无此 slot） | 节点坐标 `reducedDimK(cds)`、细胞坐标 `reducedDimS(cds)` |
| 逐分支点循环 build | 每次触发 `sparse->dense coercion: 4.4 GiB`，4 个分支点连跑易爆内存 | 只 build 要解释的那一个；其余用坐标/图结构推 |
| `plot_pseudotime_heatmap` 的 `num_clusters` | 被误读成"细胞亚群" | 它是**基因行簇**；该图横轴是按伪时间的单细胞，**无亚群维度**，要亚群须自建 pheatmap + `annotation_col` |
| `progenitor_method` | 与官方示例不一致会改 BEAM 榜单 | 官方用 `'duplicate'`，本会话用 `'sequential_split'`；交付前写明 |