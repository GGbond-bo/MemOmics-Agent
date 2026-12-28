"""Regressions for structured R/Python failures and non-disclosing recovery hints."""
import json
import unittest

from agent.display import _detect_tool_failure
from agent.tool_guardrails import (
    ToolCallGuardrailConfig,
    ToolCallGuardrailController,
    append_toolguard_guidance,
    classify_tool_failure,
)


class AnalysisToolGuardrailsTest(unittest.TestCase):
    def test_explicit_failure_wins_over_preview_and_missing_error_text(self):
        for name in ("execute_r", "execute_python"):
            for payload in ({"status": "error"}, {"status": "timeout"}, {"blocked": True},
                            {"status": "blocked"}, {"success": False}):
                with self.subTest(tool=name, payload=payload):
                    result = json.dumps({"output": "x" * 600, **payload})
                    self.assertTrue(_detect_tool_failure(name, result)[0])
                    self.assertTrue(classify_tool_failure(name, result)[0])
                    guard = ToolCallGuardrailController()
                    first = guard.after_call(name, {}, result, failed=False)
                    second = guard.after_call(name, {}, result, failed=False)
                    self.assertEqual(first.action, "allow")
                    self.assertEqual(second.code, "repeated_exact_failure_warning")
                    self.assertTrue(guard.before_call(name, {}).allows_execution)

    def test_success_resets_failures_even_when_preview_contains_error_keys(self):
        for name in ("execute_r", "execute_python"):
            for outcome in ({"status": "success"}, {"status": "ok"}, {"success": True}):
                with self.subTest(tool=name, outcome=outcome):
                    result = json.dumps({**outcome, "error": None, "output": {"failed": True}})
                    self.assertFalse(_detect_tool_failure(name, result)[0])
                    self.assertFalse(classify_tool_failure(name, result)[0])
                    guard = ToolCallGuardrailController()
                    guard.after_call(name, {}, '{"blocked":true}')
                    self.assertEqual(guard.after_call(name, {}, result, failed=True).count, 0)
                    self.assertEqual(guard.after_call(name, {}, '{"blocked":true}').count, 1)

    def test_r_missing_argument_guidance_uses_no_raw_values(self):
        args = {"code": "aggregate(n=private_column, by=list(site), FUN=length)"}
        error = 'argument "x" is missing, private_trace'
        for payload in ({"error": error}, {"mode": "subprocess", "error": "Execution halted", "output": error}):
            guard = ToolCallGuardrailController()
            result = json.dumps({"status": "error", **payload})
            for _ in range(2):
                decision = guard.after_call("execute_r", args, result, failed=True)
            self.assertIn("aggregate", decision.message)
            self.assertIn("x=", decision.message)
            self.assertNotIn("private_", json.dumps(decision.to_metadata()))
            self.assertIn("x=", append_toolguard_guidance(result, decision))

    def test_distinct_calls_get_specific_guidance_without_repeating_the_payload(self):
        cases = [
            ("execute_r", {"status": "error", "error": "no rows to aggregate"}, "空组"),
            ("execute_python", {"blocked": True, "error": "private_trace"}, "API"),
            ("execute_r", {"status": "timeout"}, "重复写入"),
            ("execute_python", {"success": False, "error": "verify installed release"}, "版本"),
        ]
        for name, payload, hint in cases:
            with self.subTest(tool=name, hint=hint):
                guard = ToolCallGuardrailController()
                for i in range(3):
                    decision = guard.after_call(name, {"code": str(i)}, json.dumps(payload))
                self.assertEqual(decision.code, "same_tool_failure_warning")
                self.assertIn(hint, decision.message)
                self.assertNotIn("private_trace", decision.message)

    def test_rscript_halted_without_mode_uses_stderr_only(self):
        args = {"code": "aggregate(n=private_column, by=list(site), FUN=length)"}
        error = 'Error in aggregate(n = private_column) : argument "x" is missing, with no default'
        for stdout, stderr, expect_hint in (("", error, True), (error, "other error", False)):
            result = json.dumps({
                "status": "error", "error": "Execution halted", "exit_code": 1,
                "output": f"{stdout}\n[STDERR]\n{stderr}\nExecution halted\n\n[Exit code: 1]",
            })
            guard = ToolCallGuardrailController()
            for _ in range(2):
                decision = guard.after_call("execute_r", args, result, failed=False)
            self.assertEqual("x=" in decision.message, expect_hint)
            self.assertNotIn("private_column", decision.message)

    def test_python_timeout_notices_override_false_preview(self):
        timeout = "Error: Python execution timed out after 1800s. "
        kernel = timeout + "Kernel killed; next call starts fresh."
        for result in (kernel, "[kernel: 复用 #6 · 变量仍在]\n" + kernel,
                       "[kernel: 新建 · private_note]\n" + kernel, timeout + "Process killed."):
            guard = ToolCallGuardrailController()
            self.assertTrue(_detect_tool_failure("execute_python", result)[0])
            self.assertTrue(classify_tool_failure("execute_python", result)[0])
            for _ in range(2):
                decision = guard.after_call("execute_python", {}, result, failed=False)
            self.assertIn("重复写入", decision.message)
            self.assertNotIn("private_note", decision.message)

    def test_python_timeout_in_normal_output_is_not_a_failure(self):
        notice = ("[kernel: 复用 #6 · 变量仍在]\nError: Python execution timed out after 1800s. "
                  "Kernel killed; next call starts fresh.")
        for result in ("quoted: " + notice, notice + "\ncompleted",
                       json.dumps({"status": "success", "output": notice})):
            guard = ToolCallGuardrailController()
            self.assertFalse(_detect_tool_failure("execute_python", result)[0])
            self.assertFalse(classify_tool_failure("execute_python", result)[0])
            self.assertEqual(guard.after_call("execute_python", {}, result, failed=False).count, 0)

    def test_other_tools_and_plain_stdout_keep_their_existing_signals(self):
        guard = ToolCallGuardrailController()
        for name, result in (("another_tool", '{"blocked":true}'), ("execute_python", "summary")):
            self.assertFalse(_detect_tool_failure(name, result)[0])
            self.assertFalse(classify_tool_failure(name, result)[0])
            self.assertEqual(guard.after_call(name, {}, result, failed=False).count, 0)
            self.assertEqual(guard.after_call(name, {}, result, failed=True).count, 1)

    def test_warning_and_hard_stop_settings_are_respected(self):
        guard = ToolCallGuardrailController(ToolCallGuardrailConfig(
            warnings_enabled=False, hard_stop_enabled=True, exact_failure_block_after=2,
        ))
        for _ in range(2):
            self.assertEqual(guard.after_call("execute_r", {}, '{"success":false}').action, "allow")
        self.assertEqual(guard.before_call("execute_r", {}).action, "block")
        guard.reset_for_turn()
        self.assertTrue(guard.before_call("execute_r", {}).allows_execution)
