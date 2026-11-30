---
name: trajectory-conclusion-validation
description: "轨迹/拟时序类结论的定稿前验证（换根枚举、换嵌入独立性、供体级配对统计、固定多重检验族、结论分级措辞），以及 Monocle3 A2「官方自算聚类」配方与批次/分辨率踩坑。触发：Monocle3/Slingshot/scVelo 跑出伪时间后要下结论、运动或处理前后细胞在轨迹上的位置比较、判断伪时间轴是「分化轨迹」还是「细胞身份差异」、辩论/审稿要求补稳健性检验、用户要求「让 monocle3 官方流程自己算聚类/一定要官方流程」、指定按某批次变量（如 library）校正、伪时间出现 Inf 或 partition 太多、终末亚群没伪时间、monocle2 图例过小/看不清、热图旁边数字(1/2/3/4 模块编号)含义不明、要求把轨迹图重绘成发表级、伪时间 top 基因被核糖体/线粒体基因占满、monocle3 只有 UMAP/箱线图没有热图、要补驱动基因/基因模块/模块热图、find_gene_modules 报 requires numeric complex matrix、模块峰值伪时间排不出先后/峰位堆在末箱、模块热图看不出差异/伪时间排序没排开/热图一片均匀渐变、去趋势口径与全局轴相关、去趋势热图有什么用途/B图能干什么/模块基因做 GO 会不会都富集到同一批功能、组别轴顺序按什么排的、graph_test 两次显著数不一致、9095 与 8745 属口径差还是非确定性、knn 与 principal_graph 结果高度重叠、辩论裁决要求把事实逐条登记成 evidence_items/证据账。"
when_to_use: "[trajectory-conclusion-validation] 拟时序/轨迹分析出结果后、写结论前；用户问某组在轨迹上位置差别、分化方向对不对；辩论裁决要求补敏感性检验；跨 R 版本跑 monocle3 的环境问题；用户要求 monocle3 官方流程自算聚类（A2）或指定批次变量校正；伪时间覆盖率不足/Inf 非随机/partition 过多需定 partition 策略时；**用户看图后追问「为什么只有命运 5、6 / 其他命运呢」「亚群拟时序热图为什么没有某几个亚群」「热图为什么只有 cluster1-4」「Pre_branch / fate1 / fate2 是什么」「**Pre-branch 和 cell fate 1,2 分别是哪两条线、怎么对应、至少标记出来让别人看得懂**」「monocle3 为什么这么多 module、能不能合并变小」**——这类「为什么只有 X」的定位规程见本 skill。配合 trajectory-analysis（方法流程）使用：那本讲怎么跑，这本讲怎么选路线、跑完怎么才能下结论。"
version: 1.0.0
author: MemOmics
license: MIT
platforms: [windows, linux, macos]
metadata:
  memomics:
    tags: [trajectory, pseudotime, monocle3, robustness, sensitivity, donor-level-stats, multiple-testing, 03_高级分析]
    difficulty: advanced
    languages: [R]
    category: scRNA
---

# 轨迹结论验证 — 跑完 Monocle3 之后、写下结论之前

方法流程见 `trajectory-analysis`（new_cell_data_set → preprocess_cds → 注入 UMAP → cluster_cells → learn_graph → order_cells）。**本 skill 管的是"这个伪时间结论能不能写"**。

## ⛔ 先看这一节：指标做齐 ≠ 用户认可（2026-11-18 A2 全线被叫停的实战结局）

下面写的 A2 配方、四道闸、分级措辞——**都是内部质量关**，不能替代用户的眼睛。
2026-11-18 的实际结局必须记在这里，否则下一轮会重演：

投入：三臂（harmony 写回 / `align_cds` 两种）→ 2×2 析因 → `use_partition=FALSE` 单连通图重排 →
13 臂参数网格；产出 21 图 / 36 表 / 集群 1.5 GB、Inf=0、三根 ρ 全正（0.64–0.99）。
用户看到结果后一句话：**「暂停，不跑这个聚类了。删掉所有 monocle3 聚类的结果，太丑了。」**

→ **用户对轨迹/聚类结果的真实验收判据是 UMAP 图好不好看；ARI / Moran's I / Inf 比例只是你自己排查用的量。**
ARI 从 0.066 提到 0.415，在"图难看"面前等于零。

执行规则（按优先级）：

1. **第一版 `plot_cells()` 出来就贴图给用户看**（一张 PNG 足够），拿到一句"这个走向可以"再往下堆统计、模块、富集。
2. 用户说"丑 / 不像 / 不好看" → **先改版式与配色重出图**（点大小、轨迹线宽、标签避让、配色：见 `cns-visualization` / `nature-figure`），
   **不要先去改算法参数**——视觉问题用视觉手段解。
3. 多臂扫描 / 参数网格（预计 >30 min）**动手前先问一句**；本会话两次扫描（12 臂 + 13 臂）最终全被否，算力全部沉没。
4. 被叫停时的标准动作：杀进程并**复查剩余进程数=0** → task_plan 标 cancelled（不再自动续跑）→
   只读清点全部产物（本机 + 集群，常常不止本次那个目录：本次集群还有更早两版 583 MB + 140 MB）→
   与历史指令冲突（用户早先说"保留 v2 基线"、现在说"全删"）时**列清单让用户用 `ask_user` 勾范围**，不替他裁决 →
   留删除 manifest → **脚本默认不删**。
   平台对 `rm` 有硬拦截（会被改写成「操作需确认」并拒绝执行），完整流程见
   `platform-execution-pitfalls/references/record-run-and-delete-gates.md`。
5. **「暂停」之后用户接着问诊断问题 = 只答问题，不动任务**。实测原话：「暂停吧」→「我后面自己会跑。
   1.你先在帮我看看 monocle2，为什么……」⇒ 这一轮**不许推进 task_plan、不许重跑脚本、不许改 Phase 状态**，
   只做只读查证 + 逐条回答；交付形态是**可直接粘贴的补丁代码**（用户自己跑），不是我去执行。
   ⛔ 别把「暂停」当成「停下来等你确认下一步」再顺手补跑一个脚本——那正是被叫停的原因。

## ⚠️ 先修正一处：注入 UMAP（A1）不是唯一路线，A2 才是"官方流程"诉求的正解

`trajectory-analysis` 把「跳过 `reduce_dimension()`、注入 Seurat UMAP」写成了通用铁律——**那只适用于 A1**。2026-11-17 用户要求「让 monocle3 官方流程自己算聚类，一定要官方流程」，按注入法交付被直接打回（原话：「我不是要你按照 monocle3 的官方流程，整一版自己的聚类呢？」）。

| 分叉 | 触发 | 做法 | 交付措辞 |
|---|---|---|---|
| **A1 注入已有 UMAP** | 已有校正好的 UMAP，只想建轨迹 | `preprocess_cds()` → **跳过** `reduce_dimension()` → 注入 Seurat UMAP | 不得声称"官方流程" |
| **A2 官方自算聚类** | 用户要"monocle3 自己算聚类/一定官方流程" | `preprocess_cds()` 拿 Size_Factor → 把高信息量外部 PCA **写回** `reducedDims(cds)$PCA` → 官方 `reduce_dimension()` → 官方 `cluster_cells()` → `learn_graph(use_partition=FALSE)` | 只能说"下游全部官方函数"，**不要**说"全程官方流程"（写回外部 PCA 这一步缺官方文档依据，辩论裁判明确要求） |

**不要单因归因 A2 的提升。** 必须跑 2×2 析因（PCA 来源 × 是否校正）才能拆开，见闸 ⓪ 与 `references/monocle3-official-recompute-and-batch-pitfalls.md`。

## 四道闸（按顺序，全部要跑）；A2 路线前面再加闸 ⓪

## 🔴 一句话前提

**伪时间轴 = 「你选的那个嵌入 + 你选的那个根」下算出来的量。** 换嵌入或换根会改变方向、甚至翻转结论。
→ 因此：**结论必须过闸再写**；不过闸的效应只能写成"探索性/不可判定"，不能用"X 诱导 Y 转换"这类措辞。

| 闸 | 做什么 | 判据 / 处置 |
|---|---|---|
| **⓪ 伪时间覆盖率 / partition 审计**（A2 必跑；A1 若 partition>1 也要跑） | 统计 `is.finite(pseudotime)` 比例，**并按 celltype / 分组 / partition / 样本分层**统计 Inf 比例 | **Inf 一旦非随机就不能下结论**。实测（3 partition、`use_partition=TRUE`）：partition2+3 的细胞 100% Inf，分层后 dMuSC 100%、lpMuSC 100%、CCND2+MuSC 94.7% 无伪时间，而 cluster1/2/3 仅 0.4–1.2% ⇒ **终末亚群被整类排除**，"谁在末端"的结论直接作废。解法：`learn_graph(use_partition=FALSE)` 建单连通图（实测 15810/15810 有效、Inf=0）。⛔ **不要用"每个 partition 各自定根"来救**——各 partition 起点不同、伪时间不可跨区比较，实测把 lpMuSC 变成根（中位 1.19），生物学上反向 |
| ① 根稳健性 | 在**已 saveRDS 的 cds** 上枚举多根：各细胞类型占比最高的 principal node + 最高度数节点 + 随机节点，逐个 `order_cells(root_pr_nodes=...)` | 先把每个根的伪时间**按与基线的 Spearman 符号归一化**（`pt * sign(rho)`）再比效应量；与基线 `\|rho\|` 很高的根若同向 ⇒ 稳健。**唯一反向的那个根，先查它是不是插进了目标分支内部**（本次 TypeII_max 根 rho=0.561、Δ 由 +1.65 翻成 −0.89）——报出根位置与 rho，别当反证 |
| ② 嵌入独立性 | 路径 A 注入 Seurat UMAP 后，`learn_graph()` 学的是 **Seurat 的降维几何**。必须跑一次不注入的对照：`preprocess_cds(num_dim=50)` → `reduce_dimension(umap.metric="cosine")` → cluster/learn/order | 比三样：伪时间 Spearman rho、**同一批 marker 在两轴上的负载方向**（锚定）、效应量方向。rho 低但 marker 同向 ⇒ 轴同源、几何不同；**效应方向在嵌入间翻转 ⇒ 该效应不可下结论**；替代嵌入下**多种细胞类型同向位移** ⇒ 更像整体/技术漂移（组成、深度、批次），不是某类型的特异效应 |
| ③ 统计单位 | 组间/前后差异**一律以样本/供体为单位**（每供体每时间点 ≥3 细胞取均值 → 配对检验） | 配对 Wilcoxon + rank-biserial + **符号翻转置换** + **bootstrap 95%CI** + 供体固定效应模型（校正测序深度/细胞数）。**禁止**把细胞级 Wilcoxon/Mann-Whitney 当结论——伪重复会把 p 压到 1e-100 量级 |
| ④ 固定多重检验族 | 把**敏感性检验一起算进同一个 BH 家族**（换根 × 细胞类型、队列拆分、替代嵌入），一次 `p.adjust(family, "BH")` | ⛔ **不准事后缩族**（"只看目标细胞类型"= alpha 膨胀）。全族 FDR 不过 0.05 ⇒ 未校正 p 只能写"探索性" |
| **⑤ 基因列表技术混杂审计**（出 `plot_pseudotime_heatmap` / `graph_test` top-N 之前必跑） | ① 统计 top-N 里 `^RP[SL]`/`^MT-`/`ATP5`/`COX`/`NDUF`/`UQCR`/`SDH`/`EEF1`/`TMSB`/`S100A` 占比；② 算 `Spearman(pseudotime, pct_counts_ribo)`；③ 出散点+LOESS 证据图 | **技术基因占比高 ⇒ 该图的"主信号"是技术轴，不能当生物学讲**。实测一例：top50 中 **34/50** 是核糖体/线粒体基因；k=4 模块尺寸 39/2/8/1（最大模块峰值伪时间 = 伪时间最大值）；`rho = 0.826`（n=15810）。处置：**同 k、同聚类法再跑一版剔除 RP/MT 的对照**，两版并列；主图用干净版、含技术基因版进补充材料，并主动交代该混杂 |

## 判读：把"分化"和"身份差异"分开（最容易下错结论的地方）

| 观察 | 结论 |
|---|---|
| 分化/发育程序 marker（如肌生成 PAX7/MYF5/MYOD1/MYOG/MYH3）与伪时间**无相关**，而谱系 marker（如 MYH7/MYH1/TNNT1）强相关 | 轴是**细胞身份/状态差**（纤维型、亚型…），**不是分化轨迹**；"1 partition 单一连通" ≠ 真实分化 |
| 根端细胞类型是人为指定的；**去掉该类型重跑，同一轴仍在**（\|rho\| 高、方向反向） | 只能称"**计算根端 / 伪时间起点**"，不能称生物学分化起点 |
| 根端细胞是静息态（如 PAX7+ 但 MKI67 0%、MYOD1 极低、DLK1/SPRY1+） | 支持"静息态被当作根端"，但不支持"正在分化" |
| 效应量出现在小细胞群里（如 162 细胞散在 6 组，每供体 6–41 个） | 低功效 ⇒ 移出主结论，标"不可判定"（≠"无效应"） |
| **对照组/年轻组落在伪时间末端**（实测 Young 中位 14.418 n=7495 vs Old 7.819 n=4088 vs 糖尿病 6.809 n=4227） | 默认根把对照放在晚期 ⇒ 任何"沿伪时间 X 随年龄/处理加剧"的方向陈述都是**反的**。要么换根重排，要么只写"本轴刻画 X"、不绑定年龄方向 |
| 同一条轴在不同根下"谁在早期"换人（6 根 × 6 类型：dMuSC 为根时 dMuSC 中位 0.928；CCND2+ 为根时 dMuSC 4.900） | 起点由研究者指定 ⇒ 只写"计算起点"，禁写祖/终末 |

## 交付图的可读性：用户「legend 太小 / 那个 1、2、3、4 是什么」怎么答

这两句抱怨都能从源码层面定位，**不要靠反复调参试**。monocle 2.30.1 实测：

| 现象 | 根因 | 解法 |
|---|---|---|
| 所有轨迹图图例极小 | 内部 `my_theme()` 把 `legend.text` 写死 `size = 8`、`legend.key` 仅 0.5 cm | 拿到 ggplot 对象后追加 `+ theme(legend.text = element_text(size=14), legend.title = element_text(size=15, face="bold"), legend.key.width = unit(0.85,"cm"))` |
| 热图想调字号 → `unused arguments (fontsize=...)` | `plot_pseudotime_heatmap()` / `plot_genes_branched_heatmap()` **不接受也不透传 `...` 给 pheatmap** | 这两张热图只能**自建 `pheatmap::pheatmap()`**；官方函数版会静默产出约 **3.6 KB 空 PDF**（有 PDF 无 PNG = 设备开了但没画） |
| 热图列序看不懂 | 列沿用 cds 的细胞原始顺序 | 自建时按 `order(Pseudotime)` 排序列 |
| 基因名全是 NA | `fData(cds)$gene_short_name` 可能整列为 NA | 退回 `gene_id`（本数据 gene_id 本身即基因符号） |
| 某系列图画不出来 | 版本差异 | 先 `ls("package:monocle")` **枚举该版本真实导出的绘图函数**再规划图集；实测 2.30.1 **没有 `plot_cell_branches`** |

**热图里 1/2/3/4 = `num_clusters` 切出的基因共表达模块**（对平滑表达曲线做层次聚类切 k 类，类别作为行注释条，图例标题 `Cluster`）。编号只由聚类树决定、**不含时间先后含义**，既不是细胞 State 也不是伪时间刻度。交付时必须同时给「基因 → 模块」对照表，否则读者无法解读。

### 「为什么亚群拟时序热图里没有 CCND2+/lpMuSC/dMuSC」——该图**根本没有亚群维度**

`plot_pseudotime_heatmap()` 的横轴是**按 `Pseudotime` 排序的单个细胞**，函数参数里没有「按细胞类型分组」
或「加注释条」这一项 ⇒ 图上永远看不到亚群。实测 OCR 该图顶部只有一条 `Cluster`（基因行簇），无任何细胞类型色条。

⇒ 三个亚群没被过滤掉，只是**没有身份标签**（它们在各 State 的分布本来就在交叉表里）。
要展示亚群只有两条路：① 自建 `pheatmap` + `annotation_col`（`Subcluster = pData(cds)$annotation_L3[ord]`）；
② 换图型：基因 × 亚群聚合热图（不是 cells × genes）。别回答「我漏画了三个亚群」。

### `progenitor_method` 与官方不一致会改榜单（容易漏）

| 出处 | 值 |
|---|---|
| 官方教程 | `BEAM(..., progenitor_method = 'duplicate')` |
| 本次自写脚本 | `BEAM(..., progenitor_method = "sequential_split")` |

两者决定**哪些细胞被算作祖先**，直接改变 branch-dependent 基因榜单。交付前必须写明用的哪一个；
要贴官方口径就改 `'duplicate'` 重跑。

### 官方 BEAM 链还多做了三步（自查清单）

1. `for (i in seq_len(length(auxOrderingData[["DDRTree"]]$branch_points)))` 遍历**所有**分支点
   （本次树只有 1 个 → 只跑 1 次结果相同，但换树会漏）；
2. `cutree(heat$ph_res$tree_row, k = 2)` 把分支基因拆两组并**导出 gene↔cluster 表**（最常漏，缺了就没有可交付表）；
3. `plot_genes_branched_pseudotime(..., color_by = 'celltype')` 与 `color_by = 'orig.ident'` **各出一张**（个体效应视角）。

### 回答「为什么只有 X」的四步定位（本次实战定稿）

```
① grep -n -E "num_clusters|branch_point|BEAM|plot_pseudotime_heatmap|color_by" <脚本>   → 写死的参数与行号
② 读结果表（STATE_profile_from_cds.csv / state_by_annotation_L3.csv / beam_*.csv）      → 分支点数、State 角色、亚群分布
③ vision_describe(图) OCR 实际标签                                                      → 图印的是 Cell fate 1/2 还是 State 5/6
④ grep 结论分级文件里的结构事实（如「树结构只有 1 个分支点」）                          → 是否已知、是否已声明
```

⛔ **③ 不能跳过**：实测同一轮里，自写分支热图印的是 `State 5 / State 6`，官方函数出的图印的是
`Cell fate 1 / Cell fate 2`——**两张图标签体系完全不同**，凭脚本印象作答必错。

**应答纪律**：用户一次问 N 个子问题时逐条编号回答；每条带「脚本行号 + 结果表路径 + 图的实际 OCR 标签」三件套；
并且**明确区分「我漏了」（参数写死、只跑了一个分支点）与「本来就没有」（树只有 1 个分支点、图没有亚群维度）**——
混淆这两种认错方式会被追问。收尾给可直接粘贴的补丁，不只给诊断。

**只放大字号救不了密度问题**：50 行基因挤一张图，屏幕缩放后必然糊。正解是**降密度**——按模块拆成 4 格均值曲线图（标出每模块峰值伪时间），读者 3 秒能读出"哪个模块在末期启动"；组间比较用提琴图（伪时间 × 条件 / × 细胞类型）替代散点。

📄 自建热图（图与模块表同源、编号必然一致）、模块表字段、官方缺失图清单、批量重绘脚本骨架见
`references/monocle2-publication-replot-and-technical-gene-audit.md`。

## 🔴 State / partition / 模块编号：不翻译成"人话"就等于没交付

用户第二轮追问原话：「`P01_trajectory_State` 这张图有命运 1,2,3……9，这是什么意思？**后面又没有结果展示他们的作用**」
「`B_top50_noTech_heatmap` 和 `E_branched_heatmap_manual`，为什么**只展示三个亚群和两个命运**呢？」

结论：**图上出现离散标签 = 必须同时交付"标签明细表 + 段落性质判定 + 组成图"三件套**，否则用户无法判断这是阶段、分支还是噪声。

### `State` 是 DDRTree 主图的分段编号 —— 不是命运、不是阶段、不是伪时间刻度

判读只看**伪时间范围**，不看编号顺序：

```
min(PT) ≈ 0          → root（根段，唯一含 PT=0 的那一段）
min(PT) > 分支点 PT  → terminal（分支点下游的终末段）
其余                 → parallel mid（平行中段）
```

实测一例（15810 细胞，9 个 State，n 之和精确等于 15810 可作自检）：

| State | n | 中位 PT | PT 范围 | 性质 |
|---:|---:|---:|---|---|
| 1 | 2973 | 1.06 | 0.00–4.05 | **root** |
| 2 / 8 / 3 | 254 / 629 / 24 | 4.38 / 5.18 / 5.34 | 4.07–5.72 | parallel mid |
| 9 / 7 / 4 | 2363 / 1380 / 756 | 5.78 / 6.40 / 6.69 | 4.07–8.25 | parallel mid |
| 6 | 833 | 8.87 | 8.31–10.34 | **terminal** |
| 5 | 6598 | 13.44 | 8.25–18.27 | **terminal** |

**6 个中间段的 PT 全挤在 4.4–6.7 且区间重叠 ⇒ 它们是同一时间点的并列分支段。**
⛔ 禁止写成"第 3、4…9 步命运"。正确表述：
「该标签是 DDRTree 主图的分段编号，不是发育阶段；N 个标签 = 1 根 + k 平行中段 + m 终末」。

### 「只有两个命运」——先说清是拓扑限制还是只跑了一个分支点（旧版此节写错过）

⛔ **本 skill 早前版本写「`DDRTree` 只有 1 个分支点 → 下游只可能 2 段」，该断言已被实测证伪**：
2026-11-18 在同一份 MuSC 对象上，`length(aux$branch_points)` 是 **4**（Y_87 / Y_110 / Y_117 / Y_122），
而 `M2_06` 脚本里写死 `branch_point = 1` ⇒ **确实只做了第 1 个分支点，另外 3 个漏了**。
旧结论的来源是**派生结论文件**（`conclusion_tiers_zh.md` 的 A10 条），不是对象本身。

```r
aux <- cds@auxOrderingData[[cds@dim_reduce_type]]
length(aux$branch_points); aux$branch_points     # 唯一可信的拓扑事实
```

⇒ 回答「其他命运呢」时必须先报这个数，并明确区分两种情形：
**「我漏了」（参数写死只跑一个分支点）vs「本来就没有」（该支确实不存在）**。
把前者说成后者，会被用户顺着追问打穿（本会话即如此）。

### 分支归属怎么定（旧版说"只能由终末段 State 定义"——不完整）

`buildBranchCellDataSet()` 能给每个细胞打 `Branch` 标签，标签即该支的终末节点名，
与 `State` 交叉制表就能把「fate ↔ 终末 State ↔ 细胞数」一次定死：

```r
bcds <- buildBranchCellDataSet(cds, branch_point = 1, progenitor_method = "sequential_split")
pd <- pData(bcds)
unique(as.character(pd$Branch))   # [1]=BranchA=Cell fate 1, [2]=BranchB=Cell fate 2（顺序决定标签归属）
table(pd$Branch, pd$State)        # 终末 State 在两支之间互斥
```

实测：`Y_131 → State 6 (n=833)`、`Y_18 → State 5 (n=6598)`；两支的 State 1–4 计数**完全相同**
（1487/127/12/378 = 2004）——这组相同数字就是 `Pre-branch` 共享祖先段的算术指纹。

⚠️ `buildBranchCellDataSet` 每次会触发 `sparse->dense coercion: 4.4 GiB`，**不要对 4 个分支点各 build 一遍**。

### 分支热图三段（Pre-branch / Cell fate 1 / Cell fate 2）的语义与标注

用户原话（2026-11-18）：「Pre-branch 和 cell fate 1,2 分别是哪两条线啊？怎么对应呢？**至少标记出来，其他人才能看得懂吧**」

三条必须知道的事实：

1. **热图的列不是细胞**——内部 `genSmoothCurves` 把每条支平滑成 100 个伪时间点再拼；
   所以 **段宽不编码细胞数**（833 vs 6598 的两支在图上等宽，实测各 257 px）。按像素宽度反推归属必然错。
2. **注释条顺序写死**：`c(fate1, Pre-branch, fate2)` ⇒ 左=fate1、中=Pre-branch、右=fate2；
   且源码里 `BranchB_num <- BranchA_num` ⇒ 两条 fate **等宽**（可作测量自检）。
3. **fate1/fate2 归属由标签出现顺序决定**：`unique(as.character(pData)$Branch)[1]` = BranchA = Cell fate 1。

交付纪律（「别人看得懂」的正解，不是调字体）：
① **在原图上叠加三段彩色小块 + 引线**（PIL 上下扩白边，x 范围取实测注释条区间），每段三行写
`名称 / branch=节点 -> terminal State / n=细胞数 | 伪时间`；底部加「段宽≠细胞数」的读图说明；
② 另出一张**轨迹图标注版**：三组着色（Pre-branch=State1-4 灰 `#969696`、fate1 `#EF5561`、fate2 `#7990C7`，
**与热图图例同色**），标出全部分支点并用金色高亮"本次实际使用的那个"；
③ 验收要机器判据：色块与注释条逐像素对齐、颜色占比≈细胞数比例（实测红 4.2%/蓝 28.5% ≈ 1:6.7 vs 833:6598=1:7.9）、
底部文字距画布边界 >0 且行块数正确、OCR 全部可读。**红点少是小支的真实情形，不许均等化。**

### "只展示三个亚群" = `dominant cell type` 注释把少数群整类丢了

旧版顶栏只画"每个伪时间箱里**占多数**的那一个亚型"。实测 60 箱平均占比 cluster2 37.9% / cluster1 30.1% / cluster3 21.9%，
而 **dMuSC 最高仅 17.1%、lpMuSC 最高仅 12.9%** ⇒ 永远当不上"占多数" ⇒ 图例里根本没有这两色。

**修法：改画全量组成堆叠条**（6 型全部出现 + 独立图例）：

```r
## comp: n_bin × n_celltype；行数必须 == ncol(热图矩阵)
top_ha <- HeatmapAnnotation(
  `Subpopulation\ncomposition` = anno_barplot(
    comp, gp = gpar(fill = ct_cols, col = NA), bar_width = 1,
    height = unit(20, "mm"), border = FALSE),
  annotation_name_gp = gpar(fontsize = 10, fontface = "bold"))
lg_ct <- Legend(labels = names(ct_cols), title = "Subpopulation\n(all 6 shown)",
                pch = 15, legend_gp = gpar(col = unname(ct_cols)))
```

⚠️ **`anno_barplot` 观测数必须等于矩阵列数**，否则
`number of observations in top annotation should be as same as ncol of the matrix` 直接拒渲。
平滑后矩阵常 150 列而注释按 60 箱算 → 必崩。固定写法：桶数跟 `ncol(mz)` 走，不要留独立 `nbins` 参数。

⚠️ **改版式时锁定模块口径**：重新平滑/重聚类会改模块边界（同数据一次 `4/2/18/26`、另一次 `4/2/32/12`）。
修版式应**直接沿用旧表 `module` + `peak_pseudotime` 列**，不要顺带重聚类，否则用户会发现前后不是一套模块。

📄 完整判定代码、State 明细表形态、组成表、`dominant` 信息损失数值见
`references/monocle2-state-semantics-and-segmentation-legibility.md`。

## Monocle3 驱动基因五件套（官方 differential 链）——只做 graph_test = 交付缺一半

用户原话：「monocle3 没有什么热图什么的吗？**我就看到了几个 umap 和箱线图**」。查证结论：不是工具不支持，
而是流程**停在 `graph_test` 就收工**了——官方把 graph_test 当中点，后面四步一张图都没出。
初诊时先数一遍已有图属于哪一类：全是「给细胞上色」（cluster/partition/pseudotime/annotation），
**没有一张是「给基因说话」**，就是这条链断了。

```
graph_test(knn) ──► find_gene_modules ──┬─► aggregate_gene_expression + pheatmap   ① 模块 × 分组 热图
       │                               ├─► plot_cells(genes = 模块)                ② 模块基因 UMAP
       │                               └─► 模块 × 伪时间箱 平滑表达热图             ③ 沿轨迹展开（本文补）
       ├──► plot_genes_in_pseudotime ─────────────────────────────────────────────  ④ 表达-伪时间曲线
       └──► graph_test(principal_graph) ──► plot_cells(genes = 分支基因)            ⑤ 分支依赖基因
```

### 🔴 前置硬门槛：`reduce_dim_aux` 为空则 `find_gene_modules` 必崩（非参数问题）

报错：`Error in cds@reduce_dim_aux[[preprocess_method]][["model"]]$svd_v %*% : requires numeric/complex matrix/vector arguments | Calls: find_gene_modules`

源码级根因（`deparse(monocle3::find_gene_modules)` 里写死）：

```r
preprocess_mat <- cds@reduce_dim_aux[[preprocess_method]][["model"]]$svd_v %*%
                  diag(cds@reduce_dim_aux[[preprocess_method]][["model"]]$svd_sdev)
```

对象经多轮 `saveRDS/readRDS`（尤其只注入过 UMAP 的 cds）后 `reduce_dim_aux` 可能是**空 list**、
`reducedDims` 只剩 `"UMAP"` ⇒ `NULL %*%` 直接抛错。**修法 + 必须的回归断言**：

```r
umap_before <- SingleCellExperiment::reducedDims(cds)[["UMAP"]]; pt_before <- pseudotime(cds)
cds <- preprocess_cds(cds, num_dim = 50, method = "PCA")   # 只写 PCA，不覆盖已注入的 UMAP
stopifnot(!is.null(cds@reduce_dim_aux[["PCA"]][["model"]]$svd_v))
stopifnot(all.equal(umap_before, SingleCellExperiment::reducedDims(cds)[["UMAP"]]) == TRUE)
```

⚠️ 诊断时**别猜字段**：monocle3 **1.4.x 的 `cell_data_set` 没有 `preprocess_aux` slot**
（`cds@preprocess_aux` → `no slot of name "preprocess_aux"`）。正确顺序：
`slotNames(cds)` → `names(cds@reduce_dim_aux)` → 逐个看 `$model$svd_v` 的 class/dim → 再 grep 函数源码确认依赖。
实测修复后 `svd_v` 40916×50、`svd_sdev` 长度 50，UMAP 与伪时间**逐元素不变**。

### 🔴 峰值伪时间口径：两种口径互不吻合，且末箱堆积使峰位不可排序

| 口径 | 实测结果（54 模块） | 判读 |
|---|---|---|
| 表达加权平均 `weighted.mean(pt, w = expr)` | 全压在 9.85–11.28（跨度 1.4） | ❌ 区分度丧失，等于没排序 |
| 分箱平均表达 argmax | 跨度 **0.13–20.37** | ⚠️ 跨度大了，但**必须再查峰位分布**（见下），否则同样不可排 |

**两套峰位放一起比（同一 54 模块）**：中位绝对差 **8.641**、Spearman **0.566**（Pearson 0.486）、
52/54 差 >1、50/54 差 >3；极例模块 1 加权 **9.851** vs 分箱 **0.132**（方向相反）。
⇒ 峰位对口径的敏感度**超过它要表达的生物学差异** ⇒ 报告必须写明用的哪种口径；
未做分箱数（20/30/50）敏感性前，峰序只能写"级别 B：仅探索性"，
不得写成"程序顺序"（"增殖→肌节→SASP 的先后"就是这种不能写的句子）。

### 出图粒度与编号语义

- `resolution = 1e-2` 在 9k 量级显著基因上实测切出 **54 个模块**（25–305 基因，中位 162）。
  逐模块出 UMAP + 曲线 = **100+ 张图**，读者无法解读、单张 pdf 5–7 MB。→ 按
  `scale(n_genes) + scale(median_morans_I)` 综合排序**取前 12 个主模块**出图，完整成员表照给。
- **模块编号 = leiden 编号，不表示时间先后**（图注必须写清；编号顺序由聚类决定）。
- ⛔ **先查峰位分布，再谈"先后"**：等频箱 + argmax 实测 54 模块中 **45 个峰位落在第 30 箱（末箱）**、
  51 个落在 bin≥20、只有 1 个在 bin≤10（分布 `{1:1, 17:1, 19:1, 20:2, 25:3, 29:1, 30:45}`）。
  这是**边界堆积伪影**——本 skill 早前版本把它读成"分段爆发、台阶属正常"，**那是错的**：
  末箱堆积说明多数模块的 argmax 被末端细胞密度/箱宽推过去，峰位已丧失排序能力。
  处置：出「两套峰位散点（带 identity 线）+ peak_bin 直方图」诊断图；末箱占比 >50% ⇒
  峰序一律不解读，热图重排只当**视觉分组**（图注写明），不进正文结论。

### 🔴 模块 × 伪时间热图「看不出差异」= 全局轴主导（不是配色、也不是排序 bug）

用户原话（2026-11-18）：「这个图是什么意思？**怎么根据伪时间的排序，怎么没有出现明显的差异呢？**」
先量三件事再动图，否则会把「口径问题」误当成「数据没信号」或「配色不好看」：

| 判据 | 怎么算 | 实测（54 模块 × 30 等频箱） |
|---|---|---|
| ① 全局轴强度 | 行 z-score 后取**每箱跨模块平均 z**，与箱序号求相关 | 由 **−0.31 单调升到 +2.87**，r = **0.83** |
| ② 模块是否各自有时序 | 每模块曲线 vs 全局平均曲线的 Pearson | **中位 0.94，42/54 > 0.80** ⇒ 54 行几乎是同一条线 |
| ③ 峰位是否退化 | 平滑后 argmax 的箱分布 | **45/54（83%）挤在末箱**（见上节边界堆积） |

**关键机制**：`pheatmap(scale="row")` 只做**行内**去均值/除标准差，
**不会去掉所有行共享的那条趋势** ⇒ 每行都"左低右高"，整块图呈均匀渐变
（实测 58% 像素落在近灰色）。所以"看不出差异"是**展示口径**问题：
矩阵里 95% 的变异属于全局轴，模块特异部分被压成一薄层。

**修法：去趋势 + 双栏呈现**

```r
Z  <- t(scale(t(curve)))            # 行 z（原图口径）
g  <- colMeans(Z)                   # 全局轴 = 每箱跨模块平均
Zd <- t(scale(t(Z - g)))            # 去掉共同趋势后再行 z（关键一步）
sm <- function(v) stats::filter(v, rep(1/3, 3), sides = 2)   # 滚动 3 箱平滑
peak <- apply(Zd, 1, function(v) which.max(zoo::na.locf(sm(v), na.rm = FALSE)))
```

实测效果：可用峰位箱 **7 → 14**、峰位真正铺开（bin30:13、bin19:9、bin16:6、bin24:4…）；
但**只有 12/54 个模块**与全局趋势 r < 0.80，能称"模块特异"。

**交付图做成双栏，让"为什么平"本身成为图的内容**（比换配色有用得多）：

- **左栏 A（原始口径）**：标题里直接写数字——"mean z rises −0.31 → +2.87; median r with global = 0.94"，
  用它自证 54 行同向；
- **右栏 B（去趋势后）**：按新峰位排序，每行一个白色小方块标峰位，行标签带 `(peak bin N)`；
- **另配一张折线图**：54 条细灰线 + 一条全局均值粗红线，一眼看出所有线都跟着红线走。
- 同时落盘去趋势峰位表（`*_module_detrended_peak.csv`：原峰位 / 去趋势峰位 / 与全局相关系数 /
  去趋势幅度 / 是否模块特异），正文引用它而不是引用图。

**措辞边界**：去趋势后可以写
「12 个模块具有独立于全局趋势的时间特异性（代表：M6 峰 bin24 r=0.63、M28 bin22 r=0.71、M3 bin16 r=0.51）」；
⛔ **仍不能写"先增殖后肌节"** —— 全局轴（此前已证实与核糖体含量相关，见闸 ⑤）没有从伪时间里移除，
峰序只在"去趋势口径"下成立；要写时序必须先把全局轴本身从伪时间定义中处理掉。

📄 完整数值、代码、双栏版式与验收判据 → `references/pseudotime-module-heatmap-global-axis-detrending.md`

### 用户追问「B 栏（去趋势）能干什么？A 我还能拿去做 GO」怎么答 —— GO 必须分层做

原话（2026-11-18）：「**A 我能理解，我后面还可以把各模块的基因给 GO 富集得到对应的功能信息，B 图能干什么呢？**」
这是去趋势热图最容易被问倒的地方。**不要答「能看出差异」**——要给一条可执行的分层：

| 层 | 用哪栏 | 做什么 | 不这么做的后果 |
|---|---|---|---|
| 第一层 | A 的**全局轴** | 42 个 `corr_with_global ≥ 0.80` 的模块**合并**做 GO → 回答「这条主控轴是什么功能」 | — |
| 第二层 | B 的**模块特异集** | 12 个 `corr_with_global < 0.80` 的模块**分别**做 GO → 回答「偏离主控轴的各是什么功能」 | **直接把 A 的 54 个模块一股脑做 GO ⇒ 绝大多数富集到同一批条目（核糖体/翻译/RNA 加工）**，得到的是细胞整体状态，不是模块身份 |

**清单要直接给出来，不要让用户自己算**（本项目 54 模块实测，来自 `*_module_detrended_peak.csv`）：

| 时序位置 | 模块（去趋势峰箱） |
|---|---|
| 极早期 | M1(bin1)、M4(bin1) |
| 早中期 | M2(bin3) |
| 中期 | M3(bin16)、M14(bin16) |
| 中晚期 | M5(bin19)、M7(bin19)、M28(bin22) |
| 晚期 | M6(bin24) |

⚠️ 12 个 `module_specific` 里只有 **9 个去趋势后峰位落在内部**；M47/M53/M54 虽 `r<0.80`
但峰位仍压在 bin30 边界。**必须把这句说出来**，否则会被当成 12 个等价「特异模块」去各自做 GO。

B 的另外两个用途一并交代：**审稿防御**（问「峰位是不是被全局轴带的」，B + 曲线 vs 全局折线图就是答案）；
**它不是新证据**（同一矩阵的重参数化，不能证明先后因果）。

### 🔴 两个「峰位口径差」数字不要混用（写报告时点名是哪一个）

| 比较对象 | 中位绝对差 | Spearman | 差 >3 的模块 |
|---|---|---|---|
| 表达加权平均 vs 分箱 argmax（**用哪种口径之争**，见上节） | 8.641 | 0.566 | 50/54 |
| **原峰位 vs 去趋势峰位**（**去趋势动了多少**，本节） | **3.50** | **0.460** | **27/54** |

两者回答的是完全不同的问题。同一份报告里同时出现却不点名来源，会被当成自相矛盾。

📄 组别轴顺序「按什么排的」这类问题的判读与验证法 → skill **`matrix-heatmap-geometry`** 铁律 11
（叶序 ≠ 生物学顺序；读 `*_ordered_matrix.csv` 列名作答，不从 PNG/转置版读）

### 稀疏化：模块聚合与峰位一律走稀疏运算

对上千基因的模块 `as.matrix(exprs(cds[gids, ]))` 会稠密化成几百 MB、且逐基因 `weighted.mean` 慢到不可用：

```r
cm  <- Matrix::colMeans(exprs(cds[gids, , drop = FALSE]))     # 每细胞的模块均值
bin <- cut(pt, breaks = unique(quantile(pt, seq(0, 1, length.out = 31))),
           include.lowest = TRUE, labels = FALSE)
curve[k, ] <- tapply(cm, bin, mean)                            # 模块 k × 30 箱
pheatmap(curve, scale = "row", cluster_cols = FALSE, cluster_rows = FALSE)
```

### 两个检验 ≠ 双重验证（9095 vs 8745 是口径差，不是随机性）

- `graph_test(knn)` 与 `graph_test(principal_graph)` 的 top 基因**可能完全重叠**（实测 top10 **10/10 连顺序都一致**：
  MKI67 0.582 / RGR 0.560 / ASPM / TOP2A / SEPTIN4 / AC096577.1 / KANK4 / DIAPH3 / RRM2 / CENPF）。
  高度重叠 ⇒ 同源信号重复，**不能当独立验证**；只能说"未检测到独立的分支增量信号"，
  **不能反推"分支信号不存在"**。
- **机制**：两检验共用同一表达矩阵与同一 Moran's I 统计量，只换邻居图（kNN 图 vs 主图近邻）
  ⇒ top 全同是**预期结果**、不是巧合。可写"两口径一致"，**不可写"互相验证"**。
- ⚠️ **本 skill 早前版本把 9095 / 8745 写成「knn 两次运行、差 4% 属非确定性」——那是错的。**
  四格表自证：`both_sig 8384 + knn_only 711 = 9095`（knn 总数）、`8384 + pgraph_only 361 = 8745`（pgraph 总数）
  ⇒ 两个数字来自**两种邻居图**。判"非确定性"必须先有**同函数、同邻居图、同种子**的两次输出，
  否则会把口径差异误判成随机性、掩盖真问题。

📄 完整配方、诊断脚本、验收数字与日志轮询技巧见 `references/monocle3-driver-genes-and-module-order.md`。

## 结论分级交付（措辞纪律，经 L2×2 + L1 辩论裁决认可）

| 级别 | 写法 | 禁用词 |
|---|---|---|
| **A 保留（限定）** | "伪时间轴主要刻画**本嵌入下**的 X 身份/程序；根端为计算意义上的起点；单连通 ≠ 真实分化轨迹" | 分化起点 / 真实谱系轨迹 / 某诱导某转换 |
| **B 不可判定** | "现有数据不能支持 X 沿该轴发生可下结论的位移：方向在基线、换根、独立降维间不稳定，全族 FDR ≥ 0.11；仅探索性，需 IHC/蛋白或独立队列验证" | "X 诱导 Y 转换"；把未校正 p 写成确认性结论 |
| **C 移出主结论** | "低功效/不可判定，移至补充材料或限制段，不作主张" | 写成"无效应" |

必须一并交付：**未排除混杂清单**（根选择偏倚 / 注入 UMAP 的几何影响 / 单核 vs 单细胞模态 / 年龄性别批次深度未入模型 / 细胞级 FDR 膨胀）+ **最小验证集与失败阈值**（例：配对活检 MYH7/MYH1/MYH2 免疫荧光；≥2 个独立验证不同向 ⇒ 淘汰 B）。

## 环境：monocle3 与 Seurat 装在两个 R 小版本里（跨版本桥接）

内核（平台 execute_r）固定某个 R；monocle3 常只装在**另一个** R 的库里，而那个 R 没有 Seurat。
→ **不要重装包**：① 在 Seurat 那侧导出纯 RDS（counts / meta.data / umap）；② 用另一个 R 的 **Rscript 绝对路径**在 bash 里直调跑 monocle3（`--` 之后给脚本；不要用 `cmd //c '...'` 包装，MSYS 会把参数吃掉、cmd 只起交互 banner，日志文件都不会生成）；③ 伪时间 CSV 回主 R 做统计出图。
可直接复用：`scripts/monocle3_cross_version_bridge.R`（导出 + 构建 + 多根枚举一体）。

**Monocle3 两个必踩的包级坑**：
- ⛔ **不要 `library(igraph)`**（2.0+）：`igraph::clusters()` 遮蔽 `monocle3::clusters()` → `partitions()`/`clusters()` 报 `Must provide a graph object (provided wrong object type)`。需要时写 `igraph::V(pg)` / `igraph::degree(pg)` 前缀。
- `saveRDS(cds)` 的 `does not save annoy or hnsw nearest neighbor indices` 警告可忽略——`order_cells()`（换根）与 `plot_cells()` 都能在回读的 cds 上跑；只有继续 `graph_test()`/`find_gene_modules()` 才需要 `save_monocle_objects()`。
- 这些坑的**方法流程**归 `trajectory-analysis`（该 skill 为人工撰写、暂不可自动改写），故在此并列记录。

## A2（官方自算聚类）路线的批次与分辨率坑（2026-11-17 实测，monocle3 1.4.27）

### 批次变量：先做嵌套诊断，再决定用哪个

用户指定批次变量时（尤其坚持"按 X 校正"），**先跑一行诊断，把数字摆给用户看，再执行**——不要先争论、也不要默默照做：

```r
n_lib  <- length(unique(md$library)); n_samp <- length(unique(md$samplename))
tab    <- table(md$library, md$samplename)
per_lib <- apply(tab, 1, function(v) sum(v > 0))
cat(n_lib, n_samp, median(per_lib), min(per_lib), max(per_lib), "\n")
```

实测结果：`n_library=94`、`n_samplename=47`、**每个 library 只来自 1 个样本**（median=min=max=1）⇒ `library ⊂ sample ⊂ type` **三层完全嵌套**，用 library 做校正等于连生物学条件一起回归。把这条数字报给用户，由他决定，但**照他的决定执行**。

### `align_cds()` 在多水平批次上会直接失败

`align_cds(alignment_group="library")` 与 `align_cds(residual_model_formula_str="~library")` 在 94 个水平（平均约 168 细胞/库）上 MNN 匹配不稳定，实测**两臂结果完全相同**：19 clusters / 8 partitions、单 cluster 内**单样本占比 0.992**（等于按文库切开）。判断指标就用「单样本最大占比」：>0.9 = 没混上，<0.2 = 混匀了。

### 分辨率瓶颈在 PCA 来源，且必须用 2×2 拆开

单看一组对照会误判。实测 2×2（同一套官方下游、同一份数据）：

| PCA 来源 | 无校正 | + harmony | 校正增益 |
|---|---|---|---|
| monocle3 `preprocess_cds(num_dim=50)` | 0.0658 | 0.1002 | +0.034 |
| Seurat PCA(30d) | 0.1903 | **0.4149** | **+0.225** |

→ PCA 来源主效应 **+0.125**、校正主效应 +0.034、**交互项 +0.190**、总增益 +0.349。
**结论只能写成"两者必须配合"**（PCA 提供身份分辨率、校正负责混批），不能写成"瓶颈在 PCA"或"瓶颈在校正"——单因归因会被辩论/审稿直接打回。

### 其它小坑（都会静默或晚爆）

| 坑 | 现象 | 修法 |
|---|---|---|
| 漏跑 `learn_graph()` 就取根 | `principal_graph_aux()` 为空 → 根返回空串 → `order_cells` 报错 / 汇总表 0 行 | 取根前 `stopifnot(!is.null(principal_graph(cds)$UMAP))`；先 `learn_graph` 并存 `cds_graph.rds` |
| `closest_vertex` 直接当顶点名用 | `All provided root_pr_nodes must be present in the principal graph` | `vnames <- igraph::V(principal_graph(cds)$UMAP)$name; vnames[as.integer(idx)]` |
| 伪时间表 `read.csv(row.names=1)` | `duplicate 'row.names' are not allowed`（首列已是数据列） | `read.csv(..., check.names=FALSE)`，再手动 `rownames()<-` |
| Rscript 中 `if (cond) expr` 换行 `else` | `unexpected 'else'` | 一律写成 `if (cond) { ... } else { ... }` |
| `plot_cells(genes=模块全部基因)` | 上千 panel，跑 >17 min 不出图 | 每模块只取前 5 个代表基因（~30 个） |
| `aggregate_gene_expression()` 模块名是纯数字 | data.frame row.names 报错 | 自己按模块基因求 `colMeans` 再按 celltype 聚合；或把模块名加前缀 `M` |
| `pkill -f <脚本名>` | 匹配到自己的 ssh 命令行，把自己杀掉（exit -1） | 用精确 PID `kill -9 <pid>` |
| 集群 `submit` 返回 `exit=124` | 假失败（setsid 已起进程） | 用 `ps -ef \| grep <脚本名>` 核实进程在跑再判成败 |
| `harmony::RunHarmony()` 矩阵输入方向 | 1.2.3 实测**返回已是「细胞×PC」**（`dim`=细胞数×PC，`rownames`=细胞名）；按老文档再转置一次会把所有臂的嵌入全搞反、白跑几十臂 | 投递前先跑 200×20 微探针：`dim(z$Z_corr)` + `head(rownames(z$Z_corr))` + 是否 ⊂ colnames(mat)，确认方向再写主脚本 |
| 外部 PCA 写回 `reducedDims(cds)$PCA` 后的溯源 | 官方 `reduce_dimension` 只断言该 slot 存在、随后整取矩阵（**能跑、零警告**），但 `prev_matrix_id` 记的仍是 preprocess 时那份矩阵指纹 ⇒ 对象自带 provenance **静默失真** | 每臂落 sidecar：PCA 哈希/来源/seed/线程/sessionInfo；措辞只写"下游全部官方函数"，**不写"官方流程"**（裁判硬要求） |
| `library` 层数远多于样本 | 94 个 library / 47 个样本、每 library 只属 1 样本 ⇒ 三层嵌套，用它校正会把条件一并回归 | 先跑嵌套诊断表把数字摆给用户，再照他的决定执行；混批效果用「单 cluster 内单样本最大占比」判（>0.9 没混上，<0.2 混匀） |
| ⛔ `pData(cds)$pseudotime` 取伪时间 | **恒为 NULL**——monocle3 把伪时间存在 `principal_graph_aux[[reduction_method]]$pseudotime`，不在 `pData`。循环全取空 ⇒ `if (length(pt_mat))` 整段被跳过 ⇒ 不存 ordered 对象、不出伪时间图，`plot_cells(color_cells_by="pseudotime")` 报 `No pseudotime for UMAP calculated`（**静默跳过，不是 reduction_method 写错**） | 一律 `pseudotime(cds, reduction_method="UMAP")`；写完立刻断言 `sum(is.finite(pt)) > 0` 再往下。修复后实测覆盖率 0% → **100%（15810/15810）** |
| `exprs(cds)` / 先 `cds[genes,]` 再取表达 | `exprs()` 把 50000×15810 sparse→dense 要 **6 GiB**；`cds[genes,]` 子集后 `exprs(sub)[, ord]` 列数与 `ord` 对不上 → `subscript out of bounds` | 走稀疏槽按行/列切片：`as.matrix(cds@assayData$exprs[genes, ord, drop = FALSE])` |
| 读旧版表取基因列名 | 假设列叫 `gene` 得 `NULL` → 基因数 0 → `hclust` 报 `must have n >= 2 objects to cluster` | 先判别 `gene_id` / `gene_short_name`，并加 `if (length(genes) < 2) stop(...)` 防御 |
| `ComplexHeatmap` 顶注释行数 ≠ 矩阵列数 | `number of observations in top annotation should be as same as ncol of the matrix` → 整图拒渲（PDF 只剩几 KB） | 注释桶数一律取 `ncol(mz)`，不要用独立 `nbins` 参数 |
| 图目录 `ls` 有 PDF 无 PNG | 设备开了但没画（报错被 tryCatch 吞） | 导出后用体积判活：**<5 KB 视为空图**；三格式（PDF/PNG/SVG）齐了才算成功 |
| `find_gene_modules` 报 `requires numeric/complex matrix/vector arguments` | `cds@reduce_dim_aux` 为空（只注入过 UMAP / 多轮 saveRDS 后丢失 PCA model） | `preprocess_cds(num_dim=50)` 重建 + 断言 UMAP/伪时间逐元素不变（见下文驱动基因一节） |
| monocle3 进度条把日志刷爆 | 每个基因/每次迭代刷新一行 `\r` 进度条，50000 基因实测日志涨到 **63 万字符 / 7.8 MB**，`tail` 直接淹掉上下文 | 轮询只用两条：阶段行 `grep -a -E '^ *\[[0-9]{2}:'`；最新进度 `tr '\r' '\n' < log \| grep -E '[0-9]+%, ETA' \| tail -2`。**禁止直接 tail 全文** |
| `aggregate_gene_expression()` 传模块表 | 要求**前两列依次为 `id`, `module`**；顺序错/列名不对会静默算错分组 | 显式 `gene_module_df[, c("id","module")]` |
| 逐模块批量出图跑不完 | 54 模块 × (UMAP + 曲线) ≈ 108 张，单张 32 s、pdf 5–7 MB | 先按 `scale(n_genes)+scale(median_morans_I)` 取前 12 个主模块；其余只留表。中途发现低价值可 `cancel` 掉（按 PID 杀，见上） |

## 交付物清单（跑完一轮轨迹分析应产出）

`results/pseudotime_full.csv`（每细胞：pseudotime + celltype/注释/分组/样本）
`results/pseudotime_root_<name>.csv`（每个根的伪时间，供敏感性复核）
`results/traj_paired_wilcoxon.csv`（供体级配对 + Δ + rank-biserial + p + FDR）
`results/traj_root_sensitivity_paired.csv`（多根 × 细胞类型的 Δ）
`results/traj_typeII_delta_CI.csv`（bootstrap CI）
`results/traj_fixed_FDR_family.csv`（固定家族全部 p/FDR）
`results/traj_cross_embedding_marker_anchoring.csv`（marker 在两轴上的 rho 方向）
`results/trajectory_summary.md`（A/B/C 分级 + 限制声明 + 验证集）
`figures/` 300dpi：轨迹图（细胞类型/伪时间/分组/注释各一）、多根对照图、独立降维对照图、伪时间 × 组小提琴、供体级配对斜率图、效应热图、根敏感性条形图。

📄 完整配方与本次实例数值（示例数据：2000 细胞，RSS/TypeI/TypeII，多供体配对）见 `references/robustness-gates-and-donor-level-stats.md`。
📄 **A2 官方自算聚类**的可跑配方、2×2 归因表、partition×Inf 分层、批次嵌套诊断与措辞边界见 `references/monocle3-official-recompute-and-batch-pitfalls.md`。
📄 **Monocle2 发表级重绘**（图例 8pt 根因、官方热图不透传 fontsize → 空 PDF、自建模块热图与模块表同源、技术基因审计与剔除后对照、分支热图后备、展示类提琴图、`ls("package:monocle")` 图函数枚举）见 `references/monocle2-publication-replot-and-technical-gene-audit.md`。
📄 **模块粒度（`find_gene_modules` 的 `resolution` → leiden 粒度）与 54 模块的二级合并**（去趋势 → ward.D2、K 档无统计最优、「混合块 > 1500 基因」硬判据 + 红像素计数验收、K=16/K=20 实测身份表、`gene_short_name` 等列名坑、方法口径声明）见 `references/monocle3-module-merging-and-granularity.md`。
📄 **monocle2 分支热图三段语义（Pre-branch / Cell fate 1 / Cell fate 2）**：`branch_points` 实测有 4 个（旧版"只有 1 个"的断言已被证伪）、`buildBranchCellDataSet` 定死 fate↔终末 State、热图列是平滑点而非细胞（段宽≠细胞数）、三重证据法（对象/源码/图像颜色定位）、原图叠加标注配方与像素级验收判据 → `references/monocle2-branched-heatmap-segment-semantics.md`。

## ⛔ 收尾强制协议

```
1. rail_review(post)（output_dir 传「一眼能看到本次全部产物的那一层」；组件型会话传 <sid> 根）
   ⚠️ 实测坑：分析产物分放两处时（表在 `results/xxx_tables/`、图在 `figures/xxx/`），传表格目录会得到
   **`figure_count=0` → passed=false「未生成任何图片」**，尽管 18 张图都在——它只扫 output_dir 这一层。
   判据：先想「哪一层同时看得到图和表」，传错就换目录重跑一次，不要归因成"图真的没生成"。
2. debate_analysis —— 结论合成前必辩（本次经 L1 设计 + L2 结论 + L2 定稿三轮）
   辩论前先 search_papers 拿真实 PMID/DOI；裁决的 recommended_params / next_actions / blocks
   要逐条落地（补跑敏感性），裁决未完成前不得把效应写进主结论
3. skill_evolution(record_run)（脚本 + 参数 + 结果摘要）
4. 更新 task_plan.md（Phase 状态 + 显式产出路径）
5. 汇报时主动问：本次脚本要沉淀吗
```

> ⚠️ 与 `enrichment-conclusion-validation`（DEG→GO/KEGG 结论定稿前四项验证）是同一族思路的**不同模态版本**：那本管富集结论，"轴是不是真的"这类轨迹结论归本 skill；两者都由"结论验证"这一族派生，供 curator 后续合并考虑。