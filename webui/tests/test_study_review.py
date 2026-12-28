"""Statistical and isolation regressions. Synthetic data, no server or provider."""
import copy
import importlib.util
import json
import unittest
import warnings
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from memomics.study_review import review
from memomics.study_table import StudyInputError, review_table

HAS_STATS = bool(importlib.util.find_spec("numpy") and importlib.util.find_spec("scipy"))
requires_stats = unittest.skipUnless(HAS_STATS, "requires NumPy and SciPy")


def table(a=(1, 2, 4, 5, 7), b=(4, 6, 7, 9, 12), *, paired=False):
    rows = [dict(unit=f"unit{'' if paired else arm}{i}", arm=arm, value=str(value), batch="b1")
            for arm, group in (("A", a), ("B", b)) for i, value in enumerate(group)]
    return dict(design="paired" if paired else "independent", rows=rows)


def codes(report):
    return {issue["code"] for issue in report["issues"]}


class TestReview(unittest.TestCase):
    def rejected(self, body, code):
        with patch("memomics.study_review._compute", side_effect=AssertionError("ran an invalid design")):
            payload = review(body)
        self.assertEqual(payload["status"], "blocked")
        self.assertIn(code, codes(payload))
        self.assertIsNone(payload["result"])
        self.assertFalse(payload["provenance"]["functions"])
        self.assertNotIn("unitA0", json.dumps(payload))

    @requires_stats
    def test_welch_direction_and_ci(self):
        from scipy import stats

        a, b = [1, 3, 5, 8, 9], [3, 5, 8, 10, 14, 21]
        body = table(a, b)
        original = copy.deepcopy(body)
        with patch.object(stats, "ttest_ind", wraps=stats.ttest_ind) as welch:
            report = review(body)
            welch.assert_called_once()
        self.assertEqual(report["status"], "complete")
        expected = stats.ttest_ind(b, a, equal_var=False)
        self.assertAlmostEqual(report["result"]["p_value"], expected.pvalue)
        self.assertAlmostEqual(report["result"]["ci_low"], expected.confidence_interval().low)
        self.assertEqual(original, body)
        reverse = review(table(b, a))["result"]
        self.assertAlmostEqual(reverse["difference"], -report["result"]["difference"])
        self.assertAlmostEqual(reverse["ci_high"], -report["result"]["ci_low"])
        self.assertAlmostEqual(reverse["p_value"], report["result"]["p_value"])

    @requires_stats
    def test_pairs_aligned_by_id(self):
        from scipy import stats

        a, b = [2.3,4.1,3.2,1.8,2.6,4.0], [3.4,3.7,4.3,2.5,3.9,4.9]
        body = table(a, b, paired=True)
        first = review(body)
        body["rows"][6:] = reversed(body["rows"][6:])
        with patch.object(stats, "ttest_rel", wraps=stats.ttest_rel) as paired:
            self.assertEqual(review(body), first)
            paired.assert_called_once()
        self.assertEqual(first["counts"]["units"], 6)
        self.assertEqual(first["counts"]["rows"], 12)
        self.assertAlmostEqual(first["result"]["p_value"], stats.ttest_rel(b, a).pvalue)
        self.assertEqual(first["result"]["sensitivity"]["tested"], 6)

    def test_repeated_measurements_do_not_increase_n(self):
        body = table()
        body["rows"].extend([body["rows"][0]] * 30)
        self.rejected(body, "repeated_unit")
        self.assertEqual(review(body)["counts"]["A"], 5)

    def test_shared_units_and_unmatched_pairs(self):
        body = table(paired=True)
        body["design"] = "independent"
        self.rejected(body, "overlapping_units")
        body["design"] = "paired"
        body["rows"].pop()
        self.rejected(body, "incomplete_pairs")

    @requires_stats
    def test_no_variation_is_not_a_negative_finding(self):
        for payload in (table([1,1],[2,2]),table([1,2,3],[2,3,4],paired=True)):
            report = review(payload)
            self.assertIn("not_estimable", codes(report))
            self.assertIsNone(report["result"])

    @requires_stats
    def test_numerically_degenerate_contrasts_stop_before_testing(self):
        from scipy import stats

        close = [1.0, 1.0 + 1e-15, 1.0 - 1e-15]
        cases = [table(close, [1, 2, 3]), table([1, 2, 3], close),
                 table([0, 0, 0], [1, 2, 3]),
                 table([1, 2, 3], [2, 3, 4 + 1e-15], paired=True)]
        with patch.object(stats, "ttest_ind") as welch, patch.object(stats, "ttest_rel") as paired:
            for payload in cases:
                with self.subTest(payload=payload):
                    report = review(payload)
                    self.assertIn("not_estimable", codes(report))
                    self.assertIsNone(report["result"])
            welch.assert_not_called()
            paired.assert_not_called()

    @requires_stats
    def test_threaded_review_does_not_replace_process_warning_filters(self):
        from scipy import stats

        entered, release = Event(), Event()
        actual = stats.ttest_ind

        def wait_then_test(*args, **kwargs):
            entered.set()
            if not release.wait(timeout=10):
                raise AssertionError("worker timeout")
            return actual(*args, **kwargs)

        with ThreadPoolExecutor(max_workers=1) as worker, patch.object(stats, "ttest_ind", wait_then_test):
            original, contents = warnings.filters, list(warnings.filters)
            pending = worker.submit(review, table())
            try:
                self.assertTrue(entered.wait(timeout=10))
                self.assertIs(warnings.filters, original)
                self.assertEqual(warnings.filters, contents)
            finally:
                release.set()
            self.assertIsNotNone(pending.result(timeout=10)["result"])
            self.assertIs(warnings.filters, original)
            self.assertEqual(warnings.filters, contents)

    def test_minimum_units(self):
        self.rejected(table([1],[1,2,3]), "insufficient_units")
        self.rejected(table([1,2],[]), "missing_arm")

    @requires_stats
    def test_scipy_underflow_never_reports_zero_probability(self):
        report = review(table(range(200), range(10000, 10200)))
        self.assertEqual(report["status"], "blocked")
        self.assertIn("probability_underflow", codes(report))
        self.assertIsNone(report["result"])

    def test_batch_confounded(self):
        body = table()
        for row in body["rows"]:
            row["batch"] = row["arm"]
        self.rejected(body, "batch_confounded")
        body["rows"][-1]["batch"] = "A"
        report = review(body, design_only=not HAS_STATS)
        self.assertIn("batch_unadjusted", codes(report))
        self.assertEqual(report["status"], "review")

    def test_incomplete_batch_and_pair_batch_shift(self):
        body = table(paired=True)
        body["rows"][-1]["batch"] = ""
        self.rejected(body, "missing_batch")
        body["rows"][-1]["batch"] = "new"
        self.rejected(body, "pair_batch_shift")

    def test_no_batch_cannot_claim_checked(self):
        body = table()
        for row in body["rows"]:
            row["batch"] = ""
        self.assertIn("batch_unchecked", codes(review(body, design_only=not HAS_STATS)))

    @requires_stats
    def test_null_and_outlier_are_reported(self):
        null = review(table([1,2,3,4,5], [5,4,3,2,1]))
        self.assertEqual(null["result"]["p_value"], 1.0)
        self.assertNotEqual(null["status"], "blocked")
        self.assertIn("不能据此判定", null["summary"])
        result = review(table([4,5,6,7,8],[2,3,4,5,40]))
        self.assertIn("direction_sensitive", codes(result))
        self.assertGreater(result["result"]["sensitivity"]["changed"], 0)
        self.assertLess(result["result"]["sensitivity"]["min"], 0)

    def test_design_only_and_dependency_failure(self):
        with patch("memomics.study_review._compute", side_effect=ImportError) as api:
            report = review(table(), design_only=True)
            api.assert_not_called()
            self.assertIsNone(report["result"])
            self.assertIn("package_unavailable", codes(review(table())))

    @requires_stats
    def test_incompatible_scipy_api_stops_inference(self):
        from scipy import stats

        with patch.object(stats, "ttest_ind", side_effect=AttributeError):
            self.assertIn("package_unavailable", codes(review(table())))

    def test_reject_invalid_json_fields(self):
        for row in ({"unit":""},{"arm":"X"},{"value":True},{"value":"nan"},{"value":"1e-999"},
                    {"value":"1_000"},{"extra":"bad"},{"value":"1e999"},{"batch":None}):
            body = table()
            body["rows"][0].update(row)
            with self.subTest(row=row), self.assertRaises(ValueError):
                review(body)
        with self.assertRaises(ValueError):
            review(dict(table(), file_path="not accepted"))
        with self.assertRaises(ValueError):
            review(dict(table(), rows=table()["rows"]*201))

    def test_identity_and_batch_aliases_are_not_optional(self):
        settings = dict(unit_col="donor.id", group_col="group", value_col="score",
                        reference="Ref", comparison="Exp", design="independent", batch_col="lane")
        raw = ("sample,donor.id,group,score,lane\ns1,p1,Ref,2,l1\ns2,p2,Ref,3,l2\n"
               "s3,p3,Exp,4,l1\ns4,p4,Exp,7,l2\n")

        def run(text, **changes):
            return review_table(text.encode(), delimiter=",", settings=dict(settings, **changes), design_only=True)

        for alias in ("donor.id", "Ｄｏｎｏｒ．ＩＤ", "病人号", "对象编号", "参与者", "subject-no", "Person No."):
            text = raw.replace("donor.id", alias)
            with self.subTest(alias=alias):
                with self.assertRaises(StudyInputError):
                    run(text, unit_col="sample")
                self.assertIn("overlapping_units", codes(run(text.replace("p3", "p1"), unit_col=alias)))
                self.assertNotIn("unit_unconfirmed", codes(run(text, unit_col=alias)))
        for candidate in ("sample", "donor.id"):
            with self.assertRaises(StudyInputError):
                run(raw, unit_col=candidate, batch_col="")
        self.assertIn("batch_confounded", codes(run(raw.replace("4,l1", "4,l3").replace("7,l2", "7,l4"))))
        for ambiguity in ("patient", "batch_no"):
            with self.assertRaises(StudyInputError):
                run(raw.replace("sample", ambiguity))
        for bad in ("Undefined", "n.a.", "缺失", "未知", "未填", "-", "＜ＮＡ＞", " p3", "p3 ",
                    "P1", "ｐ１"):
            with self.subTest(bad=bad), self.assertRaises(StudyInputError):
                run(raw.replace("p3", bad))
        for bad in ("l2 ", " l2", "Ｌ１", "L1", "missing"):
            with self.subTest(bad=bad), self.assertRaises(StudyInputError):
                run(raw.replace("l2", bad))
        for alias in ("cell", "barcode", "cell.barcode", "spot_id", "index", "行号", "细胞ID", "条形码", "文库"):
            with self.subTest(alias=alias):
                text = raw.replace("donor.id", alias)
                for candidate in (alias, "sample"):
                    with self.assertRaises(StudyInputError):
                        run(text, unit_col=candidate)
                self.assertEqual(run(raw.replace("sample", alias))["counts"]["units"], 4)

    def test_unrecognized_subject_requires_manual_confirmation_before_computing(self):
        for column in ("sample", "custom_key"):
            settings = dict(unit_col=column, group_col="arm", value_col="score", reference="Ref",
                            comparison="Exp", design="independent", batch_col="batch")
            raw = (f"{column},arm,score,batch\n" + "".join(
                f"s{i},{'Ref' if i < 5 else 'Exp'},{i},b1\n" for i in range(10))).encode()
            with self.subTest(column=column), patch("memomics.study_review._compute",
                                                     side_effect=AssertionError("unverified ID")) as compute:
                for design_only, status, level in ((True, "review", "warning"), (False, "blocked", "stop")):
                    report = review_table(raw, delimiter=",", settings=settings, design_only=design_only)
                    self.assertEqual(report["status"], status)
                    self.assertEqual(report["counts"]["units"], 10)
                    self.assertEqual(report["provenance"]["mode"], "design")
                    self.assertFalse(report["provenance"]["functions"])
                    self.assertIsNone(report["result"])
                    self.assertIn("未做统计检验", report["summary"])
                    self.assertEqual({item["code"]: item["level"] for item in report["issues"]},
                                     {"unit_unconfirmed": level})
                for design_only in (True, False):
                    repeated = review_table(raw.replace(b"s1,", b"s0,"), delimiter=",", settings=settings,
                                            design_only=design_only)
                    self.assertEqual(repeated["status"], "blocked")
                    self.assertEqual(codes(repeated), {"unit_unconfirmed", "repeated_unit"})
                with self.assertRaises(StudyInputError):
                    review_table(raw, delimiter=",", settings=dict(settings, confirmed=True), design_only=False)
                compute.assert_not_called()

    @requires_stats
    def test_long_table_stays_private(self):
        settings = dict(unit_col="donor", group_col="arm", value_col="score", reference="Ref",
                        comparison="Exp", design="independent", batch_col="batch")
        raw = b"donor,arm,score,batch\nsA,Ref,2,zz\nsB,Exp,3,zz\nsC,Ref,4,zz\nsD,Exp,7,zz\n"
        report = review_table(raw, delimiter=",", settings=settings, design_only=False)
        self.assertEqual(report["result"]["difference"], 2.0)
        lines = raw.splitlines()
        shuffled = b"\n".join([lines[0], *lines[:0:-1]])
        self.assertEqual(report, review_table(shuffled, delimiter=",", settings=settings, design_only=False))
        for secret in ("sA", "Ref", "Exp", "zz"):
            self.assertNotIn(secret, json.dumps(report))
        for variant in (raw.replace(b"sD", b"NA"), raw.replace(b"sD", b"sa"), raw.replace(b"sD", b"sD\n"),
                        raw.replace(b"Exp", b"Other"), raw.replace(b"score", b"Score,score")):
            with self.assertRaises(StudyInputError):
                review_table(variant, delimiter=",", settings=settings, design_only=False)
        with self.assertRaises(StudyInputError):
            review_table(raw, delimiter=",", settings=dict(settings,batch_col=""), design_only=True)
        with self.assertRaises(StudyInputError):
            review_table(raw.replace(b"donor,",b"donor,sample,"), delimiter=",",
                         settings=dict(settings,unit_col="sample"), design_only=True)
