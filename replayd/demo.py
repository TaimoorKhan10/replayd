"""An offline release incident with a moving build tag and a pinned repair."""
from __future__ import annotations

import json
from pathlib import Path

from .diff import compare, parse_trace
from .flight import Flight, Playback, load, write_new
from .inspect_flight import html, report
from .timing import export

# Highest priority first, keeping arrival order for ties.
QUEUE = [("first", 2), ("urgent", 3), ("later", 2)]
EXPECTED = ["urgent", "first", "later"]


def serve(build):
    if build == "v2":
        rows = sorted(QUEUE, key=lambda job: -job[1])
    elif build == "v1":
        # Reversing an ascending sort reverses equal-priority jobs too.
        rows = reversed(sorted(QUEUE, key=lambda job: job[1]))
    else:
        raise ValueError("unknown build")
    return [name for name, _ in rows]


class Registry:
    def __init__(self, move_tag):
        self.tag = "v2"
        self.move_tag = move_tag
        self.deployments = []

    def test(self):
        build = self.tag
        passed = serve(build) == EXPECTED
        if self.move_tag:
            self.tag = "v1"
        return {"build": build, "passed": passed}

    def deploy(self, ref):
        build = self.tag if ref == "latest" else ref
        self.deployments.append(build)
        return {"build": build}


def release(io, registry, pin):
    tested = io.call("test", {"ref": "latest"}, lambda: registry.test())
    if not tested["passed"]:
        raise RuntimeError("fixture failed before deployment")
    ref = tested["build"] if pin else "latest"
    receipt = io.call("deploy", {"ref": ref}, lambda: registry.deploy(ref))
    order = io.call("probe", {"queue": "priority"}, lambda: serve(registry.deployments[-1]))
    return {"tested": tested["build"], "deployed": receipt["build"], "order": order,
            "passed": order == EXPECTED}


def generate(directory):
    """Create three recordings in a new directory and verify the saved evidence."""
    root = Path(directory)
    root.mkdir(mode=0o700)
    tapes, outcomes = {}, {}
    for name, move, pin in (("stable", False, False), ("drift", True, False), ("pinned", True, True)):
        registry = Registry(move)
        io = Flight()
        outcome = release(io, registry, pin)
        expected = "v1" if move and not pin else "v2"
        if (registry.deployments != [expected] or outcome["tested"] != "v2"
                or outcome["deployed"] != expected or outcome["passed"] != (expected == "v2")):
            raise RuntimeError("unexpected deployment or queue behavior")
        path = root / f"{name}.flight.json"
        io.save(path, include_payloads=True)
        tapes[name] = load(path)
        # There is no registry during playback. Any handler invocation would fail.
        with Playback(tapes[name]) as reader:
            if release(reader, None, pin) != outcome:
                raise RuntimeError("replayed release diverged")
        outcomes[name] = outcome

    requests = [parse_trace(json.dumps(tapes[name])) for name in ("stable", "drift")]
    if compare(*requests)["changes"]:
        raise RuntimeError("expected the same requests")
    for before, after, page, field in (("stable", "drift", "review", "result"),
                                      ("drift", "pinned", "repair", "arguments")):
        summary = report(tapes[after], tapes[before], names=True)
        if summary["first_difference"] != {"position": 2, "field": field}:
            raise RuntimeError("unexpected first difference")
        summary["release_demo"] = page
        write_new(root / f"{page}.html", html(summary))

    export(root / "drift.flight.json", root / "drift.timing.json")
    write_new(root / "outcomes.json", json.dumps(outcomes, indent=2, sort_keys=True) + "\n")
    return outcomes
