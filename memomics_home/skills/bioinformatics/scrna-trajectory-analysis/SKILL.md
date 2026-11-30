---
name: scrna-trajectory-analysis
description: "单细胞轨迹推断/拟时序分析：Monocle3 (R)、Slingshot (R)、scVelo RNA velocity (Python)、CellRank 命运映射 (Python)。从 Seurat/Scanpy 对象链接。"
when_to_use: "[trajectory-analysis] scRNA-seq 轨迹推断/拟时序分析/RNA velocity/发育分化。使用场景：已聚类的 scRNA-seq 数据，需重建发育/衰老/分化轨迹，伪时间排序，RNA velocity 分析。"
version: 1.1.0
author: MemOmics
license: MIT
platforms: [windows, linux, macos]
metadata:
  memomics:
    tags: [trajectory, pseudotime, monocle3, slingshot, scvelo, rna-velocity, cellrank, cell-fate, 03_高级分析]
    difficulty: advanced
    languages: [R, Python]
    category: scRNA
prerequisites:
  r_packages:
    - monocle3
    - Seurat
    - slingshot
    - tradeSeq
    - SingleCellExperiment
    - SummarizedExperiment
  python_packages:
    - scvelo
    - scanpy
    - cellrank
    - anndata
    - numpy
    - pandas
    - matplotlib
---

# Trajectory Analysis — 轨迹推断全流程

本 skill 覆盖 4 种轨迹推断方法，按用户数据格式和需求选择对应路径。

## 方法选择决策树

```
用户数据格式？
  ├─ Seurat 对象 (R) ──→ 路径 A: Monocle3  或  路径 B: Slingshot + tradeSeq
  └─ AnnData 对象 (Python) ──→ 路径 C: scVelo  RNA velocity  或  路径 D: CellRank 命运映射

已有注释好的 Seurat 对象？
  └─ 是 → 跳过重新降维，用 Seurat 的 UMAP + 注释 → 路径 A 或 B
```

---




> 📚 **轨迹图件解读规程（用户问「这张图什么意思 / 越高越怎么样 / 分叉是什么」时必读）**：见 `references/trajectory-figure-interpretation.md`。含 图名→绘图调用→语义 对照表、伪时间/分叉点/BEAM 的准确说法、必带的「高低≠早晚」边界、引用用户自有数字的表清单、以及 Monocle 文档不可达时的取源 fallback 链与诚实声明要求。

> 📚 **Monocle3 官方流程（集群/非交互）可跑配方 + 四道结论门**（环境探测 / 官方函数序列 / 非交互定根代码 / partition→Inf 陷阱 / 根敏感性同向反向计数 / 调整后偏相关与 LMM / graph_test 独立性 / marker 面板自检 / 分档模板 / 实测耗时）：见 `references/monocle3-official-cluster-recipe.md`。**用户说"按官方流程跑 Monocle3"时先读它**——不读会踩非交互定根与 Inf 汇总两个必踩点。

> 📚 **「monocle3 为什么会重聚类？你真按官方跑了吗？」的自证三件套**（官方 partition 原文引文 / 官方程式序列↔脚本行号对账表 / partition×注释交叉表 / 外部注释只着色的代码级证据 / 交付话术）：见 `references/monocle3-official-flow-vs-annotation.md`。**用户质疑流程是否被擅自改动时必读**。

> 📚 **Monocle3「官方流程 + 注入校正嵌入」的正确组合 + 聚类质量闸门**（两个 reduction 都要注入：harmony PCA + 用户 UMAP / ARI(注释) vs ARI(分组) 判聚类好坏 / partition 单组占比与 Inf 覆盖率 / `cluster_cells` 参数扫描表 / 6 个新坑 / 耗时预算 / 交付自检）：见 `references/monocle3-harmony-injected-embedding.md`。**用户说「用我自己做好的聚类、帮我做校正」、或抱怨「聚类变差了/是不是你参数或批次有问题」时必读**——不含这一步就会重算出被批次主导的 UMAP。

## 🖼 结果图件解读（knowledge_ask，不重跑分析）

用户指着**已跑完**的产物问语义（「`02_trajectory_Pseudotime` 是什么意思」「越高越怎么样」「分叉是什么」）——这是**问知识，不是要新分析**：不建 task_plan、不重跑、不弹确认表单。做法固定四步：

1. **先读绘图调用**（`search_files` 找 `plot_cell_trajectory` / `color_by` / `show_branch_points`），不要凭文件名猜语义。
2. **答三点**：坐标 = DDRTree 二维**树骨架**（不是 UMAP）；颜色 = 沿树到根的**图距离排序**，`0`=根、越大越远离根、**无单位且不是真实时间**；分叉 = 树上连 ≥3 条边的节点（共同前体分两条去向），`BEAM(branch_point=N)` 找分支间差异基因。
3. **必须带方向边界**：伪时间高低 **≠** 早晚/老幼（换根即反转 ρ≈−0.97）；主轴可能技术轴（与核糖体占比 ρ≈0.83）；`differentialGeneTest` 与 `BEAM` 问的是不同问题，互不当验证。
4. **引用用户自己的数字**（`pseudotime_summary_by_*.csv` / `state_by_*.csv` / `beam_branchpoint1.csv`），并**点名哪张图能直接看到分叉**（`06_beam_branched_heatmap_*` 与 `07_beam_branched_pseudotime_*`）。同时自检极小 State（<300 细胞）与均值/中位数背离。

⛔ 不要因为「刚才跑过这条流程」就把图件语义问题当任务续跑；⛔ 也不要把「这张图怎么读」答成「要不要重跑一版」。

## 🔴 Monocle2（DDRTree）四道结论门：跑通 ≠ 能写结论

官方默认 `orderCells()`（不加 `root_state`）挑的根**纯属拓扑偶然，不可解释为生物学起点**。跑完先过这四门，任一门不过则该类结论降档：

| # | 门 | 判据（同一份数据的实测值） | 不过时怎么写 |
|---|---|---|---|
| 1 | **根敏感性** | 枚举端点 root 重算 ρ：root1（默认）基准 +1.000、**root5 ρ=−0.969 六组顺序完全反转**、root9 +0.795 组序改变 | 方向性结论（"某组在早期/晚期""衰老把细胞推向 X 端"）**禁止写入**；只写"root 自动选择，非生物学起点" |
| 2 | **技术轴混杂** | 伪时间 vs 协变量 ρ：**核糖体基因占比 0.826** / nCount 0.261 / MT 0.127 | 不写"分化程度"，写"与翻译活性高度共线的排序"，并把 ρ 表放进交付 |
| 3 | **信息回流** | `setOrderingFilter` 基因占 DGT top100 **74.0%**（全基因组基线 7.4%，≈10×）⇒ DGT 不是独立验证 | 必须同时给协变量校正版 DGT（实测 q<0.01 **11,659→7,971，−32%**；榜首 RPL22/RPS8→**IGFBP5/SPARCL1/CXCL14**） |
| 4 | **伪重复** | 细胞级比较把 n 个细胞当独立样本；须供体级汇总 + LMM `~condition*exercise+(1|donor)` + ICC | 细胞级 p 值一律不报。实测交互 p=5e-89、ICC=0.361 ⇒ **ICC 高≠效应假**：效应在供体水平仍显著就可以写 |

- **BEAM 稳健性**：80% 细胞重抽样 top200 重现率 94% → 头部可信；整体 −log10(q) 秩相关仅 0.567 → 中段排名别细究。
- **耗时陷阱**：`orderCells(root_state=s)` 单次 10–13 min（1.5 万细胞），枚举 9 个根 ≈ 2 h ⇒ **每个根算完立即 `write.table(append=TRUE)` 落盘**（实测循环内不落盘 → 93 min 颗粒无收被迫 kill）。
- **必配并行环境**：`OMP/OPENBLAS/MKL_NUM_THREADS=1` + `mclapply` 32 fork / 64 chunk（否则 16 进程 × 7 线程在 112 核互抢，DGT 62 min 零分块；锁线程后 3.3 min）。worker 进程名 **`workRSOCK`**，kill 主进程后须 `pkill -f workRSOCK` 清孤儿。
- **结论分档交付**：A 可直接陈述 / B 仅假设 / C 禁止写 / D 未做待补（本数据 10/4/6/4 条），⛔ 不许把 C 档"软化"成 B 档后写出来。

## 🔴 Monocle2 出图可读性与 API 坑（2.30.1 实测，2026-11-18）

> 用户原话：「这些图怎么特别乱呢？要么基因在图里面，要么就是看不到 module 的色块」
> 「这张图 legend 就一点小圆圈，怎么看得到呢？」「这里的 1，2，3，4 是什么？」
> 版式配方（分箱 / 模块分组块 / 画布反解）在 `matrix-heatmap-geometry` 铁律 5–8；本节只记 monocle2 侧的**函数行为与语义口径**。

| 坑 | 实测现象 | 解法 |
|---|---|---|
| 官方热图函数**不透传 `...`** | `plot_pseudotime_heatmap(..., fontsize=14, fontsize_row=9)` → `unused arguments`；`plot_genes_branched_heatmap` 同病；产出 **3.6 KB 空 PDF 且无 PNG** | 自建 pheatmap/ComplexHeatmap；把「3.6 KB PDF + 无 PNG」当**空图指纹**，绝不交付 |
| `fData(cds)$gene_short_name` 为 `NA` | `use_gene_short_name = TRUE` 得到全 NA 标签 | 退回 `gene_id`（本例 gene_id 本身就是符号）：`v <- as.character(gn[ids]); v[is.na(v) \| v == ""] <- ids[is.na(v) \| v == ""]` |
| `BEAM()` 返回 **data.frame**（不是 CellDataSet） | `tmp@branch_states` → `no applicable method for '@' applied to an object of class "data.frame"` | 2.30.1 的 BEAM 直接给差异表（原脚本就是 `out$gene_id <- rownames(out)`）；⛔ 别用 `@` 取分支状态 |
| 对象里**没有 `branch_states`** | `names(cds@auxOrderingData[[dim_reduce_type]])` = `pr_graph_cell_proj_closest_vertex, pr_graph_cell_proj_tree, pr_graph_cell_proj_dist, root_cell, branch_points` | 分支真归属**有正解**：`buildBranchCellDataSet(cds, branch_point=i, progenitor_method="sequential_split", stretch=TRUE)` → `pData(bc)$Branch`（见下方「分支点数」）；实在取不到才兜底「中位伪时间最晚的两个 State」，并**把来源写进图内标题**（`branch source: FALLBACK ...`）；⛔ 不要假装是 branch point 的真分支 |
| 日志 `state S only 0 cells`，误判成"分支里没细胞" | 拿 `genSmoothCurves()` 输出的 `colnames` 去索引 `pData`——列名是序号不是细胞条码 ⇒ 全 `NA` | 平滑函数显式返回 `cells = rownames(spd)[ord]`，全程用它索引元数据 |
| **「热图只有命运 1、2，其他命运呢」** | 命运数 = 2 × **实际跑过的**分支点数。本例 `length(branch_points)` = **4**，产物只有 `beam_branchpoint1.csv` ⇒ 另 3 个分支点从未计算 | 先 `length(cds@auxOrderingData[[dim_reduce_type]]$branch_points)` 数分支点，再 `ls OUT \| grep -i beam` 数产物；`for (i in 1:branch)` 补齐。⛔ 别把"没算"说成"漏画" |
| `branch_points` 的元素拿去索引 `pData` 全 NA | 它是 **MST 节点名**（`Y_87` 这类），**不是细胞 barcode** | 只用 `length()` 数个数；要细胞级分支归属用 `buildBranchCellDataSet()` |
| `BEAM(..., progenitor_method = 'duplicate')` 不生效也不报错 | 2.30.1 的 `BEAM()` **没有这个形参**（`fullModelFormulaStr/reducedModelFormulaStr/branch_states/branch_point/relative_expr/branch_labels/verbose/cores/...`），参数落进 `...` 被静默吞掉 | 该参数属于 `buildBranchCellDataSet(..., progenitor_method=c("sequential_split","duplicate"))`（默认 `sequential_split`） |
| `ggsave(plot_pseudotime_heatmap(..., return_heatmap=TRUE))` 失败，且报成「Fewer than 50 significant genes」 | 该函数返回 **list**（含 `tree_row`/`gtable`），`ggsave` 只吃 ggplot/grob；`tryCatch` 把存图失败误报成基因不足 | `grid.newpage(); grid.draw(p$gtable)`；`plot_genes_branched_heatmap` 同理用 `ph$ph_res$gtable` |
| 亚群热图图例少了几个稀有亚群（如 CCND2+MuSC/dMuSC/lpMuSC） | 顶部注释用"每箱取多数"（`dominant_ct`），稀有群合计仅 10%（1572/15784）、多数段 0–5% ⇒ 永不入选；**细胞没少** | 改**堆叠比例条**或逐细胞注释条；先用 `prop.table(table(CT, State), 2)` 量化再改图 |
| `plot_cell_branches()` 不存在 | 2.30.1 无此导出 | 用 `plot_complex_cell_trajectory` 或自算分支热图 |
| 轨迹图图例只有一点点小圆圈 | 内置 `my_theme()` 写死 `legend.text = 8`、`legend.key = 0.5 cm` | `guides(colour = guide_legend(override.aes = list(size = 5.2, alpha = 1), ncol = 1))` + `theme(legend.key.size = unit(0.95, "cm"), legend.text = element_text(size = 13), legend.title = element_text(size = 13, face = "bold"))`；连续色标改 `guide_colorbar(barwidth = unit(6,"mm"), barheight = unit(55,"mm"), title.theme = element_text(...), label.theme = element_text(...))`（是 `title.theme`，**不是 `gpar`**） |
| 「官方教程还有哪些图没出」 | 凭印象列必漏 | 列实际导出：`grep("^plot_", ls("package:monocle"), value = TRUE)` → 2.30.1 共 **17** 个 |

### 图件「编号 / 类别」语义必须能一句话说清（用户必问）

回答必须来自**绘图调用的实参**，不是猜测：
`plot_pseudotime_heatmap(..., num_clusters = 4)` ⇒ 那 4 个数字是 50 个基因按伪时间表达曲线聚出的
**基因共表达模块**，**不是**细胞 State、**不是**伪时间刻度。交付时同步落盘 `gene → module` 与
`module → n / 峰值伪时间` 两张表，并把编号按峰值伪时间重排（1 = 最早），否则用户无法复核。

- 17 个官方 `plot_*` 的「已出 / 未出」对照、分支热图自建配方、技术轴（核糖体）冒充发育程序的判据、
  推荐出图组合 → `references/monocle2-figure-legibility-and-api-quirks.md`
- 同文件 **§8–§12（2026-11-18 源码核实）**：分支点数与「命运数=2×分支点」判据 /
  `buildBranchCellDataSet()` 取真分支归属（取代兜底）/ 两类热图返回值与 `ggsave(list)` 误导性报错 /
  顶部注释「每箱取多数」吃掉稀有亚群的量化与两种修法 / 「我后面自己会跑」的交付纪律
  （只给诊断+可跑脚本，且先分清 没算 / 没标注 / 没有）

## 🔴 Monocle3 官方流程（集群/非交互）：五个必踩点 + 四道结论门

> 完整配方（环境探测命令 / 官方函数序列 / 可复制代码 / 实测耗时 / 独立性核查 / 分档模板）→ `references/monocle3-official-cluster-recipe.md`

| # | 必踩点 | 现象 | 正确做法 |
|---|---|---|---|
| 1 | **非交互必须给根** | `order_cells(cds)` → `Error: When not in interactive mode, either root_pr_nodes or root_cells must be provided` | 官方教程的"点选根"只在 RStudio 成立；脚本内自写 `get_earliest_principal_node()`（**1.4.27 未导出**）并显式传 `root_pr_nodes=` |
| 2 | **`learn_graph` 后立刻存盘** | 一旦后续报错，重跑要重学主图 | `saveRDS(cds, "cds_graph_m3.rds")`（实测 113 MB / 2 min）；换根续跑读回即可，`order_cells` 每次仅数秒 |
| 3 | **partition 不相交 → 根外细胞伪时间 = Inf** | 实测 5 partitions 时只有根所在 partition 有伪时间（14685/15810 = 92.9%，1125 个 Inf） | 汇总一律**仅统计有限值**（`v <- v[is.finite(v)]`）；⛔ `mean(na.rm=TRUE)` **不剔 Inf**，一个 Inf 就把整组均值变成 `Inf` |
| 4 | **Inf 细胞不是随机缺失** | Inf 组测序深度更高（nCount 4817 vs 3750, p=6.4e-19）、静息 marker 更低（CALCR p=1.1e-7、CXCL14 p=1.4e-5）、激活 marker 更高（MYOD1 p=1.4e-13） | 必须报"覆盖率 + Inf vs finite 对比表"；⛔ 不得把 92.9% 的结果外推全数据集 |
| 5 | **并行必须锁 BLAS 单线程** | 不锁：多线程互抢，长任务空转（Monocle2 同源实测 62 min 零产出） | `OMP/OPENBLAS/MKL_NUM_THREADS=1` + `graph_test(cores=16)`；实测 50000 基因 **15 min**；worker 名 `workRSOCK`，kill 主进程后 `pkill -f workRSOCK` 清孤儿 |

**两个 R 侧小坑**：① 用 `paste()` 拼 `lmer` 公式时默认空格不是合法分隔符（漏一个 `+` → `unexpected symbol`）——先拼右侧变量向量再整体拼；② `BiocGenerics::grepl` 会遮蔽 dplyr 内的列名解析（`mean(is_ribo(gene_id))` → `object 'gene_id' not found`）——布尔列必须在 dplyr 外先算好。

**图件命名**：Monocle2 与 Monocle3 输出编号几乎同名（如 `02_trajectory_type`、`01_trajectory_annotation_L3`），pull 到同一 `figures/` 会**互相覆盖**，而且 WebUI 面板**只显示文件名、不显示所在目录**，用户根本分不清哪张属于哪套方法 ⇒ **必须** 方法前缀（`M2_*` / `M3_*`）+ 独立子目录（`figures/monocle2/`、`figures/monocle3/`），顶层再放一张总览拼图。另外面板 `figure?path=` **必须带完整相对路径**（`figures/monocle2/x.png`；裸文件名一律 404），`remote_cluster pull` 还会套一层目录变成 `figures/figures/`。排查与命名规范详见 `platform-execution-pitfalls/references/webui-figure-panel-delivery.md`。

### "为什么又聚类了一遍？" —— 用户必问，交付时提前自证

走官方全流程（跑 `reduce_dimension()` + `cluster_cells()`）时，用户看到 cluster 数与自己注释不符，会直接质问
「monocle3 为什么会重聚类？你真的是按照官方的代码跑的吗？」。这不是擅改流程，是 `cluster_cells()` 的必然结果：

- **官方原文**：`cluster_cells()` 给每个细胞同时赋 **cluster 和 partition**，"each partition will eventually become a separate trajectory"；`learn_graph()` **在每个 partition 内**分别拟合主图 ⇒ 跳过它无法建轨迹。
- **外部注释只着色、不参与建图**：脚本里只出现在 `plot_cells(color_cells_by=)`；`cluster_cells / learn_graph / order_cells / graph_test` **都不接收注释列**。
- **交付时主动给三样**（别等用户问）：① `cluster_cells()` 的行号与实参（证明没改参数）；② 官方程式序列 ↔ 脚本行号对账表；③ partition × 注释交叉表（实测：92.9% 细胞在 partition1 且**横跨全部 6 个亚群** ⇒ 不是"重新分组"，而是"一条主轨迹 + 4 个小孤岛"）。

完整对账模板 / 官方引文 / 实测交叉表 / 交付话术 → `references/monocle3-official-flow-vs-annotation.md`。

⚠️ **与上方"通用铁律"的冲突按用户指令裁决**：通用铁律写的是「已有 Seurat 注释 → 不跑 `preprocess_cds`/`reduce_dimension`」（= 注入已有 UMAP 模式）。用户明确说「按官方流程 / 按官方代码」时**走官方全链**，并在汇报里说明两种模式的差异，⛔ 不要用注入模式冒充官方流程（否则必然被质疑）。

**[2026-11-17 同一份数据双跑实测 —— 这条冲突已解除，按下面的裁决执行]**

「官方流程」与「注入校正嵌入」**不是二选一**，之前把它当二选一是错的。官方序列
（`cluster_cells → learn_graph → order_cells → graph_test`）一步不少，只是 **PCA/UMAP 的来源**
可以由用户对象提供。同一份 MuSC 数据（15810 细胞）两条路都跑完的量化结果：

| 指标 | 跑 `reduce_dimension()` 重算 UMAP | 注入 harmony PCA + 用户 UMAP |
|---|---|---|
| clusters / partitions | 18 / 5（3 条 partition 单组占比 98%+） | **4 / 1** |
| 伪时间有限细胞 | 14685/15810（**1125 Inf**） | **15810/15810（0 Inf）** |
| ARI(cluster, 注释) | 0.0719 | **0.5637** |
| ARI(cluster, 分组) | 0.1659（聚类跟着组走 = 坏） | **0.0763** |
| 伪时间 vs 核糖体占比 | ρ 0.4825 | **ρ 0.0765** |

⇒ **默认走「官方序列 + 注入校正嵌入」**；用户明确说「我要你重算/我要看 Monocle3 自己的 UMAP」时才重算。
用户看到 cluster 数与注释不符并问「为什么重聚类/你按官方跑了吗」时，仍按上文自证三件套回答——
聚类步骤本来就是官方的，被替换的只是嵌入来源，要**在汇报里把这两件事分开讲**。

⚠️ 注入配方必须是**两个 reduction 都注入**（`reducedDims(cds)[["PCA"]] <- harmony` +
`reducedDims(cds)[["UMAP"]] <- obj umap`）；只注入 UMAP 而让未校正 PCA 参与 down-stream 等于半校正，
是上一版的真实缺陷。完整配方、四道质量闸门（ARI 注释 vs ARI 分组 / partition 单组占比 / 单样本占比 /
Inf 覆盖率）、`cluster_cells` 参数扫描表、6 个新坑与耗时预算 →
`references/monocle3-harmony-injected-embedding.md`。

### Monocle3 四道结论门（跑完先过门，再送辩论）

| # | 门 | 判据（15810 细胞 MuSC 实测） | 不过时怎么写 |
|---|---|---|---|
| 1 | **根可识别性** | 3 锚定根 + 12 随机主图节点共 15 根：14 个可比根中 **8 同向 / 5 反向**（逐细胞 ρ 从 +0.93 到 −0.77） | 方向性结论禁止写，只写"排序坐标"；报告同向/反向计数，别只报主根 |
| 2 | **技术混杂（调整后）** | 秩残差偏相关：核糖体占比 **0.4825→0.0415（衰减 91%）**、nCount 0.268→0.014、percent.mt 0.299→0.010；LMM 组别 std β（−1.84）≈ 技术项（≈0.03）的 40–60×，ICC=0.666 | 未调整不得谈组间差异；调整后技术项塌掉 ⇒ 反而支持"不是技术轴"（原始 ρ 高≠技术轴） |
| 3 | **证据独立性** | `graph_test` 显著集核糖体仅 **1.8%**（基线 2.4%）= 非技术主导；但与 Monocle2 ordering 基因重叠 13.9%（q<0.05）/23.0%（top500），富集 3–5× | 只能说"跨方法部分一致"，⛔ 不能说"独立验证"（`neighbor_graph="principal_graph"` 与轨迹同源） |
| 4 | **生物学方向自检** | 预注册 marker 面板沿伪时间 ρ：肌纤维成熟 **+0.380** > 静息 **+0.294** > 激活 **+0.135** | 用面板方向而非单基因讲轴含义；定根基因与 `graph_test` top 重叠低（实测 8 个里仅 PAX7）才可减少循环论证 |

**实测耗时基准（15810 细胞 × 50000 基因，官方全流程 ≈ 30 min）**：`preprocess_cds(50)` 1.7 min → `reduce_dimension(UMAP)` 0.9 min → `cluster_cells` 0.2 min（5 partitions/18 clusters）→ `learn_graph` 2 min（604 节点）→ `graph_test` 15 min → `find_gene_modules` 1 min（95 模块）。

### 基因模块太多 / 基因看不到 — 粒度参数与二级合并（用户必问）

> 完整配方（源码实证的 resolution 语义 / 去趋势合并代码 / K 档选择判据 / 像素核验 / 16 元模块生物学身份表 / 方法学口径）→ `references/monocle3-gene-modules-granularity-and-merging.md`

`find_gene_modules` 的模块数**不是数据的客观属性**，由 `resolution` 决定（1.4.27 源码：`resolution=NULL` 默认，
函数体内原样作为 `resolution_parameter` 传给 `leiden_clustering`；**越大越碎**）。同一份数据实测跨度：
默认参数 **95 模块**、`resolution=1e-2` **54 模块**（25–305 基因，中位 162）⇒ 报论文必须写 resolution。

用户说「怎么这么多 module？能不能合并小一点？发现基因没几个」时，**分诊两件事**：

| 用户感受 | 真实原因 | 对策 |
|---|---|---|
| 模块太多太碎 | `resolution` 偏大（`1e-2` 量级会数倍于官方示例） | 本机按「共时序」二级合并（见下）；或降 resolution 重跑（官方口径，但推翻全部下游图） |
| 基因没几个 | **展示层**问题：每模块只摆 top3/top10，9,095 基因里 8,900+ 没露脸 | 加 top20 表 / 全量 gene→module 清单表 |

**二级合并要点**（不回集群）：`detr = curve - curve.mean(axis=0)`（**必须先去全局轴**，否则跟随全局轴的模块全糊成一块）
→ 行 z-score → 相关距离 → ward.D2 → 切 K → 按加权峰位排序命名 `EM1..EMn`。

**选 K 不能用统计指标**：实测 K=6..20 的「内相关 − 间相关」gap 全在 0.80–0.87，无极值点。
改用两条可判定判据：① 任一元模块 **>1500 基因 = 超级混合块**，该档不可用（K=8 出现 3110 基因/20 模块块、
K=12 仍有 1864 基因/12 模块块、**K=16/20 无**）；② 每块 top 基因能否读出统一身份。
推荐表述：`K=16 是第一个无超级混合块且每块身份可读的档位`。

**像素级验收**：把「>1500 基因」标红再数红像素 → K=8 37,904 / K=12 24,589 / **K=16 与 K=20 均为 0**。
任何 categorical 判据都可这样「画成颜色 + 数像素」，比 OCR 可靠。

⛔ 二级合并**不是 monocle3 官方步骤**，方法里必须写明「模块谱系二次合并」；⛔ 也别擅自回集群降 resolution 重跑。
⛔ 用户描述图型含糊（「基因围成圈」这类）时先给 2–3 种候选图型确认，别自己发明一种画完全量。
⛔ 模块做 GO 前先剔除核糖体/管家模块与核糖体蛋白假基因模块，否则富集全被翻译条目淹没。

## 📌 代际差异：Monocle 2 vs Monocle 3（选型前必读）

**一句话**：Monocle2 = DDRTree（reversed graph embedding）单主图；Monocle3 = UMAP 初始化 + principal graph + 自动 partition。
**两者对象不兼容**（`CellDataSet` vs `cell_data_set`），⛔ 不能 `as()` 互转，换版本只能从 counts 重建。

| 维度 | Monocle 2 | Monocle 3 |
|---|---|---|
| 内核 | DDRTree / reversed graph embedding（Qiu 2017, PMID 28825705） | UMAP 初始化 + 主图（Cao 2019, PMID 30787437） |
| 入口 | `newCellDataSet()`，需 `expressionFamily` | `new_cell_data_set()` = counts + cell_metadata + gene_metadata（**必须含 `gene_short_name`**） |
| 降维 | `reduceDimension(reduction_method="DDRTree")` | `preprocess_cds()` 拿 Size_Factor+PCA → UMAP（或注入 Seurat UMAP） |
| 轨迹 | `orderCells()` 单根 | `cluster_cells()`（自动 partition）→ `learn_graph()` → `order_cells(root_pr_nodes=...)` |
| 多根 / 环 / 汇聚点 | 无（单一主图） | 官方更新页明确新增 |
| 轨迹依赖表达 | `differentialGeneTest()` / `BEAM()` | `graph_test(neighbor_graph="principal_graph")`（官方原话 replaces both） |
| 跨数据集 | 无 | 可把 query 投射到 reference + 注释迁移 |
| 规模 | 万级设计 | 官方称可上百万细胞（MOCA ~200 万）；**单机 `learn_graph` 仍 >6 万就慢** |

- **什么时候仍用 Monocle2**：复现已发表老流程、审稿人点名要 DDRTree 树状图；否则优先 Monocle3 / Slingshot。
- **装之前先确认**：本机 R 4.4.x 环境下 `requireNamespace("monocle")` 常为 FALSE（2.x 依赖老 Bioconductor）⇒ 别假定能直接跑，先探再决定。

## 📌 通用铁律（所有路径适用）

| 规则 | 说明 |
|------|------|
| **已有 Seurat 注释 → 不跑 Monocle3 的 preprocess_cds/reduce_dimension** | `as.cell_data_set()` 自带 Seurat 的 PCA/UMAP/注释 |
| **先用 Seurat UMAP 建轨迹** | Monocle3 的 `reduce_dimension()` 只有简单 PCA→UMAP，没有 SCTransform/Harmony |
| **>100K 细胞先 subset** | `learn_graph()` 复杂度 O(n²)，>60K 细胞会卡死 |
| **有大分支才做分支分析** | 衰老数据通常线性（Young→Old），不一定有分叉；发育数据（干细胞→多种终末细胞）才有明显分叉 |

### 🔬 为什么绝不能用 Monocle3 UMAP？

| 维度 | Seurat UMAP | Monocle3 UMAP |
|------|------------|---------------|
| 归一化 | SCTransform residuals（正则化负二项） | `log(size_factor_norm + 1)` |
| 批次校正 | Harmony 已校正 | 无 / 简单 CCA（无正则化） |
| 技术噪声 | 已去除 | 保留（低深度细胞聚在一起） |
| 与注释一致性 | 一致 | 不一致（重新聚类，注释无处可放） |

**核心原理**：SCTransform 用正则化负二项回归将测序深度信号与生物学方差分离，提取 Pearson residuals 进 PCA→Harmony→UMAP。Monocle3 的 `log(norm+1) → PCA → UMAP` 保留了测序深度作为主信号，UMAP 空间被技术变量主导。在这个空间上建的轨迹图反映的是测序深度梯度，不是生物学轨迹。

---

## 路径 A: Monocle3（R，推荐 — Seurat 对象直接使用）

### 适用场景
- 已有注释好的 Seurat 对象
- 需要伪时间排序 + 轨迹图
- 数据量 < 100K 细胞（建议 subset 到 30-60K）

### `as.cell_data_set()` 自动带过来什么

| Seurat 内容 | CDS 中的位置 | 自动？ |
|------------|-------------|:---:|
| `counts` (RNA assay) | `counts(cds)` | ✅ |
| `reductions$pca` | `cds@int_colData$reducedDims$PCA` | ✅ |
| `reductions$umap` | `cds@int_colData$reducedDims$UMAP` | ✅ |
| `meta.data` | `colData(cds)` | ✅ |
| `Idents()` | `colData(cds)$cluster` | ✅ |

### 标准流程

```r
library(monocle3)
library(Seurat)
library(dplyr)

# ==== Step 1: 加载 Seurat + subset ====
seurat_obj <- readRDS("你的seurat对象.rds")
set.seed(42)
seurat_sub <- subset(seurat_obj, cells = sample(Cells(seurat_obj), 60000))

# ==== Step 2: Seurat → CDS (PCA+UMAP+注释 自动带入) ====
cds <- as.cell_data_set(seurat_sub)

# 验证 UMAP 来自 Seurat
"UMAP" %in% names(cds@int_colData$reducedDims)  # 应返回 TRUE

# ==== Step 3: 聚类 + 学习轨迹图 ⚠️ 跳过 preprocess_cds/reduce_dimension ====
# cluster_cells 内部调用 monocle3:::cluster_cells_umap_coords()，只依赖 UMAP
cds <- cluster_cells(cds, resolution = 1e-4)
cds <- learn_graph(cds)

# ==== Step 4: 可视化 ====
plot_cells(cds, color_cells_by = "cell_type",    # 你的 Seurat 注释列名
           label_groups_by_cluster = FALSE,
           label_leaves = TRUE,
           label_branch_points = TRUE,
           graph_label_size = 1.5)

# ==== Step 5: 伪时间排序（编程式指定根节点）====
get_earliest_principal_node <- function(cds, group_col, group_val) {
  cell_ids <- which(colData(cds)[, group_col] == group_val)
  closest_vertex <- as.matrix(
    cds@principal_graph_aux[["UMAP"]]$pr_graph_cell_proj_closest_vertex[colnames(cds), ]
  )
  root_node <- igraph::V(principal_graph(cds)[["UMAP"]])$name[
    as.numeric(names(which.max(table(closest_vertex[cell_ids, ]))))
  ]
  root_node
}

cds <- order_cells(cds, root_pr_nodes = get_earliest_principal_node(cds, "condition", "Young"))

plot_cells(cds, color_cells_by = "pseudotime",
           label_cell_groups = FALSE, label_leaves = TRUE,
           label_branch_points = TRUE, graph_label_size = 1.5)

# ==== Step 6: 轨迹差异表达 ====
pr_test_res <- graph_test(cds, neighbor_graph = "principal_graph", cores = 8)
pr_deg_ids <- row.names(subset(pr_test_res, q_value < 0.05))

# 共表达模块 + 热图
gene_module_df <- find_gene_modules(cds[pr_deg_ids, ], resolution = 1e-3)
cell_group_df <- tibble::tibble(
  cell = row.names(colData(cds)),
  cell_group = colData(cds)$cell_type
)
agg_mat <- aggregate_gene_expression(cds, gene_module_df, cell_group_df)
row.names(agg_mat) <- stringr::str_c("Module ", row.names(agg_mat))
pheatmap::pheatmap(agg_mat, scale = "column", clustering_method = "ward.D2")

# 单个基因沿伪时间表达
plot_cells(cds, genes = c("MYH7", "MYH1", "TNNT1"),
           show_trajectory_graph = FALSE, label_cell_groups = FALSE)
```

### Monocle3 常见坑

| 坑 | 解法 |
|---|---|
| Seurat UMAP 被 `reduce_dimension()` 覆盖 | 坚决不跑 `reduce_dimension()`；已覆盖时：`cds@int_colData$reducedDims$UMAP <- Embeddings(seurat_sub, "umap")[colnames(cds), ]` |
| `learn_graph()` 卡死 | 细胞 >60K → subset |
| `order_cells()` 报 "no root node" / **"When not in interactive mode, either root_pr_nodes or root_cells must be provided"** | `get_earliest_principal_node()` **不是 monocle3 1.4.27 的导出函数**（实测 `exists("get_earliest_principal_node", where=asNamespace("monocle3"))==FALSE`），它是官方教程让用户**自写**的辅助函数；Rscript/集群非交互下 `order_cells(cds)` 必然报错退出 ⇒ 脚本内自写该函数并显式传 `root_pr_nodes=`（实现见 `references/monocle3-official-cluster-recipe.md`） |
| partition 太碎 | `cluster_cells(resolution=1e-4)` |
| `find_gene_modules()` 之后 `pull(gene_short_name)` 报 **object 'gene_short_name' not found** | 该函数输出列是 `id, module, supermodule, dim_1, dim_2`，**没有** `gene_short_name` ⇒ 用 `gm_mod$id`，或 `gcol <- if ("gene_short_name" %in% colnames(gm_mod)) "gene_short_name" else colnames(gm_mod)[1]` |
| 代码解析期崩 **`'\.' is an unrecognized escape in character string`** | 经 JSON/工具层传代码时 `\\` 被吃成 `\`，R 字符串里 `\.` 非法 ⇒ 用字符类规避：`grep("[.]rds$", ...)` 而不是 `"\\.rds$"` |
| `round(tapply(...))` 报 **non-numeric argument to mathematical function** | `pseudotime()` 可能返回带 dimnames 的矩阵，进 data.frame 后列不是纯 numeric ⇒ 一律 `as.numeric()` 后再汇总，或 `sapply(split(...))` 代替 `tapply` |
| `as.cell_data_set()` deprecated 警告 | 正常，忽略 |
| PCA 缺失但 UMAP 存在 | `preprocess_cds(num_dim=50)` 再覆盖 UMAP |
| 知乎代码的手动替换 UMAP | 仅 Monocle3 < 1.3 需要；v1.3+ 自动带 UMAP |
| `pseudotime(cds)` 报 **"No pseudotime calculated for reduction_method = UMAP"** | `saveRDS(cds)` 落盘点放错：必须在 `order_cells()` **之后**保存（存图骨架不存伪时间槽）；读回后补跑 `order_cells(cds, root_pr_nodes=...)` 亦可。monocle3 另建议 `save_monocle_objects()`（保留 annoy/hnsw 索引） |
| 换一个端点当 root 后"方向整个反过来" | **root 镜像伪影，不是矛盾证据**：伪时间方向由 root 定义，对侧端点定根必然反号。跨方法/跨子集（如剔除某群后重跑）比较"方向是否一致"之前，必须先把两侧 root 校准到**同一生物学端**，否则会把镜像误读成分歧 |
| `lm(pt ~ age + celltype)` 报 **找不到对象'celltype'**；`meta$col[cells]` 取子集得全 NA / `-Inf` | data.frame 列没有行名 → 必须 `meta[cells, "col"]`；公式变量先落局部向量（`celltype_v <- as.character(meta$celltype)`），不能直接写列名 |

### 方法选择速查（含混合群体场景）

| 场景 | 推荐方法 |
|------|---------|
| 单一发育/分化过程，有明确根节点 | Monocle3 + 手动指定根节点 |
| 多起源混合群体，子群体可拆分 | sub-cluster → 分别 Monocle3 |
| 多起源混合群体，子群体不可拆分 | scVelo RNA velocity 或 CellRank |

---

## 路径 B: Slingshot (R，复杂分叉轨迹)

```r
library(slingshot); library(tradeSeq); library(SingleCellExperiment); library(Seurat)

sce <- as.SingleCellExperiment(seurat_sub)
sce <- slingshot(sce, clusterLabels = "cell_type", reducedDim = "UMAP", start.clus = "Satellite_Cell")

# 可视化
colors <- rainbow(length(unique(sce$cell_type)))
plot(reducedDims(sce)$UMAP, col = colors[sce$cell_type], pch = 16, cex = 0.5)
lines(SlingshotDataSet(sce), lwd = 2, col = "black")

# tradeSeq 分叉差异表达
sce <- fitGAM(sce, nknots = 6)
asso_res <- associationTest(sce)
```

---

## 路径 C: scVelo RNA velocity (Python)

> 🔴 **前置条件不满足就别跑，改用拟时**；三模型假设与失效场景、Monocle 2 vs 3 代际差异、逐字官方原文与 PMID 台账

### 输入条件（硬要求，2026-11 官方文档核实）

| 项目 | 要求 |
|---|---|
| 双计数矩阵 | **必须** spliced + unspliced（AnnData `layers["spliced"]`/`["unspliced"]`，或 velocyto `.loom`）。只在 exon 上计数的常规矩阵**做不了** |
| 上游定量 | 要能读内含子：velocyto `run10x`（CellRanger 建议 `--include-introns`）、STARsolo 的 Velocyto 模式、kallisto\|bustools（`lamanno`/`nuclei`）、alevin-fry |
| 参数 | `filter_and_normalize(min_shared_counts=20, n_top_genes=2000)` → `moments(n_pcs=30, n_neighbors=30)`；结果对这些值敏感 ⇒ 论文必须报参数 |
| 已有嵌入 + 注释 | 箭头要投影到 UMAP/PCA；没有细胞类型注释只能得到"漂亮曲线"，无法解读 |
| ⚠️ snRNA-seq（单核） | 核内转录本组成与胞质成熟过程不同，稳态/动力学假设更难成立 ⇒ velocity 只作**辅助证据**，措辞写"提示方向"不写"证明方向" |

### 三种模型（选型，官方 About 页原文）

| 模型 | 实现 | 核心假设 | 已知风险 |
|---|---|---|---|
| steady-state / deterministic | velocyto `mode="deterministic"` | 已达稳态 + **基因间共享剪接速率** | 官方明说两假设常被违反：**多亚群异质群体里速率与细胞状态估计会出错** |
| stochastic | scVelo `mode="stochastic"`（默认） | 转录/剪接/降解当概率事件，用**二阶矩**近似 Markov 过程 | 仍需近似稳态 |
| dynamical | scVelo `mode="dynamical"`（须先 `recover_dynamics`） | 似然解**完整转录动力学**，可估基因特异速率 + latent time | 计算最贵；对 unspliced 读数质量最敏感；可出 driver 基因 |

**箭头 ≠ 因果**：官方 *Challenges and Perspectives* 页自曝多种动力学并存、转录 boost、**成熟 PBMC 上箭头被误导** ⇒ 交付一律写"提示方向"。

```python
import scvelo as scv; import scanpy as sc

adata = sc.read_h5ad("your_data.h5ad")
scv.pp.filter_and_normalize(adata, min_shared_counts=20, n_top_genes=2000)
scv.pp.moments(adata, n_pcs=30, n_neighbors=30)
scv.tl.recover_dynamics(adata)
scv.tl.velocity(adata, mode="dynamical")
scv.tl.velocity_graph(adata)
scv.pl.velocity_embedding_stream(adata, basis="umap", color="cell_type")
scv.tl.velocity_pseudotime(adata)
```

---

## 路径 D: CellRank 命运映射 (Python)

```python
import cellrank as cr; import scvelo as scv

vk = cr.kernels.VelocityKernel(adata)
ck = cr.kernels.ConnectivityKernel(adata)
combined_kernel = 0.8 * vk + 0.2 * ck

g = cr.estimators.GPCCA(combined_kernel)
g.fit(cluster_key="cell_type")
g.compute_schur(n_components=20)
g.compute_macrostates(n_states=5, cluster_key="cell_type")
g.compute_fate_probabilities()
g.plot_fate_probabilities(same_plot=False, basis="umap")
```

---

## 常见问题排查

| 问题 | 原因 | 解法 |
|------|------|------|
| `as.cell_data_set()` "not a Seurat object" | Seurat v5 格式 | 升级 monocle3 |
| `learn_graph()` 轨迹乱线 | resolution 太大 | `cluster_cells(1e-5)` |
| 伪时间方向反向 | 根节点选错 | 改 `group_val` |
| `graph_test()` 全不显著 | 细胞太少 | 每分支 ≥200 cells |
| scVelo `recover_dynamics` 慢 | 基因太多 | `n_top_genes=2000` |
| 查 Monocle3 官方文档 URL 404 | 旧 `/monocle3/reference/*.html` 已失效 | 新站为 `/monocle3/docs/{trajectories,clustering,differential,getting_started}/`（从页面 nav 链接找路径）；**"Major updates" 页在 `/monocle3/docs/updates`**（猜 `major_updates` 会 404） |
| 想在 Bioconductor 上找 monocle 2.x 官方 vignette | monocle 已被移出 Bioconductor 主库 | `/packages/3.18|3.19/bioc/vignettes/monocle/...` 固定返回 Page Not Found，**不要再试**；改引奠基文献（PMID 24658644 / 28825705 / 30787437）+ 本机 `args()` 实读函数签名 |
| `search_papers("Monocle2 pseudotime branch point")` 查不到奠基原文 | 关键词检索按相关性+时间排序，返回的全是近两年应用论文 | 用**精确标题**检索（`"Reversed graph embedding resolves complex single-cell trajectories"`）一枪命中；反之查最新应用进展才用关键词 |
| 想把 Monocle2 的 `CellDataSet` 转成 Monocle3 的 `cell_data_set` | 两代对象**不兼容**，`as()` 转换不存在 | 从 counts + metadata + `gene_short_name` 用 `new_cell_data_set()` 重建；反向同理 |
| 想引用 Monocle2 的确切参数（`expressionFamily=negbinomial.size()` 等） | Rd 渲染页正文由 JS 加载，静态 curl 只拿到骨架 | 本机装了包就 `Rscript -e 'print(args(monocle::newCellDataSet))'` 直读 formals；**没装就照实写"参数未逐字核实（只核实到函数存在）"**，⛔ 不用记忆补默认值 |

## 🔬 伪时间结论验证规程（必须做，否则结论不得升级）


| # | 检查 | 做法 | 判读 |
|---|------|------|------|
| 1 | resolution 稳定性 | 网格 `1e-4/1e-3/3e-3/1e-2/3e-2` × 多 seed（1/7/42/123/2024），记 partition 数 / 簇数 / 与注释的 ARI + seed 两两 ARI | partition 随 resolution 剧烈跳变或 ARI<0.2 → 拓扑不稳，方向/连续性结论降级 |
| 2 | root 稳健性 | **root-swap**：把所有合格端点（degree=1 & n≥10）轮流当 root，重算 ρ(伪时间, 端标记基因) | 同侧端点一致、对侧镜像 = 正常；任何"方向"结论必须注明"依赖 root 校准" |
| 3 | 端点生物学端判定 | 用端标记基因（如 MYH7=TypeI / MYH2=TypeII）+ 程序打分 AUCell + 群体比例共同定根，别只用"某组细胞最多" | 端标签与本数据一致才可用；否则先做端注释 |
| 4 | 两法交叉验证 | Slingshot `reducedDim`/`clusterLabels`/`start.clus`；**start.clus 必须用独立规则选**（如"n≥30 + Young 富集 + MYH7>中位 + MYH2<中位 + 程序打分高/低"），⛔ 不许复用 Monocle 的 root/伪时间 | ρ≥0.7 强、0.5–0.7 中等、0.3–0.5 弱同轴、<0.3 不同轴；符号必须一致 |
| 5 | 独立性折扣 | 同一嵌入下算一次 ρ，再用**另一个嵌入**（Monocle 自己的 `reduce_dimension()` UMAP，或 PCA）重跑两法再算 ρ；两法跨嵌入自比 | 共享嵌入会膨胀一致度：实测同一对方法 共享 harmony-UMAP ρ=0.901 vs 独立嵌入 ρ=0.619（Slingshot 自身换嵌入仅 0.204）→ **报独立嵌入值为主值**，共享嵌入值只作"技术一致性" |
| 6 | 伪重复控制 | 细胞级 ρ 会被细胞数灌水：算每样本均值 ρ（样本级）+ ICC + LOO（逐个删样本） | 细胞级 ρ=0.159 / 样本级 ρ=0.488；ICC 0.058；LOO 稳定 = 样本级效应真实但幅度小 → 结论写"样本水平" |
| 7 | 组成性 vs 核内推进 | `lm(pt ~ age)` → `+celltype` → `lmer(pt ~ age + celltype + (1\|sample))`；再做细胞类型内分层 ρ + 中介（样本级比例进模型） | 校正后系数骤降/CI 含 0 且群内 ρ≈0 → 是**组成性比例变化**，不可写"核内衰老推进"（实测 1.33→0.297→CI[−0.03,0.63] 含 0；RSS 比例中介掉 36%） |
| 8 | 样本混杂 | 伪时间分箱（n≈20）+ 每箱最大单样本占比 vs **打乱样本标签的置换零分布**（≥500 次，99% 分位为阈值） | 实测 Monocle3 15/107 箱超阈（最大 0.55）、Slingshot 2/69 → 必须写"部分区段受个体驱动" |
| 9 | 结论分级 | 每条结论给 medium/low + 强制限定语（方向依赖 root / 非独立互证 / 组成性 / 无独立队列与分叉 DE） | 缺独立队列、缺分叉 DE、QC 未做双胞/ambient → 一律不得写 strong 或因果 |

**⚠️ 降级/反向陷阱**：剔除某个群重跑后方向翻转（实测 D3 剔 RSS 后 Spearman vs 主分析 −0.153）**先怀疑 root 落到了对侧端点**——把 root 校准到同一生物学端后实测 ψ(D3校准, D4)=0.834–0.940、ρ 与 Slingshot 0.818–0.870，反向即消失。做任何"敏感性分析矛盾了"的判断前，先做第 2/3 步的 root 校准。

## 输出目录结构

```
results/trajectory_monocle3_{date}/
├── figures/
│   ├── trajectory_celltype.png
│   ├── trajectory_pseudotime.png
│   └── module_heatmap.png
├── results/
│   ├── graph_test_results.csv
│   └── pseudotime.csv
├── scripts/
│   └── monocle3_analysis.R
└── data/
    └── cds.rds
```
---

## ⛔ Terminal 完成后强制协议（铁律 26）

```
1. rail_review(phase='post')
2. debate_analysis(
     topic="{当前分析} 参数与结果 —— {样本}",
     context="参数: {实际参数} | 结果: {输出摘要}",
     knowledge_base_info=<KB内容>,
   )
3. save_conclusions(module="{模块}", topic="{分析名}", ...)
4. skill_evolution(action="record_run")
5. 更新 task_plan.md
```

⛔ 未完成以上 5 步 = 禁止启动下一个分析步骤。
⛔ debate confidence=low → 调整参数重跑。

## Proven Scripts

> Auto-generated from actual analysis runs. Each row records a successful execution.

| 物种 | 组织 | 方向 | 日期 | 脚本 | auto | user | ✔ |
|------|------|------|------|------|------|------|----|
| human | example_tissue | exercise+aging | 2026-11-16 | monocle2_stage3c_root_sensitivity.R | - | - |  |
| human | example_tissue | exercise+aging | 2026-11-16 | verify_delivery_consistency.sh | - | - |  |
| human | example_tissue | exercise+aging | 2026-11-16 | 终检（只读核验，无新增脚本） | - | - |  |
| human | example_tissue | exercise+aging | 2026-11-16 | 终检-辩论归档核对 | - | - |  |
| human | example_tissue | exercise+aging | 2026-11-16 | monocle2_musc_official.R + monocle2_musc_stage2_genetest.R + monocle2_stage3*_sensitivity.R | - | - |  |
| human | example_tissue | exercise+aging | 2026-11-16 | monocle2_stage3b_dgt_beam.R | - | - |  |
| human | example_tissue | exercise+aging | 2026-11-16 | monocle2_stage3b_dgt_beam.R | - | - |  |
| human | example_tissue | exercise+aging | 2026-11-16 | monocle2_stage3b_dgt_beam.R | - | - |  |
| human | example_tissue | exercise+aging | 2026-11-16 | ls 产物清点（只读） | - | - |  |
| - | - | - | 2026-11-16 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
| - | - | - | 2026-11-17 | - | - | - |  |
