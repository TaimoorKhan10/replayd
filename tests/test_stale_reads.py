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
