"""Offline checks of the public-package two-group skill against actual APIs."""
import contextlib
import csv
import importlib.util
import io
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (ROOT / "memomics_home/skills/bioinformatics/statistical-design-review/"
          "scripts/two_group_compare.py")


def load_template():
    spec = importlib.util.spec_from_file_location("two_group_compare", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TemplateDependencyTest(unittest.TestCase):
    def test_missing_dependency_stops_without_fallback(self):
        with mock.patch.dict(sys.modules, {"scipy": None}):
            with self.assertRaisesRegex(ImportError, "无手写替代"):
                load_template()


class PublishedTwoGroupTest(unittest.TestCase):
    a = [2.2, 5.4, 1.9, 3.7]
    b = [9.0, 6.1, 5.8, 8.2, 4.9, 6.6]

    @classmethod
    def setUpClass(cls):
        try:
            cls.tool = load_template()
        except ImportError as exc:
            raise unittest.SkipTest(f"requires locked analysis packages: {exc}") from exc

    def test_locked_releases_and_incompatible_version(self):
        lock = (ROOT / "requirements-lock.txt").read_text(encoding="utf-8").splitlines()
        for name, release in self.tool.RELEASES.items():
            self.assertIn(f"{name}=={release}", lock)
        with mock.patch.object(self.tool.scipy, "__version__", "0.0.dev0"):
            with self.assertRaisesRegex(ImportError, "无手写替代"):
                load_template()

    def test_pinned_selftest_runs_from_an_unrelated_working_directory(self):
        from memomics import published_policy as policy

        checked = policy.prepare_tool_call(
            "terminal", {"command": f"python -I {policy._TEMPLATE} --selftest"})
        with tempfile.TemporaryDirectory(prefix="unrelated cwd ") as directory:
            completed = subprocess.run(
                shlex.split(checked["command"]), cwd=directory, capture_output=True,
                encoding="utf-8", timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        for name, release in self.tool.RELEASES.items():
            self.assertIn(f"{name}={release}", completed.stderr)

    def test_welch_and_hedges_on_unbalanced_groups(self):
        import numpy as np
        from scipy import stats
        from statsmodels.stats.meta_analysis import effectsize_smd
        ref = stats.ttest_ind(self.a, self.b, equal_var=False, alternative="two-sided")
        with mock.patch.object(stats, "ttest_ind", wraps=stats.ttest_ind) as api:
            self.assertEqual(self.tool.welch_ttest(self.a, self.b),
                             (ref.statistic, ref.df, ref.pvalue))
            api.assert_called_once()
        expected, _ = effectsize_smd(np.mean(self.b), np.std(self.b, ddof=1), len(self.b),
                                     np.mean(self.a), np.std(self.a, ddof=1), len(self.a))
        with mock.patch.object(self.tool.meta_analysis, "effectsize_smd", wraps=effectsize_smd) as api:
            self.assertEqual(self.tool.hedges_g(self.a, self.b), expected)
            api.assert_called_once()
        self.assertGreater(expected, 0)
        self.assertAlmostEqual(self.tool.hedges_g(self.b, self.a), -expected)

    def test_bh_ties_and_power_planning(self):
        from statsmodels.stats.multitest import multipletests
        from statsmodels.stats.power import TTestIndPower
        p = [1.0, 0.01, 0.86, 0.01, 0]
        with mock.patch.object(self.tool.multitest, "multipletests", wraps=multipletests) as api:
            self.assertEqual(self.tool.bh_fdr(p), multipletests(p, method="fdr_bh")[1].tolist())
            api.assert_called_once()
        mde = self.tool.mde_two_sample(6)
        self.assertAlmostEqual(TTestIndPower().power(effect_size=mde, nobs1=6, ratio=1,
                                                     alpha=.05, alternative="two-sided"), .8, places=5)
        with self.assertRaises(ValueError):
            self.tool.mde_two_sample(1)

    def test_cli_fixed_header_and_runtime_trace(self):
        with tempfile.TemporaryDirectory() as folder:
            data, output = (Path(folder) / f for f in ["in.csv", "out.csv"])
            data.write_text("gene,group,expr,sample,donor\n" + "".join(
                f"x,{group},{v},{group}{i},d{group}{i}\n" for group, values in [("A", self.a), ("B", self.b)]
                for i, v in enumerate(values)
            ), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            args = [str(SCRIPT), "--input", str(data), "--groups", "A,B", "--output", str(output)]
            with mock.patch.object(sys, "argv", args), contextlib.redirect_stdout(stdout), \
                    contextlib.redirect_stderr(stderr):
                self.assertEqual(self.tool.main(), 0)
            with output.open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 1)
            self.assertEqual(list(rows[0]), ["gene", "mean_A", "mean_B", "pvalue", "effect_size",
                                             "qvalue", "test_method", "differential"])
            self.assertGreater(float(rows[0]["effect_size"]), 0)
            self.assertIn("未套用平衡设计", stdout.getvalue())
            self.assertIn("differential 判据 = q", stdout.getvalue())
            self.assertIn("两组独立对象数", stderr.getvalue())
            self.assertIn("未提供批次列", stderr.getvalue())
            for name, release in self.tool.RELEASES.items():
                self.assertIn(f"{name}={release}", stderr.getvalue())
            for function in ["ttest_ind", "effectsize_smd", "multipletests", "solve_power"]:
                self.assertIn(function, stderr.getvalue())

    def test_real_welch_underflow_stops_family_before_bh_or_output(self):
        from scipy import stats
        a, b = range(100), range(1000000, 1000100)
        self.assertEqual(stats.ttest_ind(a, b, equal_var=False, alternative="two-sided").pvalue, 0)
        with tempfile.TemporaryDirectory() as folder:
            src, dst = Path(folder) / "in.csv", Path(folder) / "out.csv"
            src.write_text("gene,group,expr,sample,donor\n" + "".join(
                f"{gene},{group},{v},s{group}{i},p{group}{i}\n"
                for gene, second in [("normal", a), ("underflow", b)]
                for group, values in [("A", a), ("B", second)] for i, v in enumerate(values)
            ), encoding="utf-8")
            args = [str(SCRIPT), "--input", str(src), "--groups", "A,B", "--output", str(dst)]
            with mock.patch.object(sys, "argv", args), contextlib.redirect_stderr(io.StringIO()), \
                    mock.patch.object(self.tool, "bh_fdr") as bh, self.assertRaisesRegex(ValueError, "数值下溢"):
                self.tool.main()
            bh.assert_not_called()
            self.assertFalse(dst.exists())

    def test_only_confirmed_independent_unit_column_is_accepted(self):
        header = "gene,group,expr,sample"
        rows = ["x,A,1,a1", "x,A,2,a2", "x,B,3,b1", "x,B,4,b2"]
        copied = [row + "," + row.split(",")[-1].upper() for row in rows]
        with tempfile.TemporaryDirectory() as folder:
            src, dst = Path(folder) / "in.csv", Path(folder) / "out.csv"
            for names, body, options, reason in [
                (header, rows, [], "缺少独立对象列"),
                (header, rows, ["--unit-col", "sample"], "不能把 sample"),
                (header.replace("sample", "样本编号"), rows, ["--unit-col", "样本编号"], "不能把 sample"),
                (header + ",donor", copied, [], "完全相同"),
                (header + ",custom_id", copied, ["--unit-col", "custom_id"], "完全相同"),
                (header.replace("sample", "donor"), rows, [], "缺少 sample"),
            ]:
                src.write_text("\n".join([names, *body]), encoding="utf-8")
                args = [str(SCRIPT), "--input", str(src), "--groups", "A,B", "--output", str(dst), *options]
                with self.subTest(names=names, options=options), mock.patch.object(sys, "argv", args), \
                        mock.patch.object(self.tool, "compare") as compare, contextlib.redirect_stderr(io.StringIO()), \
                        self.assertRaisesRegex(ValueError, reason):
                    self.tool.main()
                compare.assert_not_called()
                self.assertFalse(dst.exists())

    def test_existing_output_and_input_are_preserved_before_read(self):
        with tempfile.TemporaryDirectory() as folder:
            src, dst = Path(folder) / "in.csv", Path(folder) / "old.csv"
            src.write_bytes(b"input")
            dst.write_bytes(b"previous report")
            alias = Path(folder) / "input_alias.csv"
            alias.hardlink_to(src)
            for target in (src, dst, alias, Path(folder)):
                args = [str(SCRIPT), "--input", str(src), "--groups", "A,B", "--output", str(target)]
                with self.subTest(target=target), mock.patch.object(sys, "argv", args), \
                        mock.patch.object(self.tool, "load_long") as load, \
                        contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaisesRegex(ValueError, "已存在"):
                        self.tool.main()
                    load.assert_not_called()
                    with self.assertRaisesRegex(ValueError, "已存在"):
                        self.tool.write_csv([], ["A", "B"], target)
            self.assertEqual(src.read_bytes(), b"input")
            self.assertEqual(dst.read_bytes(), b"previous report")

    @unittest.skipUnless(os.name == "nt" and hasattr(Path, "is_junction"), "Windows junctions")
    def test_directory_junction_does_not_redirect_output(self):
        import _winapi
        with tempfile.TemporaryDirectory() as folder:
            actual, link = Path(folder) / "actual", Path(folder) / "link"
            actual.mkdir()
            _winapi.CreateJunction(str(actual), str(link))
            with self.assertRaisesRegex(ValueError, "目录联接"):
                self.tool.write_csv([], ["A", "B"], link / "out.csv")
            self.assertFalse((actual / "out.csv").exists())

    def test_symlinks_and_dangling_links_are_never_followed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src, missing = root / "old.csv", root / "missing.csv"
            src.write_bytes(b"keep")
            for target in (src, missing):
                link = root / ("link_" + target.name)
                try:
                    link.symlink_to(target)
                except OSError as exc:
                    if getattr(exc, "winerror", None) != 1314:
                        raise
                    # Windows without the symlink privilege still exercises the
                    # dangling-directory-entry check, separately from O_EXCL.
                    with mock.patch.object(os.path, "lexists", return_value=True), \
                            self.assertRaisesRegex(ValueError, "链接"):
                        self.tool.write_csv([], ["A", "B"], link)
                else:
                    with self.assertRaisesRegex(ValueError, "链接"):
                        self.tool.write_csv([], ["A", "B"], link)
                    self.assertTrue(link.is_symlink())
            self.assertEqual(src.read_bytes(), b"keep")
            self.assertFalse(missing.exists())

    def test_exclusive_creation_even_when_precheck_races(self):
        with tempfile.TemporaryDirectory() as folder:
            dst = Path(folder) / "out.csv"
            def racing_open(path, mode, **kwargs):
                dst.write_bytes(b"created by another writer")
                return open(path, mode, **kwargs)
            with mock.patch.object(self.tool, "open", racing_open, create=True), \
                    self.assertRaisesRegex(ValueError, "已存在"):
                self.tool.write_csv([], ["A", "B"], dst)
            self.assertEqual(dst.read_bytes(), b"created by another writer")

    @unittest.skipUnless(os.name == "nt", "Windows streams")
    def test_no_alternate_data_streams(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "input.csv"
            src.write_bytes(b"input")
            with self.assertRaisesRegex(ValueError, "备用数据流"):
                self.tool.write_csv([], ["A", "B"], str(src) + ":extra.csv")
            self.assertFalse(os.path.exists(str(src) + ":extra.csv"))

    def test_invalid_precision_stops_before_analysis_or_csv_creation(self):
        with tempfile.TemporaryDirectory() as folder:
            dst = Path(folder) / "out.csv"
            for digits in (-1, 0, 16, 100000000):
                args = [str(SCRIPT), "--input", "unused.csv", "--groups", "A,B",
                        "--output", str(dst), "--digits", str(digits)]
                with self.subTest(digits=digits), mock.patch.object(sys, "argv", args), \
                        mock.patch.object(self.tool, "load_long") as load, \
                        contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaisesRegex(ValueError, "digits"):
                        self.tool.main()
                    load.assert_not_called()
                    with self.assertRaisesRegex(ValueError, "digits"):
                        self.tool.write_csv([], ["A", "B"], dst, digits=digits)
                    self.assertFalse(dst.exists())

    def test_tiny_nonzero_probabilities_survive_csv_and_report(self):
        data = {"x": {"A": list(range(10)), "B": list(range(1000, 1010))},
                "y": {"A": self.a, "B": self.b}}
        rows = self.tool.compare(data, list(data), ["A", "B"])
        for key in ("pvalue", "qvalue"):
            self.assertTrue(0 < rows[0][key] < 1e-15)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.tool.report(rows, ["A", "B"], "q")
        for key in ("pvalue", "qvalue"):
            self.assertIn(f"{rows[0][key]:.6e}", stdout.getvalue())
        with tempfile.TemporaryDirectory() as folder:
            for digits in (1, 6, 15):
                dst = Path(folder) / f"results_{digits}.csv"
                self.tool.write_csv(rows, ["A", "B"], dst, digits=digits)
                with dst.open(encoding="utf-8", newline="") as stream:
                    first = next(csv.DictReader(stream))
                for key in ("pvalue", "qvalue"):
                    self.assertGreater(float(first[key]), 0)
                    self.assertEqual(first[key], f"{rows[0][key]:.{digits}e}")
                self.assertEqual(first["differential"], "yes")

    def test_unverified_rows_stop_before_comparison_or_output(self):
        rows = ("x,A,1,a1,p1,run1\nx,A,2,a2,p2,run2\n"
                "x,B,5,b1,p3,run1\nx,B,6,b2,p4,run2\n")
        header = "gene,group,expr,sample,donor,batch\n"
        cases = [
            ("", "输入为空"),
            (header, "没有数据行"),
            (header.replace(",sample", ",other") + rows, "缺少 sample"),
            (header.replace(",donor", ", Sample ") + rows, "重复列名"),
            (header.replace(",donor", ",sample_id") + rows, "多个 sample"),
            (header.replace(",batch", ",subject_id") + rows, "多个 donor"),
            (header + rows.replace("a1,p1", ",p1"), "缺失"),
            (header + rows.replace("p1,", "N/A,"), "缺失"),
            (header + rows.replace(",run1", ","), "缺失"),
            (header + rows.replace("p2", "p1"), "独立对象对应多个样本"),
            (header.replace("donor", "Patient ID") + rows.replace("p3", "p1"), "配对"),
            (header.replace("donor", "subject_id") + rows.replace("p4", "p3"), "重复采样"),
            (header.replace("donor", "pair_id") + rows.replace("p3", "p1"), "配对"),
            (header + rows.replace("b1", "a1"), "同一样本"),
            (header + rows + rows.splitlines()[0], "同一指标重复"),
            (header + rows + "y,A,1,a1,p1,run1\n", "样本集合不完整"),
            (header + rows + "y,A,1,a1,p1,run2\n", "批次不一致"),
            (header + rows.replace("p3,run1", "p3,run3").replace("p4,run2", "p4,run4"), "完全混杂"),
            (header + rows.replace("x,B", "x,C"), "指定的两组"),
            (header + rows.replace("x,A", ",A"), "缺失"),
            (header + rows.replace("A,1,", "A,inf,"), "非有限"),
            (header + rows.replace("A,1,", "A,bad,"), "格式无效"),
            (header + rows.replace("p1,run1", "p1"), "列数"),
        ]
        with tempfile.TemporaryDirectory() as folder:
            src, dst = Path(folder)/"in.csv", Path(folder)/"out.csv"
            args = [str(SCRIPT), "--input", str(src), "--output", str(dst), "--groups", "A,B"]
            with mock.patch.object(sys, "argv", args), mock.patch.object(self.tool, "compare") as compare:
                for source, reason in cases:
                    with self.subTest(reason=reason), contextlib.redirect_stderr(io.StringIO()):
                        src.write_text(source, encoding="utf-8")
                        with self.assertRaisesRegex(ValueError, reason):
                            self.tool.main()
                        self.assertFalse(dst.exists())
                compare.assert_not_called()

    def test_aliases_missing_tokens_and_ambiguous_ids(self):
        header = "sample,donor.id,group,score,lane,gene\n"
        rows = ("s1,p1,A,1,l1,x\ns2,p2,A,2,l2,x\n"
                "s3,p3,B,5,l1,x\ns4,p4,B,6,l2,x\n")
        src_text = header + rows
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "long.csv"

            def load(text, **options):
                src.write_text(text, encoding="utf-8")
                return self.tool.load_long(src, "gene", "group", "score", ["A","B"], **options)

            for alias in ("donor.id", "ＤＯＮＯＲ．ＩＤ", "病人号", "参与者编号", "Person No.",
                          "patient-id", "patient_no", "供体 号", "对象编号"):
                with self.subTest(alias=alias), self.assertRaisesRegex(ValueError, "重复采样"):
                    load(src_text.replace("donor.id", alias).replace("p3", "p1"))
            with self.assertRaisesRegex(ValueError, "完全混杂"):
                load(src_text.replace("5,l1", "5,l3").replace("6,l2", "6,l4"))
            for missing in ("未知", "<NA>", "ＮＡ", "未填", "-", "missing", "n.a.", "undefined", "缺失"):
                with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, "缺失"):
                    load(src_text.replace("p1", missing))
            for ambiguous in (("p3", "P1"), ("p4", "ｐ１"), ("s4", "Ｓ１"), ("l2", "Ｌ１")):
                with self.subTest(ambiguous=ambiguous), self.assertRaisesRegex(ValueError, "歧义"):
                    load(src_text.replace(*ambiguous))
            for raw in ("p1", "s3", "l2"):
                with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "首尾空格"):
                    load(src_text.replace(raw, f" {raw}"))
            for alias in ("cell.id", "barcode", "行号", "library_no", "文库编号", "细胞核ID",
                          "index", "spot.id", "cell.barcode", "条形码"):
                with self.subTest(alias=alias), self.assertRaisesRegex(ValueError, "文库"):
                    load(src_text.replace("donor.id", alias), unit_col=alias)
            with self.assertRaisesRegex(ValueError, "文库"):
                load(src_text.replace("donor.id", "cell_id"))
            with self.assertRaisesRegex(ValueError, "文库"):
                load(src_text.replace("sample", "row.id"), sample_col="row.id")
            with contextlib.redirect_stderr(io.StringIO()):
                data, order = load(src_text)
            self.assertEqual(order, ["x"])
            self.assertEqual(data["x"], {"A": [1., 2.], "B": [5., 6.]})

    def test_complete_grid_custom_ids_and_order_independence(self):
        rows = ["x,A,1,a1,p1,run1", "x,A,2,a2,p2,run2",
                "x,B,5,b1,p3,run1", "x,B,6,b2,p4,run2"]
        rows += [s.replace("x,", "y,") for s in rows]
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "long.csv"
            logs = io.StringIO()
            for reverse in (False, True):
                src.write_text("marker,arm,score,tube,person_key,plate\n" +
                               "\n".join(reversed(rows) if reverse else rows), encoding="utf-8-sig")
                with contextlib.redirect_stderr(logs):
                    data, order = self.tool.load_long(
                        src, "marker", "arm", "score", ["A", "B"],
                        sample_col="tube", unit_col="person_key", batch_col="plate")
                self.assertEqual(set(order), {"x", "y"})
                self.assertEqual(data["x"], {"A": [1., 2.], "B": [5., 6.]})
                self.assertEqual(data["x"], data["y"])
                for result in self.tool.compare(data, order, ["A", "B"]):
                    self.assertGreater(result["effect_size"], 0)
                    self.assertEqual((result["n1"], result["n2"]), (2, 2))
            self.assertIn("未校正批次",logs.getvalue())
            self.assertIn("完整检验族 2 项", logs.getvalue())
            self.assertNotIn("p1", logs.getvalue())
            with self.assertRaisesRegex(ValueError, "不同列"):
                self.tool.load_long(src, "marker", "arm", "score", ["A", "B"],
                                    sample_col="tube", unit_col="tube")
            with self.assertRaisesRegex(ValueError, "缺少指定"):
                self.tool.load_long(src, "marker", "arm", "score", ["A", "B"],
                                    sample_col="tube", unit_col="wrong")

    def test_bh_default_and_explicit_raw_flag(self):
        data = {"x": {"A": [1, 2, 3, 4], "B": [3.5, 4.5, 5.5, 6.5]},
                "y": {"A": [1, 2, 3, 4], "B": [1, 2, 3, 4]}}
        primary = self.tool.compare(data, list(data), ["A", "B"])
        exploratory = self.tool.compare(data, list(data), ["A", "B"], flag="p")
        self.assertLess(primary[0]["pvalue"], .05)
        self.assertGreater(primary[0]["qvalue"], .05)
        self.assertEqual(primary[0]["differential"], "no")
        self.assertEqual(exploratory[0]["differential"], "yes")
        self.assertEqual(primary[0]["qvalue"], exploratory[0]["qvalue"])
        with self.assertRaisesRegex(ValueError, "检验族"):
            self.tool.compare(data, ["x"], ["A", "B"])

    def test_invalid_inputs_stop_instead_of_shrinking_the_family(self):
        for values in ([2.0], [3, float("nan")], [float("inf"), 2.0]):
            with self.assertRaises(ValueError):
                self.tool.welch_ttest(values, self.b)
        for p in [[float("nan")], [1.5], [-.1]]:
            with self.assertRaises(ValueError):
                self.tool.bh_fdr(p)
        with self.assertRaises(ValueError):
            self.tool.compare({"x": {"A": self.a, "B": [1]}}, ["x"], ["A", "B"])


if __name__ == "__main__":
    unittest.main()
