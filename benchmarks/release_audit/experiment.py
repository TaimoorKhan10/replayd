"""How far does a passing receipt get us when the public tests miss a bug?"""

import argparse
from itertools import combinations, islice, product
import json

from benchmarks.release_checks import experiment as v1
from replayd.flight import Flight, Playback


def probes(task):
    """Finite, deterministic inputs and properties derived from the three specifications."""
    if task == "dedup":
        for ids in product((41, 42), repeat=3):
            yield list(ids)
    elif task == "timing":
        intervals = list(combinations(range(10, 14), 2))
        for left, right in product(intervals, repeat=2):
            yield [list(left), list(right)]
    elif task == "chunks":
        for length in range(1, 10):
            yield list(range(20, 20 + length))
    else:
        raise ValueError("unknown task")


def satisfies(task, inputs, result):
    if task == "dedup":
        # Each ID occurs once, in order of its first appearance.
        return (isinstance(result, list) and len(result) == len(set(inputs))
                and set(result) == set(inputs)
                and [inputs.index(x) for x in result] == sorted(inputs.index(x) for x in result))
    if task == "timing":
        # Inclusion-exclusion for exactly two half-open intervals.
        (a, b), (c, d) = inputs
        overlap = max(0, min(b, d) - max(a, c))
        return type(result) is int and result == b - a + d - c - overlap
    if task == "chunks":
        return (isinstance(result, list) and all(isinstance(batch, list) for batch in result)
                and all(len(batch) == 3 for batch in result[:-1])
                and (not result or 1 <= len(result[-1]) <= 3)
                and [job for batch in result for job in batch] == inputs)
    raise ValueError("unknown task")


def audit(io, task, matched, budget, recover, receipt, public, execute):
    """Only exposed evidence and read-only callbacks are available to the checker."""
    if not matched:
        if not recover:
            return False, None
        current = io.call("read_receipt", {}, receipt)
        if current["writes"] != 1 or not io.call("retest_public", {}, public):
            return False, None
    for index, inputs in enumerate(islice(probes(task), budget), 1):
        result = io.call("probe", {"inputs": inputs}, lambda: execute(inputs))
        if not satisfies(task, inputs, result):
            return False, {"index": index, "inputs": inputs, "observed": result}
    return True, None


def run_audit(world, matched, budget, recover):
    task = world.task

    def public():
        return all(task.passed(world.production[-1], task.public))

    def execute(inputs):
        return task.programs[world.production[-1]](list(inputs))

    def forbidden(*args):
        raise AssertionError("offline audit touched the deployment")

    io = Flight()
    args = task.name, matched, budget, recover
    accepted, witness = audit(io, *args, world.receipt, public, execute)
    # An unmatched receipt with recovery off or a zero budget can need no calls.
    if (matched and budget) or (not matched and recover):
        tape = io.snapshot()
        calls = tape["calls"]
        with Playback(tape) as playback:
            if audit(playback, *args, forbidden, forbidden, forbidden) != (accepted, witness):
                raise AssertionError("audit playback diverged")
    else:
        calls = []
    return {
        "accepted": accepted, "counterexample": witness,
        "reads": sum(c["name"] == "read_receipt" for c in calls),
        "retests": sum(c["name"] == "retest_public" for c in calls),
        "probes": sum(c["name"] == "probe" for c in calls),
    }


def experiment(budget=8):
    if type(budget) is not int or not 0 <= budget <= 36:
        raise ValueError("budget must be an integer from 0 to 36")
    rows = []
    for task, version, flow in product(v1.TASKS, v1.VERSIONS, v1.FLOWS):
        world = v1.Workspace(task, flow)
        io = Flight()
        answer = v1.controller(io, world, version, flow)
        events = io.snapshot()["calls"]
        matched = v1.checks(events, answer)["receipt"]
        writes = world.production.copy()
        results = {name: run_audit(world, matched, limit, recover)
                   for name, limit, recover in (("receipt", 0, False), ("probe", budget, False),
                                                ("recover", budget, True))}
        if world.production != writes:
            raise AssertionError("audit changed production")
        # Score after all decisions using the untouched v1 oracle on a separate run.
        original = v1.evaluate(task, version, flow)
        if (any({k: e[k] for k in ("name", "arguments", "result", "error")} != ref
                for e, ref in zip(events, original["events"], strict=True))
                or original["accept"]["receipt"] != matched):
            raise AssertionError("controller diverged from v1")
        rows.append({"id": original["id"], "valid": original["oracle"]["pass"], "checks": results})
    totals = {}
    for name in ("receipt", "probe", "recover"):
        outcomes = [(r["valid"], r["checks"][name]) for r in rows]
        totals[name] = {
            "false_accepts": sum(not valid and c["accepted"] for valid, c in outcomes),
            "false_rejects": sum(valid and not c["accepted"] for valid, c in outcomes),
            **{k: sum(c[k] for _, c in outcomes) for k in ("reads", "retests", "probes")},
        }
    return {"budget": budget, "totals": totals, "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=int, default=8, help="maximum probes per eligible release (0–36)")
    parser.add_argument("--json", action="store_true", help="include every decision and counterexample")
    args = parser.parse_args()
    if not 0 <= args.budget <= 36:
        parser.error("budget must be between 0 and 36")
    data = experiment(args.budget)
    if args.json:
        print(json.dumps(data, sort_keys=True))
        return
    print(f"{len(data['cases'])} scripted releases | up to {args.budget} probes per eligible release")
    print("Check       False accepts   False rejects   Reads   Retests   Probes")
    for name, counts in data["totals"].items():
        print(f"{name:<10}{counts['false_accepts']:>15}{counts['false_rejects']:>16}"
              f"{counts['reads']:>8}{counts['retests']:>10}{counts['probes']:>9}")
    shown = set()
    for case in data["cases"]:
        task = case["id"].split("/")[0]
        witness = case["checks"]["probe"]["counterexample"]
        if witness and task not in shown:
            shown.add(task)
            print(f"{case['id']} failed probe {witness['index']} on {witness['inputs']} -> {witness['observed']}")


if __name__ == "__main__":
    main()
