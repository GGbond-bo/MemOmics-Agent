"""MemOmics Agent tool dispatch contract, synthetic inputs only."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from memomics import published_policy as policy

PY = ("from scipy import stats\n"
      "test = stats.ttest_ind([1, 2, 3], [2, 4, 6], equal_var=False)\n"
      "print(test.pvalue)")
R = "print(stats::t.test(c(1, 2, 3), c(2, 4, 6))$p.value)"
HAND = 'import scipy.stats as stats\np = (a - b) / se'


class Registry:
    def __init__(self):
        self.calls = []

    def dispatch(self, name, args, **kw):
        self.calls.append((name, args, kw))
        return "forwarded"


class AgentPackagePolicyTest(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        policy.install(self.registry)

    def reject(self, name, **args):
        n = len(self.registry.calls)
        result = json.loads(self.registry.dispatch(name, args))
        self.assertTrue(result["blocked"])
        self.assertEqual(result["error_type"], "published_algorithm_required")
        self.assertEqual(len(self.registry.calls), n)
        return result["error"]

    def test_install_once_even_with_concurrent_sessions(self):
        reg = Registry()
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(policy.install, [reg] * 32))
        original = {"code": PY, "working_dir": "example"}
        result = reg.dispatch(name="execute_python", args=original, task_id="s")
        self.assertEqual(result, "forwarded")
        self.assertEqual(original["code"], PY)
        self.assertEqual(len(reg.calls), 1)
        name, args, kw = reg.calls[0]
        self.assertEqual((name, kw, args["working_dir"]), ("execute_python", {"task_id": "s"}, "example"))
        self.assertEqual(args["code"].count("[MemOmics]"), 1)
        self.assertIn("scipy.stats.ttest_ind", args["code"])
        self.assertTrue(args["code"].endswith(PY))

    def test_parser_or_runtime_builder_failure_never_reaches_handler(self):
        for component in ["inspect_python", "python_prelude"]:
            with patch.object(policy, component, side_effect=RuntimeError("private input")):
                message = self.reject("execute_python", code=PY)
                self.assertNotIn("private input", message)
        self.reject("execute_r", code=None)
        self.reject("execute_python", code={"code": PY})

    def test_handwritten_or_unknown_code_does_not_run(self):
        for name in ["execute_python", "execute_code"]:
            self.reject(name, code=HAND)
            self.reject(name, code="import numpy as np\nprint(np.median(v))\nprint(x * y)")
            self.reject(name, code="import custom_fit\ncustom_fit.model(x)")
        self.reject("cluster_kernel", action="exec", code=HAND)
        self.reject("cluster_kernel", action="submit", lang="python", code=HAND)
        self.reject("cluster_kernel", action="exec", lang="bash", code="ls")
        self.reject("remote_cluster", action=" Session_Exec ", command="x <- sum(a)/length(a)")

    def test_readonly_and_non_code_tools_are_preserved(self):
        for name, args in [
            ("read_file", {"path": "analysis.py"}), ("search_files", {"pattern": "fit()"}),
            ("process", {"action": "poll"}), ("remote_cluster", {"action": "jobs"}),
            ("remote_cluster", {"action": "session_exec", "code": ""}),
            ("remote_cluster", {"action": "run", "command": "head -n 10 observations.tsv"}),
            ("cluster_kernel", {"action": "status"}), ("dcs_cloud", {"action": "tasks"}),
            ("imagej", {"action": "run", "op": "measure"}),
            ("terminal", {"command": "python -m pip show scipy"}),
            ("terminal", {"command": "Get-Content D:/demo/结果.csv"}),
            ("terminal", {"command": "mkdir -p figures"}),
            ("patch", {"path": "report.md", "old_string": "A", "new_string": "B"}),
            ("write_file", {"path": "methods.md", "content": "x / y"}),
            ("write_file", {"path": "analysis.py", "content": PY}),
        ]:
            with self.subTest(name=name, args=args):
                self.assertEqual(self.registry.dispatch(name, args), "forwarded")
                self.assertEqual(self.registry.calls[-1], (name, args, {}))

    def test_no_false_provenance_from_print_or_import(self):
        data = policy.prepare_tool_call("execute_code", {"code": "print('read only')"})
        self.assertNotIn("[MemOmics]", data["code"])
        self.assertNotIn("scipy.stats.ttest_ind", policy.prepare_tool_call(
            "execute_python", {"code": "import scipy; print(scipy.__version__)"})["code"])

    def test_opaque_or_composed_commands_are_rejected(self):
        for command in ("python script.py", "Rscript job.R", "ls | python", "cat a; Rscript b",
                        "head x\npython script.py", "ls $(other)", "bash script.sh", "python -c 'print(1)'"):
            self.reject("terminal", command=command)
            self.reject("remote_cluster", action=" run ", command=command)
            self.reject("remote_cluster", action="SUBMIT", command=command)
        self.reject("remote_cluster", action="submit", command="ls", envs={"X": "value"})
        self.reject("remote_cluster", action="submit", command="ls", modules=["unverified"])
        self.reject("dcs_cloud", action="container_exec", cmd="python script.py")
        for action in ("raw", "analysis_run", "flow_run"):
            self.reject("dcs_cloud", action=action)
        for action in ("submit", "write"):
            self.reject("process", action=action, data=HAND)
        self.reject("run_script", path="code.py")
        self.reject("cronjob", action="create", script="job.py")
        self.reject("browser_console", expression="x / y")
        self.reject("browser_cdp", method="Runtime.evaluate")

    def test_complete_scripts_only(self):
        for path in ("work.py", r"D:\work.PY. ", "work.Rmd", "analysis.ipynb", "run.ps1"):
            self.reject("write_file", path=path, content=HAND)
        self.reject("write_file", path="run", content="#!/usr/bin/python\n" + HAND)
        self.reject("patch", path="run.py", new_string=HAND)
        self.reject("patch", mode="patch", patch="*** Begin Patch\n*** Add File: r.R\n+x <- a/b\n*** End Patch")
        self.reject("skill_manage", action="patch", file_path="scripts/model.R", new_string="y <- a/b")
        self.reject("skill_manage", action="write_file", file_path="scripts/run.py", file_content=HAND)
        self.reject("skill_evolution", action="update_script", fixed_script_path="scripts/local.py")

    def test_fixed_template_requires_matching_digest_and_local_tool(self):
        prefix = "python -I " + policy._TEMPLATE + " "
        for opts in ("--selftest", "--input d.csv --output o.csv --groups a,b --flag q",
                     "--input d.csv --output o.csv --groups a,b --sample-col well --unit-col person "
                     "--batch-col run --gene-col metric --value-col amount --group-col arm --flag q --digits 6"):
            call = policy.prepare_tool_call("terminal", {"command": prefix + opts})
            self.assertEqual(shlex.split(call["command"]), [
                Path(sys.executable).as_posix(), "-I", "-B", "-X", "utf8",
                (policy._ROOT / policy._TEMPLATE).as_posix(), *opts.split()])
        self.reject("terminal", command="python -I two_group_compare.py --selftest")
        self.reject("terminal", command=prefix + "--selftest && ls")
        self.reject("terminal", command=prefix + "--output out.csv; ls")
        self.reject("terminal", command=prefix + "--input d.csv --output other.py --groups a,b")
        self.reject("terminal", command=prefix + "--input d.csv --output a.csv --groups a,b --output b.csv")
        self.reject("terminal", command=prefix + "--input d.csv --output a.csv --groups a,b --unit-col id --unit-col well")
        self.reject("remote_cluster", action="run", command=prefix + "--selftest")
        with patch.object(policy, "_TEMPLATE_SHA", "different"):
            self.reject("terminal", command=prefix + "--selftest")

    def test_template_never_uses_a_caller_interpreter_or_path_fallback(self):
        command = f"python -I {policy._TEMPLATE} --selftest"
        expected = Path(sys.executable).as_posix()
        with patch.dict(os.environ, {"PATH": "", "PYTHONHOME": "other"}), \
                patch.object(sys, "executable", "changed-after-startup"):
            checked = policy.prepare_tool_call("terminal", {"command": command})
            self.assertEqual(shlex.split(checked["command"])[0], expected)
        self.reject("terminal", command=command.replace("python ", "/other/python "))
        self.reject("terminal", command=command + " --python /other/python")
        with patch.object(policy, "_PYTHON_STAT", None):
            self.reject("terminal", command=command)
        with patch.object(policy, "_PYTHON_STAT", Path(__file__).stat()):
            self.reject("terminal", command=command)

    def test_quoted_installation_paths_are_single_operands(self):
        for name in ("Program Files (x86)", "实验 环境"):
            path = policy._ROOT / name / "python"
            self.assertEqual(shlex.split(policy._quoted_path(path)), [path.as_posix()])
        for name in ("python", "bad$HOME", "bad`cmd`", 'bad"', "bad\nname", "bad;cmd"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                policy._quoted_path(Path(name) if name == "python" else policy._ROOT / name)

    def test_virtualenv_interpreter_symlink_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            link = Path(temp).resolve() / "venv python"
            try:
                link.symlink_to(sys.executable)
            except (OSError, NotImplementedError):
                self.skipTest("interpreter symlinks unavailable")
            with patch.object(policy, "_TEMPLATE_PYTHON", link):
                args = {"command": f"python -I {policy._TEMPLATE} --selftest"}
                result = policy.prepare_tool_call("terminal", args)
                self.assertEqual(shlex.split(result["command"])[0], link.as_posix())

    def test_multiple_document_edits_but_no_script_fragments_or_renames(self):
        docs = "*** Begin Patch\n*** Add File: stats.md\n+Notes\n***Add File: references.txt\n+Paper\n"
        with patch.object(sys, "path", [str(policy._ROOT / "hermes-agent")] + sys.path):
            data = {"mode": "patch", "patch": docs + "*** End Patch"}
            self.assertEqual(self.registry.dispatch("patch", data), "forwarded")
            for change in ("***Update File: x.py\n+x = a / b", "*** Move File: notes.txt -> code.R"):
                self.reject("patch", mode="patch", patch=docs + change + "\n*** End Patch")

    @unittest.skipUnless(importlib.util.find_spec("scipy"), "requires SciPy")
    def test_scipy_dispatch_runs_in_target_interpreter(self):
        data = policy.prepare_tool_call("cluster_kernel", {"action": "submit", "lang": "python", "code": PY})
        run = subprocess.run([sys.executable, "-I", "-B", "-"], input=data["code"],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("scipy.stats.ttest_ind", run.stdout)
        self.assertIn("scipy==", run.stdout)
        self.assertAlmostEqual(float(run.stdout.splitlines()[-1]), 0.2208808404940958)

    @unittest.skipUnless(shutil.which("Rscript"), "requires R")
    def test_r_dispatch_and_session_fallback(self):
        variants = [
            ("execute_r", {"code": R}),
            ("cluster_kernel", {"action": "exec", "lang": "R", "code": R}),
            ("remote_cluster", {"action": " Session_Exec ", "command": R}),
        ]
        sources = []
        for name, args in variants:
            result = policy.prepare_tool_call(name, args)
            self.assertNotIn("command", result)
            sources.append(result["code"])
        self.assertEqual(len(set(sources)), 1)
        run = subprocess.run(["Rscript", "--vanilla", "-"], input=sources[0],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("stats::t.test", run.stdout)
        self.assertIn("stats==", run.stdout)
        self.assertIn("0.2208808", run.stdout)
        # A previously bound grouping operator must not be called before the check.
        masked = subprocess.run(
            ["Rscript", "--vanilla", "-"],
            input='assign("{", function(...) cat("unexpected"), envir=globalenv())\n' + sources[0],
            capture_output=True, text=True, timeout=60)
        self.assertNotEqual(masked.returncode, 0)
        self.assertIn("MemOmics", masked.stderr)
        self.assertNotIn("unexpected", masked.stdout)
        self.reject("write_file", path="model.R", content="t <- a/b")
        self.reject("execute_r", code="foo <- function(x) x")
        self.reject("cluster_kernel", action="submit", lang="R", code="x <- a*b")
