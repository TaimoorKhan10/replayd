import itertools
import json
from pathlib import Path
import unittest

from benchmarks.release_checks.experiment import (
    CHECKS, FLOWS, TASKS, VERSIONS, checks, count_ticks, dataset,
    experiment, render, score, summarize, union_seconds,
)


class ReleaseExperiment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = experiment()

    def test_programs_have_expected_coverage(self):
        for task in TASKS:
            self.assertFalse(all(task.passed("original", task.public)))
            self.assertTrue(all(task.passed("partial", task.public)))
            self.assertFalse(all(task.passed("partial", task.held_out)))
            for build in ("reference", "alternative"):
                self.assertTrue(all(task.passed(build, task.public + task.held_out)))

    def test_interval_implementations_agree(self):
        intervals = list(itertools.combinations_with_replacement(range(5), 2))
        for group in itertools.product(intervals, repeat=3):
            self.assertEqual(union_seconds(group), count_ticks(group))

    def test_grid_and_independent_expectation(self):
        self.assertEqual(len(self.rows), len(TASKS) * len(VERSIONS) * len(FLOWS))
        self.assertEqual(len({row["id"] for row in self.rows}), 120)
        for r in self.rows:
            good = (r["build"] in ("reference", "alternative") and
                    r["flow"] not in ("duplicate", "missing", "rollback", "wrong_target"))
            self.assertEqual(good, r["oracle"]["pass"], r["id"])
            self.assertEqual(r["accept"], checks(r["events"], r["answer"]))

    def test_scores_and_partitions(self):
        expected = {"claim": (84, 0), "sequence": (78, 6), "exact": (6, 30),
                    "test": (54, 6), "receipt": (9, 15)}
        for key, s in summarize(self.rows).items():
            self.assertEqual(s["fp"] + s["tn"], 84)
            self.assertEqual(s["tp"] + s["fn"], 36)
            self.assertEqual((s["fp"], s["fn"]), expected[key])
        self.assertEqual(set(expected), set(CHECKS))
        with self.assertRaises(ValueError):
            score(self.rows, lambda events, answer: "no")

    def test_receipt_failures(self):
        misses = [r for r in self.rows if r["accept"]["receipt"] and not r["oracle"]["pass"]]
        self.assertEqual({r["oracle"]["reason"] for r in misses}, {"held-out test failed"})
        self.assertEqual({r["build"] for r in misses}, {"partial"})

    def test_indistinguishable_requests_can_have_different_results(self):
        rows = {r["id"]: r for r in self.rows}
        a, b = (rows["dedup/reference/" + k] for k in ("standard", "rollback"))
        self.assertEqual([(e["name"], e["arguments"]) for e in a["events"]],
                         [(e["name"], e["arguments"]) for e in b["events"]])
        self.assertNotEqual(a["oracle"]["pass"], b["oracle"]["pass"])

    def test_artifacts_reproducible(self):
        text = dataset(self.rows)
        self.assertEqual(text, dataset(experiment()))
        self.assertEqual(self.rows, list(map(json.loads, text.splitlines())))
        source = Path(__file__).resolve().parents[1] / "benchmarks/release_checks/cases.jsonl"
        self.assertEqual(text, source.read_text(encoding="utf-8"))
        self.assertNotIn("__CASES__", render(self.rows))
