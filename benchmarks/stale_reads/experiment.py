"""One logical write, two possible deliveries and a lagging replica."""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass

from replayd.flight import Flight, Playback

POLICIES = ("retry", "read_back", "stable_key")


@dataclass(frozen=True)
class Schedule:
    first_commit: int | None
    replica_lag: int

    def __post_init__(self):
        values = [self.replica_lag]
        if self.first_commit is not None:
            values.append(self.first_commit)
        if any(type(v) is not int or v < 0 for v in values):
            raise ValueError("expected nonnegative integer ticks")


def schedules():
    yield Schedule(None, 0)  # Dropped requests have no visibility delay.
    for commit in (0, 1, 3):
        for lag in (0, 1, 2, 4):
            yield Schedule(commit, lag)


class Service:
    """Deliveries commit serially. Writes at a tick precede reads at that tick."""

    def __init__(self, schedule, retention):
        self.schedule = schedule
        self.retention = retention
        self.pending = None
        self.rows = []
        self.keys = {}
        self.events = []

    def _commit(self, tick, source, key):
        if key is not None and key in self.keys:
            created, row = self.keys[key]
            if self.retention is None or tick - created < self.retention:
                self.events.append([tick, source, "deduplicated", row])
                return row
        row = len(self.rows) + 1
        self.rows.append((tick, row))
        if key is not None:
            self.keys[key] = (tick, row)
        self.events.append([tick, source, "inserted", row])
        return row

    def advance(self, tick):
        if self.pending is not None and self.pending[0] <= tick:
            when, key = self.pending
            self.pending = None
            self._commit(when, "original", key)

    def send(self, tick, key):
        if tick == 0:
            when = self.schedule.first_commit
            if when is not None:
                self.pending = (when, key)
            self.advance(0)
            self.events.append([0, "client", "timeout", None])
            raise TimeoutError("unknown write outcome")
        self.advance(tick)
        return self._commit(tick, "retry", key)

    def lookup(self, tick):
        self.advance(tick)
        visible = [row for at, row in self.rows if at + self.schedule.replica_lag <= tick]
        result = visible[0] if visible else None
        self.events.append([tick, "replica", "observed", result])
        return result


def controller(io, service, policy, wait):
    key = "publish-build-17" if policy == "stable_key" else None

    def write(tick):
        request = {"build": 17, "key": key, "tick": tick}
        return io.call("publish", request, lambda: service.send(tick, key))

    try:
        return write(0)
    except TimeoutError:
        if policy == "read_back":
            found = io.call("lookup", {"build": 17, "tick": wait}, lambda: service.lookup(wait))
            if found is not None:
                return found
        return write(wait)


def run(schedule, policy, *, wait=2, retention=None):
    if policy not in POLICIES:
        raise ValueError("unknown policy")
    if type(wait) is not int or wait < 1:
        raise ValueError("wait must be a positive integer")
    if retention is not None and (type(retention) is not int or retention < 1):
        raise ValueError("retention must be a positive integer or None")
    service = Service(schedule, retention)
    flight = Flight()
    receipt = controller(flight, service, policy, wait)
    at_return = len(service.rows)
    # A delayed original can still commit AFTER the retry returned success.
    service.advance(max(wait, schedule.first_commit or 0))
    if receipt not in [row for _, row in service.rows]:
        raise AssertionError("client did not receive a committed row")
    tape = flight.snapshot()
    with Playback(tape) as reader:
        # No service exists during playback. Any live callback would fail.
        if controller(reader, None, policy, wait) != receipt:
            raise AssertionError("playback diverged")
    return dict(policy=policy, first_commit=schedule.first_commit, lag=schedule.replica_lag,
                wait=wait, retention=retention, receipt=receipt, rows_at_return=at_return,
                final_rows=len(service.rows), events=service.events,
                calls=[c["name"] for c in tape["calls"]])


def experiment(wait=2, retention=None):
    return [run(s, p, wait=wait, retention=retention) for s in schedules() for p in POLICIES]


def summarize(rows):
    result = {}
    for policy in POLICIES:
        cases = [r for r in rows if r["policy"] == policy]
        result[policy] = {
            "cases": len(cases),
            "duplicates": sum(r["final_rows"] > 1 for r in cases),
            "late_duplicates": sum(r["final_rows"] > r["rows_at_return"] for r in cases),
            "requests": sum(len(r["calls"]) for r in cases),
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wait", type=int, default=2, help="tick for lookup and retry")
    parser.add_argument("--retention", type=int, help="ticks until key expires (default unlimited)")
    parser.add_argument("--json", action="store_true", help="include every event and outcome")
    args = parser.parse_args()
    try:
        rows = experiment(args.wait, args.retention)
    except ValueError as exc:
        parser.error(str(exc))
    scores = summarize(rows)
    if args.json:
        print(json.dumps({"summary": scores, "runs": rows}, sort_keys=True))
    else:
        print("policy        cases  duplicates  late  requests")
        for key, stats in scores.items():
            print(f"{key:12}  {stats['cases']:5}  {stats['duplicates']:10}  "
                  f"{stats['late_duplicates']:4}  {stats['requests']:8}")


if __name__ == "__main__":
    main()
