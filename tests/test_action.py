"""Exercise the action process in an isolated synthetic workspace."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ActionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = self.root / "work"
        self.work.mkdir()
        for name in ("baseline.json", "candidate.json"):
            (self.work / name).write_bytes((ROOT / "examples" / name).read_bytes())

    def check_action(self, code, before="baseline.json", after="candidate.json", strict="true", mode="tools"):
        output, summary = self.root / "output", self.root / "summary"
        output.write_text("")
        summary.write_text("")
        env = dict(os.environ, GITHUB_WORKSPACE=str(self.work), GITHUB_OUTPUT=str(output),
                   GITHUB_STEP_SUMMARY=str(summary), BEFORE_TRACE=before, AFTER_TRACE=after,
                   FAIL_ON_CHANGE=strict, REPLAYD_MODE=mode)
        result = subprocess.run([sys.executable, "-I", "-S", ROOT / "replayd/action.py"],
                                env=env, capture_output=True, cwd=self.work, timeout=10, text=True)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        values = dict(line.split("=") for line in output.read_text().splitlines())
        if code == 2:
            self.assertEqual(values, {})
            self.assertEqual(summary.read_text(), "")
        return values, result.stdout + summary.read_text(encoding="utf-8")

    def test_report_only_and_blocking(self):
        for strict, code in [("false", 0), ("true", 1)]:
            data, summary = self.check_action(code, strict=strict)
            self.assertEqual(data, dict(changed="true", added="0", removed="1", modified="1"))
            self.assertIn("| 3 | 2 | 0 | 1 | 1 |", summary)
            self.assertNotIn("run_tests", summary)

    def test_flights_compare_only_tool_requests(self):
        tool = self.event()
        model = self.event(kind="model", name="canary-model")
        self.save("a", [model, tool])
        self.save("b", [dict(tool, result=None, error="TimeoutError")])
        self.assertEqual(self.check_action(0, "a", "b")[0]["changed"], "false")
        self.save("b", [tool, model, dict(tool, arguments={"private_key": "another"})])
        for strict, code in [("false", 0), ("true", 1)]:
            values, output = self.check_action(code, "a", "b", strict)
            self.assertEqual(values, dict(changed="true", added="1", removed="0", modified="0"))
            self.assertNotIn("canary", output)
            self.assertIn("| 1 | 2 | 1 | 0 | 0 |", output)
        self.save("b", [model])
        self.assertEqual(self.check_action(1, "a", "b")[0]["removed"], "1")
        self.check_action(2, "b", "b", "false")
        self.save("b", [tool], projection="timing-only")
        self.check_action(2, "a", "b", "false")
        self.save("b", [dict(model, duration_us=-1), tool])
        self.check_action(2, "a", "b", "false")

    def test_identical_and_empty(self):
        self.assertEqual(self.check_action(0, after="baseline.json")[0]["changed"], "false")
        (self.work / "empty.json").write_text('{"tool_calls":[]}')
        self.check_action(2, "empty.json", "empty.json", "false")
        self.assertEqual(self.check_action(1, before="empty.json")[0]["added"], "2")

    def test_opaque_fields_and_spaces_in_paths(self):
        path = self.work / "private log.json"
        path.write_text(json.dumps({"tool_calls":[{"name":"private-name",
                        "arguments":{"private-field":"private-value"}}]}))
        _, result = self.check_action(1, after=path.name)
        self.assertNotIn("private", result)

    def test_rejects_missing_large_and_malformed_inputs(self):
        self.check_action(2, after="absent")
        self.check_action(2, strict="maybe")
        for content in ["invalid", '{"tool_calls":[],"tool_calls":[]}', " "*(2*1024*1024+1),
                        json.dumps({"tool_calls":[{"name":"x","arguments":{}}]*1001})]:
            (self.work / "bad").write_text(content)
            self.check_action(2, after="bad", strict="false")

    def test_confine_inputs_to_workspace(self):
        other = self.root / "outside.json"
        other.write_bytes((self.work / "baseline.json").read_bytes())
        self.check_action(2, after=str(other))
        self.check_action(2, after="../outside.json")
        (self.work / "link").symlink_to(other)
        self.check_action(2, after="link")

    def test_workspace_modules_cannot_shadow_action(self):
        (self.work / "replayd.py").write_text("raise RuntimeError('wrong module')")
        self.check_action(0, after="baseline.json")

    def event(self, **kwargs):
        row = dict(kind="tool", name="canary-name", arguments={"canary-key": "canary-input"},
                   result="canary-result", error=None, start_us=0, duration_us=1,
                   input_tokens=0, output_tokens=0, cost_microusd=0)
        return dict(row, **kwargs)

    def save(self, name, calls, **extra):
        data = dict(format="replayd.flight/1", calls=calls, **extra)
        (self.work / name).write_text(json.dumps(data))

    def test_outcome_changes_and_summary_privacy(self):
        self.save("a", [self.event()])
        for field, change in (("result", dict(result="canary-new")),
                              ("error", dict(error="TimeoutError", result=None)),
                              ("kind", dict(kind="model")),
                              ("name", dict(name="canary-other")),
                              ("arguments", dict(arguments={"canary-key": True}))):
            self.save("b", [self.event(**change)])
            with self.subTest(field=field):
                values, output = self.check_action(1, "a", "b", mode="flight")
                self.assertEqual(values, {"changed": "true", "added": "0", "removed": "0",
                                          "modified": "1", "first-position": "1", "first-field": field})
                self.assertNotIn("canary", output)
                self.assertNotIn("TimeoutError", output)

    def test_model_only_and_telemetry_noise(self):
        self.save("a", [self.event(kind="model")])
        self.save("b", [self.event(kind="model", duration_us=7, input_tokens=1, cost_microusd=10)])
        values, _ = self.check_action(0, "a", "b", mode="flight")
        self.assertEqual(values["first-position"], "0")
        self.assertEqual(values["first-field"], "none")
        self.assertEqual(values["changed"], "false")
        self.save("b", [self.event(kind="model", result=False)])
        self.assertEqual(self.check_action(1, "a", "b", mode="flight")[0]["first-field"], "result")

    def test_completion_order_only(self):
        calls = [self.event(name="canary-primary"), self.event(name="canary-replica")]
        self.save("a", calls, batches=[[1, 2]])
        self.save("b", calls, batches=[[2, 1]])
        self.check_action(0, "a", "b")
        for strict, code in (("true", 1), ("false", 0)):
            values, summary = self.check_action(code, "a", "b", strict, mode="flight")
            self.assertEqual(values["modified"], "2")
            self.assertEqual(values["first-field"], "batch")
            self.assertIn("call 1", summary)
            self.assertNotIn("canary", summary)

    def test_changed_length_and_shifted_positions(self):
        self.save("a", [self.event()])
        self.save("b", [self.event(), self.event()])
        for left, right, count in (("a", "b", "added"), ("b", "a", "removed")):
            values, _ = self.check_action(1, left, right, mode="flight")
            self.assertEqual(values[count], "1")
            self.assertEqual(values["first-position"], "2")
            self.assertEqual(values["first-field"], "call-count")
            self.assertEqual(values["modified"], "0")
        self.save("b", [self.event(kind="model"), self.event()])
        values, _ = self.check_action(1, "a", "b", mode="flight")
        self.assertEqual((values["added"], values["modified"]), ("1", "1"))

    def test_no_fallback_in_report_mode(self):
        self.save("a", [self.event()])
        self.check_action(2, "a", "a", "false", mode="invalid")
        for extra in ({"projection": "timing-only"}, {"batches": [[2]]}, {"tool_calls": []},
                      {"role": "assistant", "content": []}, {"model_usage": [["input_tokens"]]}):
            self.save("b", [self.event()], **extra)
            _, output = self.check_action(2, "a", "b", "false", mode="flight")
            self.assertNotIn("canary", output)
        self.check_action(2, "a", "candidate.json", "false", mode="flight")
