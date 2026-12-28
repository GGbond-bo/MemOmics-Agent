"""Exercise scanner registration with temporary session folders only."""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("test_scanner", ROOT / "memomics/bio_tools/data_scanner.py")
scanner = importlib.util.module_from_spec(SPEC)
with patch.dict(sys.modules, {"tools.registry": None}):
    SPEC.loader.exec_module(scanner)

TABLE = b"donor,arm,score\nu1,A,1\nu2,A,3\nu3,B,4\nu4,B,8\n"
CHOICE = dict(unit_col="donor", group_col="arm", value_col="score",
              reference="A", comparison="B", design="independent")
HAS_STATS = bool(importlib.util.find_spec("numpy") and importlib.util.find_spec("scipy"))


@contextmanager
def session(root):
    context = SimpleNamespace(get_session_results_dir=lambda: str(root), get_session_sid=lambda: "test")
    # Restore only the session stub, never unload SciPy extensions imported
    # by the real compare call (they need not support reinitialization).
    key = "memomics.bio_tools.debate_analysis"
    missing = object()
    old = sys.modules.get(key, missing)
    sys.modules[key] = context
    try:
        yield
    finally:
        if old is missing:
            sys.modules.pop(key)
        else:
            sys.modules[key] = old


def scan(path):
    return json.loads(scanner.scan_data(str(path)))


def compare(path):
    # The same file-integrity gate must work in service-only environments.
    action = "compare" if HAS_STATS else "review_design"
    return json.loads(scanner.scan_data(str(path), action=action, **CHOICE))


def worker(directory, start):
    root = Path(directory)
    with session(root), ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(scan, (root / f"{i}.csv" for i in range(start, start + 6))))
        if not all(row["success"] for row in results):
            raise RuntimeError("worker registration failed")


class RescanTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.path = self.root / "data.csv"
        self.path.write_bytes(TABLE)
        self.index = self.root / "datasets" / "index.json"
        context = session(self.root)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def rows(self):
        return json.loads(self.index.read_bytes())

    def assert_current_table(self, difference):
        report = compare(self.path)
        self.assertTrue(report["success"])
        self.assertEqual(report["provenance"]["source_sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())
        if HAS_STATS:
            self.assertEqual(report["result"]["difference"], difference)
        else:
            self.assertIsNone(report["result"])

    def test_mutation_is_blocked_until_rescan_and_old_digest_is_not_reused(self):
        original = scan(self.path)
        self.assertTrue(original["success"])
        self.assert_current_table(4.0)
        self.path.write_bytes(TABLE.replace(b"B,8", b"B,10"))
        self.assertFalse(compare(self.path)["success"])
        updated = scan(self.path)
        self.assertTrue(updated["persisted"]["registered"])
        self.assertNotEqual(updated["sha256"], original["sha256"])
        self.assert_current_table(5.0)
        entry, = self.rows()
        self.assertEqual(entry["sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.path.write_bytes(TABLE)
        self.assertFalse(compare(self.path)["success"])

    def test_same_content_and_basename_registered_independently(self):
        other = self.root / "other" / self.path.name
        other.parent.mkdir()
        other.write_bytes(TABLE)
        a, b = scan(self.path), scan(other)
        self.assertEqual(a["sha256"], b["sha256"])
        self.assertNotEqual(a["persisted"]["meta_file"], b["persisted"]["meta_file"])
        self.assertTrue(compare(other)["success"])
        self.assertEqual(len(self.rows()), 2)
        for row in self.rows():
            meta = json.loads((self.index.parent / row["meta_file"]).read_bytes())
            self.assertEqual(meta["file_path"], row["file_path"])

    def test_relative_paths_are_normalized_and_stale_duplicates_collapsed(self):
        cwd = os.getcwd()
        try:
            os.chdir(self.root)
            self.assertTrue(scan("./data.csv")["success"])
        finally:
            os.chdir(cwd)
        row, = self.rows()
        self.assertEqual(Path(row["file_path"]), self.path)
        self.index.write_text(json.dumps([row, dict(row, sha256="stale")]), encoding="utf-8")
        self.assertFalse(compare(self.path)["success"])
        self.assertTrue(scan(self.path)["success"])
        self.assertEqual(len(self.rows()), 1)
        self.assertTrue(compare(self.path)["success"])

    def test_bad_index_and_write_failures_do_not_register_or_reset(self):
        self.index.parent.mkdir()
        for data in (b"{", b"{}", b"[null]", b'[{"file_path":""}]'):
            with self.subTest(data=data):
                self.index.write_bytes(data)
                result = scan(self.path)
                self.assertFalse(result["success"])
                self.assertFalse(result["persisted"]["registered"])
                self.assertEqual(self.index.read_bytes(), data)
        self.index.write_bytes(b"[]")
        real = os.replace

        def fail_commit(source, dest):
            if Path(dest) == self.index:
                raise PermissionError("sensitive")
            real(source, dest)

        with patch.object(scanner.os, "replace", side_effect=fail_commit):
            result = scan(self.path)
        self.assertFalse(result["success"])
        self.assertNotIn("sensitive", result["error"])
        self.assertFalse(compare(self.path)["success"])
        self.assertEqual(self.index.read_bytes(), b"[]")
        self.assertFalse(list(self.index.parent.glob(".scan-*")))

    def test_failed_hash_or_late_scan_cannot_replace_newer_registration(self):
        old_stat = self.path.stat()
        old = scanner._scan_file(str(self.path))
        self.path.write_bytes(TABLE.replace(b"B,8", b"B,10"))
        self.assertTrue(scan(self.path)["success"])
        before = self.index.read_bytes()
        self.assertFalse(scanner._persist_metadata(self.path, old, scanned_stat=old_stat)["registered"])
        with patch.object(scanner, "_sha256_of", return_value=""):
            self.assertFalse(scan(self.path)["success"])
        self.assertEqual(self.index.read_bytes(), before)

    def test_parallel_threads_and_processes_keep_every_path(self):
        files = [self.root / f"{i}.csv" for i in range(18)]
        for file in files:
            file.write_bytes(TABLE)
        def run(start):
            subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                            "worker", str(self.root), str(start)], check=True, timeout=45)
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(run, [0, 6, 12]))
        self.assertCountEqual([Path(row["file_path"]) for row in self.rows()], files)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "worker":
        worker(sys.argv[2], int(sys.argv[3]))
    else:
        unittest.main()
