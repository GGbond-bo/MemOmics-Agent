"""Read-back checks using synthetic aggregates and a temporary session inventory."""
import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from memomics.summary_check import StudyInputError, verify_summary

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("summary_scanner", ROOT / "memomics/bio_tools/data_scanner.py")
scanner = importlib.util.module_from_spec(SPEC)
with patch.dict(sys.modules, {"tools.registry": None}):
    SPEC.loader.exec_module(scanner)

CSV = "type,n,arm1,arm2\nPrivateGroupA,6,2,4\nPrivateGroupB,4,4,0\n"
CHOICE = dict(group_col="type", count_col="n", part_cols=["arm1", "arm2"])
EXPECT = [{"group": "PrivateGroupB", "count": 4}, {"group": "PrivateGroupA", "count": 6}]


class SummaryCheckTest(unittest.TestCase):
    def check(self, table=CSV, **fields):
        return verify_summary(table.encode(), delimiter=",", settings={**CHOICE, **fields})

    def test_consistent_does_not_claim_a_match_to_a_reference(self):
        report = self.check()
        self.assertEqual(report["status"], "consistent")
        self.assertEqual(report["result"], {"groups": 2, "total": 10})
        self.assertEqual(report["checks"], dict(parts=True, expected_total=False, expected_counts=False))
        self.assertNotIn("PrivateGroup", json.dumps(report))
        self.assertNotIn("arm1", json.dumps(report))

    def test_independent_constraints_are_exact_and_order_invariant(self):
        for fields in (dict(expected_total=10), dict(expected_counts=EXPECT),
                       dict(expected_counts=EXPECT, expected_total=10)):
            with self.subTest(fields=fields):
                self.assertEqual(self.check(**fields)["status"], "matched")
        # Equal totals alone cannot detect a label swap.
        swapped = CSV.replace("GroupA", "GroupC").replace("GroupB", "GroupA").replace("GroupC", "GroupB")
        self.assertEqual(self.check(swapped, expected_total=10)["status"], "matched")
        with self.assertRaisesRegex(StudyInputError, "第 2 行"):
            self.check(swapped, expected_counts=EXPECT)

    def test_wrong_column_and_invalid_counts_never_leak_content(self):
        for value in ("PrivateGroupA", "n", "", "NA", "-1", "0", "+6", "6.0", "6e0", " 6", "６",
                      "6 ", "NaN", "=2+4", "9007199254740992", "9" * 5000):
            with self.subTest(value=value), self.assertRaisesRegex(StudyInputError, "第 2 行") as caught:
                self.check(CSV.replace(",6,", f",{value},"))
            self.assertNotIn("PrivateGroup", str(caught.exception))

    def test_missing_or_wrong_parts_and_bad_records_are_blocked(self):
        for bad in (CSV.replace(",4,0", ",0,0"), CSV.replace(",4,0", ",4,"),
                    CSV.replace(",4,0", ",5,-1"), CSV.replace(",4,0", ",4,NA"),
                    CSV.replace("PrivateGroupB", "privategroupa"), CSV.replace("PrivateGroupB", "PrivateGroupA"),
                    CSV.replace("PrivateGroupA", "unknown\nx"), CSV.replace("PrivateGroupB", "NA"),
                    CSV.replace("PrivateGroupA", '"x\ny"'), CSV.replace("PrivateGroupA", "PrivateGroupA "),
                    CSV + "\n", CSV + "x,1,0\n", CSV.replace("type,n", "type,Type"),
                    "type,n,arm1,arm2\n", CSV.replace("arm2", "extra"), CSV + "X,3,0,3,0\n"):
            with self.subTest(bad=bad), self.assertRaises(StudyInputError):
                self.check(bad)

    def test_invalid_settings_inconsistent_references_and_missing_groups(self):
        for bad in (dict(expected_total=11), dict(expected_total=True), dict(expected_total=10.0),
                    dict(expected_total=None), dict(expected_total="10"), dict(expected_counts=[]),
                    dict(expected_counts=EXPECT[:1]), dict(expected_counts=EXPECT + [{"group": "X", "count": 1}]),
                    dict(expected_counts=EXPECT + [{"group": "privategroupa", "count": 6}]),
                    dict(expected_counts=EXPECT, expected_total=11), dict(expected_counts=EXPECT * 51),
                    dict(expected_counts=[{"group": "X", "count": True}]), dict(expected_counts=[None]),
                    dict(part_cols="arm1"), dict(part_cols=[{}, "arm1"]), dict(part_cols=[]),
                    dict(part_cols=["n", "arm1"]), dict(part_cols=["arm1", "arm1"]),
                    dict(group_col="n"), dict(count_col="missing"), dict(reference="X")):
            with self.subTest(bad=bad), self.assertRaises(StudyInputError):
                self.check(**bad)

    def test_large_input_is_not_silently_truncated(self):
        table = "type,n\n" + "".join(f"x{i},1\n" for i in range(2000))
        fields = dict(group_col="type", count_col="n")
        self.assertEqual(verify_summary(table.encode(), delimiter=",", settings=fields)["result"]["total"], 2000)
        with self.assertRaisesRegex(StudyInputError, "2000"):
            verify_summary((table + "last,1\n").encode(), delimiter=",", settings=fields)


class SummaryScannerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.session = self.home / "session"
        self.path = self.home / "private.csv"
        self.path.write_bytes(CSV.encode())
        context = SimpleNamespace(get_session_results_dir=lambda: str(self.session), get_session_sid=lambda: "test")
        self.enterContext(patch.dict(sys.modules, {"memomics.bio_tools.debate_analysis": context}))

    def test_scan_requires_a_regular_file(self):
        report = json.loads(scanner.scan_data(str(self.home)))
        self.assertFalse(report["success"])
        self.assertIn("one data file", report["error"])
        self.assertFalse(self.session.exists())

    def scan(self):
        self.assertTrue(json.loads(scanner.scan_data(str(self.path)))["success"])

    def verify(self, **settings):
        raw = scanner.scan_data(str(self.path), action="verify_summary", **{**CHOICE, **settings})
        self.assertNotIn("PrivateGroup", raw)
        self.assertNotIn("private.csv", raw)
        return json.loads(raw)

    def test_registration_is_session_local_and_digest_is_required(self):
        self.assertFalse(self.verify()["success"])
        self.scan()
        report = self.verify(expected_counts=EXPECT)
        self.assertTrue(report["success"])
        self.assertEqual(report["status"], "matched")
        self.assertEqual(report["provenance"]["source_sha256"], hashlib.sha256(CSV.encode()).hexdigest())
        self.session = self.home / "other"
        self.assertFalse(self.verify()["success"])
        self.session = self.home / "session"
        self.path.write_bytes(CSV.replace("6,2,4", "7,3,4").encode())
        self.assertIn("重新扫描", self.verify()["error"])
        self.scan()
        self.assertFalse(self.verify(expected_total=10)["success"])
        self.assertEqual(self.verify(expected_total=11)["status"], "matched")

    def test_invalid_export_does_not_return_a_partial_count_or_write_the_file(self):
        bad = CSV.replace(",6,", ",PrivateGroupA,").encode()
        self.path.write_bytes(bad)
        self.scan()
        report = self.verify()
        self.assertFalse(report["success"])
        self.assertEqual(report["status"], "blocked")
        self.assertIsNone(report["result"])
        self.assertIn("第 2 行", report["error"])
        self.assertEqual(self.path.read_bytes(), bad)

    def test_tsv_bom_and_file_limits(self):
        self.path = self.home / "input.tsv"
        self.path.write_bytes(CSV.replace(",", "\t").encode("utf-8-sig"))
        self.scan()
        self.assertEqual(self.verify()["result"]["total"], 10)
        for data in (b"\xff", b'"unclosed', b"x" * 2_000_001):
            self.path.write_bytes(data)
            self.scan()
            self.assertEqual(self.verify()["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
