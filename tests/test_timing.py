"""Test export by invoking the CLI, including opt-in cross-repo reader checks."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from replayd.flight import Flight, Metered, Playback


def fixture():
    f = Flight()
    f.call("CANARY_model", {"CANARY_prompt": ["CANARY_input"]},
           lambda: Metered({"CANARY_reply": "CANARY_output"}, 721, 512, 9981), kind="model")
    f.call("bash", {"path": "CANARY_path"}, lambda: "CANARY_result")

    def timeout():
        raise TimeoutError("CANARY_exception")

    try:
        f.call("CANARY_name", {}, timeout)
    except TimeoutError:
        pass
    f.call("bash", {"path": "CANARY_path"}, lambda: "CANARY_result")
    tape = f.snapshot()
    tape["extra"] = {"CANARY_extension": "CANARY_unexpected"}
    for event, start, duration in zip(tape["calls"], [41000, 42000, 42500, 47000],
                                      [3000, 3000, 0, 1001]):
        event.update(start_us=start, duration_us=duration)
    return tape


class TimingExport(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "CANARY_raw.flight.json"
        self.out = Path(folder.name) / "timing.json"
        self.tape = fixture()
        self.source.write_text(json.dumps(self.tape), encoding="utf-8")

    def invoke(self, code=0):
        p = subprocess.run([sys.executable, "-S", "-m", "replayd", "timing",
                            self.source, self.out], capture_output=True, text=True)
        self.assertEqual(p.returncode, code, p.stderr)
        self.assertNotIn("CANARY", p.stdout + p.stderr)
        self.assertEqual(p.stdout, "")
        if not code:
            self.assertEqual(p.stderr, "")

    def test_allowlist_rebase_and_no_playback(self):
        self.invoke()
        text = self.out.read_text(encoding="utf-8")
        self.assertEqual(len(text.splitlines()), 1)
        self.assertNotIn("CANARY", text)
        projection = json.loads(text)
        self.assertEqual(projection, {
            "format": "replayd.flight/1", "projection": "timing-only",
            "calls": [
                {"kind": "model", "name": "_", "start_us": 0, "duration_us": 3000},
                {"kind": "tool", "name": "_", "start_us": 1000, "duration_us": 3000},
                {"kind": "tool", "name": "_", "start_us": 1500, "duration_us": 0},
                {"kind": "tool", "name": "_", "start_us": 6000, "duration_us": 1001},
            ],
        })
        with self.assertRaises(ValueError):
            Playback(projection)
        if os.name == "posix":
            self.assertEqual(self.out.stat().st_mode & 0o077, 0)

    def test_invalid_input_creates_no_file(self):
        self.tape["calls"][0]["kind"] = "CANARY_kind"
        for content in ('{"CANARY":', json.dumps(self.tape), '{"calls":[],"calls":null}'):
            self.source.write_text(content, encoding="utf-8")
            self.invoke(2)
            self.assertFalse(self.out.exists())

    def test_never_overwrite(self):
        self.out.write_bytes(b"unchanged")
        self.invoke(2)
        self.assertEqual(self.out.read_bytes(), b"unchanged")
        self.out = self.source
        self.invoke(2)
        self.assertEqual(json.loads(self.source.read_bytes()), self.tape)

    @unittest.skipUnless(os.getenv("RUNSPAN_ROOT"), "set RUNSPAN_ROOT to a trusted checkout")
    def test_runspan_cli_and_browser(self):
        root = Path(os.environ["RUNSPAN_ROOT"]).resolve()
        self.invoke()

        def parse(*cmd):
            return json.loads(subprocess.check_output(
                cmd, cwd=root, input=self.out.read_bytes(), timeout=15))

        cli = parse(sys.executable, "-S", "-m", "runspan", "-", "--strict", "--json")
        browser = parse("node", "-e", """
            const input = require("node:fs").readFileSync(0,"utf8");
            console.log(JSON.stringify(require("./runspan/web/engine.js").parse(input)));
        """)
        self.assertEqual(cli, browser)
        self.assertEqual(set(cli["groups"]), {"Model", "Other"})
        self.assertEqual(cli["calls"], 4)
        self.assertEqual(cli["window_ms"], 7.001)
        self.assertEqual(cli["covered_ms"], 5.001)
        self.assertEqual(cli["parallel_ms"], 2)
        self.assertEqual(cli["peak"], 2)
