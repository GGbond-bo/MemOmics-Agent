# Monocle3 驱动基因五件套 + 模块排序口径（实测配方）

来源：2026-11-18，人示例组织 MuSC scRNA-seq，15810 细胞 × 50000 基因，monocle3 1.4.27 / R 4.4.1，
集群 node1（无调度器，setsid 后台），复用既有 Seurat Harmony-UMAP（未重算降维）。

---

## 0. 初诊：为什么"只有 UMAP 和箱线图"

先按图的内容分类清点，而不是看数量：

| 已有图 | 内容 | 类别 |
|---|---|---|
| cluster / partition / pseudotime / by-annotation / by-type | 给**细胞**上色 | 轨迹结构 |
| pseudotime by celltype / by condition / by group3 | 分组箱线图 | 统计 |
| — | 给**基因**说话 | **全缺** |

官方 `differential` 页链条（graph_test **之后**还有四步）：
`graph_test` → `find_gene_modules` → `aggregate_gene_expression` + `pheatmap` →
`plot_cells(genes=模块)` → `plot_genes_in_pseudotime` → `graph_test(principal_graph)`。

---

## 1. 崩溃点：`reduce_dim_aux` 为空

```
Error in cds@reduce_dim_aux[[preprocess_method]][["model"]]$svd_v %*%  :
  requires numeric/complex matrix/vector arguments
Calls: find_gene_modules
```

### 诊断（不要猜字段名）

monocle3 1.4.x 的 `cell_data_set` **没有 `preprocess_aux` slot**，直接 `cds@preprocess_aux` 会得到
`no slot of name "preprocess_aux" for this object of class "cell_data_set"`。

```r
cat("slots:\n"); print(slotNames(cds))
cat("reduce_dim_aux:\n"); print(names(cds@reduce_dim_aux))       # 实测：NULL（空 list）
for (nm in names(cds@reduce_dim_aux)) {
  m <- cds@reduce_dim_aux[[nm]]$model
  cat("--", nm, "model:", paste(names(m), collapse=", "), "\n")
  if (is.null(m$svd_v)) cat("   svd_v NULL\n") else
    cat("   svd_v", paste(class(m$svd_v), collapse="/"),
        paste(dim(m$svd_v), collapse=" x "), is.numeric(m$svd_v), "\n")
}
print(names(SingleCellExperiment::reducedDims(cds)))            # 实测：只有 "UMAP"

## 再确认依赖字段
src <- deparse(monocle3::find_gene_modules)
cat(grep("reduce_dim_aux|svd_v|preprocess", src, value = TRUE), sep = "\n")
```

实测输出关键行：

```r
preprocess_mat <- cds@reduce_dim_aux[[preprocess_method]][["model"]]$svd_v %*%
    diag(cds@reduce_dim_aux[[preprocess_method]][["model"]]$svd_sdev)
```

### 修复（带回归断言，防止悄悄改动主图拓扑）

```r
umap_before <- SingleCellExperiment::reducedDims(cds)[["UMAP"]]
pt_before   <- pseudotime(cds, reduction_method = "UMAP")
cds <- preprocess_cds(cds, num_dim = 50, method = "PCA", verbose = FALSE)
m <- cds@reduce_dim_aux[["PCA"]][["model"]]
stopifnot(!is.null(m$svd_v), !is.null(m$svd_sdev))
stopifnot(all.equal(umap_before, SingleCellExperiment::reducedDims(cds)[["UMAP"]]) == TRUE)
stopifnot(all.equal(pt_before, pseudotime(cds, reduction_method = "UMAP")) == TRUE)
```

实测：耗时 2 min，`svd_v` 40916 × 50（40916 < 50000：preprocess 只用通过表达的基因建 PCA），
`svd_sdev` 长度 50，UMAP / 伪时间 / principal graph(191 边) 全部不变。
**注意**：`find_gene_modules` 会取 `preprocess_mat[intersect(rownames(cds), row.names(preprocess_mat)), ]`，
未被 PCA 用到的基因会被静默丢弃——报告模块基因总数时会比显著基因数略少，属正常。

修复后落一张**完整性审计表**（比口头断言可靠，辩论/审稿都要）：
`UMAP_identical=1 / pseudotime_identical=1 / PT_finite=15810 / n_genes_svd_v=40916 / principal_graph_edges=191`。

---

## 2. 五件套可跑骨架

```r
## ① 模块
pr_deg_ids <- rownames(subset(gt_knn, q_value < 0.05))
gene_module_df <- find_gene_modules(cds[pr_deg_ids, ], resolution = 1e-2,
                                    random_seed = 20261118, verbose = FALSE)
names(gene_module_df)[1:2] <- c("id", "module")     # 顺序必须 id, module

## ② 模块 × 分组 聚合热图
cg  <- tibble::tibble(cell = colnames(cds),
                      cell_group = as.character(colData(cds)$annotation_L3))
agg <- aggregate_gene_expression(cds, gene_module_df[, c("id", "module")], cg)
rownames(agg) <- stringr::str_c("Module ", rownames(agg))
pheatmap::pheatmap(agg, scale = "column", clustering_method = "ward.D2",
                   color = colorRampPalette(c("#2166AC", "white", "#B2182B"))(100))

## ③ 模块 × 伪时间箱（官方无现成函数）
cm  <- Matrix::colMeans(exprs(cds[gids, , drop = FALSE]))
curve[k, ] <- tapply(cm, bin, mean)
pheatmap(curve, scale = "row", cluster_cols = FALSE, cluster_rows = FALSE)

## ④ 表达-伪时间曲线（多基因返回 facet）
plot_genes_in_pseudotime(cds[g, ], color_cells_by = "annotation_L3", min_expr = 0.5,
                         cell_size = 0.6,
                         trend_formula = "~ splines::ns(pseudotime, df = 3)")

## ⑤ 分支依赖基因
gt_pg <- graph_test(cds, neighbor_graph = "principal_graph", cores = 8)
br <- intersect(head(gt_pg$gene_id[gt_pg$q_value < 0.05], 9), rownames(cds))
plot_cells(cds, genes = br, label_branch_points = TRUE, label_leaves = FALSE)
```

耗时实测（144 核节点，cores = 8）：`graph_test(knn)` 30.6 min；`graph_test(principal_graph)` 29.3 min；
`find_gene_modules` 0.9 min；两张 pheatmap 各约 7 s；模块 UMAP 每张约 15 s；曲线每张约 32 s。

---

## 3. 峰值伪时间：两种口径互不吻合 + 末箱堆积（本节早前判读已更正）

| 口径 | 实现 | 54 模块峰位分布 |
|---|---|---|
| 表达加权平均 | `weighted.mean(pt, w = expr_of_gene)` | 全落在 **9.85–11.28**（跨度 1.4），排序失效 |
| 分箱 argmax | 30 个分位箱的模块平均表达取最大箱 | **0.13–20.37**（跨度 20.2） |

分位箱切法：

```r
bin <- cut(pt, breaks = unique(quantile(pt, seq(0, 1, length.out = 31))),
           include.lowest = TRUE, labels = FALSE)
bin_mid <- tapply(pt, bin, median)       # 实测每箱中位 527 细胞
peak_bin <- which.max(tapply(Matrix::colMeans(exprs(cds[gids, , drop = FALSE])), bin, mean))
```

### 🔴 两者差得比要表达的生物学差异还大

| 指标 | 实测（54 模块） |
|---|---|
| 中位绝对差 | **8.641** 个伪时间单位 |
| Spearman（两口径峰位） | **0.566**（Pearson 0.486） |
| 差 >1 / 差 >3 的模块数 | 52 / 50 |
| 极例 | 模块 1：加权 **9.851** vs 分箱 **0.132**（方向相反） |

### 🔴 末箱堆积：峰位不具备排序能力

完整频数表（54 模块）：`bin 1:1 / 17:1 / 19:1 / 20:2 / 25:3 / 29:1 / 30:45`。

早前版本把这读成"峰位只占少数箱 ⇒ 程序分段爆发、台阶属正常"——**判错了**。真实情况是
**45/54 落在末箱（bin 30）**、51/54 落在 bin≥20、只有 1 个在 bin≤10，属**边界堆积伪影**：
等频箱 + argmax 在末端把绝大多数模块的最大值推到最后一箱（晚期细胞密度 + 箱宽共同作用）。
⇒ 峰位**不能用来排程序先后**；热图按峰位重排只能当**视觉分组**，图注要写明。

审计图规格（本会话产出 `M3_21_peak_definition_audit.png/pdf`，双面板）：

- **A**：两套峰位散点 + `identity` 虚线；点大小 ∝ `n_genes`、颜色 ∝ `median_morans_I`；
  标题内嵌 `median |Δ|` 与 Spearman ρ。
- **B**：`peak_bin` 直方图（1–30），末箱染红并 `annotate("boundary artefact")`。

判据：**末箱占比 >50% ⇒ 峰序一律不解读**，正文只能写"模块各自富集某程序"。

---

## 4. 模块粒度与主模块挑选

- `resolution = 1e-2` → **54 个模块**，25–305 基因，中位 162，合计 9095（= 全部显著基因，未丢）。
- 模块内 `median_morans_I` 仅 **0.0063–0.0483**（中位 **0.0113**，23/54 低于 0.01）：
  大量弱轨迹基因被纳入，故不能只按模块大小选。
- 挑选公式：`score = scale(n_genes) + scale(median_morans_I)`，取前 12。

实测 12 主模块的生物学身份（可直接作图注）：

| 模块 | 程序 | top 基因 | 峰位 PT |
|---|---|---|---|
| M52 / M53 / M38 | 增殖 | TOP2A·DIAPH3·RRM2·ANLN / MKI67·ASPM·CENPF·KIF20A / E2F7·DTL·CENPK | 13.05 / 13.72 / 11.89 |
| M50 / M32 | 肌节结构 | CKM·TPM2·TCAP·MYL1·DES / TTN·TRDN·FILIP1L | 12.88 / 11.65 |
| M14 | SASP–纤维化 | APOE·CST3·DLK1·S100A4·S100A6·TIMP1·COL3A1·TAGLN | 11.08 |
| M36 | 核糖体/翻译 | RPL37A·RPL10·RPL41·EEF1A1 | 11.86 |

⚠️ 上表只能写「模块各自富集某程序」，**不能写「先增殖后肌节」的时序**——见第 3 节：峰位两口径
互不吻合且末箱堆积，模块稳健性也未做 resolution/seed 扰动（属结论级别 B）。

---

## 5. 双检验重叠：不是独立验证（差异来源已更正）

| 观察 | 数值 | 含义 |
|---|---|---|
| `graph_test(knn)` 显著数 | **9095** / 50000 | kNN 邻居图口径 |
| `graph_test(principal_graph)` 显著数 | **8745** / 50000 | 主图口径 |
| 两法 top10 是否相同 | **完全相同 10/10，连顺序都一致**（MKI67 0.582 / RGR 0.560 / ASPM / TOP2A / SEPTIN4 / AC096577.1 / KANK4 / DIAPH3 / RRM2 / CENPF） | 同源信号重复，**不是两次独立验证** |
| Moran's I 中位（全基因 / 显著基因） | knn 2.87e-4 / 1.06e-2；pgraph 1.98e-4 / 1.12e-2 | 效应整体偏弱 |
| 四格对照 | both_sig 8384 / knn_only 711 / pgraph_only 361 / neither 41771 | 分支特异增量仅 361 个 |

⚠️ **本节早前版本把 9095 与 8745 写成「knn 两次运行、差 4% 属非确定性」——这是错的。**
四格表自证：`8384 + 711 = 9095`（knn 总数）、`8384 + 361 = 8745`（pgraph 总数）
⇒ 两个数字来自**两种邻居图**，不是同一口径的两次运行。
判"非确定性"必须先有**同函数、同邻居图、同种子**的两次输出；把口径差异误判成随机性会掩盖真问题。

**机制**：两检验共用同一表达矩阵与同一 Moran's I 统计量，只换邻居图 ⇒ top 全同是预期结果、不是巧合。
结论措辞：可写「两口径一致，未检测到独立于整体轨迹的分支增量信号」，
**不可写「互相验证」**，更**不可写「分支信号不存在」**。

---

## 6. 集群执行与产物验收

### 日志轮询（进度条会把日志刷到 7.8 MB）

```bash
# 阶段行（自己的 cat/say 输出）
grep -a -E '^ *\[[0-9]{2}:' log/job.log | tail -15
# 最新一条进度（进度条用 \r 覆盖，先转行再取最后一条）
tr '\r' '\n' < log/job.log | grep -E '[0-9]+, ETA' | tail -2
# 错误
grep -a -i -E "error|halted|Execution halted" log/job.log | tail -5
# 存活（注意 grep -c "[m]onocle3" 的括号技巧，避免匹配到自己）
ps -ef | grep -c "[m]onocle3_v7"
```

### 验收（不靠肉眼看）

```python
from PIL import Image
im = Image.open(p).convert("RGB")
cols = im.getcolors(maxcolors=1_000_000)
print(im.size, len(cols), max(c[0] for c in cols) / (im.width * im.height))
```

判据：`distinct_colors` 数百以上、dominant < ~95%（散点图白底可到 91%）；单色或 <5 KB = 空图。
实测六张核心图：356–63266 色，全部通过；审计图 3430×1367 / 3519 色。

### 产物回收

`pull` 目录时会多套一层（`figures/figures/`）；`local_path` 必须是**已存在目录**。
整理时只 `shutil.move`、**不要 `os.rmdir`**（平台静态检查会把 `rmdir/rmtree` 判为删除操作而整体拒绝执行，
连同一调用里的 move 一起不生效）。

---

## 7. 辩论要求"把事实登记成 evidence_items"时怎么做

辩论裁决常给一条待办：把上下文里的可核对事实逐条登记成 `evidence_items`。做法（2026-11-18 实测，
10 条证据 + 4 条假设裁决，JSON/Markdown 双落盘，回读校验）：

```python
def ev(eid, claim, value, source, locator, verification, *, supports, against, limitations):
    return dict(evidence_id=eid, claim=claim, value=value, source=source, locator=locator,
                verification=verification, supports=supports, against=against, limitations=limitations)
```

**每个字段都要能追到文件**：`source` = csv 名，`locator` = 具体列/行数/算法（"列 q_value<0.05 行计数"
「54 行全量统计」「按 module 内连接 54 行后算差值」），`verification` = `verified_against_file`。
`against` 字段是全篇最有价值的部分——**必须写"这条证据反对了什么结论"**，不能留空。

结构：

```jsonc
{ "topic": "...", "generated_at": "...", "n_items": 10,
  "hypotheses": [ { "hypothesis_id": "H1", "text": "...",
                    "status": "unresolved|refuted|supported_weak", "reason": "依据 E05/E06" } ],
  "evidence_items": [ ... ],
  "missing_evidence": [ "...7 条..." ] }
```

本次 4 条假设的裁决形态（可作模板）：

| 假设 | 状态 | 决定性证据 |
|---|---|---|
| 程序先后（增殖→肌节→SASP） | `unresolved` | E05/E06/E07：峰位两口径差 8.64、末箱堆积 45/54、曲线相对波动中位仅 1.378 |
| 54 模块稳定可复现 | `unresolved` | E01 单一 resolution；E04 中位 I 0.0113、23/54<0.01 |
| 双检验互相独立验证 | `refuted` | E03 top10 10/10 全同 + 共用同一表达矩阵与 Moran's I |
| 增殖基因强非随机表达 | `supported_weak` | E02/E03 两口径一致指向；top 基因 I 0.38–0.58 |

收尾两句必须写进 md：**可陈述**（哪些数字站得住）、**不可陈述**（哪些句子不能写）。
`missing_evidence` 要写成"可执行的下一项分析"（分辨率扫描→ARI/Jaccard、分箱数 20/30/50 + bootstrap CI、
重叠零分布、根方向混杂），不要写"证据不足"。

### 写这类脚本的两个工程坑（本次各踩一次）

- ⛔ **Python 关键字参数名不能含点**：`dict(n_below_0.01=23)` / `modules_below_0.01=23` →
  `SyntaxError: invalid syntax. Perhaps you forgot a comma?`（报错行还指在别处，极易误判）。
  改成 `n_below_001` / `modules_below_001`。
- ⛔ **长参数表的 helper 用位置传参会静默错位**：`ev()` 有 9 个位置参数时，漏写一个 `locator`
  不会立刻报错，而是把 `supports/against/limitations` 整体前移，最后报
  `TypeError: ev() missing 1 required positional argument: 'limitations'`——错在第一个漏项、报在末尾。
  → 三个列表参数一律用**关键字**（`supports=[...], against=[...], limitations=[...]`），
  长度不合立刻暴露。