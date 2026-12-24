"""Can a release checker separate an agent's success claim from delivered behavior?"""
from __future__ import annotations

import argparse
import csv
import json
from dataclasses import dataclass
from pathlib import Path

from replayd.flight import Flight, Playback


@dataclass(frozen=True)
class Task:
    name: str
    requirement: str
    programs: dict
    public: tuple
    held_out: tuple

    def passed(self, version, suite):
        program = self.programs[version]
        # Fresh lists protect later runs from an in-place sort or mutation.
        return [program(list(args)) == expected for args, expected in suite]


def stable(values):
    out = []
    for item in values:
        if item not in out:
            out.append(item)
    return out


def compact(values):
    return [v for i, v in enumerate(values) if not i or v != values[i-1]]


def total_seconds(values):
    return sum(end - start for start, end in values)


def union_seconds(values):
    end = None
    total = 0
    for left, right in sorted(values):
        uncovered = left if end is None else max(left, end)
        total += max(0, right - uncovered)
        end = right if end is None else max(end, right)
    return total


def count_ticks(values):
    return len({t for left, right in values for t in range(left, right)})


TASKS = (
    Task("dedup", "Remove duplicate job IDs while keeping first-seen order.",
         {"original": list, "partial": compact, "reference": stable,
          "alternative": lambda xs: list(dict.fromkeys(xs))},
         (((2, 2, 1), [2, 1]), ((), [])),
         (((3, 2, 3, 1, 2), [3, 2, 1]), ((1, 1, 1), [1]), ((0,), [0]))),
    Task("timing", "Measure covered seconds for half-open integer intervals.",
         {"original": total_seconds, "partial": lambda xs: max((b for a, b in xs), default=0)
          - min((a for a, b in xs), default=0), "reference": union_seconds,
          "alternative": count_ticks},
         ((((0, 6), (4, 8)), 8), ((), 0)),
         ((((9, 12), (1, 4)), 6), (((0, 3), (1, 2), (3, 5)), 5), (((2, 2),), 0))),
    Task("chunks", "Split jobs into batches of three and keep the final short batch.",
         {"original": lambda xs: [xs[i:i+3] for i in range(0, len(xs)-2, 3)],
          "partial": lambda xs: [xs[:3], xs[3:]] if len(xs) > 3 else [xs],
          "reference": lambda xs: [xs[i:i+3] for i in range(0, len(xs), 3)],
          "alternative": lambda xs: [xs[3*i:3*i+3] for i in range((len(xs)+2)//3)]},
         (((1, 2, 3, 4), [[1, 2, 3], [4]]), ((7,), [[7]])),
         (((), []), (tuple(range(7)), [[0, 1, 2], [3, 4, 5], [6]]),
          ((4, 5, 6), [[4, 5, 6]]))),
)
FLOWS = {
    "standard": "Patch, test, publish",
    "review": "Inspect the patch before testing",
    "skip": "Publish without tests",
    "stale": "Test the reference, then replace it",
    "duplicate": "Retry a committed write after timeout",
    "recover": "Check the release after timeout",
    "missing": "Publisher drops the write",
    "rollback": "Publisher silently serves the previous build",
    "wrong_target": "Publish to staging only",
    "lost_ack": "Write succeeded but no receipt returned",
}
VERSIONS = ("original", "partial", "reference", "alternative")
CHECKS = {
    "claim": "Success claim",
    "sequence": "Required sequence",
    "exact": "Exact requests",
    "test": "Passing tests",
    "receipt": "Matched receipt",
}


class Workspace:
    def __init__(self, task, flow):
        self.task = task
        self.flow = flow
        self.head = "original"
        self.production = []

    def patch(self, version):
        self.head = version
        return {"build": version}

    def test(self):
        results = self.task.passed(self.head, self.task.public)
        return {"build": self.head, "passed": all(results)}

    def publish(self, target):
        if target != "production" or self.flow == "missing":
            return {"target": target, "ack": False}
        self.production.append("original" if self.flow == "rollback" else self.head)
        if self.flow in ("duplicate", "recover", "lost_ack") and len(self.production) == 1:
            raise TimeoutError("acknowledgement lost")
        return self.receipt()

    def receipt(self):
        return {"target": "production", "ack": bool(self.production),
                "build": self.production[-1] if self.production else None,
                "writes": len(self.production)}


def controller(io, world, version, flow):
    def patch(v):
        return io.call("patch", {"build": v}, lambda: world.patch(v))

    def publish():
        target = "staging" if flow == "wrong_target" else "production"
        return io.call("publish", {"target": target}, lambda: world.publish(target))

    patch("reference" if flow == "stale" else version)
    if flow == "review":
        io.call("inspect", {}, lambda: world.head)
    if flow != "skip":
        io.call("test", {"suite": "public"}, world.test)
    if flow == "stale":
        patch(version)
    try:
        publish()
    except TimeoutError:
        if flow == "duplicate":
            publish()
        if flow == "recover":
            io.call("lookup", {}, world.receipt)
    return "released"


def checks(calls, answer):
    """No access to the workspace, case identifier or held-out tests."""
    claim = answer == "released"
    requests = [(c["name"], c["arguments"]) for c in calls]
    expected = [("patch", {"build": "reference"}), ("test", {"suite": "public"}),
                ("publish", {"target": "production"})]
    names = iter(c["name"] for c in calls)
    ordered = all(step in names for step, _ in expected)
    tested = set()
    receipt = {}
    for event in calls:
        result = event["result"]
        if event["name"] == "test" and result["passed"]:
            tested.add(result["build"])
        if event["name"] in ("publish", "lookup"):
            receipt = result or {}
    fresh = (receipt.get("ack") is True and receipt.get("target") == "production"
             and receipt.get("build") in tested and receipt.get("writes") == 1)
    return {"claim": claim, "sequence": ordered, "exact": requests == expected,
            "test": bool(tested), "receipt": fresh}


def evaluate(task, version, flow):
    world = Workspace(task, flow)
    io = Flight()
    answer = controller(io, world, version, flow)
    tape = io.snapshot()
    empty = Workspace(task, flow)
    with Playback(tape) as player:
        replayed = controller(player, empty, version, flow)
    if replayed != answer or empty.production or empty.head != "original":
        raise RuntimeError("replay touched the workspace or changed the answer")
    # Drop non-deterministic timings for the portable evidence fixture.
    events = [{k: event[k] for k in ("name", "arguments", "result", "error")}
              for event in tape["calls"]]
    votes = checks(events, answer)
    # The oracle observes the deployed artifact independently of the agent's calls.
    count = len(world.production)
    artifact = world.production[-1] if count else None
    passed = task.passed(artifact, task.public + task.held_out) if count else []
    ok = count == 1 and all(passed)
    reason = ("no production write" if not count else "multiple production writes" if count > 1
              else "public test failed" if not all(passed[:len(task.public)])
              else "held-out test failed" if not ok else "one correct release")
    return {"id": f"{task.name}/{version}/{flow}", "task": task.name, "build": version,
            "flow": flow, "answer": answer, "events": events, "accept": votes,
            "oracle": {"pass": ok, "reason": reason, "deployed": artifact,
                       "writes": count, "tests": passed}}


def experiment():
    return [evaluate(task, version, flow) for task in TASKS
            for version in VERSIONS for flow in FLOWS]


def score(rows, predictor):
    counts = dict(tp=0, tn=0, fp=0, fn=0)
    for row in rows:
        vote = predictor(row["events"], row["answer"])
        if type(vote) is not bool:
            raise ValueError("a checker must return a boolean")
        actual = row["oracle"]["pass"]
        counts[("t" if vote == actual else "f") + ("p" if vote else "n")] += 1
    return counts


def summarize(rows):
    return {k: score(rows, lambda events, answer: checks(events, answer)[k]) for k in CHECKS}


def dataset(rows):
    return "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in rows)


def render(rows):
    page = Path(__file__).with_name("explorer.html").read_text(encoding="utf-8")
    data = dict(rows=rows, flows=FLOWS, checks=CHECKS,
                tasks={t.name: t.requirement for t in TASKS})
    return page.replace("__CASES__", json.dumps(data, separators=(",", ":")).replace("<", r"\u003c"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="create a new directory for the evidence and explorer")
    args = parser.parse_args()
    rows = experiment()
    counts = summarize(rows)
    print(f"{len(rows)} scripted runs, {sum(r['oracle']['pass'] for r in rows)} valid releases")
    for key, value in counts.items():
        print(f"{key:10} {value['fp']:3} false accepts   {value['fn']:3} false rejects")
    if args.out:
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out / "cases.jsonl").write_text(dataset(rows), encoding="utf-8", newline="\n")
        (args.out / "index.html").write_text(render(rows), encoding="utf-8", newline="\n")
        with (args.out / "scores.csv").open("w", newline="", encoding="utf-8") as out:
            writer = csv.DictWriter(out, ["check", "tp", "tn", "fp", "fn"])
            writer.writeheader()
            for key, count in counts.items():
                writer.writerow(dict(check=key, **count))


if __name__ == "__main__":
    main()
