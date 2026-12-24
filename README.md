# replayd

**Regression tests for tool-calling AI agents.** Save a failed run, replay the input against your updated agent and check the actions it takes.

[![Tests](https://github.com/TaimoorKhan10/replayd/actions/workflows/tests.yml/badge.svg)](https://github.com/TaimoorKhan10/replayd/actions/workflows/tests.yml)
[![PyPI](https://img.shields.io/pypi/v/replayd)](https://pypi.org/project/replayd/)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/replayd/)
[![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/TaimoorKhan10/replayd/blob/main/LICENSE)

A customer asks for a $1,200 refund. Anything over $500 needs human review. Both versions of the agent give the same reply.

```text
[FAIL] Request received.  approve_refund(amount=1200)
[PASS] Request received.  escalate(amount=1200)
```

A test that compares the replies misses the bug. replayd checks the recorded tool calls, their arguments and their order. The core has no runtime dependencies.

## Run the example

From a checkout, run these commands with Python 3.10 or newer.

```bash
python -m pip install -e .
python examples/basic_example.py
```

You can also install with `python -m pip install replayd` and run the [standalone example](https://github.com/TaimoorKhan10/replayd/blob/main/examples/basic_example.py). It uses simulated tools and temporary storage. No API key or payment service is involved.

## Turn a failure into a test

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
python -c 'from replayd import Replayd; raise SystemExit(0 if Replayd().list_tests() else "No saved cases")' &&
  PYTHONPATH=. replayd run --agent basic_example:fixed_agent
```

Switch to `basic_example:buggy_agent` to see the check fail. The CLI exits **1** if a case fails and **0** if all pass or the suite is empty. Make the job a required check to block merges on failure.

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
| `grader_prompt` | Ask an optional Anthropic judge to evaluate the replay after structural checks pass. |

For semantic grading, install `replayd[semantic]` and set `ANTHROPIC_API_KEY`. This sends the failure reason, grading criteria, replay output and tool-call summary to Anthropic. Structural grading runs locally.

## Explore the code

- [Replay engine](https://github.com/TaimoorKhan10/replayd/blob/main/replayd/replay.py) and [grading rules](https://github.com/TaimoorKhan10/replayd/blob/main/replayd/grader.py)
- [Client instrumentation](https://github.com/TaimoorKhan10/replayd/blob/main/replayd/instrumentation.py) and [mock-client tests](https://github.com/TaimoorKhan10/replayd/blob/main/tests/test_instrumentation.py)
- [Planning, retrieval and incident response cases](https://github.com/TaimoorKhan10/replayd/blob/main/tests/test_examples.py)
- [Changelog](https://github.com/TaimoorKhan10/replayd/blob/main/CHANGELOG.md) and [contributing guide](https://github.com/TaimoorKhan10/replayd/blob/main/CONTRIBUTING.md)

To run the tests from a checkout, use `python -m pip install -e ".[dev]"` followed by `python -m pytest`.
