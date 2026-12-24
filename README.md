# replayd

**Diff tool calls and regression-test AI agents in Python.** Compare two saved traces offline, or rerun a failed input against a new agent and check its actions.

[![Tests](https://github.com/TaimoorKhan10/replayd/actions/workflows/tests.yml/badge.svg)](https://github.com/TaimoorKhan10/replayd/actions/workflows/tests.yml)
[![PyPI](https://img.shields.io/pypi/v/replayd)](https://pypi.org/project/replayd/)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/replayd/)
[![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/TaimoorKhan10/replayd/blob/main/LICENSE)

## Catch a duplicate write after a timeout

A tracker saves a comment but the response gets lost. One agent retries immediately. Another checks the tracker first. Both tell the user the comment was posted.

Run the [in-memory reproduction](https://github.com/TaimoorKhan10/replayd/blob/main/examples/retry_guard.py) with Python 3.10+ from a checkout. It uses temporary storage and needs no API key, network service or installed dependencies.

```bash
git clone https://github.com/TaimoorKhan10/replayd.git
cd replayd
python -S -m examples.retry_guard
```

```text
[FAIL] Comment posted.  post_comment -> post_comment
[PASS] Comment posted.  post_comment -> find_comment
```

Require one recorded write and reject a second attempt, even if its arguments change.

```python
rp.save_test(run.id, expected_action="post_comment", max_calls={"post_comment": 1})
```

The limit counts calls across one replay, including attempts recorded as timeouts. It runs **after execution**. Use test doubles for writes and check the resulting state separately. In a real system, a lookup can race with another writer or return stale data.

> Use the current checkout for both capture and replay. Older versions, including the 0.1.3 package, ignore the new `max_calls` field in saved tests.

## Try a trace diff

To inspect a change without executing an agent, run the synthetic trace comparison from the same checkout.

```bash
python -m replayd diff --demo
```

```text
Tool calls: 3 -> 3
- check_policy  #2
~ issue_refund  #3 -> #2  /amount
+ send_receipt  #3
```

The same number of tools ran. One check disappeared, the amount changed and the agent added a receipt. The diff prints tool names and changed argument paths. Argument values stay out of the CLI report. [See the annotated example](https://github.com/TaimoorKhan10/replayd/blob/main/assets/refund-diff.svg).

### Compare your own traces

```bash
python -m replayd diff before.json after.json
python -m replayd diff before.json after.json --json --fail-on-change
```

Each input is a JSON object. A minimal example looks like this.

```json
{"tool_calls": [{"name": "issue_refund", "arguments": {"amount": 120}}]}
```

Use a replayd run, a Control Tower trace with `input` arguments, an OpenAI Chat Completions assistant message with function `tool_calls`, or an Anthropic assistant message with `tool_use` blocks. Provider messages show what the model requested. Only a trace recorded at execution can confirm what ran.

Diff compares ordered tool names and arguments. It ignores results, IDs and reply text. Identical calls anchor the comparison. Reordering can appear as a removal and addition. Positions start at 1, and field paths use JSON Pointer syntax. Check tool names and field names for sensitive information before sharing reports.

By default a valid diff exits 0. Use `--fail-on-change` for exit 1 on any difference, including an intended improvement. Invalid input exits 2.

> **Version note** — The diff command and `--fail-on-empty` are available in this checkout. The 0.1.3 PyPI release supports the original capture and replay API.

## Test a policy by replaying a run

This example checks that an agent escalates refunds above $500. Run it from the checkout with simulated tools and temporary storage.

```bash
python -m pip install -e .
python examples/basic_example.py
```

```text
[FAIL] Request received.  approve_refund(amount=1200)
[PASS] Request received.  escalate(amount=1200)
```

### Turn a failure into a test

Run this snippet alongside `basic_example.py`. The check rejects the original approval, catches an agent that silently drops the request and requires the correct amount on the escalation.

```python
from replayd import Replayd
from basic_example import buggy_agent, fixed_agent

rp = Replayd()
request = {"amount": 1200}
with rp.capture(input=request) as run:
    run.output = buggy_agent(request, run)

rp.mark_failed(run.id, reason="Approved a refund above the $500 limit")
case = rp.save_test(
    run.id,
    forbidden_actions=["approve_refund"],
    expected_action="escalate",
    expected_action_args={"amount": 1200},
)

result = rp.replay_one(case.id, agent=fixed_agent)
print(result.verdict.value, result.reason)
```

The snippet saves the case in `.replayd/` under the current working directory. This case covers one request. Test the $500 boundary separately.

## Use the CLI in CI

From that same directory, replay all saved cases against an importable Python callable. This Bash example checks that the suite has at least one case.

```bash
PYTHONPATH=. replayd run --agent basic_example:fixed_agent --fail-on-empty
```

Switch to `basic_example:buggy_agent` to see the check fail. A failed case exits **1**. Empty suites exit **0** by default and **1** with `--fail-on-empty`. Make the job a required check to block merges on failure.

**A clean runner needs both files.** Each `.replayd/tests/<id>.json` references a `.replayd/runs/<run_id>.json` containing the input. Generate synthetic cases in the job with the capture snippet above, or restore reviewed, sanitized pairs. Keep raw production data private. Use `--storage DIR` to select another suite.

## Connect your agent

Replay calls `agent(input, run_ctx)` again with the original input. Use test doubles for payments, messages and other external effects. A live model can take a different path on each run.

- **Manual** — Call `run_ctx.record_tool_call(name, arguments, result)` in your dispatcher. Assign `run.output` inside the capture block.
- **OpenAI and Anthropic** — Use `rp.instrument_openai(client)` for Chat Completions or `rp.instrument_anthropic(client)` for Messages. Both support sync and async capture. Wrap async agents in a synchronous callable for replay.
- **Recording limits** — The wrappers match tool requests to results sent back in a later model call. Record a final tool manually when its result stays in Python. Streaming also requires manual recording.

## Choose what to check

| Rule in `save_test` | What it checks |
| --- | --- |
| `forbidden_actions` with optional `forbidden_call_args` | Reject matching calls, optionally limited to particular arguments. |
| `expected_action` with optional `expected_action_args` | Require at least one call with the specified key-value pairs. |
| `required_sequence=["validate", "submit"]` | Require both tools. The first validation must precede the first submission. Other calls may occur between them. |
| `max_calls={"post_comment": 1}` | Allow at most one recorded attempt. A zero limit forbids all attempts. |
| `grader_prompt` | Ask an optional Anthropic judge to evaluate the replay after structural checks pass. |

Argument filters match a subset of top-level keys. A missing key differs from explicit JSON `null`. Booleans differ from numbers, including in nested objects and lists. Nested values must match in full.

For semantic grading, install `replayd[semantic]` and set `ANTHROPIC_API_KEY`. This sends the failure reason, grading criteria, replay output and tool-call summary to Anthropic. Structural grading runs locally.

## Explore the code

- [Replay engine](https://github.com/TaimoorKhan10/replayd/blob/main/replayd/replay.py) and [grading rules](https://github.com/TaimoorKhan10/replayd/blob/main/replayd/grader.py)
- [Client instrumentation](https://github.com/TaimoorKhan10/replayd/blob/main/replayd/instrumentation.py) and [mock-client tests](https://github.com/TaimoorKhan10/replayd/blob/main/tests/test_instrumentation.py)
- [Planning, retrieval and incident response cases](https://github.com/TaimoorKhan10/replayd/blob/main/tests/test_examples.py)
- [Changelog](https://github.com/TaimoorKhan10/replayd/blob/main/CHANGELOG.md) and [contributing guide](https://github.com/TaimoorKhan10/replayd/blob/main/CONTRIBUTING.md)

To run the tests from a checkout, use `python -m pip install -e ".[dev]"` followed by `python -m pytest`.
