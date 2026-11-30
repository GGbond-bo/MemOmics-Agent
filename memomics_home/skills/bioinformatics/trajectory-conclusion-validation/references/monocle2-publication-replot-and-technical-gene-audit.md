# Monocle2 发表级重绘 + 伪时间基因列表技术混杂审计

2026-11-18 实战配方（human / example_tissue / 15810 细胞 × 50000 基因，monocle 2.30.1，R 4.3.3）。
背景：用户原话「monocle2 的结果也不是很好，很多图的 legend 太小了，根本看不到」
+「M2_05_heatmap_top50_pseudotime 这里的 1，2，3，4 是什么？」。

---

## 0. 前置：环境别选错（一次白跑就是这么来的）

两套 monocle 分属不同 conda env，投错 env 会在 1 秒内 `library()` 失败：

| env | 有 | 用途 |
|---|---|---|
| `envs/R4.3.3` | monocle **2.30.1**、pheatmap 1.0.12、Seurat 5.3.0 | 所有 monocle2 重绘 |
| `envs/R4.41` | monocle3 **1.4.27**、Seurat 5.3.0（**无 monocle**） | monocle3 |

投递前先确认（比看文档快）：
```bash
for E in R4.3.3 R4.41; do
  $ROOTS/envs/$E/bin/Rscript -e 'for (p in c("monocle","monocle3","pheatmap")) cat(p, tryCatch(as.character(packageVersion(p)), error=function(e) "MISSING"), "\n")'
done
```

## 1. 枚举「这个版本到底有哪些图函数」

不要凭记忆列官方图集。用已安装包的真实导出列表（比文档准，且直接决定"能画什么"）：

```r
grep("^(plot_|BEAM|differentialGeneTest)", ls("package:monocle"), value = TRUE)
grep("^plot_", ls("package:monocle3"), value = TRUE)
```

monocle **2.30.1** 实得 19 个：
`BEAM, differentialGeneTest, plot_cell_clusters, plot_cell_trajectory, plot_clusters,
plot_complex_cell_trajectory, plot_genes_branched_heatmap, plot_genes_branched_pseudotime,
plot_genes_in_pseudotime, plot_genes_jitter, plot_genes_positive_cells, plot_genes_violin,
plot_multiple_branches_heatmap, plot_multiple_branches_pseudotime, plot_ordering_genes,
plot_pc_variance_explained, plot_pseudotime_heatmap, plot_rho_delta, plot_spanning_tree`

→ **注意 `plot_cell_branches` 不在其中**（2.30.1 无此函数，调用报 `could not find function`）。
`plot_multiple_branches_*` 需要 >1 个分支点；DDRTree 单分支点时 `nrow(branch_points)` 可为空 ⇒ 不适用，不是漏做。

monocle3 **1.4.27** 实得 11 个：
`plot_cells, plot_cells_3d, plot_cells_per_sample_and_perturbation, plot_genes_by_group,
plot_genes_hybrid, plot_genes_in_pseudotime, plot_genes_violin, plot_mito_umi_per_cell,
plot_pc_variance_explained, plot_percent_cells_positive, plot_umi_per_cell,
plot_umi_per_cell_and_perturbation`

官方文档图集可用 `curl + sed 去标签 + grep 函数名计数` 交叉核对（monocle3 有效页：
`/docs/clustering/`、`/docs/trajectories/`、`/docs/differential/`、`/docs/projection/`；
`/docs/starting/`、`/docs/gene_modules/` 会返回空，改用导航页 `/docs/trajectories/` 提取全部 href）。

## 2. 图例放大：拿到 ggplot 对象后追加 theme

```r
big_legend <- function(lsize = 14, tsize = 15, keysize = 0.85) {
  theme(
    legend.text       = element_text(size = lsize),
    legend.title      = element_text(size = tsize, face = "bold"),
    legend.key.width  = unit(keysize, "cm"),
    legend.key.height = unit(keysize, "cm"),
    legend.spacing.y  = unit(0.25, "cm"),
    legend.background = element_rect(fill = "white", colour = NA),
    axis.text  = element_text(size = 11),
    axis.title = element_text(size = 13),
    plot.title = element_text(size = 15, face = "bold")
  )
}
# 轨迹图 / plot_genes_in_pseudotime / plot_genes_branched_pseudotime 都适用
p <- plot_cell_trajectory(cds, color_by = "State", cell_size = 0.7,
                          show_branch_points = TRUE) + big_legend()
```

导出规格：PDF（`useDingbats = FALSE`）+ PNG `res = 300` `type = "cairo"`；画布按图型给
（轨迹 8.5×7、分面 14×8、热图 13×13）。**每张图 tryCatch 并在成功后写 manifest**，
因为官方热图函数会"成功返回但画布空白"，只有核对文件大小才发现。

## 3. 热图必须自建：官方函数不透传字号

实测报错：
```
Error in ... : unused arguments (fontsize = 14, fontsize_row = 9)
```
后果：设备已打开、什么都没画 → PDF 约 3611 字节且**没有对应 PNG**。
判别式：**有 PDF 无 PNG，且 PDF < 5 KB ⇒ 空图**，不能当交付物。

自建版算法与 `monocle::plot_pseudotime_heatmap` 一致，且**图与模块表同源 ⇒ 编号必然一致**：

```r
make_modules <- function(cds, genes, k = 4) {
  sub <- cds[genes, ]; spd <- pData(sub)
  exprs <- genSmoothCurves(sub, cores = 1,
             trend_formula = "~sm.ns(Pseudotime, df=3)",
             relative_expr = FALSE,
             new_data = data.frame(Pseudotime = spd$Pseudotime))
  exprs <- log10(exprs)
  sdv <- apply(exprs, 1, sd, na.rm = TRUE); sdv[!is.finite(sdv) | sdv == 0] <- 1
  exprs <- (exprs - rowMeans(exprs, na.rm = TRUE)) / sdv   # 行 z-score
  exprs[exprs >  3] <-  3                                   # 截断 ±3（同官方 scale_max/min）
  exprs[exprs < -3] <- -3
  exprs[is.na(exprs)] <- 0
  ord <- order(spd$Pseudotime); exprs <- exprs[, ord, drop = FALSE]   # ★ 列按伪时间排序
  hc  <- hclust(dist(exprs), method = "ward.D2")            # 同官方 hclust_method
  list(exprs = exprs, hc = hc, cl = cutree(hc, k = k),
       pt = spd$Pseudotime[ord], ct = spd[[ct_col]][ord])
}

pheatmap::pheatmap(mr$exprs,
  cluster_cols = FALSE, cluster_rows = mr$hc, cutree_rows = k,
  annotation_row = ann_row,            # data.frame(Module = factor(cl))
  annotation_col = ann_col,            # data.frame(CellType = factor(...))
  show_rownames = TRUE, show_colnames = FALSE,   # ★ 1 万多列必须关列名
  fontsize = 15, fontsize_row = 9,
  color = colorRampPalette(c("#2166AC","#F7F7F7","#B2182B"))(100),
  main = "Top-50 pseudotime genes | 1-4 = gene co-expression modules\n(...; columns ordered by pseudotime)")
```

**基因名**：`fData(cds)$gene_short_name` 可能整列 NA → 退回 `gene_id`：
```r
gn <- fData(cds)$gene_short_name
if (is.null(gn)) gn <- rownames(fData(cds))
disp_name <- function(ids) { v <- as.character(gn[ids]); v[is.na(v)|v==""] <- ids[is.na(v)|v==""]; v }
```

## 4. 模块表（回答"1/2/3/4 是什么"的必备交付物）

`<tag>_module_genes.csv`：`gene_id, gene_short_name, module, peak_pseudotime`
（`peak_pseudotime` = 该基因平滑曲线 argmax 对应的伪时间）

`<tag>_module_summary.csv`：`module, n_gene, median_peak_pseudotime, genes_by_peak`

实战输出（全部 top50，含技术基因）：

| module | n_gene | median peak PT | 主要成员 |
|---|---|---|---|
| 1 | **39** | **18.272（=最大值）** | RPL22/RPL11/RPS8/RPL5、ATP5MC3/ATP5ME/COX5B/COX7C/UQCRQ、S100A4/A6/A10、TMSB10、PTMA |
| 2 | 2 | 5.521 | KAZN, SNED1 |
| 3 | 8 | 16.402 | SPARCL1, IGFBP5, TXNIP, GLUL, SLC25A4, CXCL14 |
| 4 | 1 | 0 | AC099066.2 |

→ 39/2/8/1 的严重失衡本身就是"这个图不适合当主图"的信号。

## 5. 技术基因审计 + 剔除后对照（闸 ⑤ 的可跑实现）

技术基因正则（R，注意 `^RP[SL][0-9]` 才抓核糖体蛋白、不误伤 `RPSA` 之外的真基因前先核对）：
```r
tech_pat <- "^(RP[SL][0-9]|RP[SL]P|MRP[SL]|MT-|MTRNR|HB[AB][0-9]|MALAT1|NEAT1|XIST|EEF1|EEF2|ATP5[A-Z0-9]|COX[0-9]|NDUF|UQCR|SDH[A-D]|TMSB[0-9]|PTMA|BTF3|S100A)"
sum(grepl(tech_pat, top50))                      # 实测 34 / 50
cor(pd$Pseudotime, pd$pct_counts_ribo, method = "spearman")   # 实测 0.826
```

**必须同时交付的 4 件**：
1. `top50_flags.csv`（每个基因是否技术基因）
2. `D_pseudotime_vs_ribosomal`（散点 + LOESS，副标题写 rho 与 n）
3. `B_top50_noTech_*`（同 k=4、同 ward.D2，剔除后重算）＋ `A_top50_all_*` 并列
4. `C_module_curves_all_vs_clean`（两套模块均值曲线 2 行 × 4 列对照）

**剔除后结构大变即证明原模块由技术变异主导**：A = 39/2/8/1（peak 18.272/5.521/16.402/0）
→ B = 2/18/26/4（peak 5.521/18.272/18.272/0）。
B 版出现 `ACTA1, MYL1, TNNC1, TNNI2, TPM2, SLN, CRYAB, CSRP3` 的肌节模块 ⇒ 生物学信号被还原，
这才是可以写进主图的故事。

模块均值曲线（把"模块编号"讲清楚的关键图）：
```r
bins <- cut(pt, breaks = 40, labels = FALSE)
# 每个模块：colMeans(exprs[基因, ]) → tapply(bins, mean)，x 轴用 tapply(pt, bins, median)
# facet_wrap(~dataset + module, ncol = 4, scales = "free_y")
```

## 6. 分支热图：官方函数调不了字号时的后备

官方 `plot_genes_branched_heatmap()` 同样不透传 `fontsize`。后备链：

1. 先试 `monocle:::calABCs()` 取分支表达矩阵后自绘 `pheatmap`（需确认该版本签名）；
2. 失败则 `plot_genes_branched_heatmap(..., return_heatmap = TRUE)`，
   取 `res$pheatmap_plotting_obj` 再 `print()`（字号不可调，**必须在交付里注明**）。

## 7. 展示类主图（用户说"怎么展示好结果"时直接给这两张）

```r
# 伪时间 × 条件提琴图（比散点可读得多）
ggplot(dfp, aes(Condition, Pseudotime, fill = Condition)) +
  geom_violin(scale = "width", trim = TRUE, colour = NA, alpha = .85) +
  geom_boxplot(width = .16, outlier.shape = NA, fill = "white", alpha = .9) +
  theme_bw(base_size = 13) + theme(legend.position = "none")
```
条件按生物学顺序显式设 levels（如 `GrpA_Pre, GrpA_Post, GrpB_Pre, GrpB_Post, GrpC_Pre, GrpC_Post`），
否则按字母序排会误导读者。

## 8. 复用的脚本骨架（本会话产出）

- `monocle2_pub_replot.R` —— 读 `cds_ordered.rds` 重绘 12 张（不重跑 DDRTree，省 42 min；首轮因此暴露了上面所有坑）
- `monocle2_pub_replot2.R` —— 修正版：自建热图 / 基因名回退 / A-B 对照 / rho 证据图 / 分支后备
- `monocle3_v4_existing_umap.R` —— 注入既有 UMAP + 多根比选

**关键前提**：`cds_ordered.rds`（含 DDRTree + State + Pseudotime）只要还在，重绘就不需要重跑降维；
重绘脚本必须先检查该 rds 是否存在再决定是"重画"还是"重跑"。