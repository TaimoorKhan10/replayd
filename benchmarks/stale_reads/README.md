# When a read after a timeout still duplicates a write

A build publisher loses the first acknowledgement and checks a read replica before retrying. An empty lookup can mean three things. The first request never arrived, the replica has not caught up, or the first request is still in flight.

Run from the replayd checkout with Python 3.10+. Everything executes in memory. Each controller records its I/O with [Flight](../../docs/flight.md), then replays against **no service**. The test fails if playback invokes a service callback, diverges or leaves calls unread.

```bash
python -S -m benchmarks.stale_reads.experiment
python -S -m benchmarks.stale_reads.experiment --retention 2
python -S -m benchmarks.stale_reads.experiment --wait 7
python -S -m benchmarks.stale_reads.experiment --json
python -S -m unittest discover -s tests -p test_stale_reads.py -v
```

## What changed after the caller returned?

At tick 0 the client sees a timeout. At tick 2 it recovers. Each policy sees the same 13 schedules. One request is dropped. The other 12 combine initial commit ticks 0, 1 or 3 with replica lags 0, 1, 2 or 4. A pending delivery at the same tick runs before the lookup or retry. Retries commit immediately and their responses arrive.

| Policy | Duplicate outcomes | Of those, duplicates after return | Client requests |
| --- | ---: | ---: | ---: |
| Retry once | 12 / 13 | 4 | 26 |
| Read once, retry if absent | 7 / 13 | 4 | 34 |
| Reuse one atomic idempotency key | 0 / 13 | 0 | 26 |

Three read-back failures came from stale replicas. Four came from a request that had **yet to commit**. For example, with first commit at tick 3 and zero lag, the lookup at tick 2 correctly sees no row. The retry succeeds. The original arrives one tick later, leaving two rows. A test that stops when the controller returns misses this failure.

Inspect a single delayed delivery:

```python
from benchmarks.stale_reads.experiment import Schedule, run

trace = run(Schedule(first_commit=3, replica_lag=0), "read_back")
assert (trace["rows_at_return"], trace["final_rows"]) == (1, 2)
print(trace["events"])
```

## Where each policy breaks

- Waiting until tick 7 covers the latest possible visibility tick in this grid. It eliminates read-back duplicates here at the expense of waiting longer. The grid imposes an upper bound a real client might not have.
- The keyed service stores one receipt per logical operation atomically with the write. By default keys never expire. With `--retention 2`, a receipt expires exactly two ticks after insertion. The four original writes committed at tick 0 now duplicate at tick 2. A fresh key per attempt would lose the protection.
- The oracle counts actual inserts after all deliveries settle. JSON events are arrays of tick, source, action and row ID. Ticks are logical, independent of the recorder's measured wall time. Identical inputs produce identical evidence.

These are controlled cases with one client, one intended write and a reliable second request. They do not estimate production failure rates or model quality. The [tests](../../tests/test_stale_reads.py) compare 2,100 additional policy executions against independent timing inequalities. The [v1 release experiment](../release_checks) remains separate.
