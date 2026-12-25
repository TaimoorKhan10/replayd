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

    def check_action(self, code, before="baseline.json", after="candidate.json", strict="true"):
        output, summary = self.root / "output", self.root / "summary"
        output.write_text("")
        summary.write_text("")
        env = dict(os.environ, GITHUB_WORKSPACE=str(self.work), GITHUB_OUTPUT=str(output),
                   GITHUB_STEP_SUMMARY=str(summary), BEFORE_TRACE=before, AFTER_TRACE=after,
                   FAIL_ON_CHANGE=strict)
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
        def event(kind, name):
            return dict(kind=kind, name=name, arguments={"private_key": "private_value"},
                        result="private_result", error=None, start_us=0, duration_us=1,
                        input_tokens=0, output_tokens=0, cost_microusd=0)

        def save(name, calls, **extra):
            data = dict(format="replayd.flight/1", calls=calls, **extra)
            (self.work / name).write_text(json.dumps(data))

        tool = event("tool", "private_tool")
        model = event("model", "private_model")
        save("a", [model, tool])
        save("b", [dict(tool, result=None, error="TimeoutError")])
        self.assertEqual(self.check_action(0, "a", "b")[0]["changed"], "false")
        save("b", [tool, model, dict(tool, arguments={"private_key": "another"})])
        for strict, code in [("false", 0), ("true", 1)]:
            values, output = self.check_action(code, "a", "b", strict)
            self.assertEqual(values, dict(changed="true", added="1", removed="0", modified="0"))
            self.assertNotIn("private", output)
            self.assertIn("| 1 | 2 | 1 | 0 | 0 |", output)
        save("b", [model])
        self.assertEqual(self.check_action(1, "a", "b")[0]["removed"], "1")
        self.check_action(2, "b", "b", "false")
        save("b", [tool], projection="timing-only")
        self.check_action(2, "a", "b", "false")
        save("b", [dict(model, duration_us=-1), tool])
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
