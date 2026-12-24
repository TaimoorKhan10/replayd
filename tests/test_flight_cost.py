"""Check the benchmark arithmetic and documented limits, never absolute speed."""
import json
from pathlib import Path
from statistics import median
import tempfile
import unittest

from benchmarks.flight_cost.measure import measure, stats
from replayd.flight import Flight, MAX_BYTES, MAX_CALLS, Playback, load


class CostTests(unittest.TestCase):
    def test_sample_and_live_arithmetic(self):
        sample = Path(__file__).resolve().parents[1] / "benchmarks/flight_cost/sample.json"
        for report in [measure(calls=3, rounds=5), json.loads(sample.read_text())]:
            self.assertEqual(set(report["batch_ns"]), {"scalar", "text_16k", "nested"})
            for workload, samples in report["batch_ns"].items():
                self.assertEqual(report["rounds"], len(samples))
                for batch in samples:
                    self.assertEqual(batch["capture"] - batch["direct"], batch["extra"])
                for metric, summary in report["us_per_call"][workload].items():
                    values = [s[metric] / (report["calls"] * 1000) for s in samples]
                    self.assertEqual(round(median(values), 3), summary["median"])
                    self.assertEqual(stats(values), summary)
                    if len(values) == 21:
                        self.assertEqual(summary["p10"], round(sorted(values)[2], 3))
                        self.assertEqual(summary["p90"], round(sorted(values)[18], 3))

    def test_call_limit_blocks_next_handler(self):
        self.assertEqual(MAX_CALLS, 1000)
        f = Flight()
        for i in range(MAX_CALLS):
            f.call("read", {"index": i}, lambda: i)
        with self.assertRaises(ValueError):
            f.call("write", {}, lambda: self.fail("over-limit write ran"))
        with Playback(f.snapshot()) as reader:
            for i in range(MAX_CALLS):
                self.assertEqual(reader.call("read", {"index": i}), i)

    def test_byte_limit_is_checked_after_the_handler(self):
        self.assertEqual(MAX_BYTES, 8 * 1024 * 1024)
        effects = []

        def big():
            effects.append("insert")
            return "x" * MAX_BYTES

        f = Flight()
        f.call("write", {}, big)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "oversize.json"
            with self.assertRaisesRegex(ValueError, "8 MiB"):
                f.save(path, include_payloads=True)
            self.assertFalse(path.exists())
        self.assertEqual(effects, ["insert"])

    def test_file_read_limit_is_inclusive(self):
        f = Flight()
        f.call("echo", {}, lambda: "ok")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "boundary.json"
            f.save(path, include_payloads=True)
            with path.open("ab") as out:
                out.write(b" " * (MAX_BYTES - path.stat().st_size))
            self.assertEqual(load(path), f.snapshot())
            with path.open("ab") as out:
                out.write(b" ")
            with self.assertRaisesRegex(ValueError, "8 MiB"):
                load(path)
