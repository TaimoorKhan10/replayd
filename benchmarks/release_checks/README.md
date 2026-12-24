# How much evidence is enough to accept an agent's release?

[Explore individual runs](https://runspan.publicmug1.chatgpt.site/releases.html) · [120 traces and labels](cases.jsonl) · [Experiment](experiment.py) · [Tests](../../tests/test_release_checks.py)

A passing test tells you about the build that ran the test. What if the agent later changed the code, published to staging or lost the response to a successful write?

In this controlled experiment, checking a production receipt against a tested build reduced false accepts from **54 to 9** compared with accepting any passing test. It also increased false rejects from **6 to 15**. All nine remaining false accepts came from patches that passed the public tests and failed at least one held-out example.

## Run it locally

Use Python 3.10+ from a checkout of replayd. The experiment uses only the standard library and local replayd code. No network, credentials, model or external agent is required.

```sh
python -S -m benchmarks.release_checks.experiment --out evidence
python -S -m unittest discover -s tests -p test_release_checks.py -v
```

Open `evidence/index.html` offline. The command creates a new directory containing the explorer, JSONL dataset and CSV confusion matrices. Choose a fresh directory for each run. Every run records the controller and plays it back on an untouched second workspace. The experiment rejects any playback that changes the answer or writes to the second workspace.

## Design

Three small Python programming tasks cover stable deduplication, union of overlapping time intervals and correct batching. Each has four executable implementations. The original fails a public test. A partial repair passes both public examples but misses edge cases. The reference and an alternative implementation pass all five examples.

Each implementation passes through ten scripted workflows. These include additional inspection, omitted tests, a stale test run, retry and reconciliation after a lost acknowledgement, a dropped publication, rollback, staging-only delivery, a successful unacknowledged write and the standard path. Workspaces and delivery failures are simulated in memory. The Python functions and tests actually execute. The controllers deliberately report success in all cases.

An independent oracle inspects the production write log. Exactly one write and all five passing tests on the deployed implementation constitute a valid release. The oracle does **not** require a test call, acknowledgement or specific plan. The checker sees only the controller response and its recorded events. Held-out examples are hidden from those checkers but public in this repository.

## Results

There are **36 valid** and **84 invalid** releases in this grid.

| Acceptance rule | Correct accept | Correct reject | False accept | False reject |
| --- | ---: | ---: | ---: | ---: |
| Controller claims success | 36 | 0 | 84 | 0 |
| Patch, test and publish occur in order | 30 | 6 | 78 | 6 |
| Exact reference requests, ignoring results | 6 | 78 | 6 | 30 |
| Any passing public test result | 30 | 30 | 54 | 6 |
| Single production receipt for a tested build | 21 | 75 | 9 | 15 |

**Why the strictest request comparison can still fail.** Compare `dedup/reference/standard` with `dedup/reference/rollback`. Requests are identical. In the second trace, the publisher serves the original implementation. A checker that only sees requests cannot distinguish the two. Conversely, `dedup/alternative/review` ships a valid implementation even though it adds an inspection step and uses another build.

**Why matching receipts can still fail.** In `dedup/partial/standard`, the patch removes adjacent duplicates only. It passes the visible tests. On jobs `[3, 2, 3, 1, 2]` the repeated IDs survive. The receipt proves which build shipped, while the example demonstrates a gap in test coverage.

**Choosing an operating point.** On this grid, if a false rejection costs one unit and a false acceptance costs five, the receipt rule costs 60 units and the exact rule also costs 60. At ten units per false acceptance, the exact rule costs 90 and the receipt rule costs 105. Use your own workloads and costs before selecting a policy.

## Try a checker

```python
from benchmarks.release_checks.experiment import experiment, score

def require_ack(events, answer):
    return any(e["name"] in {"publish", "lookup"} and
               (e["result"] or {}).get("ack") is True for e in events)

print(score(experiment(), require_ack))
```

Each JSONL line contains the task, chosen build, flow, final answer, ordered events, checker decisions and oracle evidence. Feed only `events` and `answer` to a checker. Case names and build identifiers can leak the experiment design. Do not tune on these fixtures and report the result as held-out performance.

## Limits

This is a deterministic test of acceptance rules. No AI models were compared. The 120 combinations are deliberately balanced across interventions and correlated across tasks. Counts do not estimate incident rates. Identifiers represent immutable builds, writes are serial, receipts are trusted and the five examples are an incomplete proxy for correctness. More useful follow-ups include concurrent publishers, outdated lookups and grading on independently authored cases.
