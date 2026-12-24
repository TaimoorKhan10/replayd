"""Measure paired recorder overhead without making model or network requests."""
from __future__ import annotations

import argparse
import json
import platform
import random
from statistics import median, quantiles
import time

from replayd.flight import Flight, Playback, MAX_CALLS


def payloads():
    return {
        "scalar": ({"id": 17}, True),
        "nested": ({"terms": ["build", "test"], "limit": 20},
                   [{"rank": i, "tags": ["log", "build"], "score": i / 20} for i in range(20)]),
        "text_16k": ({"path": "synthetic.log"}, "x" * 16384),
    }


def stats(values):
    cut = quantiles(values, n=10, method="inclusive")
    return {"p10": round(cut[0], 3), "median": round(median(values), 3),
            "p90": round(cut[8], 3)}


def trial(args, result, calls, capture_first):
    """Time only the loop for each condition. Report setup costs separately."""
    clock = time.perf_counter_ns
    tape = Flight()

    def handler():
        return result

    def direct():
        for _ in range(calls):
            handler()

    def capture():
        for _ in range(calls):
            tape.call("lookup", args, handler)

    elapsed = {}
    for fn in ((capture, direct) if capture_first else (direct, capture)):
        start = clock()
        fn()
        elapsed[fn.__name__] = clock() - start
    start = clock()
    data = tape.snapshot()
    snapshot = clock() - start
    start = clock()
    reader = Playback(data)
    setup = clock() - start
    start = clock()
    for _ in range(calls):
        last = reader.call("lookup", args)
    playback = clock() - start
    reader.verify()
    if last != result or len(data["calls"]) != calls:
        raise AssertionError("benchmark lost calls or results")
    return {
        "direct": elapsed["direct"],
        "capture": elapsed["capture"],
        "extra": elapsed["capture"] - elapsed["direct"],
        "snapshot": snapshot,
        "reader_setup": setup,
        "playback": playback,
    }


def measure(calls=64, rounds=21, seed=71):
    if not 1 <= calls <= MAX_CALLS or not 5 <= rounds <= 101:
        raise ValueError(f"use 1..{MAX_CALLS} calls and 5..101 rounds")
    rng = random.Random(seed)
    workloads = payloads()
    samples = {k: [] for k in workloads}
    for args, result in workloads.values():
        trial(args, result, calls, False)
    for index in range(rounds):
        names = list(workloads)
        rng.shuffle(names)
        for name in names:
            samples[name].append(trial(*workloads[name], calls, bool(index % 2)))
    summary = {
        name: {metric: stats([s[metric] / (calls * 1000) for s in batch])
               for metric in batch[0]}
        for name, batch in samples.items()
    }
    return {"python": platform.python_version(), "implementation": platform.python_implementation(),
            "os": platform.system(), "arch": platform.machine(), "seed": seed,
            "calls": calls, "rounds": rounds, "batch_ns": samples, "us_per_call": summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=64)
    parser.add_argument("--rounds", type=int, default=21)
    parser.add_argument("--seed", type=int, default=71)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        report = measure(args.calls, args.rounds, args.seed)
    except ValueError as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(report, sort_keys=True, indent=2))
        return
    print("{implementation} {python} {os} {arch} | {rounds} batches x {calls} calls".format(**report))
    print("Microseconds per call, median [p10, p90] across batch means")
    for name, values in report["us_per_call"].items():
        print(name)
        for metric, spread in values.items():
            print(f"  {metric:14}" + "{median:9.3f} [{p10:.3f}, {p90:.3f}]".format(**spread))


if __name__ == "__main__":
    main()
