"""Parse Agent R snippets without running them. Only reviewed calls are accepted.

This is a source-level policy, not a sandbox or proof of the installed package
version. The parser uses base R only. Check versions in the target environment.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import NamedTuple

# Keep the callable surface explicit. Merely installing a package or attaching
# its namespace does not approve its other exports, e.g. dynamic evaluators.
_EXPORTS = {
    "base": """c list matrix data.frame as.data.frame as.matrix as.numeric as.integer
        as.character as.logical as.factor factor ordered levels names colnames
        rownames nrow ncol dim length dimnames rowSums rowMeans colMeans
        colSums mean min max sum range prod abs sqrt log log2 log10 exp scale t table
        prop.table unique duplicated anyDuplicated is.na is.finite is.null is.numeric
        is.character all any which which.max which.min rep seq seq_len seq_along
        order sort rank match intersect union setdiff setequal subset merge split
        cbind rbind unlist unname droplevels round signif format paste paste0 sprintf
        print cat message stopifnot set.seed file.path file.exists dir.exists
        dir.create getwd setwd readRDS saveRDS summary""",
    "utils": """read.table read.csv read.delim write.table write.csv head tail str
        sessionInfo packageVersion installed.packages""",
    "stats": """median sd var mad IQR quantile na.omit complete.cases aggregate
        t.test wilcox.test p.adjust cor cor.test chisq.test fisher.test kruskal.test
        shapiro.test pairwise.t.test pairwise.wilcox.test binom.test prop.test
        lm glm gaussian poisson binomial quasipoisson quasibinomial aov anova
        TukeyHSD model.matrix model.frame contrasts predict residuals fitted coef
        confint vcov pnorm qnorm pt qt pf pchisq dist hclust cutree kmeans prcomp
        princomp cmdscale density loess power.t.test power.prop.test""",
    "graphics": "plot points lines boxplot hist barplot pairs legend axis title abline",
    "grDevices": "pdf png tiff svg jpeg dev.off hcl.colors colorRampPalette",
    "Matrix": "Matrix sparseMatrix readMM writeMM rowSums colSums rowMeans colMeans",
    "dplyr": """select filter mutate summarise summarize arrange group_by ungroup
        rename distinct count n n_distinct left_join inner_join full_join bind_rows
        bind_cols desc between slice slice_head slice_max all_of everything""",
    "tidyr": "pivot_longer pivot_wider drop_na replace_na separate unite",
    "readr": "read_csv read_tsv write_csv write_tsv",
    "readxl": "read_excel",
    "ggplot2": """ggplot aes ggsave geom_point geom_line geom_path geom_segment
        geom_boxplot geom_violin geom_jitter geom_bar geom_col geom_errorbar
        geom_pointrange geom_linerange geom_hline geom_vline geom_tile geom_raster
        geom_histogram geom_density geom_text geom_label geom_smooth geom_ribbon
        geom_abline stat_summary labs ggtitle xlab ylab facet_wrap facet_grid
        scale_color_manual scale_colour_manual scale_fill_manual scale_color_brewer
        scale_fill_brewer scale_color_gradient scale_fill_gradient scale_fill_gradient2
        scale_color_viridis_c scale_color_viridis_d scale_fill_viridis_c scale_fill_viridis_d
        scale_x_continuous scale_y_continuous scale_x_discrete scale_y_discrete
        scale_y_log10 coord_equal coord_cartesian coord_flip theme theme_bw
        theme_classic theme_minimal theme_light theme_void element_blank element_text
        element_line element_rect margin position_dodge position_jitter guides guide_legend""",
    "ggrepel": "geom_text_repel geom_label_repel",
    "ggpubr": "ggboxplot ggscatter ggviolin ggpaired ggarrange stat_compare_means",
    "patchwork": "wrap_plots plot_layout plot_annotation",
    "cowplot": "plot_grid theme_cowplot",
    "ComplexHeatmap": "Heatmap HeatmapAnnotation draw rowAnnotation",
    "pheatmap": "pheatmap",
    "RColorBrewer": "brewer.pal",
    "survival": "Surv survfit survdiff coxph cox.zph",
    "lme4": "lmer glmer fixef ranef VarCorr",
    "ppcor": "pcor pcor.test spcor spcor.test",
    "performance": "icc",
    "mclust": "adjustedRandIndex Mclust",
    "glmnet": "glmnet cv.glmnet",
    "Rtsne": "Rtsne",
    "uwot": "umap",
    "Seurat": """Read10X Read10X_h5 CreateSeuratObject PercentageFeatureSet
        NormalizeData FindVariableFeatures ScaleData SCTransform RunPCA RunUMAP
        RunTSNE FindNeighbors FindClusters FindMarkers FindAllMarkers
        AggregateExpression AverageExpression AddModuleScore GetAssayData
        FetchData DimPlot FeaturePlot DotPlot VlnPlot DoHeatmap ElbowPlot""",
    "SeuratObject": "CreateSeuratObject GetAssayData LayerData FetchData Idents Embeddings",
    "harmony": "RunHarmony",
    "SingleCellExperiment": "SingleCellExperiment reducedDim",
    "SummarizedExperiment": "assay assays colData rowData",
    "SingleR": "SingleR",
    "edgeR": """DGEList filterByExpr calcNormFactors estimateDisp glmFit glmLRT
        glmQLFit glmQLFTest exactTest cpm topTags""",
    "DESeq2": """DESeqDataSetFromMatrix DESeq estimateSizeFactors results resultsNames
        lfcShrink counts vst varianceStabilizingTransformation rlog plotPCA""",
    "limma": """voom lmFit makeContrasts contrasts.fit eBayes topTable
        removeBatchEffect normalizeBetweenArrays treat""",
    "clusterProfiler": "enrichGO enrichKEGG enricher GSEA gseGO",
    "fgsea": "fgsea fgseaMultilevel",
}
_APIS = {k: frozenset(v.split()) for k, v in _EXPORTS.items()}
_DEFAULTS = ("base", "utils", "stats", "graphics", "grDevices")
_OPERATORS = {"$", "@", "[", "[[", "(", ":", "==", "!=", "<", ">", "<=", ">=",
              "!", "&", "|", "&&", "||", "%in%"}
_LAYERS = {"ggplot2", "ggrepel", "ggpubr", "patchwork", "cowplot"}
# Only a short, stable positional prefix is accepted. The remaining options
# must be spelled out, since R also matches partial names before positions.
# Do not allow model fitting overrides, e.g. glm(method=...) or contrasts
# functions supplied as character vectors, through a variadic argument.
_MODEL_ARGS = {
    "stats::glm": ("formula family data", "weights subset na.action start etastart mustart offset model x y singular.ok"),
    "stats::lm": ("formula data", "subset weights na.action model x y qr singular.ok offset"),
    "stats::aov": ("formula data", "projections qr subset weights na.action offset"),
    "stats::loess": ("formula data", "weights subset na.action model span enp.target degree parametric drop.square normalize family"),
    "stats::model.matrix": ("object data", "xlev"),
    "stats::model.frame": ("formula data", "subset na.action drop.unused.levels xlev weights offset"),
    "survival::coxph": ("formula data", "weights subset na.action ties singular.ok robust model x y id cluster istate nocenter"),
    "lme4::lmer": ("formula data", "REML start verbose subset weights na.action offset devFunOnly"),
    "lme4::glmer": ("formula data family", "start verbose nAGQ subset weights na.action offset mustart etastart devFunOnly"),
}
_TEST_ARGS = {
    "stats::t.test": "alternative mu paired var.equal conf.level",
    "stats::wilcox.test": "alternative mu paired exact correct conf.int conf.level tol.root digits.rank",
}
_LINKS = {
    "stats::gaussian": {"identity", "log", "inverse"},
    "stats::poisson": {"log", "identity", "sqrt"},
    "stats::binomial": {"logit", "probit", "cauchit", "log", "cloglog"},
}
_LINKS["stats::quasipoisson"] = _LINKS["stats::poisson"]
_LINKS["stats::quasibinomial"] = _LINKS["stats::binomial"]
_DISPATCH_NAMES = {"library", "require", "~", "::", "<-", "=", "{", "+", "-", "*", "^"} | _OPERATORS
_GENERIC_PREFIXES = tuple(f"{name}." for name in _APIS["stats"] | {
    "print", "summary", "plot", "mean", "as.data.frame", "as.matrix", "Ops", "Math", "Summary",
})
_GROUP = r"(?:[^\W\d_]|\.(?!\d))[\w.]*"
_CONTRAST = re.compile(rf"[ \t]*{_GROUP}(?:[ \t]*[-+][ \t]*{_GROUP})*[ \t]*")
_FAMILIES = frozenset(_LINKS)
_REDUCERS = {"base::mean", "stats::median", "base::min", "base::max",
             "stats::sd", "base::sum", "base::length"}
_MAX_BYTES = 128 * 1024
_MAX_NODES = 16000

# Data is supplied on stdin, never as R code via -e. The only code passed to -e
# is this fixed parser. Hex encoding makes arbitrary names and strings inert.
_PARSER = r"""
hex <- function(s) paste(as.character(charToRaw(enc2utf8(s))), collapse="")
emit <- function(x, tag="", depth=0L) {
  count <<- count + 1L
  if (count > 16000L || depth > 96L) stop("size")
  if (is.call(x)) {
    cat("C", length(x), ":", hex(tag), "\n", sep="")
    tags <- names(x)
    for (i in seq_along(x)) emit(x[[i]], if (is.null(tags)) "" else tags[[i]], depth+1L)
  } else {
    kind <- if (is.symbol(x)) "S" else if (is.character(x) && !is.na(x)) "T" else "K"
    cat(kind, if (kind == "K") "" else hex(as.character(x)), ":", hex(tag), "\n", sep="")
  }
}
count <- 0L
src <- readLines(file("stdin", encoding="UTF-8"), warn=FALSE)
for (expr in parse(text=src, keep.source=FALSE, encoding="UTF-8")) emit(expr)
cat("DONE\n")
"""


class _Node(NamedTuple):
    kind: str
    value: str
    tag: str
    parts: tuple


def _parse(code: str) -> list[_Node]:
    if not isinstance(code, str) or not code.strip() or "\x00" in code or "\x1a" in code:
        raise ValueError("R 源码为空或含有不支持的控制字符。")
    raw = code.encode("utf-8")
    if len(raw) > _MAX_BYTES:
        raise ValueError("R 源码超过 128 KiB，请拆分成独立的包调用。")
    exe = shutil.which("Rscript")
    if not exe:
        raise ValueError("本机缺少 Rscript，无法解析核对 R 包函数，已停止。")
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TMPDIR", "TEMP", "TMP", "LANG", "LC_CTYPE"}}
    if os.name == "nt":
        env.pop("LANG", None)
        env.pop("LC_CTYPE", None)
    try:
        proc = subprocess.run(
            [exe, "--vanilla", "--default-packages=NULL", "-e", _PARSER],
            input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8, env=env,
            cwd=os.path.dirname(os.path.abspath(exe)), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("R 解析器无法启动或超时，未执行代码。") from exc
    rows = proc.stdout.splitlines()
    # R for Windows can emit CR CR LF on redirected stdout.
    rows = [row for row in rows if row]
    if proc.returncode or not rows or rows.pop() != b"DONE" or len(rows) > _MAX_NODES:
        raise ValueError("R 语法异常或过于复杂，无法核对包函数，已停止。")
    records = iter(rows)

    def node(row):
        data, tag = row.decode("ascii").split(":")
        kind = data[0]
        if kind not in ("C", "S", "T", "K"):
            raise ValueError
        parts = tuple(node(next(records)) for _ in range(int(data[1:]))) if kind == "C" else ()
        value = bytes.fromhex(data[1:]).decode() if kind != "C" else ""
        return _Node(kind, value, bytes.fromhex(tag).decode(), parts)

    try:
        return [node(row) for row in records]
    except (ValueError, IndexError, StopIteration, RuntimeError) as exc:
        raise ValueError("无法读取 R 解析结果，已停止。") from exc


def _bind(args, positional, named=""):
    """Match exact names first, then only approved positions, as R would."""
    slots = positional.split()
    allowed = set(slots + named.split())
    tags = [a.tag for a in args if a.tag]
    if len(set(tags)) != len(tags) or not set(tags) <= allowed:
        raise ValueError("请使用支持的完整 R 参数名，禁止缩写、重复参数或替换拟合器。")
    remaining = iter(name for name in slots if name not in tags)
    result = []
    for arg in args:
        tag = arg.tag or next(remaining, None)
        if not tag or (arg.kind == "S" and not arg.value):
            raise ValueError("R 位置参数不可核对，请显式提供完整参数名和值。")
        result.append(arg._replace(tag=tag))
    return result


def inspect_r(code: str, *, packages: list[str] | None = None) -> list[str]:
    """Return unique exports and optionally append explicitly attached packages."""
    roots = _parse(code)
    search_path = list(_DEFAULTS)
    attached = {}
    calls = {}
    assigned = {}

    def resolve(head):
        if head.kind == "S":
            name = head.value
            if name in assigned:
                raise ValueError("禁止把变量用作 R 函数，请直接调用 包名::函数名。")
            package = next((p for p in search_path if name in _APIS[p]), "")
        elif (len(head.parts) == 3 and head.parts[0].value == "::"
              and all(x.kind == "S" for x in head.parts)):
            _, package, name = (x.value for x in head.parts)
        else:
            raise ValueError("禁止 R 动态调用、私有 API 或嵌套函数名，请使用 包名::函数名。")
        if name not in _APIS.get(package, ()):
            safe = name if name.isidentifier() or name.replace(".", "_").isidentifier() else "该表达式"
            raise ValueError("R 调用未登记或包不明（" + safe[:70] + "），请改用已登记的公开包函数。")
        full = package + "::" + name
        calls[full] = None
        return full

    def callback(arg, allowed):
        # Recognize a small number of documented callback arguments. Never
        # accept arbitrary values resolved by match.fun() at execution time.
        if arg.kind == "T":
            arg = arg._replace(kind="S")
        if resolve(arg) not in allowed:
            raise ValueError("不支持该 R 回调，请显式指定已登记的包内函数。")

    def contrast(expr):
        # makeContrasts parses text again. Restrict that second language to
        # group identifiers and sums/differences, even for quoted strings.
        if expr.kind == "S" and re.fullmatch(_GROUP, expr.value):
            return
        if expr.kind == "C" and expr.parts[0].kind == "S":
            op, *terms = expr.parts
            if ((op.value in {"+", "-"} and len(terms) == 2) or
                    (op.value == "(" and len(terms) == 1)):
                if not any(term.tag for term in terms):
                    for term in terms:
                        contrast(term)
                    return
        raise ValueError("limma 对比仅支持明确的组名及加减表达式，如 treated - control。")

    def contrasts(args):
        levels = [a for a in args if a.tag == "levels"]
        others = [a for a in args if a.tag != "levels"]
        if len(levels) != 1 or not others:
            raise ValueError("请用 levels=design 并明确指定 limma 组间对比。")
        for arg in args:
            if arg.tag == "levels":
                check(arg)
            elif arg.tag == "contrasts":
                if len(others) != 1:
                    raise ValueError("请勿混用 contrasts 参数和直接表达式。")
                values = [arg]
                if arg.kind == "C":
                    if resolve(arg.parts[0]) != "base::c":
                        raise ValueError("请使用显式的 limma 对比字符串或 c() 列表。")
                    values = arg.parts[1:]
                if not values or any(v.kind != "T" or not _CONTRAST.fullmatch(v.value) for v in values):
                    raise ValueError("limma 对比字符串仅支持组名及加减，如 contrasts='A-B'。")
            else:
                contrast(arg)

    def check(x, *, statement=False, formula=False):
        if x.kind != "C":
            if x.kind == "S" and re.fullmatch(r"\.\.(?:\.|\d+)", x.value):
                raise ValueError("禁止转发不透明 R 参数。")
            return assigned.get(x.value, "") if x.kind == "S" else ""
        head, *args = x.parts
        op = head.value if head.kind == "S" else ""
        if op in ("<-", "=") and len(args) == 2 and statement:
            target, rhs = args
            kind = check(rhs)
            if target.kind == "S" and not target.value.startswith("."):
                if target.value in _DISPATCH_NAMES or target.value.startswith(_GENERIC_PREFIXES):
                    raise ValueError("禁止覆盖 R 运算符、包加载函数或派发方法。")
                assigned[target.value] = kind
            elif target.kind == "C" and target.parts[0].value in ("$", "[", "[[", "names", "colnames", "rownames"):
                check(target)
            else:
                raise ValueError("R 赋值目标不可核对，请赋给普通数据变量。")
            return kind
        if op == "{" and statement:
            for item in args:
                check(item, statement=True)
            return ""
        if op in ("library", "require") and statement and len(args) == 1:
            package = args[0]
            if (package.kind not in ("S", "T") or package.value not in _APIS
                    or package.tag not in ("", "package")):
                raise ValueError("请仅加载已登记的 R 包，或使用 包名::函数名。")
            search_path.insert(0, package.value)
            attached[package.value] = None
            return ""
        if op in ("function", "for", "while", "repeat", "if", "<<-", "->>", ":::", "::"):
            raise ValueError("禁止自定义 R 函数、循环、条件实现或动态引用，请直接调用公开包函数。")
        if op == "~" or (formula and op in ("+", "-", "*", ":", "|", "^")):
            for arg in args:
                check(arg, formula=True)
            return "formula"
        if op in _OPERATORS:
            for arg in args:
                check(arg, formula=formula and op == "(")
            return ""
        if op in ("+", "-") and len(args) == 1 and args[0].kind == "K":
            return ""
        if op == "+" and len(args) == 2:
            lhs, rhs = (check(item) for item in args)
            if lhs == "plot" and rhs == "layer":
                return "plot"
        if op in ("+", "-", "*", "/", "^", "%%", "%/%", "%*%", "%>%"):
            raise ValueError("禁止手写 R 数值运算或不透明管线，改用登记的包函数或原生 |> 管线。")

        full = resolve(head)
        package, name = full.split("::", 1)
        # String formulas can be parsed and evaluated by model.frame after this
        # check. Require the actual formula AST in the submitted snippet.
        if full == "stats::aggregate" and not any(a.tag == "FUN" for a in args):
            raise ValueError("请用 aggregate(..., FUN = stats::median) 等明确的包内汇总函数。")
        if full == "limma::makeContrasts":
            contrasts(args)
            return ""
        if full in _MODEL_ARGS:
            args = _bind(args, *_MODEL_ARGS[full])
            first = "object" if full == "stats::model.matrix" else "formula"
            if not any(a.tag == first for a in args):
                raise ValueError("拟合模型请显式提供 R 公式，如 y ~ group + batch。")
        elif full in _TEST_ARGS:
            use_formula = any(a.tag == "formula" for a in args)
            slots = "formula data" if use_formula else "x y"
            args = _bind(args, slots, _TEST_ARGS[full] + " data subset na.action")
        elif full in _FAMILIES:
            args = _bind(args, "link")
            if args and (args[0].kind != "T" or args[0].value not in _LINKS[full]):
                raise ValueError("请用该分布支持的固定 link 字符串，或使用默认链接函数。")
        elif full in ("ggplot2::geom_smooth", "ggplot2::stat_summary", "ggpubr::stat_compare_means"):
            # Keep the first two common slots (mapping, data). Later positions
            # and abbreviations can silently replace a method or reducer.
            sensitive = {"method", "method.args", "formula", "fun", "fun.data", "fun.min",
                         "fun.max", "fun.args", "fun.y", "fun.ymin", "fun.ymax"}
            if (sum(not a.tag or a.tag in ("mapping", "data") for a in args) > 2 or
                    any(a.tag and a.tag not in sensitive and any(k.startswith(a.tag) for k in sensitive)
                        for a in args) or
                    any(a.tag in {"method.args", "fun.args", "fun.y", "fun.ymin", "fun.ymax"} for a in args)):
                raise ValueError("请完整命名绘图拟合参数，禁止动态传递回调。")
        for arg in args:
            if arg.tag == "formula" or (arg.tag == "object" and full == "stats::model.matrix"):
                if check(arg) != "formula":
                    raise ValueError("拟合模型请使用可核对的 R 公式，不能使用字符串或未知对象。")
            elif arg.tag == "na.action":
                callback(arg, {"stats::na.omit"})
            elif arg.tag == "family" and full == "stats::loess":
                if arg.kind != "T" or arg.value not in ("gaussian", "symmetric"):
                    raise ValueError("请使用 loess 支持的固定 family 字符串。")
            elif arg.tag == "family" and full in ("stats::glm", "lme4::glmer"):
                if arg.kind == "C" and arg.parts[0].value != "::":
                    if resolve(arg.parts[0]) not in _FAMILIES:
                        raise ValueError("请使用已登记的 stats 包分布函数。")
                    check(arg)
                else:
                    callback(arg, _FAMILIES)
            elif arg.tag in ("fun", "fun.data", "fun.min", "fun.max", "FUN", "summary.fun"):
                callback(arg, _REDUCERS)
            elif arg.tag == "method" and full == "ggplot2::geom_smooth":
                callback(arg, {"stats::lm", "stats::glm", "stats::loess"})
            elif arg.tag == "method" and full == "ggpubr::stat_compare_means":
                callback(arg, {"stats::t.test", "stats::wilcox.test", "stats::anova", "stats::kruskal.test"})
            else:
                check(arg)
        if (full in ("ggplot2::ggplot", "patchwork::wrap_plots") or
                (package == "Seurat" and name.endswith("Plot")) or
                (package == "ggpubr" and name.startswith("gg"))):
            return "plot"
        if package in _LAYERS and (name.startswith(("geom_", "stat_", "scale_", "theme", "coord_", "facet_"))
                                  or name in ("labs", "xlab", "ylab", "ggtitle", "plot_layout", "plot_annotation", "guides")):
            return "layer"
        return ""

    for root in roots:
        check(root, statement=True)
    if packages is not None:
        packages.extend(p for p in attached if p not in packages)
    return list(calls)
