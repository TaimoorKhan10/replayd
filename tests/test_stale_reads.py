import json
import subprocess
import sys
import unittest
from itertools import product

from benchmarks.stale_reads.experiment import POLICIES, Schedule, experiment, run, summarize


class StaleReadTests(unittest.TestCase):
    def test_dropped_request_needs_recovery(self):
        for policy in POLICIES:
            row = run(Schedule(None, 0), policy)
            self.assertEqual(row["final_rows"], 1)
            self.assertEqual(row["events"][-1], [2, "retry", "inserted", 1])

    def test_same_client_view_different_state(self):
        dropped, stale, late = [run(s, "read_back") for s in
                                (Schedule(None, 0), Schedule(0, 4), Schedule(3, 0))]
        for row in (dropped, stale, late):
            self.assertEqual(row["calls"], ["publish", "lookup", "publish"])
            self.assertIn([2, "replica", "observed", None], row["events"])
        self.assertEqual([r["rows_at_return"] for r in (dropped, stale, late)], [1, 2, 1])
        self.assertEqual([r["final_rows"] for r in (dropped, stale, late)], [1, 2, 2])
        self.assertEqual(late["events"][-1], [3, "original", "inserted", 2])

    def test_inclusive_visibility_and_exclusive_expiry(self):
        self.assertEqual(run(Schedule(1, 1), "read_back")["calls"], ["publish", "lookup"])
        early = run(Schedule(0, 4), "stable_key", retention=2)
        self.assertEqual(early["final_rows"], 2)
        late = run(Schedule(3, 4), "stable_key", retention=2)
        self.assertEqual(late["events"][-1], [3, "original", "deduplicated", 1])

    def test_grid_against_closed_form(self):
        for commit, lag, wait, ttl in product(range(7), range(5), range(1, 6), (None, 1, 2, 5)):
            expected = {"retry": True, "read_back": commit + lag > wait,
                        "stable_key": ttl is not None and abs(commit - wait) >= ttl}
            for policy, duplicate in expected.items():
                result = run(Schedule(commit, lag), policy, wait=wait, retention=ttl)
                self.assertEqual(result["final_rows"], 1 + duplicate, result)
                self.assertEqual(result["rows_at_return"], 1 + (duplicate and commit <= wait))

    def test_published_counts(self):
        rows = experiment()
        self.assertEqual(len(rows), 39)
        self.assertEqual(rows, experiment())
        scores = summarize(rows)
        self.assertEqual([scores[k]["duplicates"] for k in POLICIES], [12, 7, 0])
        self.assertEqual([scores[k]["requests"] for k in POLICIES], [26, 34, 26])
        self.assertEqual(summarize(experiment(7))["read_back"]["duplicates"], 0)
        self.assertEqual(summarize(experiment(retention=2))["stable_key"]["duplicates"], 4)

    def test_cli(self):
        cmd = [sys.executable, "-S", "-m", "benchmarks.stale_reads.experiment"]
        result = subprocess.check_output(cmd + ["--json"], text=True)
        self.assertEqual(json.loads(result)["runs"], experiment())
        for arg in ("--wait", "--retention"):
            res = subprocess.run(cmd + [arg, "0"], capture_output=True)
            self.assertEqual(res.returncode, 2)


class ReconciliationTests(unittest.TestCase):
    def test_probe_evidence_against_timing_inequalities(self):
        from benchmarks.stale_reads.reconcile import experiment as probes

        grid = probes()
        self.assertEqual(len(grid), 13)
        for row in grid:
            self.assertEqual(len(row["cases"]), 13)
            self.assertEqual((row["duplicates"], row["false_alarms"]), (7, 0))
            for case in row["cases"]:
                commit, lag = case["first_commit"], case["lag"]
                retry = commit is None or commit + lag > 2
                duplicate = commit is not None and retry
                self.assertEqual(case["final_rows"], 1 + duplicate)
                self.assertEqual(case["receipt"], 1 + (duplicate and commit <= 2))
                if row["source"] == "none":
                    self.assertIsNone(case["visible"])
                    continue
                cutoff = row["tick"] - (lag if row["source"] == "replica" else 0)
                visible = int(commit is not None and commit <= cutoff) + int(retry and 2 <= cutoff)
                self.assertEqual(case["visible"], visible)
        self.assertEqual([r["missed"] for r in grid], [4, 4, 0, 0, 0, 0, 0, 4, 3, 2, 1, 1, 0])
        self.assertEqual([r["ambiguous_cases"] for r in grid], [5, 5, 0, 0, 0, 0, 0, 2, 2, 2, 0, 2, 0])
        self.assertEqual([r["minimum_errors"] for r in grid], [1, 1, 0, 0, 0, 0, 0, 1, 1, 1, 0, 1, 0])

    def test_witnesses_with_real_cli(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as root:
            out = Path(root) / "pair"
            cmd = [sys.executable, "-S", "-m", "benchmarks.stale_reads.reconcile", "--out", str(out)]
            subprocess.run(cmd, check=True, capture_output=True, timeout=15)
            self.assertEqual(len(json.loads((out / "scores.json").read_text())), 13)
            self.assertEqual(subprocess.run(cmd, capture_output=True, timeout=15).returncode, 2)
            cli = [sys.executable, "-S", "-m", "replayd"]
            for mode in ("client", "audit"):
                a, b = [out / f"{name}.{mode}.flight.json" for name in ("dropped", "late")]
                self.assertEqual(a.read_bytes() == b.read_bytes(), mode == "client")
                subprocess.run([*cli, "diff", a, b, "--fail-on-change"], check=True,
                               capture_output=True, timeout=10)
                check = subprocess.run([*cli, "flight", b, "--baseline", a, "--fail-on-change",
                                        "--json"], capture_output=True, timeout=10)
                self.assertEqual(check.returncode, int(mode == "audit"), check.stderr)
                self.assertEqual(json.loads(check.stdout)["first_difference"],
                                 {"field": "result", "position": 4} if mode == "audit" else None)
