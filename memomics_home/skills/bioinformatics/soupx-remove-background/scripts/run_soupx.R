#!/usr/bin/env Rscript
# SoupX 环境 RNA 去污染 — real workflow implementation (Biomni-style custom skill)
# Usage: Rscript run_soupx.R --raw_dir <10x_raw_dir> --filtered_dir <10x_filtered_dir> --output_dir <dir> [--clusters_csv clusters.csv] [--cluster_col seurat_clusters] [--sample_name sample]

args_all <- commandArgs(trailingOnly = TRUE)
get_arg <- function(flag, default = NULL) {
  i <- match(flag, args_all)
  if (!is.na(i) && i < length(args_all)) args_all[[i + 1]] else default
}
raw_dir <- get_arg("--raw_dir")
filtered_dir <- get_arg("--filtered_dir")
output_dir <- get_arg("--output_dir", "soupx")
clusters_csv <- get_arg("--clusters_csv", "")
sample_name <- get_arg("--sample_name", "sample")
if (is.null(raw_dir) || is.null(filtered_dir)) {
  stop("--raw_dir and --filtered_dir (Cell Ranger 10x matrix folders) are required")
}
if (!dir.exists(raw_dir) || !dir.exists(filtered_dir)) stop("raw_dir or filtered_dir does not exist")

required <- c("SoupX", "Seurat", "DropletUtils", "Matrix")
for (pkg in required) {
  if (!requireNamespace(pkg, quietly = TRUE)) {
    stop(sprintf("Missing R package '%s'. Install in this R environment before rerun.", pkg))
  }
}
suppressPackageStartupMessages({
  library(SoupX)
  library(Seurat)
  library(DropletUtils)
})
dir.create(output_dir, recursive = TRUE, showWarnings = FALSE)

read_gex <- function(path) {
  m <- Read10X(data.dir = path)
  if (is.list(m)) {
    if ("Gene Expression" %in% names(m)) return(m[["Gene Expression"]])
    return(m[[1]])
  }
  m
}
cat(sprintf("[SoupX] loading raw=%s filtered=%s\n", raw_dir, filtered_dir))
raw <- read_gex(raw_dir)
filtered <- read_gex(filtered_dir)
toc <- SoupChannel(toc = raw, tod = filtered)

clusters <- NULL
if (nzchar(clusters_csv)) {
  if (!file.exists(clusters_csv)) stop(paste("clusters_csv not found:", clusters_csv))
  cd <- read.csv(clusters_csv, check.names = FALSE)
  if (ncol(cd) < 2) stop("clusters_csv needs a barcode column and a cluster column")
  barcodes <- as.character(cd[[1]])
  clusters <- as.character(cd[[2]])
  names(clusters) <- barcodes
} else {
  cat("[SoupX] no clusters_csv provided -> deriving quick Seurat clusters\n")
  sobj <- CreateSeuratObject(counts = filtered)
  sobj <- NormalizeData(sobj, verbose = FALSE)
  sobj <- FindVariableFeatures(sobj, verbose = FALSE)
  sobj <- ScaleData(sobj, verbose = FALSE)
  sobj <- RunPCA(sobj, npcs = min(20L, max(2L, ncol(sobj) - 1L)), verbose = FALSE)
  sobj <- FindNeighbors(sobj, dims = seq_len(min(20L, ncol(Embeddings(sobj, "pca")))), verbose = FALSE)
  sobj <- FindClusters(sobj, resolution = 0.6, verbose = FALSE)
  clusters <- as.character(Idents(sobj))
  names(clusters) <- colnames(sobj)
}

missing_barcodes <- setdiff(colnames(filtered), names(clusters))
if (length(missing_barcodes) > 0) clusters[missing_barcodes] <- "unknown"
clusters <- clusters[colnames(filtered)]
setClusters(toc, clusters)
toc <- autoEstCont(toc, doPlot = FALSE)
rho <- toc$metaData$rho[1]
max_rho <- max(toc$metaData$rho, na.rm = TRUE)
adjusted <- adjustCounts(toc, roundToInt = FALSE)
cat(sprintf("[SoupX] estimated rho=%.4f max_rho=%.4f\n", rho, max_rho))

Matrix::writeMM(adjusted, file = file.path(output_dir, "soupx_adjusted_matrix.mtx"))
writeLines(colnames(adjusted), file.path(output_dir, "soupx_barcodes.txt"))
writeLines(rownames(adjusted), file.path(output_dir, "soupx_genes.txt"))
saveRDS(adjusted, file.path(output_dir, "soupx_adjusted_counts.rds"))

before_total <- Matrix::colSums(filtered)
after_total <- Matrix::colSums(adjusted)
per_cell <- data.frame(
  barcode = colnames(filtered),
  total_before = as.numeric(before_total),
  total_after = as.numeric(after_total),
  removed_fraction = 1 - as.numeric(after_total) / pmax(1, as.numeric(before_total))
)
write.csv(per_cell, file.path(output_dir, "soupx_per_cell_removal.csv"), row.names = FALSE)
metrics <- sprintf(
  '{\n  "sample": "%s",\n  "estimated_rho": %s,\n  "max_rho": %s,\n  "n_cells": %d,\n  "n_genes": %d,\n  "median_removed_fraction": %s\n}\n',
  sample_name, rho, max_rho, ncol(adjusted), nrow(adjusted),
  format(median(per_cell$removed_fraction, na.rm = TRUE), digits = 5)
)
writeLines(metrics, file.path(output_dir, "soupx_metrics.json"))

png(file.path(output_dir, "soupx_removal_boxplot.png"), width = 1400, height = 900, res = 150)
boxplot(per_cell$removed_fraction ~ clusters, las = 2, ylab = "Removed fraction",
        xlab = "Cluster", main = sprintf("SoupX removed fraction (rho=%.3f)", rho))
dev.off()
cat("Outputs:", output_dir, "\n")
