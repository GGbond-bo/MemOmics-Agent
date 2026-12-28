"""Static checks and an isolated pandas preamble test with synthetic data."""
import importlib.util
import subprocess
import sys
import unittest
from unittest.mock import patch

from memomics.published_python import inspect_python
from memomics.published_runtime import python_prelude


class PublishedPythonTest(unittest.TestCase):
    def reject(self, *sources):
        for code in sources:
            with self.subTest(code=code[:60]), self.assertRaises(ValueError):
                inspect_python(code)

    def test_aliases_canonical_names_and_seen_order(self):
        self.assertEqual(inspect_python("""
from scipy import stats as s
from statsmodels.stats.multitest import multipletests as adjust
r = s.ttest_ind(x, y, equal_var=False)
p = s.ttest_ind(u, v, equal_var=False).pvalue
print(adjust([p, r.pvalue], method='fdr_bh')[1])
"""), ["scipy.stats.ttest_ind", "statsmodels.stats.multitest.multipletests"])
        self.assertEqual(inspect_python("import scipy.stats; scipy.stats.wilcoxon(before, after)"),
                         ["scipy.stats.wilcoxon"])

    def test_no_module_import_or_analysis_at_check_time(self):
        source = "import numpy as np; print(np.__version__); print(np.median([1,2,3]))"
        with patch("builtins.__import__", side_effect=AssertionError("must not import")):
            result = inspect_python(source)
        self.assertEqual(result, ["numpy.median"])
        self.assertEqual(inspect_python("import scipy; print('no call')"), [])

    def test_column_selection_group_summary_and_output(self):
        calls = inspect_python("""
import pandas as pd
import numpy as np
t = pd.read_csv("input.csv")
t = t.loc[(t['group'] == 'A') & (t['batch'] == 3), :]
t['value'] = pd.to_numeric(t['value'])
print(t.groupby('group')['value'].median())
out = t.merge(other, on='id')
out.to_csv("table.csv", index=False)
print(np.quantile(t['value'], [0.25, 0.75]))
""")
        self.assertEqual(calls, ["pandas.read_csv", "pandas.to_numeric", "pandas.DataFrame.groupby",
                                 "pandas.api.typing.SeriesGroupBy.median", "pandas.DataFrame.merge",
                                 "pandas.DataFrame.to_csv", "numpy.quantile"])

    def test_grouped_counts_preserve_receiver_types(self):
        source = """import pandas as pd
t = pd.DataFrame(metadata)
g = t.groupby('group')
g['donor'].nunique().to_frame('people')
g.size().to_frame('rows')
g[['donor']].nunique().reset_index()
t.groupby('group', as_index=False)['donor'].nunique().set_index('group')
t.groupby('group', as_index=False).size().set_index('group')
t.groupby('group')['donor'].count().reset_index().set_index('group')
t.nunique().to_list()
t.duplicated(subset=['group', 'donor'], keep=False).to_list()
t.drop_duplicates(['group', 'donor']).set_index('group')
t['donor'].drop_duplicates().to_list()
t['donor'].duplicated(keep=False).to_list()
"""
        calls = inspect_python(source)
        for api in ("pandas.api.typing.SeriesGroupBy.nunique", "pandas.api.typing.DataFrameGroupBy.nunique",
                    "pandas.DataFrame.duplicated", "pandas.DataFrame.drop_duplicates",
                    "pandas.Series.duplicated", "pandas.Series.drop_duplicates",
                    "pandas.DataFrame.nunique", "pandas.Series.to_frame", "pandas.DataFrame.set_index"):
            self.assertIn(api, calls)

    def test_grouped_counts_reject_unknown_sources_and_callbacks(self):
        prefix = "import pandas as pd; t = pd.DataFrame(metadata); "
        self.reject(*(prefix + query for query in (
            "unknown.nunique()", "unknown.drop_duplicates()", "unknown.duplicated()",
            "t.groupby('group').agg(custom)", "t.groupby('group')['donor'].apply(fn)",
            "t.groupby('group', as_index=custom).size()", "t.groupby('group')[choose].nunique()",
            "t.duplicated(subset=callback)", "t.drop_duplicates([callback])",
            "t['donor'].nunique().to_frame()", "t.nunique().set_index('x')",
            "t.drop_duplicates(inplace=True).to_csv('out.csv')",
            "t.groupby('group', as_index=False).size().to_frame()",
            "t.groupby('group')['donor'].nunique().set_index('x')",
        )))

    @unittest.skipUnless(importlib.util.find_spec("pandas"), "needs pandas")
    def test_published_pandas_counts_actual_donors_and_repeated_observations(self):
        source = """
import pandas as pd
t = pd.DataFrame({'group':['A','A','B','B'], 'donor':['d1','d1','d2','d3']})
print(t.groupby('group').size().to_list())
print(t.groupby('group')['donor'].nunique().to_frame('n')['n'].to_list())
print(t.duplicated(subset=['group', 'donor'], keep=False).to_list())
print(t.drop_duplicates(['group', 'donor']).groupby('group').size().to_list())
print(t.groupby('group')[['donor']].nunique()['donor'].to_list())
print(t.groupby('group', as_index=False)['donor'].nunique()['donor'].to_list())
print(t.nunique().to_list(), t['donor'].nunique())
"""
        packages = []
        calls = inspect_python(source, packages=packages)
        run = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-"],
                             input=python_prelude(calls, packages=packages) + source,
                             text=True, encoding="utf-8", capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        trace, *rows = run.stdout.splitlines()
        self.assertIn("pandas==", trace)
        self.assertIn("pandas.api.typing.SeriesGroupBy.nunique", trace)
        self.assertEqual(rows, ["[2, 2]", "[1, 2]", "[True, True, False, False]",
                                "[1, 2]", "[1, 2]", "[1, 2]", "[2, 3] 3"])

    def test_estimators_and_plots(self):
        calls = inspect_python("""
from sklearn.decomposition import PCA
from sklearn.cluster import KMeans as Cluster
import matplotlib.pyplot as plt
import seaborn as sns
pcs = PCA(n_components=2).fit_transform(data)
model = Cluster(n_clusters=3, random_state=0)
labels = model.fit_predict(pcs)
fig, ax = plt.subplots(figsize=(7, 5))
sns.scatterplot(x=pcs[:, 0], y=pcs[:, 1], hue=labels, ax=ax)
ax.set_xlabel('PC1')
fig.savefig('pca.svg')
""")
        self.assertIn("sklearn.decomposition.PCA.fit_transform", calls)
        self.assertIn("sklearn.cluster.KMeans.fit_predict", calls)
        self.assertIn("matplotlib.figure.Figure.savefig", calls)

    def test_supported_data_packages_do_not_need_local_install(self):
        self.assertEqual(inspect_python("""
import scanpy as sc
a = sc.read_h5ad('example.h5ad')
sc.pp.normalize_total(a)
sc.pp.log1p(a)
sc.tl.pca(a)
sc.pl.pca(a, color='group')
"""), ["scanpy.read_h5ad", "scanpy.pp.normalize_total", "scanpy.pp.log1p",
       "scanpy.tl.pca", "scanpy.pl.pca"])

    def test_import_does_not_excuse_custom_computation(self):
        self.reject(
            "import scipy.stats as s; p = (a - b) / se",
            "import numpy as np; np.median(x); result = x @ y",
            "import numpy as np; print(np.mean(x) * n)",
            "import numpy as np; a = np.sqrt(np.sum(x))",
            "def custom_p(x):\n    return x",
            "class Model:\n    pass",
            "f = lambda x: x",
            "for x in values:\n    print(x)",
            "a = [x for x in values]",
            "while True:\n    pass",
            "import numpy as np; a = np.median([x*x for x in xs])",
            "import numpy as np; np.mean(x, axis=(v:=1))",
            "import numpy as np; result = np.median(x); result += 1",
            "import numpy as np; x = np.median(a); print(f'{x * 2}')",
        )

    def test_only_bound_package_functions_and_methods(self):
        self.reject(
            "some_object.fit(x)",
            "fake.median(data)",
            "import pandas as pd; fake = pd; fake.read_csv('table.csv')",
            "from scipy.stats import ttest_ind as test; test = x; test(a,b)",
            "import numpy as np; np.median = caller",
            "import numpy as np; np = x; np.median(a)",
            "import numpy as np; import pandas as np",
            "import numpy as np; np.median.custom(x)",
            "import numpy as np; np.not_a_function(x)",
            "import scipy.stats as s; unknown = s.ttest_ind; unknown(a,b)",
            "import os as np; np.median(x)",
            "import scipy.stats as st; st.ttest_ind = st.wilcoxon",
            "import numpy as print; print(x)",
            "from .scipy.stats import ttest_ind",
            "from scipy.stats import *",
            "print = callback; print(x)",
        )

    def test_no_dynamic_calls_shell_or_callbacks(self):
        self.reject(
            "eval(code)", "exec(source)", "compile(source, 'x', 'exec')",
            "getattr(pkg, 'fn')(data)", "__import__('os')",
            "import subprocess; subprocess.run(command)",
            "import numpy as np; np.load('object.npy', allow_pickle=True)",
            "import pandas as pd; pd.read_csv('x', converters={'a': callback})",
            "import pandas as pd; pd.read_csv('x').groupby(custom_group)",
            "import pandas as pd; pd.read_csv('x').rename(columns=custom_mapping)",
            "from scipy.spatial.distance import pdist; pdist(x, my_metric)",
            "from scipy.stats import kstest; kstest(x, custom_cdf)",
            "from sklearn.metrics import silhouette_score; silhouette_score(x, y, metric=my_metric)",
            "import matplotlib.pyplot as plt; plt.savefig('test.svg', backend='module://test')",
            "import pandas as pd; pd.read_csv('x').apply(f)",
            "import pandas as pd; pd.read_csv('x').eval('column')",
            "import numpy as np; np.median(*values)",
            "import numpy as np; np.median(x, **args)",
            "import numpy as np; np.median(x, axis=eval(code))",
            "import numpy as np; np.median(x[callback()])",
            "assert dynamic()", "from local_algorithm import stat",
        )

    def test_invalid_or_oversized_sources(self):
        self.reject("", "  ", "\x00", "a = (", "print(1)\n" * 35000, "\udfff")
        with self.assertRaises(ValueError):
            inspect_python(None)

    def test_package_roots_even_for_import_only_and_no_partial_results(self):
        roots = ["pandas"]
        self.assertEqual(inspect_python("""
from scipy.stats import median_abs_deviation as mad
from importlib.metadata import version
import scanpy as sc
import numpy as np
import pandas
from scipy import stats
""", packages=roots), [])
        self.assertEqual(roots, ["pandas", "scipy", "scanpy", "numpy"])
        with self.assertRaises(ValueError):
            inspect_python("import seaborn; eval(code)", packages=roots)
        self.assertNotIn("seaborn", roots)

    def test_old_kernel_callbacks_in_selectors_and_distributions(self):
        frame = "import pandas as pd; df = pd.read_csv('input.csv'); "
        self.reject(*(frame + query for query in (
            "df.loc[callback]", "df.iloc[callback]", "df[callback]",
            "df.loc[:, callback]", "df.iloc[callback, 1] = 0",
            "f = callback; df.loc[f, 'x']", "df.loc[callbacks[0]]",
            "df.loc[callback, 'x'] = 5", "df.loc[[callback]]",
        )))
        kstest = "from scipy.stats import kstest; "
        self.reject(*(kstest + query for query in (
            "kstest(my_rvs, 'norm')", "kstest(rvs=my_rvs, cdf='norm')",
            "f = my_rvs; kstest(f, 'norm')", "kstest([1,2,3], my_cdf)",
            "kstest([1,2,3], cdf=my_cdf)",
        )))
        self.assertEqual(inspect_python(kstest + "x = [1,2,3]; kstest(x, 'norm')"),
                         ["scipy.stats.kstest"])
        self.assertIn("scipy.stats.kstest", inspect_python(frame + kstest +
            "mask = df['age'] > 18; kstest(df.loc[mask, 'score'], 'norm')"))
        self.assertIn("scipy.stats.kstest", inspect_python(kstest +
            "import numpy as np; kstest(rvs=np.array([1,2,3]), cdf='norm')"))


if __name__ == "__main__":
    unittest.main()
