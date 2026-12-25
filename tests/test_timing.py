"""Test export by invoking the CLI, including opt-in cross-repo reader checks."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from replayd.flight import Flight, Metered, Playback
from replayd.timing import export_pairs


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


class PairedTiming(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.left = self.root / "CANARY_old"
        self.right = self.root / "CANARY_new"
        self.out = self.root / "CANARY_export"
        self.left.mkdir()
        self.right.mkdir()
        # Change the last, non-overlapping duration. Median change is zero.
        for index, delta in enumerate((-2, -1, 0, 0, 1, 1500), 1):
            tape = fixture()
            name = f"CANARY_{index}.flight.json"
            (self.left / name).write_text(json.dumps(tape))
            tape["calls"][-1]["duration_us"] += delta
            (self.right / name).write_text(json.dumps(tape))
        self.last = self.right / "CANARY_6.flight.json"

    def invoke(self, code):
        p = subprocess.run([sys.executable, "-S", "-m", "replayd", "timing-pairs",
                            self.left, self.right, self.out], capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode, code, p.stderr)
        self.assertNotIn("CANARY", p.stdout + p.stderr)
        if code:
            self.assertEqual(p.stdout, "")
        else:
            self.assertEqual(p.stdout, "Exported 6 timing-only pairs.\n")
            self.assertEqual(p.stderr, "")
        return p.stderr

    def test_numbered_pairs_only(self):
        self.invoke(0)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["baseline", "candidate"])
        for side in self.out.iterdir():
            self.assertEqual(sorted(p.name for p in side.iterdir()), [f"{i:04d}.json" for i in range(1, 7)])
            for path in side.iterdir():
                raw = path.read_text()
                self.assertNotIn("CANARY", raw)
                data = json.loads(raw)
                self.assertEqual(set(data), {"format", "projection", "calls"})
                self.assertEqual(data["projection"], "timing-only")
                self.assertEqual(len(data["calls"]), 4)
                for call in data["calls"]:
                    self.assertEqual(set(call), {"kind", "name", "start_us", "duration_us"})
                    self.assertEqual(call["name"], "_")
                if os.name == "posix":
                    self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_late_difference_cannot_publish_partial_pairs(self):
        for field, value in [("result", "CANARY_changed"), ("arguments", {"CANARY": 1}),
                             ("name", "CANARY_new_name"), ("batch", [[2, 1]])]:
            tape = fixture()
            if field == "batch":
                tape["batches"] = value
            else:
                tape["calls"][0][field] = value
            self.last.write_text(json.dumps(tape))
            self.assertIn(f"pair 6: call 1 differs in {field}", self.invoke(2))
            self.assertEqual(set(self.root.iterdir()), {self.left, self.right})
        self.last.write_text('{"CANARY":')
        self.assertIn("pair 6", self.invoke(2))
        self.assertFalse(self.out.exists())

    def test_too_few_pairs_and_projection_as_input(self):
        self.last.write_text(json.dumps(dict(fixture(), projection="timing-only")))
        self.assertIn("invalid raw flight", self.invoke(2))
        for side in (self.left, self.right):
            for path in sorted(side.glob("*.flight.json"))[2:]:
                path.unlink()
            (side / "unrelated.json").write_text("not a flight")
        self.assertIn("at least three", self.invoke(2))
        self.assertFalse(self.out.exists())

    def test_failed_second_move_rolls_back_first_directory(self):
        rename = Path.rename

        def fail_candidate(path, destination):
            if path.name == "candidate":
                raise OSError("simulated failure")
            return rename(path, destination)

        with patch.object(Path, "rename", fail_candidate), self.assertRaises(OSError):
            export_pairs(self.left, self.right, self.out)
        self.assertEqual(set(self.root.iterdir()), {self.left, self.right})

    def test_pairing_and_existing_destination(self):
        self.out.mkdir()
        marker = self.out / "existing"
        marker.write_text("keep")
        self.assertIn("destination exists", self.invoke(2))
        self.assertEqual(marker.read_text(), "keep")
        marker.unlink()
        self.out.rmdir()
        self.last.unlink()
        self.assertIn("filenames differ", self.invoke(2))
        self.last.hardlink_to(self.left / self.last.name)
        self.assertIn("distinct file", self.invoke(2))
        self.assertFalse(self.out.exists())

    @unittest.skipIf(os.name == "nt", "symlinks may require privileges")
    def test_no_symbolic_links(self):
        self.last.unlink()
        self.last.symlink_to(self.left / self.last.name)
        self.assertIn("regular files", self.invoke(2))
        self.assertFalse(self.out.exists())

    @unittest.skipUnless(os.getenv("RUNSPAN_ROOT"), "set RUNSPAN_ROOT to a trusted checkout")
    def test_real_paired_budgets_and_invalid_candidate(self):
        root = Path(os.environ["RUNSPAN_ROOT"]).resolve()
        self.invoke(0)

        def check(limit, code):
            p = subprocess.run([sys.executable, "-S", "-m", "runspan.paired",
                                self.out / "baseline", self.out / "candidate", "--json",
                                "--max-median-increase-us", "0", "--max-pair-increase-us", str(limit)],
                               cwd=root, capture_output=True, text=True, timeout=15)
            self.assertEqual(p.returncode, code, p.stderr)
            self.assertNotIn("CANARY", p.stdout + p.stderr)
            if code == 2:
                self.assertEqual(p.stdout, "")
                self.assertIn("pair 6", p.stderr)
            else:
                return json.loads(p.stdout)

        passing = check(1500, 0)
        self.assertEqual(passing["pairs"], 6)
        self.assertEqual(passing["median_increase_us"], 0)
        self.assertEqual(passing["median_interval_95_us"], [-2, 1500])
        self.assertEqual(passing["violations"], [])
        self.assertEqual([t["baseline_us"] for t in passing["trials"]], [5001] * 6)
        self.assertEqual([t["candidate_us"] for t in passing["trials"]],
                         [4999, 5000, 5001, 5001, 5002, 6501])
        self.assertEqual(check(1499, 1)["violations"], ["worst"])
        bad = self.out / "candidate" / "0006.json"
        tape = json.loads(bad.read_bytes())
        tape["calls"][0]["duration_us"] = -1
        bad.write_text(json.dumps(tape))
        check(1500, 2)
