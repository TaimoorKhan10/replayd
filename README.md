# replayd

**Diff tool calls and regression-test AI agents in Python.** Compare two saved traces offline, or rerun a failed input against a new agent and check its actions.

[![Tests](https://github.com/TaimoorKhan10/replayd/actions/workflows/tests.yml/badge.svg)](https://github.com/TaimoorKhan10/replayd/actions/workflows/tests.yml)
[![PyPI](https://img.shields.io/pypi/v/replayd)](https://pypi.org/project/replayd/)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/replayd/)
[![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/TaimoorKhan10/replayd/blob/main/LICENSE)

[Inspect a duplicate write](https://runspan.publicmug1.chatgpt.site/flight.html) · [Explore 120 scripted releases](https://runspan.publicmug1.chatgpt.site/releases.html) · [Reproduce the benchmark](benchmarks/release_checks)

## Already have an MCP Inspector recording?

Export **Protocol** from Inspector Web for one server. With the [GitHub build](#did-the-retry-create-a-duplicate), turn the saved exchanges into a regression test without contacting the server. Try the [synthetic export](examples/mcp-protocol.json) as `mcp-protocol.json`.

```bash
python -m replayd import-mcp mcp-protocol.json preview.flight.json --server preview
python -m replayd flight preview.flight.json --max-failures 0
```

The sample ends in success, but the second command exits **1** because the server rejected the first build. [Replay offline and check the repair](docs/flight.md#import-an-mcp-inspector-protocol-export). Raw flights retain arguments and successful responses. Keep them private.

## Did the retry create a duplicate?

An agent queues a build, loses the response after commit and retries. Two SQLite databases see identical requests. One ends up with two jobs.

**Try it without cloning** using Python 3.10+ with SQLite and [uv](https://docs.astral.sh/uv/). Run from an empty directory.

```bash
uvx --no-cache --from "replayd @ https://github.com/TaimoorKhan10/replayd/archive/refs/heads/main.zip" replayd demo --scenario sqlite
```

Open `replayd-demo/review.html` and select **Changes**. Call 3 reads the committed count, **1 guarded, 2 unsafe**. Both recordings replay after the databases close. Installation needs internet access. The demo uses no network, credentials or model.

**Prefer pip?** Install the GitHub source in a fresh virtual environment. The PyPI 0.1.3 wheel has only the `run` subcommand and the [original Python SDK](docs/flight.md#try-the-published-sdk-without-a-checkout). Both builds currently report 0.1.3, so check `demo --help` to identify the available scenarios.

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install --no-deps "https://github.com/TaimoorKhan10/replayd/archive/refs/heads/main.zip"
python -m replayd demo --help
python -m replayd demo --scenario sqlite --out queue
```

On Windows PowerShell, activate with `.\.venv\Scripts\Activate.ps1`. Use a new output directory each time. [Reproduce the failing CI check and recovery](docs/flight.md#detect-a-duplicate-sqlite-write) · [Read the SQLite example](replayd/sqlite_demo.py)

## Catch a failed MCP tool behind a successful reply

Both agents queue build 17. One sends an invalid build first. The MCP server returns a tool error in a normal response, so a check that counts only transport exceptions misses it.

Run two local MCP servers in memory with Python 3.12 and uv. No checkout, API key or listening port is needed.

```bash
uvx --no-cache --python 3.12 --with "mcp==2.4.1" --from "replayd @ https://github.com/TaimoorKhan10/replayd/archive/refs/heads/main.zip" replayd demo --scenario mcp --out preview
```

Open `preview/review.html` to compare the calls. Each server accepted one write. The demo closes both clients, replays the recordings and checks that changing the build to 18 fails at call 2. [Use your own MCP client, gate the failure in CI and replay without the SDK](docs/flight.md#mcp-tool-calls).

## Try a release failure offline

A test passes on v2. Before deployment the `latest` tag moves to v1, which reverses equal-priority jobs. Can your check catch the failure when **every tool request stays the same**?

After the GitHub install above, run this in a new directory. From a source checkout, use `python -S -m replayd demo` instead.

```bash
python -m replayd demo
```

Open `replayd-demo/review.html` and select **Changes**. The deployment receipt changes at call 2 and the queue order changes at call 3. Open `repair.html` in the same folder to inspect the repair. It pins the tested build. The [demo](replayd/demo.py) runs three synthetic deployments in memory and verifies offline playback without a registry. [Reproduce the CI checks](docs/flight.md#inspect-a-moving-build-tag).

## Replay the decision without repeating the write

A request times out after the server saves a post. Both agents say it worked. One checks the tracker first. The other posts twice. [Flight recorder](docs/flight.md) captures model and tool boundaries, returns recorded outcomes during playback and pinpoints the first decision that changed.

From a checkout of this branch with Python 3.10+ (no API key or dependencies):

```bash
python -S -m examples.flight_demo
python -S -m replayd flight retry.flight.json --baseline lookup.flight.json --html review.html --names
```

Open `review.html` and select **Repeats**. The tracker sees one write in the baseline, two in the candidate and zero during playback. [Python SDK, async capture and CI budgets](docs/flight.md) · [Require model usage in CI](docs/flight.md#require-model-usage-in-ci) · [Reproduction](examples/flight_demo.py). Flight files contain raw payloads. [Export only call timing for Runspan](docs/flight.md#share-timing-without-payloads) before sharing a timeline. For repeated trials, [check that each pair did the same recorded work](docs/flight.md#compare-repeated-trials) before comparing latency.

**Parallel reads** · Two lookups can return the same values in different orders and change which build an agent selects. [Replay the observed finish order](docs/flight.md#replay-a-batch-in-completion-order) with `python -S -m examples.batch_replay`.

**Framework examples** · [OpenAI Agents SDK with scripted model turns](docs/flight.md#openai-agents-sdk) · [MCP tool failures and offline playback](docs/flight.md#mcp-tool-calls)

### What if the lookup is stale?

[Run the timeout experiment](benchmarks/stale_reads). In 13 deterministic schedules, checking a replica before retrying still produced seven duplicate writes. Four appeared **after the controller returned**. Compare blind retry, read-back and a stable idempotency key, then shorten key retention to see where protection fails. [Generate two identical client recordings](benchmarks/stale_reads#can-two-identical-recordings-end-with-different-write-counts) and see which extra read exposes a late duplicate.

## When a passing test belongs to the wrong build

In a [controlled experiment](benchmarks/release_checks), 84 of 120 scripted releases were invalid. Accepting any passing public test let 54 bad releases through. Matching the tested build to a single production receipt cut that to 9, but also blocked 15 valid releases instead of 6. The [case explorer](https://runspan.publicmug1.chatgpt.site/releases.html) shows the requests, results and deployed artifact for each decision.

[What if the checker can retest the deployed code?](benchmarks/release_audit) Reading back the receipt and rerunning the same public tests recovered all 15 missed valid releases but doubled false accepts to 18. Run the follow-up to see which extra inputs expose the bugs, how many checks they cost and which defect still gets through.

## Check agent traces in GitHub Actions

An agent reports success but skips the tests. The [baseline](examples/baseline.json) calls three tools. The [candidate](examples/candidate.json) drops `run_tests` and changes the verification flag on `report`. The action reports the difference without printing tool names or argument values.

| Baseline | Candidate | Added | Removed | Modified |
| ---: | ---: | ---: | ---: | ---: |
| 3 | 2 | 0 | 1 | 1 |

Try the same comparison locally from a checkout with Python 3.10+. No model, credentials or dependencies are required.

```bash
git clone https://github.com/TaimoorKhan10/replayd.git
cd replayd
python -m replayd diff examples/baseline.json examples/candidate.json
```

```text
Tool calls: 3 -> 2
- run_tests  #2
~ report  #3 -> #2  /verified
```

### Add the check to a workflow

Save a reviewed baseline and generate a fresh candidate in your own test job. Use sanitized JSON traces in the workspace. The action reads both files and writes a count table to the job summary. It never imports the target agent or contacts a model.

```yaml
name: Check agent tools
on: [pull_request]
permissions:
  contents: read
jobs:
  trace:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803 # v6
        with:
          persist-credentials: false
      - uses: actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1 # v6
        with:
          python-version: "3.12"
      # Produce traces/candidate.json here, or use a committed test fixture.
      - uses: TaimoorKhan10/replayd@main
        id: trace
        with:
          before: traces/baseline.json
          after: traces/candidate.json
          fail-on-change: "false"
```

Start in report mode, then remove `fail-on-change: "false"` to fail on any change, including an intentional one. For production workflows, replace `@main` with a reviewed full commit SHA. Protect the baseline and workflow from unreviewed changes.

- Outputs are `changed` (true or false), `added`, `removed` and `modified` (counts). Read them with `steps.trace.outputs.changed` and the corresponding count names.
- Each file must resolve inside the workspace, contain a [supported trace](#compare-your-own-traces) and fit within 2 MiB and 1,000 calls. Invalid input or two empty traces fail even in report mode.
- The default `mode: tools` compares tool requests and arguments. Keep your test runner's own checks. A request to run tests cannot prove they passed.

### Catch the wrong build in GitHub Actions

The [offline release demo](#try-a-release-failure-offline) makes identical requests against two different builds. The default check passes. Use `mode: flight` on two **raw synthetic recordings** to catch the changed receipt. After checkout and Python setup in this repo, try these steps.

```yaml
- run: python -S -m replayd demo --out incident
- uses: ./
  id: receipt
  with:
    mode: flight
    before: incident/stable.flight.json
    after: incident/drift.flight.json
    fail-on-change: "false"
```

In another repository, replace `./` with `TaimoorKhan10/replayd@main` pinned to a reviewed commit and supply your own fixtures. Keep private recordings out of source control and shared runners. The action emits counts and a fixed field label. GitHub can display the input paths.

- The demo reports `changed=true`, `modified=2`, `first-position=2` and `first-field=result`. Remove `fail-on-change: "false"` to block on this difference.
- Flight mode compares model and tool calls by position, including requests, results, error labels and async batch grouping or finish order. It ignores timing and usage. Use the [flight CLI](docs/flight.md) to check budgets. A timing export or a plain trace fails validation in flight mode.
- `modified` counts differing positions shared by both recordings. `added` and `removed` count positions past the shorter recording. Inserting a call can shift later positions. The first difference uses a one-based index and one of `kind`, `name`, `arguments`, `error`, `result`, `batch` or `call-count`. Identical flights return `0` and `none`. Both first-difference outputs are empty in tools mode.

[Action definition](action.yml) · [Workflow using both modes](.github/workflows/tests.yml) · [Process tests](tests/test_action.py)

## Catch a duplicate write after a timeout

A tracker saves a comment but the response gets lost. One agent retries immediately. Another checks the tracker first. Both tell the user the comment was posted.

From the same checkout, run the [in-memory reproduction](https://github.com/TaimoorKhan10/replayd/blob/main/examples/retry_guard.py) with Python 3.10+ from a checkout. It uses temporary storage and needs no API key, network service or installed dependencies.

```bash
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

Use either raw flight from the [demo](#replay-the-decision-without-repeating-the-write) directly in the CLI or as an Action input.

```bash
python -S -m replayd diff lookup.flight.json retry.flight.json
```

The second tool call changes from `lookup` to `post`. Model calls are skipped, so this is call 3 in the full recording. Failed attempts count. Timing-only exports lack arguments and are rejected. Use [flight comparison](docs/flight.md#reading-a-comparison) to catch changes to results or enforce a limit on additional calls, failures, tokens or cost.

You can also pass a replayd run, a Control Tower trace with `input` arguments, an OpenAI Chat Completions assistant message with function `tool_calls`, or an Anthropic assistant message with `tool_use` blocks. Provider messages show what the model requested. Only a trace recorded at execution can confirm what ran.

Diff compares ordered tool names and arguments. It ignores results, IDs and reply text. Identical calls anchor the comparison. Reordering can appear as a removal and addition. Positions start at 1, and field paths use JSON Pointer syntax. Check tool names and field names for sensitive information before sharing reports.

By default a valid diff exits 0. Use `--fail-on-change` for exit 1 on any difference, including an intended improvement. Invalid input exits 2.

> **Version note** — The diff command, `validate` and `--fail-on-empty` are available via the [GitHub install](#did-the-retry-create-a-duplicate) or a checkout. The 0.1.3 PyPI release supports the original capture and replay API.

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

From the directory containing your saved suite, check the fixtures before installing an agent’s dependencies or configuring model credentials.

```bash
replayd validate --storage .replayd
```

This read-only command checks saved cases in filename order and loads each referenced source run once. It exits **0** for a nonempty valid suite, **1** for no cases and **2** for invalid input. Errors identify the one-based case position without printing stored values. Unreferenced runs are ignored. Validation does not execute the agent or a semantic grader.

Then replay the suite against an importable callable.

```bash
PYTHONPATH=. replayd run --agent basic_example:fixed_agent --fail-on-empty
```

`replayd run` checks the same fixtures **before importing the agent** and replays the checked inputs. A missing second run stops the job before the first call. Invalid rules also stop replay with exit **2**. For example, `forbidden_actions` must be an array such as `["post_comment"]`, not a single string.

Switch to `basic_example:buggy_agent` to see the check fail. A failed case exits **1**. Empty suites exit **0** by default and **1** with `--fail-on-empty`. Make the job a required check to block merges on failure.

**A clean runner needs both files.** Each `.replayd/tests/<id>.json` references a `.replayd/runs/<run_id>.json` containing the input. Generate synthetic cases in the job with the capture snippet above, or restore reviewed, sanitized pairs. Keep raw production data private. Use `--storage DIR` to select another suite.

## Connect your agent

Replay calls `agent(input, run_ctx)` again with the original input. Use test doubles for payments, messages and other external effects. A live model can take a different path on each run.

The checkout snapshots JSON input when you call `capture()` and copies tool arguments and results when you record them. Reusing a dictionary for a retry preserves the first attempt. Each replay receives a fresh input copy, even when several cases share a source run. Sanitize sensitive values before capture or recording. Editing the original objects afterward leaves the recorded values intact.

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

To check that an agent reads back a change, use `rp.save_test(run.id, required_sequence=["read", "write", "read"])` in this checkout. Each step needs a distinct call. Extra reads before the write cannot satisfy the final step, and a write before the first read fails even if the agent retries in order. This checks call order only. It does not verify the value returned by the last read.

Argument filters match a subset of top-level keys. A missing key differs from explicit JSON `null`. Booleans differ from numbers, including in nested objects and lists. Nested values must match in full.

For semantic grading, install `replayd[semantic]` and set `ANTHROPIC_API_KEY`. This sends the failure reason, grading criteria, replay output and tool-call summary to Anthropic. Structural grading runs locally.

## Explore the code

- [Replay engine](https://github.com/TaimoorKhan10/replayd/blob/main/replayd/replay.py) and [grading rules](https://github.com/TaimoorKhan10/replayd/blob/main/replayd/grader.py)
- [Client instrumentation](https://github.com/TaimoorKhan10/replayd/blob/main/replayd/instrumentation.py) and [mock-client tests](https://github.com/TaimoorKhan10/replayd/blob/main/tests/test_instrumentation.py)
- [Planning, retrieval and incident response cases](https://github.com/TaimoorKhan10/replayd/blob/main/tests/test_examples.py)
- [Changelog](https://github.com/TaimoorKhan10/replayd/blob/main/CHANGELOG.md) and [contributing guide](https://github.com/TaimoorKhan10/replayd/blob/main/CONTRIBUTING.md)

To run the tests from a checkout, use `python -m pip install -e ".[dev]"` followed by `python -m pytest`.
