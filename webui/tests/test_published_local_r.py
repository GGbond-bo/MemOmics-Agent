"""Exercise the actual local R handler with only a parser and synthetic kernels."""
import importlib.util
import json
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from memomics import published_policy as policy


class _Registry:
    def register(self, *, name, handler, **kwargs):
        self.name, self.handler = name, handler

    def dispatch(self, name, args, **kwargs):
        assert name == self.name
        return self.handler(args, **kwargs)


class ScheduleReview(unittest.TestCase):
    def test_no_inherited_script_or_agentless_job(self):
        for args in ({"action": "create", "no_agent": True},
                     {"action": " Update ", "schedule": "30m"},
                     {"action": "update", "no_agent": False},
                     {"action": "run"}, {"action": "resume"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                policy.prepare_tool_call("cronjob", args)
        for action in ("list", "pause", "create"):
            args = {"action": action, "prompt": "Check project status"}
            self.assertEqual(policy.prepare_tool_call("cronjob", args), args)


@unittest.skipUnless(shutil.which("Rscript"), "requires base R for parsing")
class LocalRReview(unittest.TestCase):
    def setUp(self):
        self.registry = _Registry()
        policy.install(self.registry)
        self.pool = Mock()
        self.pool.execute.return_value = {"status": "ok", "output": "synthetic"}
        # Load the real handler without importing bio_tools.__init__, starting a
        # worker, reading a user's configuration, or probing an actual sandbox.
        self.enterContext(patch.dict(sys.modules, {
            "tools.registry": SimpleNamespace(registry=self.registry),
            "tools.persistent_kernel": SimpleNamespace(KERNEL_POOL=self.pool),
            "tools.sandbox_probe": SimpleNamespace(
                probe_sandbox_capability=lambda: {"degraded": False},
                is_write_path_allowed=lambda _: False),
        }))
        path = Path(policy.__file__).parent / "bio_tools" / "execute_r.py"
        spec = importlib.util.spec_from_file_location("isolated_local_r", path)
        self.local = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.local)

    def dispatch(self, source, /, **kwargs):
        return json.loads(self.registry.dispatch(
            "execute_r", {"code": source, **kwargs}, task_id="synthetic"))

    def test_preflight_does_not_suppress_sct_defaults(self):
        source = "obj <- Seurat::SCTransform(obj, workers=4)"
        with patch.object(policy, "_source", wraps=policy._source) as check:
            result = self.dispatch(source)
        self.assertEqual(result["status"], "success")
        self.assertIn("SCTransform铁轨", result["output"])
        self.assertIn("workers=N→workers=1", result["output"])
        self.assertEqual(check.call_count, 2)
        self.assertEqual(check.call_args_list[0].args, (source, "r"))
        final = check.call_args.args[0]
        self.assertIn('method="glmGamPoi"', final)
        self.assertIn("conserve.memory=TRUE", final)
        self.assertIn("workers=1", final)
        self.assertNotIn("[MemOmics]", final)
        self.pool.execute.assert_called_once()
        actual = self.pool.execute.call_args.args[0]
        self.assertIs(type(actual), str)
        self.assertEqual(actual, policy._source(final, "r"))
        self.assertTrue(actual.startswith("evalq({\n"))
        self.assertIn("evalq({\n" + final + "\n}, envir=globalenv())", actual)
        self.assertTrue(actual.endswith("}, envir=new.env(parent=baseenv()))"))
        self.assertEqual(actual.count("[MemOmics]"), 1)

    def test_explicit_sct_method_preserved(self):
        source = 'obj <- Seurat::SCTransform(obj, method="poisson")'
        result = self.dispatch(source)
        self.assertEqual(result["status"], "success")
        called = self.pool.execute.call_args.args[0]
        self.assertIn('method="poisson"', called)
        self.assertNotIn('method="glmGamPoi"', called)
        self.assertIn("conserve.memory=TRUE", called)

    def test_post_rewrite_rejection_never_reaches_kernel(self):
        for rewrite, source in (("_apply_sct_rail", "Seurat::SCTransform(obj)"),
                                ("_sanitize_r_backslashes", "print(1)")):
            invalid = "z <- a/b"
            value = (invalid, ["synthetic adjustment"]) if rewrite == "_apply_sct_rail" else invalid
            with self.subTest(rewrite=rewrite), patch.object(self.local, rewrite, return_value=value):
                response = self.dispatch(source)
                self.assertTrue(response["blocked"])
                self.assertEqual(response["error_type"], "published_algorithm_required")
                self.assertNotIn(invalid, str(response))
                self.pool.execute.assert_not_called()

    def test_fake_review_metadata_cannot_authorize_formula(self):
        self.assertTrue(self.dispatch("z <- a/b", reviewed=True, source="print(1)")["blocked"])
        self.pool.execute.assert_not_called()

    def test_oom_retry_passes_identical_checked_code_to_both_processes(self):
        code = policy.prepare_tool_call("execute_r", {"code": "print(stats::median(c(1,2,3)))"})["code"]
        self.pool.execute.return_value = {"status": "error", "error": "worker write failed"}
        self.pool._rscript_path.return_value = "Rscript"
        self.pool._r_lib_env.return_value = {}
        script = MagicMock()
        script.__enter__.return_value = script
        script.name = "mock-file.R"
        failure = Mock(returncode=1)
        failure.communicate.return_value = b"", b"out of memory"
        success = Mock(returncode=0)
        success.communicate.return_value = b"ok", b""
        with patch.object(self.local, "tempfile", SimpleNamespace(NamedTemporaryFile=lambda **kw: script)), \
             patch.object(self.local, "_ensure_win_env", return_value={}), \
             patch.object(self.local.os, "unlink"), \
             patch.object(self.local.subprocess, "Popen", side_effect=[failure, success]), \
             patch.object(self.local, "_apply_sct_rail") as rail:
            result = json.loads(self.local.execute_r(code, task_id="synthetic"))
        self.assertEqual(result["status"], "success")
        self.assertEqual([call.args[0] for call in script.write.call_args_list], [str(code), str(code)])
        rail.assert_not_called()


if __name__ == "__main__":
    unittest.main()
