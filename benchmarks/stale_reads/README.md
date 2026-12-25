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

## Can two identical recordings end with different write counts?

Yes. Compare a dropped request with one delivered at tick 3. In both cases, the caller times out, reads an empty replica and receives row ID 1 on retry. The two client files are byte-identical. Only the late delivery creates a second row.

Generate four synthetic flights and the evidence for each probe in a new directory. The first two comparisons exit 0. The last exits 1 and identifies the **result of call 4**.

```bash
python -S -m benchmarks.stale_reads.reconcile --out evidence-pair
cmp evidence-pair/dropped.client.flight.json evidence-pair/late.client.flight.json
python -S -m replayd diff evidence-pair/dropped.audit.flight.json evidence-pair/late.audit.flight.json --fail-on-change
python -S -m replayd flight evidence-pair/late.audit.flight.json --baseline evidence-pair/dropped.audit.flight.json --fail-on-change
```

The audit adds one read of the primary at tick 3. Both runs request the same read. The first returns 1 and the second returns 2. A request comparison cannot see that distinction. The [flight outcome check](../../docs/flight.md#reading-a-comparison) can.

### When is a check early?

[Reconciliation experiment](reconcile.py) · [Tests](../../tests/test_stale_reads.py)

The read-back policy runs on all 13 schedules with no audit or one additional read at a chosen tick. The detector flags a duplicate if the receipt ID or visible row count exceeds 1. This works here because IDs start at 1 in an empty store with one logical operation. Seven schedules have duplicate writes after settlement. The detector raised zero false alarms across the grid.

| Audit | Missed duplicates out of 7 | Cases sharing a tape with a different final outcome |
| --- | ---: | ---: |
| None | 4 | 5 |
| Primary at tick 2 | 4 | 5 |
| Primary at tick 3 | 0 | 0 |
| Replica at tick 3 | 3 | 2 |
| Replica at tick 5 | 1 | 0 |
| Replica at tick 6 | 1 | 2 |
| Replica at tick 7 | 0 | 0 |

Each entry in `scores.json` groups cases by the full recording, with start times set from logical ticks (one second per tick) and zero durations. For each group a deterministic classifier using only that tape must assign one label. The smaller label count gives the fewest possible mistakes for that group. Summing these gives `minimum_errors`. For example, the five identical client recordings include one drop and four late writes. Always predicting a duplicate for that group would still get the drop wrong.

Ambiguity depends on this exact grid. At tick 5 a replica with lag 4 shows zero rows for the late case. At tick 6 it shows one, matching the dropped case, before the second appears at tick 7. A classifier could exploit the absence of a lagged drop in this grid. The simple detector misses that late case at both ticks. Real systems need their own delivery and visibility bounds. These probes diagnose writes after the fact and cannot prevent duplicates.
