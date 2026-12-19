#!/usr/bin/env Rscript
# DoubletFinder 去双胞 — real workflow implementation (Biomni-style custom skill)
# Usage: Rscript run_doubletfinder.R --input <seurat.rds> --output_dir <dir> [--pN 0.25] [--pK auto] [--npcs 30] [--doublet_rate 0.008] [--annotations <metadata column>]

args_all <- commandArgs(trailingOnly = TRUE)
get_arg <- function(flag, default = NULL) {
  i <- match(flag, args_all)
  if (!is.na(i) && i < length(args_all)) args_all[[i + 1]] else default
}
input_rds <- get_arg("--input")
output_dir <- get_arg("--output_dir", "doubletfinder")
if (is.null(input_rds)) stop("--input <seurat.rds> is required")
if (!file.exists(input_rds)) stop(paste("Input not found:", input_rds))

required <- c("Seurat", "DoubletFinder", "ggplot2")
for (pkg in required) {
  if (!requireNamespace(pkg, quietly = TRUE)) {
    stop(sprintf("Missing R package '%s'. Install in this R environment (e.g. install.packages / BiocManager) before rerun.", pkg))
  }
}
suppressPackageStartupMessages({
  library(Seurat)
  library(DoubletFinder)
  library(ggplot2)
})

pN <- as.numeric(get_arg("--pN", "0.25"))
npcs <- as.integer(get_arg("--npcs", "30"))
doublet_rate <- as.numeric(get_arg("--doublet_rate", "0.008"))
pK_arg <- get_arg("--pK", "auto")
annotation_col <- get_arg("--annotations", "")
dir.create(output_dir, recursive = TRUE, showWarnings = FALSE)

obj <- readRDS(input_rds)
if (!inherits(obj, "Seurat")) stop("--input must be a Seurat object saved as .rds")
if ("RNA" %in% Assays(obj)) DefaultAssay(obj) <- "RNA"
n_cells <- ncol(obj)
if (n_cells < 50) stop(sprintf("Too few cells for DoubletFinder: %d", n_cells))
npcs <- min(npcs, max(2L, n_cells - 2L), nrow(obj) - 1L)
cat(sprintf("[DoubletFinder] cells=%d genes=%d npcs=%d pN=%s doublet_rate=%s\n",
            n_cells, nrow(obj), npcs, pN, doublet_rate))

if (!"pca" %in% Reductions(obj)) {
  obj <- NormalizeData(obj, verbose = FALSE)
  obj <- FindVariableFeatures(obj, verbose = FALSE)
  obj <- ScaleData(obj, verbose = FALSE)
  obj <- RunPCA(obj, npcs = npcs, verbose = FALSE)
}
if (!"umap" %in% Reductions(obj)) {
  obj <- RunUMAP(obj, dims = seq_len(min(npcs, 20L)), verbose = FALSE)
}

pcs_use <- seq_len(npcs)
pK <- NA_real_
if (identical(tolower(pK_arg), "auto") || is.null(pK_arg)) {
  cat("[DoubletFinder] pK=auto: running paramSweep\n")
  sweep_res <- paramSweep(obj, PCs = pcs_use, sct = FALSE)
  sweep_stats <- summarizeSweep(sweep_res, GT = FALSE)
  bcmvn <- find.pK(sweep_stats)
  pK <- as.numeric(as.character(bcmvn$pK[which.max(bcmvn$BCmetric)]))
  write.csv(bcmvn, file.path(output_dir, "doubletfinder_pK_bcmvn.csv"), row.names = FALSE)
} else {
  pK <- as.numeric(pK_arg)
  if (is.na(pK) || pK <= 0 || pK >= 1) stop("--pK must be 'auto' or a number in (0,1)")
}

nExp_poi <- max(1, round(doublet_rate * n_cells))
nExp_poi_adj <- nExp_poi
if (nzchar(annotation_col) && annotation_col %in% colnames(obj@meta.data)) {
  homotypic_prop <- modelHomotypic(obj@meta.data[[annotation_col]])
  nExp_poi_adj <- max(1, round(nExp_poi * (1 - homotypic_prop)))
  cat(sprintf("[DoubletFinder] homotypic adjustment: %s -> %d expected doublets\n",
              nExp_poi, nExp_poi_adj))
}

obj <- doubletFinder(obj, PCs = pcs_use, pN = pN, pK = pK,
                     nExp = nExp_poi_adj, reuse.pANN = NULL, sct = FALSE)
df_cols <- grep("^DF\\.classifications", colnames(obj@meta.data), value = TRUE)
pann_cols <- grep("^pANN", colnames(obj@meta.data), value = TRUE)
if (length(df_cols) == 0) stop("DoubletFinder did not add a DF.classifications column")
class_col <- tail(df_cols, 1)
pann_col <- if (length(pann_cols)) tail(pann_cols, 1) else NA_character_
obj$doublet_class <- obj@meta.data[[class_col]]
if (!is.na(pann_col)) obj$doublet_pANN <- obj@meta.data[[pann_col]]

singlets <- subset(obj, subset = doublet_class == "Singlet")
saveRDS(obj, file.path(output_dir, "doubletfinder_annotated.rds"))
saveRDS(singlets, file.path(output_dir, "doubletfinder_singlets.rds"))

summary_df <- as.data.frame(table(obj$doublet_class))
colnames(summary_df) <- c("class", "n_cells")
summary_df$fraction <- summary_df$n_cells / sum(summary_df$n_cells)
write.csv(summary_df, file.path(output_dir, "doubletfinder_summary.csv"), row.names = FALSE)

metrics <- sprintf(
  '{\n  "cells_input": %d,\n  "cells_singlet": %d,\n  "pN": %s,\n  "pK": %s,\n  "nExp_poi": %d,\n  "nExp_poi_adjusted": %d,\n  "doublet_rate": %s\n}\n',
  n_cells, ncol(singlets), pN, pK, nExp_poi, nExp_poi_adj, doublet_rate
)
writeLines(metrics, file.path(output_dir, "doubletfinder_metrics.json"))

plot_obj <- obj
plot_obj$doublet_class <- factor(plot_obj$doublet_class)
p <- DimPlot(plot_obj, reduction = "umap", group.by = "doublet_class",
             cols = c(Singlet = "#2b8cbe", Doublet = "#de2d26")) +
  ggtitle(sprintf("DoubletFinder (pK=%.3g, expected=%d)", pK, nExp_poi_adj))
ggsave(file.path(output_dir, "doubletfinder_umap.pdf"), p, width = 6.5, height = 5.2)
ggsave(file.path(output_dir, "doubletfinder_umap.png"), p, width = 6.5, height = 5.2, dpi = 180)

cat(sprintf("[DoubletFinder] done: input=%d singlet=%d doublet=%d pK=%.4f\n",
            n_cells, ncol(singlets), n_cells - ncol(singlets), pK))
cat("Outputs:", output_dir, "\n")
