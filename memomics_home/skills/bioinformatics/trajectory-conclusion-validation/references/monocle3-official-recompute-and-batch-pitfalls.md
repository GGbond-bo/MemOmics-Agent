# Monocle3 A2「官方自算聚类」配方与实测数字

> 来源：2026-11-17/18 会话（human skeletal muscle MuSC，15810 细胞 × 50000 基因，多样本 / 多供体 / 6 组，
> 批次变量 `library`；monocle3 1.4.27 + harmony 1.2.3；集群 SGE，112 核 / 503 GB）。
> 用户诉求原话：「让 monocle3 官方流程自己算聚类」「一定要官方流程」「校正按照 library」。

---

## 1. A2 完整可跑配方（下游全部官方函数）

```r
suppressPackageStartupMessages({ library(monocle3); library(Seurat) })

# 1) Seurat 对象 → 取它已算好的高信息量降维（harmony / PCA）
musc <- readRDS(IN)
harm <- Embeddings(musc, "harmony")          # 或 Embeddings(musc, "pca")[, 1:30]

# 2) 官方建 CDS + 跑 preprocess_cds 拿 Size_Factor（graph_test 依赖）
cts <- GetAssayData(musc, assay = "RNA", layer = "counts")
gm  <- data.frame(gene_short_name = rownames(cts), row.names = rownames(cts))
cds <- new_cell_data_set(cts, cell_metadata = musc@meta.data, gene_metadata = gm)
cds <- preprocess_cds(cds, num_dim = 50, norm_method = "log")

# 3) ★ 关键：把外部高信息量 PCA 写回，之后全部走官方函数
reducedDims(cds)$PCA <- harm[colnames(cds), , drop = FALSE]

# 4) 官方降维 + 官方聚类（不要跳！用户要的就是这一步）
cds <- reduce_dimension(cds, umap.n_neighbors = 15, umap.min_dist = 0.1, cores = 8)
cds <- cluster_cells(cds, reduction_method = "UMAP")   # 官方默认 leiden k=20

# 5) ★ 单连通主图（解决 partition 造成的 Inf）
cds <- learn_graph(cds, use_partition = FALSE, close_loop = TRUE)

# 6) 取根：序号 → 顶点名映射（不映射必报错）
prj    <- principal_graph_aux(cds)$UMAP$pr_graph_cell_proj_closest_vertex
vnames <- igraph::V(principal_graph(cds)$UMAP)$name        # "Y_1".."Y_401"
node_name <- function(idx) vnames[as.integer(idx)]
qd     <- intersect(c("PAX7","MEGF10","CALCR","CXCL14","IGFBP5","SPARCL1","DLK1"), rownames(cds))
score  <- Matrix::colMeans(as.matrix(normalized_counts(cds)[qd, , drop = FALSE]))
top    <- names(sort(score, decreasing = TRUE))[1:ceiling(0.02 * ncol(cds))]
root   <- node_name(names(sort(table(prj[top, 1]), decreasing = TRUE))[1])

cds <- order_cells(cds, root_pr_nodes = root)

# 7) 覆盖率先查，再谈结论（闸 ⓪）
pt <- pseudotime(cds); cat(sum(is.finite(pt)), "/", length(pt), "\n")   # 要 15810/15810

# 8) 官方基因分析
gt  <- graph_test(cds, neighbor_graph = "principal_graph", cores = 16)
mod <- find_gene_modules(cds[rownames(gt)[gt$q_value < 0.05], ], resolution = 1e-2, cores = 16)
```

**成本实测（15810 细胞）**：`preprocess_cds` 91 s；写回 PCA 后 `reduce_dimension` 42 s；`cluster_cells` 13 s；
`learn_graph(use_partition=FALSE)` ~90 s（401 节点 / 409 边）；`order_cells` 0.2–0.4 s/根；
`graph_test(cores=16)` 16.25 min；`find_gene_modules` 54 s。

---

## 2. 2×2 归因（说清提升来自哪里，禁止单因结论）

| PCA 来源 | 未校正 | + harmony | 校正增益 |
|---|---|---|---|
| monocle3 `preprocess_cds(num_dim=50)` | 0.0658 | 0.1002 | +0.034 |
| Seurat PCA(30d) | 0.1903 | **0.4149** | **+0.225** |

- PCA 来源主效应 **+0.1245**；校正主效应 +0.0344（Seurat PCA 上 +0.2246）；**交互项 +0.1902**；总增益 +0.3491
- 判读：**两者必须配合**。PCA 提供细胞身份分辨率，harmony 负责混批
- 「单样本最大占比」是混批指标：未校正 0.915–0.992（按样本/库切开）→ 校正后 0.159–0.171

⚠️ `preprocess_cds(num_dim=500)` 在 50000×15810 上单步 >30 min（14 min 时仍在第一步），**不要靠拉大 num_dim 换分辨率**。

---

## 3. ⛔ partition × Inf 审计（A2 必须先过这一关）

`use_partition=TRUE`（默认）实测得到 3 partitions，根只落在 partition 1：

| 分层 | 无伪时间比例 |
|---|---|
| partition 2 (n=1365) / partition 3 (n=287) | **100% / 100%** |
| partition 1 (n=14158) | 0% |
| **dMuSC (271)** | **100%** |
| **lpMuSC (266)** | **100%** |
| **CCND2+MuSC (1061)** | **94.7%** |
| cluster1 / cluster2 / cluster3 | 1.2% / 0.4% / 0.8% |

⇒ **缺失完全非随机，恰好是全部终末亚群被整类排除**，"谁在末端"的排序结论直接作废。
⇒ 换 `learn_graph(use_partition=FALSE)` 后 15810/15810 有效、Inf=0，终末群归位：

| | 中位伪时间（单连通图，全局静息根） |
|---|---|
| cluster1 | 6.05（最靠根） |
| cluster2 | 7.87 |
| cluster3 | 12.49 |
| lpMuSC | 14.98 |
| CCND2+MuSC | 19.65 |
| **dMuSC** | **22.40（终端）** |
| 分组 | GrpB_Post 7.37 ≈ GrpC_Post 7.54 ≈ GrpB_Pre 7.59 ≈ GrpC_Pre 8.02 < GrpA_Post 10.90 ≈ GrpA_Pre 10.94 |

**⛔ 不要用「每个 partition 各自定根」补救**：实测把 lpMuSC 变成根（中位 1.19）、dMuSC 3.81，
是"每区一个起点"造成的假象；各 partition 起点不同 ⇒ 伪时间不可跨区比较。

---

## 4. 批次变量嵌套诊断（先给数字，再照用户决定执行）

```
n_library = 94 / n_samplename = 47 / n_type = 6
median=min=max samples-per-library = 1
⇒ library ⊂ sample ⊂ type（三层完全嵌套）
```

`align_cds(alignment_group="library")` 与 `align_cds(residual_model_formula_str="~library")`
在 94 水平（~168 细胞/库）上结果**完全相同**：19 clusters / 8 partitions、单样本最大占比 **0.992**、ARI(注释) 0.0658。
判据速记：**单样本最大占比 >0.9 = 没混上**。

---

## 5. 方向性结论的表述边界（辩论裁决要求）

- 三根（静息锚定 / GrpA_Pre / GrpC_Post）Spearman 实测 **0.640 / 0.684 / 0.989（全正）**，
  相比早期版本 −0.63 的翻转已是明显改善；但裁判仍判「**只支持趋势，不支持强方向结论**」
- ⛔ **不得声称"全程 Monocle3 官方流程"**——"把外部 PCA 写回 `reducedDims$PCA`"这一步缺官方文档依据；
  准确措辞是「下游全部官方函数（reduce_dimension / cluster_cells / learn_graph / order_cells / graph_test / find_gene_modules）」
- 定稿前仍需补：随机批次标签置换零分布、根置换 bootstrap、注释是否与降维同源（避免 ARI 循环论证）