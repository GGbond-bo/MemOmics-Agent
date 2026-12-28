# Run from the repository root using Rscript --vanilla webui/tests/test_published_module_stability.R
# Test metrics, permutation and reporting in memory. Never open project data or run a network.
if (.Platform$OS.type == "windows" && !l10n_info()[["UTF-8"]]) {
  invisible(Sys.setlocale("LC_CTYPE", ".UTF-8"))
}
path <- "memomics_home/skills/bioinformatics/hdwgcna-official-workflow/scripts/module_stability_ari.R"
src <- parse(text = readLines(path, encoding = "UTF-8"))
assignment <- function(name) {
  matches <- Filter(function(expr) {
    is.call(expr) && identical(expr[[1]], as.name("<-")) && identical(expr[[2]], as.name(name))
  }, as.list(src))
  stopifnot(length(matches) == 1L)
  matches[[1L]]
}

# Simulate a missing dependency before the script can open any file.
check <- new.env(parent = baseenv())
check$requireNamespace <- function(package, ...) package != "proxy"
stopifnot(tryCatch({
  eval(src[1:3], envir = check)
  FALSE
}, error = function(e) startsWith(conditionMessage(e), "Missing stability packages: proxy")))
eval(src[1:3])
eval(assignment("ari"))
eval(assignment("jac_stats"))

genes <- letters[1:6]
ref <- factor(c("A", "A", "B", "B", "grey", "grey"))
alt <- c("X", "X", "X", "X", "Y", "grey")
stopifnot(identical(ari(ref, alt), mclust::adjustedRandIndex(as.character(ref), alt)),
          is.na(ari("A", "B")), identical(ari(1:3, 3:1), NA_real_),
          ari(rep("A", 3), rep("grey", 3)) == 1)
# Both A and B should match X. In reverse, Y has no non-grey intersection.
j <- jac_stats(ref, rev(alt), genes, rev(genes))
stopifnot(j$mean_jac == 0.5, j$median_jac == 0.5, j$n_jac_ge50 == 2L, j$n_modules == 2L,
          jac_stats(alt, ref, genes, genes)$mean_jac == 0.25,
          jac_stats(c("A", "grey"), c("grey", "B"), genes[1:2], genes[1:2])$mean_jac == 0,
          jac_stats(rep("grey", 6), alt, genes, genes)$n_modules == 0L,
          jac_stats("A", "B", "g", "g")$mean_jac == 1)
for (case in list(list(ref, rep("grey", 6)), list(rep("grey", 6), alt))) {
  unavailable <- jac_stats(case[[1]], case[[2]], genes, genes)
  stopifnot(is.na(unavailable$mean_jac), is.na(unavailable$median_jac),
            is.na(unavailable$n_jac_ge50))
}

# Verify the stored CSV fields in memory. Disjoint modules must remain distinguishable from NA.
TR <- function(...) invisible(NULL)
write.csv <- function(...) invisible(NULL)
eval(assignment("add"))
res <- list()
primary_lab <- setNames(ref, genes)
add("unavailable", "no candidate", setNames(rep("grey", 6), genes))
add("disjoint", "empty intersection", setNames(c(rep("grey", 4), "Y", "Y"), genes))
fields <- c("mean_jaccard", "median_jaccard", "n_jac_ge0.5", "pct_jac_ge0.5")
stopifnot(all(is.na(res$unavailable[fields])), all(res$disjoint[fields] == 0))

set.seed(15)
datExpr <- matrix(seq_len(35L), nrow = 5L, dimnames = list(letters[1:5], LETTERS[1:7]))
runBlock <- function(datExpr, tag) datExpr
eval(assignment("cP"))
stopifnot(identical(dimnames(cP), dimnames(datExpr)), !identical(cP, datExpr),
          identical(apply(unname(cP), 2, sort), apply(unname(datExpr), 2, sort)))

# Report only current rows. Keep a sentinel for the previous CSV and never read it back.
eval(assignment("report_stability"))
messages <- character()
TR <- function(...) messages <<- c(messages, paste0(...))
saved <- "previous run"
write.csv <- function(x, ...) saved <<- x
variants <- list(list(gb = "type", k = 3L))
empty_error <- tryCatch(report_stability(list(), variants, TRUE, "unused"),
                        error = conditionMessage)
stopifnot(startsWith(empty_error, "No current stability results"),
          identical(saved, "previous run"), any(grepl("CSV", messages)),
          !any(grepl("ARI_vs_primary", messages)))

tags <- c("reproduce", "permuted", "split_odd", "split_even", "k3_type", "single_cell")
rows <- setNames(lapply(tags, function(tag) transform(res$disjoint, variant = tag)), tags)
messages <- character()
report_stability(rows, variants, TRUE, "unused")
stopifnot(setequal(saved$variant, tags), any(grepl("reproduce.*\u5df2\u8bb0\u5f55", messages)),
          any(grepl("\u53d8\u4f53\u7f3a\u5931\uff1aseed999$", messages)))

messages <- character()
report_stability(rows[-1], variants, FALSE, "unused")
stopifnot(!("reproduce" %in% saved$variant), any(grepl("reproduce.*\u7f3a\u5931", messages)),
          any(grepl("\u53d8\u4f53\u7f3a\u5931\uff1a\u65e0$", messages)),
          any(grepl("seed999 \u672a\u542f\u7528", messages)))
cat("PASS: package checks, ARI, directional Jaccard, non-square permutation, missing and empty runs\n")
