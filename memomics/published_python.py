"""Read-only AST check for MemOmics' package-only Python analysis subset.

A package reference must be bound by an explicit import in this submission.
Calls on objects require a known producer. Existing notebook variables may be
read as data, but cannot supply a callable. This is a source check, not a
Python sandbox or proof of the installed distribution's identity/version.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass


# Exact public entry points. Never grant access to an entire module merely
# because its distribution is trusted. Keep this catalog reviewable.
_API = {
    "numpy": """array asarray arange linspace concatenate stack column_stack
        vstack hstack reshape squeeze unique sort argsort where isfinite isnan
        mean median std var quantile percentile min max sum nanmean nanmedian
        nanstd nanvar nanquantile nanpercentile nanmin nanmax nansum
        corrcoef cov histogram histogram2d loadtxt genfromtxt savetxt""",
    "scipy.stats": """ttest_ind ttest_rel ttest_1samp mannwhitneyu wilcoxon
        ranksums kruskal friedmanchisquare f_oneway chi2_contingency fisher_exact
        pearsonr spearmanr kendalltau pointbiserialr linregress shapiro levene
        bartlett kstest ks_2samp normaltest zscore sem iqr median_abs_deviation
        rankdata false_discovery_control binomtest describe""",
    "scipy.cluster.hierarchy": "linkage fcluster dendrogram leaves_list",
    "scipy.spatial.distance": "pdist cdist squareform",
    "statsmodels.stats.multitest": "multipletests fdrcorrection",
    "statsmodels.stats.meta_analysis": "effectsize_smd combine_effects",
    "statsmodels.stats.power": "TTestIndPower TTestPower",
    "statsmodels.api": "OLS WLS GLM Logit add_constant",
    "pandas": """DataFrame Series read_csv read_table read_excel read_parquet
        concat merge crosstab melt pivot to_numeric to_datetime isna notna""",
    "sklearn.decomposition": "PCA TruncatedSVD NMF",
    "sklearn.cluster": "KMeans MiniBatchKMeans AgglomerativeClustering DBSCAN",
    "sklearn.preprocessing": "StandardScaler MinMaxScaler RobustScaler normalize",
    "sklearn.metrics": """silhouette_score adjusted_rand_score normalized_mutual_info_score
        roc_auc_score roc_curve accuracy_score confusion_matrix classification_report
        mean_squared_error mean_absolute_error r2_score""",
    "sklearn.manifold": "TSNE",
    "sklearn.model_selection": "train_test_split",
    "sklearn.linear_model": "LinearRegression LogisticRegression Ridge Lasso",
    "umap": "UMAP",
    "anndata": "AnnData read_h5ad concat",
    "scanpy": "read_h5ad read_10x_mtx read_10x_h5",
    "scanpy.pp": """filter_cells filter_genes calculate_qc_metrics normalize_total
        log1p highly_variable_genes scale pca neighbors combat regress_out""",
    "scanpy.tl": "pca umap tsne leiden louvain rank_genes_groups score_genes",
    "scanpy.get": "rank_genes_groups_df obs_df",
    "scanpy.pl": "umap pca tsne dotplot heatmap violin rank_genes_groups",
    "matplotlib.pyplot": """figure subplots plot scatter bar barh errorbar hist
        boxplot violinplot imshow colorbar legend xlabel ylabel xlim ylim title
        xticks yticks grid tight_layout savefig show close""",
    "seaborn": """scatterplot lineplot barplot histplot boxplot violinplot
        stripplot swarmplot pointplot heatmap clustermap set_theme""",
    "importlib.metadata": "version",
}
_CALLS = {module + "." + name for module, names in _API.items() for name in names.split()}
_MODULES = {".".join(m.split(".")[:n]) for m in _API for n in range(1, len(m.split(".")) + 1)}
_GLUE = {"print", "len", "str", "int", "float", "list", "tuple", "dict"}
_TABLE = "pandas.DataFrame"
_SERIES = "pandas.Series"
_TABLE_GROUP = "pandas.api.typing.DataFrameGroupBy"
_SERIES_GROUP = "pandas.api.typing.SeriesGroupBy"
_ARRAY = "numpy.ndarray"
_OBS = "anndata.AnnData"
_AXES = "matplotlib.axes.Axes"
_FIG = "matplotlib.figure.Figure"
_TABULAR = """head tail copy dropna fillna sort_values sort_index rename reset_index
    duplicated drop_duplicates nunique
    drop astype to_numpy to_csv to_excel isin isna notna
    value_counts groupby mean median std var quantile min max sum count describe"""
_METHODS = {
    _TABLE: _TABULAR + " merge join melt pivot set_index to_parquet",
    _SERIES: _TABULAR + " unique to_frame to_list tolist",
    _ARRAY: "reshape squeeze transpose flatten ravel astype tolist mean std var min max sum",
    _OBS: "copy write_h5ad",
    _AXES: """plot scatter bar barh boxplot violinplot errorbar hist imshow legend
        set_xlabel set_ylabel set_title set_xlim set_ylim grid""",
    _FIG: "tight_layout savefig",
    _TABLE_GROUP: "mean median std var quantile min max sum count size nunique",
    _SERIES_GROUP: "mean median std var quantile min max sum count size nunique",
    "sklearn.decomposition.PCA": "fit transform fit_transform score",
    "sklearn.decomposition.TruncatedSVD": "fit transform fit_transform",
    "sklearn.decomposition.NMF": "fit transform fit_transform",
    "sklearn.cluster.KMeans": "fit transform fit_transform predict fit_predict score",
    "sklearn.cluster.MiniBatchKMeans": "fit transform fit_transform predict fit_predict score",
    "sklearn.cluster.AgglomerativeClustering": "fit fit_predict",
    "sklearn.cluster.DBSCAN": "fit fit_predict",
    "sklearn.preprocessing.StandardScaler": "fit transform fit_transform",
    "sklearn.preprocessing.RobustScaler": "fit transform fit_transform",
    "sklearn.preprocessing.MinMaxScaler": "fit transform fit_transform",
    "sklearn.manifold.TSNE": "fit fit_transform",
    "sklearn.linear_model.LinearRegression": "fit predict score",
    "sklearn.linear_model.LogisticRegression": "fit predict predict_proba score",
    "sklearn.linear_model.Ridge": "fit predict score",
    "sklearn.linear_model.Lasso": "fit predict score",
    "umap.UMAP": "fit transform fit_transform",
    "statsmodels.stats.power.TTestIndPower": "solve_power power",
    "statsmodels.stats.power.TTestPower": "solve_power power",
    "statsmodels.api.OLS": "fit",
    "statsmodels.api.WLS": "fit",
    "statsmodels.api.GLM": "fit",
    "statsmodels.api.Logit": "fit",
}
_METHODS = {k: frozenset(v.split()) for k, v in _METHODS.items()}
_FIELDS = set("""shape size ndim dtype dtypes columns index values loc iloc name T
    statistic pvalue df correlation slope intercept stderr params pvalues bse
    labels_ components_ explained_variance_ratio_ coef_ intercept_ cluster_centers_
    obs var obs_names var_names obsm X n_obs n_vars""".split())
# No arbitrary callbacks or expression engines, including callbacks supplied
# by a previous kernel cell. Literal selectors are permitted for common plots.
_CALLBACKS = {"converters", "date_parser", "on_bad_lines", "key", "backend",
              "func", "aggfunc", "estimator", "metric", "weights", "init",
              "skiprows", "usecols", "engine", "errorbar", "fmt", "cdf",
              "mapper", "float_format", "optimal_ordering", "row_linkage",
              "col_linkage", "connectivity", "transformer", "by"}
_CALLBACK_POSITIONS = {
    "scipy.spatial.distance.pdist": {1}, "scipy.spatial.distance.cdist": {2},
    "scipy.cluster.hierarchy.linkage": {2}, "scipy.stats.kstest": {1},
    "sklearn.metrics.silhouette_score": {2}, "numpy.genfromtxt": {6},
    "numpy.loadtxt": {4}, _TABLE + ".groupby": {0}, _SERIES + ".groupby": {0},
    _TABLE + ".rename": {0}, _SERIES + ".rename": {0},
    _TABLE + ".duplicated": {0}, _TABLE + ".drop_duplicates": {0},
}


def _reject(node, message):
    raise ValueError(f"Python 第 {getattr(node, 'lineno', 1)} 行：{message}")


def _literal_option(node):
    try:
        ast.literal_eval(node)
    except (ValueError, TypeError):
        _reject(node, "请使用明确的内置选项，禁止传入动态回调。")


@dataclass(frozen=True)
class _Grouped:
    api: str
    as_index: bool


def _bool_option(node, name, default):
    for kw in node.keywords:
        if kw.arg == name:
            if not isinstance(kw.value, ast.Constant) or type(kw.value.value) is not bool:
                _reject(kw, f"请明确指定 {name}=True 或 False，以核对返回类型。")
            return kw.value.value
    return default


def _result(path, owner, node):
    if path == "matplotlib.pyplot.subplots":
        return (_FIG, _AXES)
    if path == "matplotlib.pyplot.figure":
        return _FIG
    if path in _METHODS:
        return path
    if path.startswith("seaborn.") and path.endswith("plot") and not path.endswith("clustermap"):
        return _AXES
    if path.startswith(("anndata.", "scanpy.read_")):
        return _OBS
    if path in {"pandas.Series", "pandas.to_numeric", "pandas.to_datetime"}:
        return _SERIES
    if path.startswith(("pandas.", "scanpy.get.")):
        if path.endswith(".groupby"):
            # pandas 2.x accepts positional as_index, but its position changes
            # across releases. Require keywords beyond the grouping columns.
            if len(node.args) > 1:
                _reject(node, "groupby 请用命名参数指定分组列以外的选项。")
            return _Grouped(_SERIES_GROUP if owner == _SERIES else _TABLE_GROUP,
                            _bool_option(node, "as_index", True))
        if isinstance(owner, _Grouped):
            if owner.as_index and (owner.api == _SERIES_GROUP or path.endswith(".size")):
                return _SERIES
            return _TABLE
        if path.endswith(".duplicated") or path == _TABLE + ".nunique":
            return _SERIES
        if path == _SERIES + ".nunique":
            return None  # A scalar count is not a Series producer.
        if path.endswith((".drop_duplicates", ".reset_index")) and _bool_option(node, "inplace", False):
            return None
        if path == _SERIES + ".reset_index" and not _bool_option(node, "drop", False):
            return _TABLE
        if path.endswith(".to_numpy"):
            return _ARRAY
        if path.endswith((".tolist", ".to_list", ".to_csv", ".to_excel", ".to_parquet")):
            return None
        if owner == _SERIES and not path.endswith(".to_frame"):
            return _SERIES
        return _TABLE
    if path.endswith(".fit") or path == _OBS + ".copy":
        return owner
    if path.startswith("numpy.") or path.endswith((".transform", ".fit_transform", ".fit_predict", ".predict")):
        return _ARRAY
    return None


class _Check:
    def __init__(self):
        self.imports = {}
        self.variables = {}
        self.calls = {}

    def data_argument(self, node, *, selector=False):
        """A prior kernel binding can be a function, even in a subscript.

        Permit inline literals, masks and data from known producers. Bare
        variables from previous cells are intentionally not sufficient here.
        """
        if isinstance(node, (ast.List, ast.Tuple, ast.Slice)):
            for child in ast.iter_child_nodes(node):
                if not isinstance(child, ast.expr_context):
                    self.data_argument(child, selector=selector)
            return
        kind = self.value(node)
        if isinstance(node, (ast.Constant, ast.UnaryOp, ast.Compare, ast.BinOp)):
            return
        if kind in {_TABLE, _SERIES, _ARRAY, "literal", "mask"}:
            return
        if selector:
            _reject(node, "行列选择不能使用来源不明的回调。请直接写出列名、切片或本段生成的布尔条件。")
        _reject(node, "该参数可执行回调。请直接传入数据、已发布包产生的数组或分布名。")

    def bind(self, node, name, source):
        if (name in _GLUE or name.startswith("_") or name in self.variables
                or (name in self.imports and self.imports[name] != source)):
            _reject(node, "不能覆盖包、内置函数或变量绑定，请更换别名。")
        self.imports[name] = source

    def assign(self, target, kind):
        if isinstance(target, (ast.Tuple, ast.List)):
            if isinstance(kind, tuple) and len(target.elts) != len(kind):
                _reject(target, "解包数量与已知返回值不符。")
            for i, elt in enumerate(target.elts):
                self.assign(elt, kind[i] if isinstance(kind, tuple) else None)
        elif isinstance(target, ast.Name):
            if target.id in self.imports or target.id in _GLUE or target.id.startswith("__"):
                _reject(target, "不能改写已绑定的包或内置函数。")
            self.variables[target.id] = kind
        elif isinstance(target, ast.Subscript) and self.value(target.value) in {_TABLE, _SERIES}:
            self.data_argument(target.slice, selector=True)
        else:
            _reject(target, "只允许写入本地变量或数据表列，不可改写函数或模块。")

    def statement(self, node):
        if isinstance(node, (ast.ImportFrom, ast.Import)):
            module = ""
            if isinstance(node, ast.ImportFrom):
                if node.level or node.module not in _MODULES:
                    _reject(node, "请从已登记的发行包显式导入函数。")
                module = node.module + "."
            for item in node.names:
                source = module + item.name
                if source not in _MODULES and not (module and source in _CALLS):
                    _reject(node, "此包或函数未登记。请核实公开 API 后扩充清单，禁止本地替代。")
                if module or item.asname:
                    self.bind(node, item.asname or item.name, source)
                else:
                    root = item.name.split(".")[0]
                    self.bind(node, root, root)
        elif isinstance(node, ast.Assign):
            kind = self.value(node.value)
            if isinstance(node.value, (ast.List, ast.Tuple, ast.Constant)):
                try:
                    ast.literal_eval(node.value)
                except (ValueError, TypeError):
                    pass
                else:
                    kind = "literal"
            if isinstance(node.value, (ast.Compare, ast.BinOp)):
                kind = "mask"
            for target in node.targets:
                self.assign(target, kind)
        elif isinstance(node, ast.Expr):
            self.value(node.value)
        else:
            _reject(node, "请直接调用已发布包的函数，禁止自定义算法、循环或动态控制流。")

    def qualified(self, node):
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name) and node.id in self.imports:
            return ".".join([self.imports[node.id], *reversed(parts)])
        return None

    def call(self, node):
        owner = None
        path = self.qualified(node.func)
        if path:
            if path not in _CALLS:
                _reject(node, "未登记该包函数。请改用已核准的公开 API。")
        elif isinstance(node.func, ast.Name) and node.func.id in _GLUE:
            path = node.func.id
        elif isinstance(node.func, ast.Attribute):
            owner = self.value(node.func.value)
            name = node.func.attr
            api = owner.api if isinstance(owner, _Grouped) else owner
            if name not in _METHODS.get(api, ()):
                _reject(node, "无法确认方法来源。请在同一段代码中直接调用已登记包函数。")
            path = api + "." + name
        else:
            _reject(node, "不能调用未知函数或执行动态代码。请显式导入并调用已登记的包函数。")
        for i, arg in enumerate(node.args):
            if path == "scipy.stats.kstest" and i == 0:
                self.data_argument(arg)
                continue
            if i in _CALLBACK_POSITIONS.get(path, ()):
                _literal_option(arg)
            self.value(arg)
        for kw in node.keywords:
            if not kw.arg or kw.arg.startswith("_"):
                _reject(node, "请显式提供参数名，禁止动态参数展开。")
            if path == "scipy.stats.kstest" and kw.arg == "rvs":
                self.data_argument(kw.value)
                continue
            if (kw.arg in _CALLBACKS or (path.endswith(".rename") and kw.arg in {"columns", "index"})
                    or (path.endswith((".duplicated", ".drop_duplicates")) and kw.arg in {"subset", "keep"})):
                _literal_option(kw.value)
            if kw.arg == "backend":
                _reject(kw, "请使用默认绘图后端，禁止加载外部模块。")
            self.value(kw.value)
        if path not in _GLUE:
            self.calls[path] = None
        return _result(path, owner, node)

    def value(self, node):
        if isinstance(node, ast.Call):
            return self.call(node)
        if isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in self.imports:
                _reject(node, "不能转存模块或函数。请直接调用包 API。")
            return self.variables.get(node.id)
        if isinstance(node, ast.Constant):
            return None
        if isinstance(node, ast.Attribute):
            if node.attr == "__version__" and self.qualified(node.value) in _MODULES:
                return None
            if node.attr not in _FIELDS:
                _reject(node, "只允许读取已登记的结果字段。")
            kind = self.value(node.value)
            if node.attr in {"loc", "iloc"} and kind in {_TABLE, _SERIES}:
                return kind
            if node.attr in {"obs", "var"} and kind == _OBS:
                return _TABLE
            if node.attr in {"values", "T", "X"} and kind in {_TABLE, _SERIES, _ARRAY, _OBS}:
                return _ARRAY
            return None
        if isinstance(node, ast.Subscript):
            kind = self.value(node.value)
            # pandas accepts a function for df[...], df.loc[...] and iloc.
            # Also guard unknown receivers, which may be retained dataframes.
            self.data_argument(node.slice, selector=True)
            if isinstance(kind, tuple):
                return kind[node.slice.value] if isinstance(node.slice, ast.Constant) and type(node.slice.value) is int and 0 <= node.slice.value < len(kind) else None
            if kind == _TABLE and isinstance(node.slice, ast.Constant):
                return _SERIES
            if isinstance(kind, _Grouped) and kind.api == _TABLE_GROUP and isinstance(node.slice, ast.Constant):
                return _Grouped(_SERIES_GROUP, kind.as_index)
            return kind
        if isinstance(node, (ast.List, ast.Tuple, ast.Dict, ast.Slice)):
            if isinstance(node, ast.Dict) and None in node.keys:
                _reject(node, "不允许动态字典展开。")
            for child in ast.iter_child_nodes(node):
                if not isinstance(child, ast.expr_context):
                    self.value(child)
            return None
        if (isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub))
                and isinstance(node.operand, ast.Constant) and type(node.operand.value) in (int, float)):
            return None
        if isinstance(node, ast.Compare):
            for item in [node.left, *node.comparators]:
                self.value(item)
            return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.BitAnd, ast.BitOr)):
            if isinstance(node.left, ast.Compare) and isinstance(node.right, ast.Compare):
                self.value(node.left)
                self.value(node.right)
                return None
        _reject(node, "禁止手写计算、回调或动态表达式。请改用已发布的统计或模型函数。")


def inspect_python(code: str, *, packages=None) -> list[str]:
    """Return distinct calls, optionally appending explicit import roots on success.

    Imports are reported even if they are not called. Never mutate the caller's
    list until the entire submission has passed validation.
    """
    if not isinstance(code, str) or not code.strip() or len(code) > 256_000:
        raise ValueError("请提交非空、最多 256000 字符的完整 Python 代码。")
    try:
        tree = ast.parse(code, mode="exec")
        checker = _Check()
        for stmt in tree.body:
            checker.statement(stmt)
        if packages is not None:
            for source in checker.imports.values():
                root = source.split(".", 1)[0]
                if root != "importlib" and root not in packages:
                    packages.append(root)
        return list(checker.calls)
    except SyntaxError as exc:
        raise ValueError(f"Python 第 {exc.lineno or 1} 行：语法错误，请提供可解析的完整代码。") from None
    except (RecursionError, OverflowError, UnicodeError) as exc:
        raise ValueError("Python 代码过深或编码异常，无法核对包函数。") from exc
