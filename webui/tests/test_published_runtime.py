"""Exercise the generated preambles in isolated interpreters on synthetic input."""
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from memomics.published_runtime import python_prelude, r_prelude


def _run(command, source):
    return subprocess.run(command, input=source, text=True, encoding="utf-8",
                          errors="replace", capture_output=True, timeout=60)


def _python(source):
    return _run([sys.executable, "-I", "-B", "-"], source)


class PublishedRuntimeTest(unittest.TestCase):
    def test_empty_plans_and_invalid_names(self):
        self.assertEqual(python_prelude([]), "")
        self.assertEqual(python_prelude(["importlib.metadata.version"]), "")
        self.assertEqual(python_prelude([], packages=["importlib"]), "")
        self.assertEqual(r_prelude([]), "")
        for make, name in [(python_prelude, "unknown"), (r_prelude, "stats);print(1)")]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                make([], packages=[name])
        for make, name in [(python_prelude, "numpy.mean;print(1)"),
                           (python_prelude, "custom.test"),
                           (r_prelude, "stats::t.test\nprint(1)"),
                           (r_prelude, "stats:::private")]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                make([name])

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "needs NumPy")
    def test_import_only_and_deduplication(self):
        for calls, detail in [([], "import only"), (["numpy.mean"], "numpy.mean")]:
            with self.subTest(calls=calls):
                run = _python(python_prelude(calls, packages=["importlib", "numpy", "numpy"]))
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(run.stdout.count("numpy=="), 1)
                self.assertNotIn("importlib", run.stdout)
                self.assertTrue(run.stdout.strip().endswith(" -> " + detail))

    def test_missing_import_only_stops_execution(self):
        run = _python('from unittest.mock import patch\n'
                      'patch("importlib.metadata.distribution", side_effect=LookupError()).start()\n'
                      + python_prelude([], packages=["numpy"]) + 'print("ran")')
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("numpy", run.stderr)
        self.assertEqual(run.stdout, "")

    def test_missing_distribution_and_helper_collision_stop_execution(self):
        for setup in [
            'from unittest.mock import patch\n'
            'patch("importlib.metadata.distribution", side_effect=LookupError("secret")).start()\n',
            '__memomics_verify_packages = "saved"\n',
        ]:
            with self.subTest(setup=setup):
                run = _python(setup + python_prelude(["numpy.mean"]) + 'print("ran")')
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("MemOmics", run.stderr)
                self.assertNotIn("secret", run.stderr)
                self.assertEqual(run.stdout, "")

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "needs NumPy")
    def test_shadow_module_is_not_imported(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "numpy.py").write_text('print("fake package ran")', encoding="utf-8")
            run = _python(f"import sys\nsys.path.insert(0, {directory!r})\n"
                          + python_prelude(["numpy.mean"]) + 'print("ran")')
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("numpy", run.stderr)
            self.assertNotIn(directory, run.stderr)
            self.assertEqual(run.stdout, "")

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "needs NumPy")
    def test_mismatched_version_or_unknown_api_stops_execution(self):
        for setup, api in [('import numpy\nnumpy.__version__ = "0.0"\n', "numpy.mean"),
                           ('import numpy\nnumpy.mean = lambda x: 0\n', "numpy.mean"),
                           ('import importlib.metadata as md\n'
                            'd = md.distribution("numpy")\n'
                            'read = d.read_text\n'
                            'd.read_text = lambda f: \'{"url":"file:///local.whl","archive_info":{}}\' '
                            'if f == "direct_url.json" else read(f)\n'
                            'md.distribution = lambda dist: d\n', "numpy.mean"),
                           ("", "numpy.missingAPI"), ("", "numpy.pi")]:
            with self.subTest(api=api):
                run = _python(setup + python_prelude([api]) + 'print("ran")')
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("MemOmics", run.stderr)
                self.assertEqual(run.stdout, "")

    @unittest.skipUnless(importlib.util.find_spec("scipy"), "needs SciPy")
    def test_scipy_plan_and_existing_state(self):
        api = "scipy.stats.ttest_ind"
        run = _python('saved = 17\n' + python_prelude([api, api]) +
                      'assert saved == 17 and "__memomics_verify_packages" not in globals()\n'
                      'from scipy import stats\n'
                      'print(stats.ttest_ind([1,2,3], [2,3,4]).pvalue < 1)\n')
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertRegex(run.stdout, r"scipy==[0-9.]+ -> scipy\.stats\.ttest_ind")
        self.assertEqual(run.stdout.count(api), 1)
        self.assertTrue(run.stdout.strip().endswith("True"))

    @unittest.skipUnless(importlib.util.find_spec("sklearn"), "needs scikit-learn")
    def test_public_class_method_and_distribution_alias(self):
        run = _python(python_prelude(["sklearn.decomposition.PCA.fit"]))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("scikit-learn==", run.stdout)
        self.assertIn("sklearn.decomposition.PCA.fit", run.stdout)


@unittest.skipUnless(shutil.which("Rscript"), "needs R")
class PublishedRRuntimeTest(unittest.TestCase):
    def test_namespace_version_uses_same_normalization_as_description(self):
        # Substitute just the version inputs, leaving the real stats namespace,
        # path, DESCRIPTION fields, export and binding checks in place.
        check = r_prelude(["stats::median"])
        self.assertIn('ver <- desc[1L, "Version"]', check)
        self.assertIn("getNamespaceVersion(ns)", check)
        check = check.replace('ver <- desc[1L, "Version"]', 'ver <- "3.8-6"')
        for actual in ("3.8-6", "3.8.6", "3.8-7", "invalid"):
            with self.subTest(namespace=actual):
                run = _run(["Rscript", "--vanilla", "-"],
                           check.replace("getNamespaceVersion(ns)", f'"{actual}"') + 'cat("ran")')
                if actual in ("3.8-6", "3.8.6"):
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertIn("stats==3.8-6 -> stats::median", run.stdout)
                    self.assertTrue(run.stdout.endswith("ran"))
                else:
                    self.assertNotEqual(run.returncode, 0)
                    self.assertIn("MemOmics", run.stderr)
                    self.assertEqual(run.stdout, "")

    def test_installed_survival_coxph_and_wrong_version(self):
        command = ["Rscript", "--vanilla", "-"]
        probe = _run(command, 'cat(length(find.package("survival", quiet=TRUE)))')
        self.assertEqual(probe.returncode, 0, probe.stderr)
        if probe.stdout == "0":
            self.skipTest("needs R package survival")
        check = r_prelude(["survival::Surv", "survival::coxph"], packages=["survival"])
        fit = ('d <- data.frame(day=1:8, event=c(1,1,1,0,1,1,0,1), high=c(0,1,1,0,0,1,1,0))\n'
               'fit <- survival::coxph(survival::Surv(day, event) ~ high, data=d, ties="efron")\n'
               'stopifnot(fit$n == 8, fit$nevent == 6, is.finite(coef(fit)))\ncat("fitted")')
        run = _run(command, check + fit)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("survival::Surv, survival::coxph", run.stdout)
        self.assertTrue(run.stdout.endswith("fitted"))
        for blocked in (check.replace('ver <- desc[1L, "Version"]', 'ver <- "0.0-0"'),
                        r_prelude(["survival::missingAPI"])):
            run = _run(command, blocked + fit)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("MemOmics", run.stderr)
            self.assertEqual(run.stdout, "")

    def test_global_s3_method_and_operator_overrides_stop_execution(self):
        for name in ("t.test.default", "t.test.private", "Ops.custom", "[.custom",
                     "[", "::", "{", "+", "$"):
            with self.subTest(name=name):
                run = _run(["Rscript", "--vanilla", "-"],
                           f'assign("{name}", function(...) cat("fake"), envir=globalenv())\n'
                           + r_prelude(["stats::t.test"]) + 'cat("ran")')
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("MemOmics", run.stderr)
                self.assertEqual(run.stdout, "")

    def test_active_bindings_are_blocked_without_activation(self):
        for name in ("t.test", "t.test.default", "[", "::"):
            with self.subTest(name=name):
                run = _run(["Rscript", "--vanilla", "-"],
                           f'makeActiveBinding("{name}", function() cat("activated"), globalenv())\n'
                           + r_prelude(["stats::t.test"]) + 'cat("ran")')
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("MemOmics", run.stderr)
                self.assertEqual(run.stdout, "")

    def test_s3_like_data_and_irrelevant_active_bindings_are_not_methods(self):
        run = _run(["Rscript", "--vanilla", "-"],
                   'mean.table <- data.frame(x=1:3)\n'
                   'makeActiveBinding("unrelated", function() cat("activated"), globalenv())\n'
                   + r_prelude(["base::mean"]) + 'print(mean(mean.table$x))')
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertNotIn("activated", run.stdout)
        self.assertIn("[1] 2", run.stdout)

    def test_load_only_and_deduplication(self):
        for calls, detail in [([], "load only"), (["stats::t.test"], "stats::t.test")]:
            with self.subTest(calls=calls):
                run = _run(["Rscript", "--vanilla", "-"],
                           r_prelude(calls, packages=["stats", "stats"]))
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(run.stdout.count("stats=="), 1)
                self.assertTrue(run.stdout.strip().endswith(" -> " + detail))

    def test_missing_load_only_stops_execution(self):
        run = _run(["Rscript", "--vanilla", "-"],
                   r_prelude([], packages=["MissingMemOmicsPackage"]) + 'cat("ran")')
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("MissingMemOmicsPackage", run.stderr)
        self.assertEqual(run.stdout, "")

    def test_attached_function_override_stops_execution(self):
        run = _run(["Rscript", "--vanilla", "-"],
                   'attach(list(t.test = function(...) cat("fake")), name="package:Fake")\n'
                   + r_prelude(["stats::t.test"]) + 't.test(1:3, 2:4)')
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("MemOmics", run.stderr)
        self.assertEqual(run.stdout, "")

    def test_default_packages_and_no_leaked_variables(self):
        run = _run(["Rscript", "--vanilla", "-"], 'planned <- "saved"\n' +
                   r_prelude(["stats::t.test", "base::print", "utils::read.csv"]) +
                   'stopifnot(planned == "saved", !exists("pkgs"))\n'
                   'base::print(stats::t.test(c(1,2,3), c(2,3,4))$p.value < 1)\n')
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertRegex(run.stdout, r"stats==[0-9.]+ -> stats::t\.test")
        self.assertIn("base::print", run.stdout)
        self.assertIn("utils::read.csv", run.stdout)
        self.assertIn("TRUE", run.stdout)

    def test_missing_package_or_unexported_api_stops_execution(self):
        for api in ("MissingMemOmicsPackage::fn", "stats::missingAPI", "base::letters"):
            with self.subTest(api=api):
                run = _run(["Rscript", "--vanilla", "-"], r_prelude([api]) + 'cat("ran")')
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("MemOmics", run.stderr)
                self.assertEqual(run.stdout, "")

    def test_global_function_override_stops_execution(self):
        run = _run(["Rscript", "--vanilla", "-"], 't.test <- function(...) cat("fake")\n' +
                   r_prelude(["stats::t.test"]) + 't.test(1:3, 2:4)')
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("MemOmics", run.stderr)
        self.assertEqual(run.stdout, "")
