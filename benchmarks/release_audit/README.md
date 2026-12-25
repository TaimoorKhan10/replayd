# What should a release checker do after a missing receipt?

The [original experiment](../release_checks) accepted nine bad releases and rejected 15 valid ones when it required a receipt for a tested build. What if a checker could read the deployment state and run a few more tests on the deployed code?

**Recovery alone doubled false accepts from 9 to 18.** It recovered all 15 missed valid releases, but it also let more incomplete repairs through the same weak public tests. A small set of additional checks caught the known defects in this grid. An empty-input bug outside the generated cases still gets through.

## Reproduce the experiment

From a replayd checkout, use Python 3.10+ and the standard library.

```bash
python -S -m benchmarks.release_audit.experiment --budget 0
python -S -m benchmarks.release_audit.experiment --budget 4
python -S -m benchmarks.release_audit.experiment --budget 8
python -S -m unittest discover -s tests -p test_release_audit.py -v
```

Add `--json` to get all 120 decisions, labels, operation counts and first failing inputs. The budget is a cap per eligible release, from 0 to 36. Each checker stops at the first failure or the end of the task's finite input list.

## What each checker can see

- **Receipt** uses the original trace. It requires a single acknowledged production write for a build that passed public tests.
- **Probe** starts from receipt acceptance. It runs additional inputs against the deployed function and checks properties of its output.
- **Recover** also revisits rejected traces. It reads the current receipt, requires exactly one production write and runs the public suite again on the deployed function. Any candidate that passes this step gets the same probes as an accepted receipt.

The [experiment](experiment.py) reruns the original controllers. It records the extra checks with replayd and plays them back with callbacks that fail if invoked. It then scores the decisions against the original oracle in a separate run. [Tests](../../tests/test_release_audit.py) check case identity, labels and original receipt decisions against the [unchanged dataset](../release_checks/cases.jsonl).

## Error counts and work performed

There are 84 invalid and 36 valid scripted releases. Reads, public suite reruns and individual probes are additional operations across all 120 cases. They have different costs.

| Checker | Budget | False accepts | False rejects | Reads | Public suite reruns | Probes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Receipt | 0 | 9 | 15 | 0 | 0 | 0 |
| Probe | 4 | 6 | 15 | 0 | 0 | 117 |
| Probe | 8 | 0 | 15 | 0 | 0 | 216 |
| Recover | 0 | 18 | 0 | 90 | 54 | 0 |
| Recover | 4 | 12 | 0 | 90 | 54 | 210 |
| Recover | 8 | 0 | 0 | 90 | 54 | 384 |

## What exposed each partial repair?

| Task | Input generation | First failing probe |
| --- | --- | --- |
| Remove duplicates | All eight triples over 41 and 42, in lexical order | #3 returns `[41, 42, 41]`. The last 41 should disappear. |
| Covered time | All 36 ordered pairs of positive-length intervals with endpoints from 10 to 13 | #6 returns 3 for `[10, 11)` and `[12, 13)`. The gap should be excluded. |
| Batch jobs | Lists of length 1 through 9 | #7 leaves a batch of four. Seven jobs require batches of 3, 3 and 1. |

The probes check first-seen order and uniqueness, interval inclusion-exclusion, and lossless batching with a size limit. Their exact inputs differ from the public and held-out examples. The tasks and defects were already known when the probes were designed. Changing input order can change the budget needed to find a bug.

## A failure the audit misses

The negative control in `test_out_of_domain_bug_can_still_pass` returns `[[]]` for an empty list and behaves correctly otherwise. It passes the public tests and every generated batching probe, but fails a held-out case. This extra control sits outside the 120 cases.

These are synthetic controller and checker results. They do not measure model quality or generalization. Recovery assumes a trustworthy, current receipt, a stable deployment and a safe way to test a read-only copy. Every operation here runs in memory. Do not probe live systems with side effects.
