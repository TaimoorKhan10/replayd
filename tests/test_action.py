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
