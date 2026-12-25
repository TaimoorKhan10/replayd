"""Can the same client recording hide different final write counts?"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from replayd.flight import Flight, Playback, write_new
from .experiment import Schedule, Service, controller, schedules


def client(io, service, source, tick):
    receipt = controller(io, service, "read_back", 2)
    if source == "none":
        return receipt, None

    def count():
        service.advance(tick)
        lag = service.schedule.replica_lag if source == "replica" else 0
        return sum(at + lag <= tick for at, _ in service.rows)

    visible = io.call("count_rows", {"build": 17, "source": source, "tick": tick}, count)
    return receipt, visible


def observe(schedule, source="none", tick=None):
    if source == "none":
        if tick is not None:
            raise ValueError("no tick without a probe")
    elif source not in ("primary", "replica") or type(tick) is not int or tick < 2:
        raise ValueError("probe the primary or replica at tick 2 or later")
    service = Service(schedule, retention=None)
    recorder = Flight()
    receipt, visible = client(recorder, service, source, tick)
    tape = recorder.snapshot()
    # Deterministic virtual time. A tick is represented as one second.
    for row in tape["calls"]:
        row.update(start_us=row["arguments"]["tick"] * 1_000_000, duration_us=0)
    with Playback(tape) as offline:
        if client(offline, None, source, tick) != (receipt, visible):
            raise AssertionError("replay changed the client evidence")

    # Only the oracle sees deliveries still pending after the last observation.
    service.advance(max(tick or 2, schedule.first_commit or 0))
    return tape, {
        "first_commit": schedule.first_commit, "lag": schedule.replica_lag,
        "receipt": receipt, "visible": visible, "final_rows": len(service.rows),
        # Row IDs are consecutive from 1 in this single-build simulation.
        "detected": receipt > 1 or (visible is not None and visible > 1),
    }


def measure(source, tick):
    groups = defaultdict(Counter)
    cases = []
    for schedule in schedules():
        tape, case = observe(schedule, source, tick)
        cases.append(case)
        groups[json.dumps(tape, sort_keys=True)][case["final_rows"]] += 1
    mixed = [counts for counts in groups.values() if len(counts) > 1]
    return {
        "source": source, "tick": tick, "cases": cases,
        "duplicates": sum(c["final_rows"] > 1 for c in cases),
        "missed": sum(c["final_rows"] > 1 and not c["detected"] for c in cases),
        "false_alarms": sum(c["final_rows"] == 1 and c["detected"] for c in cases),
        "ambiguous_cases": sum(sum(counts.values()) for counts in mixed),
        # A deterministic classifier must give identical tapes one label.
        "minimum_errors": sum(sum(c.values()) - max(c.values()) for c in mixed),
    }


def experiment():
    return [measure("none", None)] + [
        measure(source, tick) for source in ("primary", "replica") for tick in range(2, 8)
    ]


def export(path, rows):
    path.mkdir(exist_ok=False)
    for label, schedule in (("dropped", Schedule(None, 0)), ("late", Schedule(3, 0))):
        for mode, source, tick in (("client", "none", None), ("audit", "primary", 3)):
            tape, _ = observe(schedule, source, tick)
            write_new(path / f"{label}.{mode}.flight.json", json.dumps(tape, sort_keys=True) + "\n")
    write_new(path / "scores.json", json.dumps(rows, sort_keys=True, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="new folder for paired flights and case evidence")
    args = parser.parse_args()
    rows = experiment()
    if args.out:
        try:
            export(args.out, rows)
        except OSError:
            parser.error("provide a new directory in a writable parent")
    print("probe    tick  missed  false_alarms  ambiguous_cases  minimum_errors")
    for row in rows:
        print(f"{row['source']:8} {row['tick'] or '-':>4} {row['missed']:7} "
              f"{row['false_alarms']:13} {row['ambiguous_cases']:16} {row['minimum_errors']:15}")


if __name__ == "__main__":
    main()
