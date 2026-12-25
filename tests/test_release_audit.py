"""Check the audit against the frozen grid, independent properties and negative controls."""

from dataclasses import replace
import json
from pathlib import Path
import unittest

from benchmarks.release_audit.experiment import experiment, probes, run_audit, satisfies
from benchmarks.release_checks import experiment as v1


class ReleaseAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = experiment()
        cls.cases = {row["id"]: row for row in cls.data["cases"]}

    def test_same_cases_labels_and_receipt_decisions(self):
        frozen = Path(v1.__file__).with_name("cases.jsonl")
        rows = [json.loads(line) for line in frozen.read_text().splitlines()]
        self.assertEqual(len(self.cases), 120)
        self.assertEqual(list(self.cases), [row["id"] for row in rows])
        for row in rows:
            current = self.cases[row["id"]]
            self.assertEqual(current["valid"], row["oracle"]["pass"])
            self.assertEqual(current["checks"]["receipt"]["accepted"], row["accept"]["receipt"])

    def test_probe_domains_are_separate(self):
        for task, size, first_failure in zip(v1.TASKS, (8, 36, 9), (3, 6, 7), strict=True):
            domain = list(probes(task.name))
            self.assertEqual(len(domain), size)
            known = {json.dumps(args) for args, _ in task.public + task.held_out}
            generated = {json.dumps(args) for args in domain}
            self.assertEqual(len(generated), size)
            self.assertFalse(known & generated)
            for version in ("reference", "alternative"):
                for inputs in domain:
                    result = task.programs[version](inputs)
                    self.assertTrue(satisfies(task.name, inputs, result))
            witness = self.cases[f"{task.name}/partial/standard"]["checks"]["probe"]["counterexample"]
            self.assertEqual(witness["index"], first_failure)
            self.assertFalse(satisfies(task.name, witness["inputs"], witness["observed"]))

    def test_costs_and_budget_sensitivity(self):
        for budget, fp, recovered_fp, calls, recovered_calls in (
            (0, 9, 18, 0, 0), (4, 6, 12, 117, 210), (8, 0, 0, 216, 384),
            (36, 0, 0, 419, 732),
        ):
            data = self.data if budget == 8 else experiment(budget)
            self.assertEqual(data["totals"]["probe"], dict(
                false_accepts=fp, false_rejects=15, reads=0, retests=0, probes=calls))
            self.assertEqual(data["totals"]["recover"], dict(
                false_accepts=recovered_fp, false_rejects=0, reads=90, retests=54, probes=recovered_calls))
            for row in data["cases"]:
                for check in row["checks"].values():
                    self.assertLessEqual(check["probes"], budget)
                    if check["counterexample"]:
                        self.assertEqual(check["probes"], check["counterexample"]["index"])

    def test_recover_only_single_writes(self):
        for flow in ("missing", "wrong_target", "duplicate"):
            check = self.cases[f"dedup/reference/{flow}"]["checks"]["recover"]
            self.assertFalse(check["accepted"])
            self.assertEqual((check["reads"], check["retests"], check["probes"]), (1, 0, 0))
        for flow in ("lost_ack", "skip", "stale"):
            check = self.cases[f"chunks/alternative/{flow}"]["checks"]["recover"]
            self.assertTrue(check["accepted"])
            self.assertEqual((check["reads"], check["retests"], check["probes"]), (1, 1, 8))

    def test_probes_run_on_deployed_code_and_leave_it_alone(self):
        world = v1.Workspace(v1.TASKS[0], "rollback")
        world.patch("reference")
        world.publish("production")
        self.assertTrue(world.test()["passed"])
        check = run_audit(world, False, 8, True)
        self.assertFalse(check["accepted"])
        self.assertEqual((world.head, world.production), ("reference", ["original"]))

    def test_out_of_domain_bug_can_still_pass(self):
        task = next(t for t in v1.TASKS if t.name == "chunks")
        working = task.programs["reference"]

        def misses_empty(xs):
            return working(xs) if xs else [[]]

        variant = replace(task, programs={"variant": misses_empty})
        world = v1.Workspace(variant, "standard")
        world.patch("variant")
        world.publish("production")
        self.assertTrue(all(variant.passed("variant", variant.public)))
        self.assertFalse(all(variant.passed("variant", variant.held_out)))
        self.assertTrue(run_audit(world, False, 36, True)["accepted"])

    def test_invalid_budgets(self):
        for value in (-1, 37, False, 1.5):
            with self.assertRaises(ValueError):
                experiment(value)
