"""Offline tests using only temporary, fabricated session data."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from webui import result_evidence as evidence


class ResultEvidenceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "session"
        self.index = self.root / "claims" / "index.json"
        self.manifest = self.root / "analysis_manifest.json"

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def read(self):
        result = evidence.list_evidence(self.root)
        json.dumps(result, allow_nan=False, ensure_ascii=False).encode("utf-8")
        return result

    def test_missing_is_empty_without_creating_anything(self):
        empty = {"claims": [], "manifest": None, "warnings": [], "truncated": False}
        self.assertEqual(self.read(), empty)
        self.assertFalse(self.root.exists())
        self.assertEqual(evidence.list_evidence(None), empty)
        self.assertEqual(evidence.list_evidence("relative"), empty)
        self.root.mkdir()
        self.assertEqual(self.read(), empty)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_current_claims_and_manifest_are_separate_and_read_only(self):
        self.write(self.index, {"c-0001": {
            "claim_id": "c-0001", "level": "C1", "statement": "差异需复核", "status": "draft",
            "evidence": {
                "data": [{"path": "data/counts.csv", "source": "hidden"}],
                "code": [{"path": r"scripts\deg.R"}],
                "artifacts": ["Figures/pca.png", "Figures/pca.png"],
                "params": {"method": ["DESeq2", "edgeR"], "sample_unit": "供体", "padj": 0.05},
            },
        }})
        self.write(self.manifest, {
            "version": 2, "params": {"method": "PCA", "n_pcs": 25},
            "artifacts": [{"path": "Figures/pca.png", "type": "figure"}],
            "claims": [{"claim_id": "c-0001", "statement": "obsolete"}],
            "provenance": {"git": {"commit": "abc1234", "dirty": False},
                           "env": {"packages": {"scanpy": "1.10.1"}}},
        })
        for name in ("data/counts.csv", "Figures/pca.png"):
            self.write(self.root / name, "hidden output contents")
        paths = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.read()
        self.assertFalse(result["warnings"])
        self.assertFalse(result["truncated"])
        self.assertNotIn("hidden", json.dumps(result))
        claim, = result["claims"]
        self.assertEqual((claim["id"], claim["statement"], claim["level"], claim["status"]),
                         ("c-0001", "差异需复核", "C1", "draft"))
        self.assertEqual((claim["method"], claim["sample_unit"], claim["params"]),
                         ("DESeq2、edgeR", "供体", {"padj": 0.05}))
        table, script, figure = claim["files"]
        self.assertEqual(table["kind"], "table")
        self.assertEqual(table["path"], str(self.root / "data/counts.csv"))
        self.assertEqual(script, {"kind": "script", "rel": "scripts/deg.R", "exists": False})
        self.assertEqual(figure["kind"], "figure")
        manifest = result["manifest"]
        self.assertEqual(manifest["files"], [figure])
        self.assertEqual(manifest["version"], 2)
        self.assertEqual(manifest["method"], "PCA")
        self.assertEqual(manifest["params"], {"n_pcs": 25})
        self.assertEqual(manifest["git"], {"commit": "abc1234", "dirty": False})
        self.assertEqual(manifest["packages"], {"scanpy": "1.10.1"})
        self.assertEqual(paths, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_untrusted_paths_secrets_and_malformed_fields(self):
        self.write(self.index, {"c-0001": {"statement": "Result", "level": {}, "status": [],
            "evidence": {
                "code": [None, {}, {"path": ["bad"]}],
                "artifacts": ["../hidden.png", "data/../../hidden.R", r"data\..\hidden.png",
                              str(self.root.parent / "hidden.png"), "C:relative.png", r"\\server\share\hidden.R",
                              "CON.csv", "CON .csv", ".env.csv", ".git/data.csv", "out.png:extra.csv",
                              "logs/custom.csv", "secrets.csv", "api_key.csv", "private-key.csv",
                              "%2e%2e/hidden.csv", "trace.log", "output.jsonl", "a\0.png", "\ud800.png"],
                "params": {"method": "C:\\hidden", "sample_unit": "hidden/dir", "padj": float("nan"),
                           "log2fc": float("inf"), "seed": 10**500, "paired": False, "n_cells": [1, 2],
                           "alpha": {"nested": "hidden"}, "test": "sk-hidden", "password": "hidden"},
                "env": {"conda_env": "hidden"}, "logs": [{"path": "hidden.csv"}],
            }},
            "bad": {"statement": "token=hidden"}, "wrong": ["hidden"],
            "broken": {"statement": "\ud800"}, "sk-hidden": {"statement": "hidden"},
        })
        self.write(self.manifest, {
            "title": "hidden", "model": {"api_key": "hidden"}, "version": {},
            "provenance": {"git": {"commit": "hidden", "dirty": "hidden"},
                           "env": {"packages": {"custom": "1.2", "pandas": "hidden", "scanpy": "2.0"},
                                   "note": "hidden"}},
        })
        result = self.read()
        claim, = result["claims"]
        self.assertEqual(claim["files"], [])
        self.assertEqual(claim["params"], {"paired": False})
        self.assertEqual((claim["method"], claim["sample_unit"], claim["level"], claim["status"]),
                         ("", "", "", ""))
        self.assertNotIn("hidden", json.dumps(result))
        self.assertEqual(result["manifest"]["packages"], {"scanpy": "2.0"})
        self.assertEqual(result["manifest"]["git"], {"commit": "", "dirty": None})

    def test_snapshot_only_if_no_current_ledger_and_warns(self):
        self.write(self.manifest, {"claims": [{"claim_id": "c-0001", "statement": "snapshot"}],
                                    "claim_count": 55})
        result = self.read()
        self.assertIn("快照", "".join(result["warnings"]))
        self.assertTrue(result["truncated"])
        self.assertEqual(result["claims"][0]["statement"], "snapshot")
        self.write(self.index, {})
        self.assertEqual(self.read()["claims"], [])

    def test_corrupt_large_and_limited_metadata(self):
        self.write(self.index, {"c-0001": {"statement": "重复的长句。" * 300}})
        self.manifest.write_bytes(b"not json")
        result = self.read()
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["claims"][0]["statement"]), 1601)
        self.assertIsNone(result["manifest"])
        self.assertTrue(result["warnings"])
        self.index.write_bytes(b"a" * (evidence._MAX_BYTES + 1))
        self.write(self.manifest, {"version": 1})
        result = self.read()
        self.assertTrue(result["truncated"])
        self.assertEqual(result["claims"], [])
        self.assertEqual(result["manifest"]["version"], 1)
        self.assertIn("过大", "".join(result["warnings"]))
        self.write(self.index, {f"c-{i}": {"statement": str(i)} for i in range(55)})
        self.write(self.manifest, {"artifacts": [f"demo{i}.png" for i in range(30)]})
        result = self.read()
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["claims"]), evidence._MAX_CLAIMS)
        self.assertEqual(result["claims"][0]["id"], "c-54")
        self.assertEqual(len(result["manifest"]["files"]), evidence._MAX_FILES)

    def test_linked_metadata_and_outputs_are_ignored(self):
        outside = self.root.parent / "outside"
        self.write(outside / "index.json", {"c-1": {"statement": "hidden"}})
        self.write(outside / "out.csv", "hidden")
        self.write(self.manifest, {"artifacts": ["linked.csv", "linked/out.csv"]})
        try:
            self.index.parent.symlink_to(outside, target_is_directory=True)
            (self.root / "linked").symlink_to(outside, target_is_directory=True)
            (self.root / "linked.csv").symlink_to(outside / "out.csv")
        except OSError as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        result = self.read()
        self.assertEqual(result["claims"], [])
        self.assertTrue(result["warnings"])
        self.assertEqual(result["manifest"]["files"], [])

    def test_hardlinks_and_windows_reparse_points(self):
        outside = self.root.parent / "outside.json"
        self.write(outside, {"c-1": {"statement": "hidden"}})
        self.index.parent.mkdir(parents=True)
        os.link(outside, self.index)
        self.assertEqual(self.read()["claims"], [])
        self.write(self.manifest, {"artifacts": ["data/out.csv"]})
        self.write(self.root / "data/out.csv", "hidden")
        original = Path.lstat

        def reparse(path):
            info = original(path)
            if path == self.root / "data":
                return type("Reparse", (), {"st_mode": info.st_mode, "st_file_attributes": 0x400})()
            return info

        with patch.object(Path, "lstat", reparse):
            self.assertEqual(self.read()["manifest"]["files"], [])
