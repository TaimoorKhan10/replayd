# Replay a decision without repeating a write

## Detect a duplicate SQLite write

Use the [pip instructions](../README.md#did-the-retry-create-a-duplicate) in a clean environment. For CI, replace `refs/heads/main` in the archive URL with a reviewed full commit SHA. If `demo` is missing, check `python -m pip show replayd` and reinstall the GitHub ZIP with `--force-reinstall --no-deps` in that environment. Do not use `-S` with an installed wheel. It skips the site-packages directory.

Run the following commands from a fresh directory. The demo records two local databases, then closes both before playback.

```bash
python -m replayd demo --scenario sqlite --out before
python -m replayd diff before/guarded.flight.json before/unsafe.flight.json --fail-on-change
```

The request check exits 0. Both runs send the same job twice, first getting a timeout and then an acknowledgement. Even a gate on the number of retries cannot tell them apart. Compare the recorded results too.

```bash
python -m replayd flight before/unsafe.flight.json --baseline before/guarded.flight.json --fail-on-change
```

Expect exit **1** and `First difference: #3 result`. Open `before/counts.json` for the row counts. The demo deliberately loses the first response **after** SQLite commits. The client reuses the job ID. The unsafe schema accepts both inserts. The guarded schema makes that ID unique, so `ON CONFLICT DO NOTHING` suppresses the second insert. Re-record with the guard and compare against the original known-good recording.

```bash
python -m replayd demo --scenario sqlite --out after
python -m replayd flight after/guarded.flight.json --baseline before/guarded.flight.json --fail-on-change
```

Expect exit **0**. The second command compares separate runs and ignores elapsed time. Each demo creates both schemas from scratch. It never opens an existing database.

**Adapting the check.** In [the client](../replayd/sqlite_demo.py), `count_jobs` is a separate recorded call. Remove it and even the outcome comparison misses the duplicate. For a real queue, record an authoritative read by operation ID after the write has settled. This test assumes a single writer, an identical payload on retry and immediate visibility. A [stale read or delayed commit](../benchmarks/stale_reads) can conceal a duplicate. Playback returns the saved count without checking live state. Keep raw recordings private.

## Try the published SDK without a checkout

In a separate virtual environment, run `python -m pip install replayd==0.1.3`. Save this as `check_job.py` and run `python check_job.py`. The SDK can enforce a policy after a timeout even without the flight commands. Here the test forbids blindly submitting again and requires a lookup for the right job.

```python
from tempfile import TemporaryDirectory
from replayd import Replayd


def retry(job, ctx):
    ctx.record_tool_call("enqueue", {"job": job}, "accepted")
    return "queued"


def verify(job, ctx):
    ctx.record_tool_call("count_jobs", {"job": job}, 1)
    return "queued"


with TemporaryDirectory() as tmp:
    rp = Replayd(storage_dir=tmp)
    with rp.capture(input="build-17") as run:
        run.output = retry("build-17", run)
    rp.mark_failed(run.id, reason="Retried after an ambiguous commit")
    case = rp.save_test(run.id, forbidden_actions=["enqueue"],
                        expected_action="count_jobs", expected_action_args={"job": "build-17"})
    for agent in (retry, verify):
        result = rp.replay_one(case.id, agent=agent)
        print(agent.__name__, result.verdict.value)
```

Expected output is `retry fail` followed by `verify pass`. Both agents return the same text. Their tool calls differ. These are simulated calls, and the rule cannot tell whether the count was really one. The [SQLite example](#detect-a-duplicate-sqlite-write) shows how to record and compare that result. SDK replay executes the supplied Python function again, so keep live services out of it.

## Replay a post after a timeout

Two agents both say "published". One has written a duplicate because it retried a timed-out POST. The other looked for the original post first. Use the current checkout (Python 3.10+, standard library only). These commands are newer than the 0.1.3 package.

```bash
git clone https://github.com/TaimoorKhan10/replayd.git
cd replayd
python -S -m examples.flight_demo
python -S -m replayd flight retry.flight.json --baseline lookup.flight.json --html review.html --names
```

Open `review.html` locally or [try the synthetic walkthrough](https://runspan.publicmug1.chatgpt.site/flight.html). Select **Repeats** to see the second post. In this deterministic fixture, the simulated tracker confirms one write for lookup and two for retry. Both offline playbacks make zero writes. In a real trace, two requests do not establish two effects.

```bash
python -S -m replayd flight retry.flight.json --max-repeats 0 --json
```

That command exits 1. A candidate passes if each supplied inclusive ceiling holds. Options include `--max-failures`, `--max-repeats`, `--max-cost-microusd` and `--max-span-us`. Exit 2 indicates invalid input, an invalid budget or an output error. Comparison by itself is informational. [Baseline checks](#reading-a-comparison) can also enforce limits on increases. Use new paths on each run. The demo and HTML exporter refuse to overwrite files.

## Inspect a moving build tag

From this checkout, run the commands below. After installing the checkout with `python -m pip install .`, you can also use `replayd demo` outside the source directory. Choose a new folder. The demo refuses to overwrite an existing directory.

```bash
python -S -m replayd demo --out incident
python -S -m replayd diff incident/stable.flight.json incident/drift.flight.json --fail-on-change
python -S -m replayd flight incident/drift.flight.json --baseline incident/stable.flight.json --fail-on-change
```

The demo exits 0 when the synthetic failure and repair reproduce. The request comparison exits 0 because both releases use the same tag. The last command exits 1 because deployment returns a different build and the queue probe returns a different order. Both tools returned normally, so an exception budget alone would miss the problem.

| Recording | Test | Deployment | Equal-priority jobs |
| --- | --- | --- | --- |
| `stable.flight.json` | v2 | latest resolves to v2 | Arrival order |
| `drift.flight.json` | v2 | latest moves to v1 | Reversed |
| `pinned.flight.json` | v2 | v2 by tested ID | Arrival order |

Open `incident/review.html` to compare stable and drift. Then open `incident/repair.html` to compare drift and pinned. Select **Changes** to inspect each affected position. The raw outcomes are in `outcomes.json`. The synthetic fixture uses local, measured durations that vary between runs. Open `drift.timing.json` in [Runspan](https://runspan.publicmug1.chatgpt.site/) for a timeline without payloads. This tool-only example exercises release logic and has no model usage.

## Capture only the boundary

Pass a zero-argument callback for each external operation. Defer every side effect until the callback runs. The controller runs in both modes.

```python
from replayd.flight import Flight, Metered, Playback

def controller(io, send):
    request = {"ticket": 17}
    result = io.call("draft", request,
                     lambda: Metered("ready", 12, 2, 30), kind="model")
    return io.call("post", {"body": result}, lambda: send(result))

outbox = []
live = Flight()
controller(live, outbox.append)
assert outbox == ["ready"]

with Playback(live.snapshot()) as offline:
    controller(offline, outbox.append)
assert outbox == ["ready"]
```

- Use `await io.acall(name, arguments, async_handler)` for async boundaries. Calls are matched in start order. Playback returns immediately and does not recreate latency, task scheduling or completion order.
- Supply plain JSON values only. Include all behaviorally relevant inputs and the model identifier in your request. A missing argument in your instrumentation is invisible to playback. Wrap leaf calls only.
- Recording invokes the actual callback. Playback never invokes it. **Code outside these callbacks still runs**, including argument evaluation, file access, logging and network calls. This is not a sandbox. Keep untrusted code out of the controller.
- A mismatch raises `Mismatch` with a one-based position. The reader stays failed, even if the exception is caught. On a normal context exit it also checks for unconsumed calls. Use a fresh reader per replay.
- The recorder re-raises the original exception. Playback reconstructs built-in TimeoutError, ConnectionError, FileNotFoundError, PermissionError, ValueError and RuntimeError with a generic message. Other classes become RecordedError. Code branching on exception text, attributes or custom subclasses may behave differently. Cancelled or incomplete recordings cannot be saved.
- Return `Metered(value, input_tokens, output_tokens, cost_microusd)` to supply usage. One USD equals 1,000,000 microUSD. Omitted fields default to `None`. [Check reporting coverage](#require-model-usage-in-ci) before relying on a total. The demo supplies illustrative numbers. Use provider billing records for actual spend.

## Replay a batch in completion order

A primary returns the tested build and a replica returns an old one. A controller that takes the first successful reply can select either build even when both requests and both responses stay the same. Run [the offline example](../examples/batch_replay.py) with `python -S -m examples.batch_replay`. Two event-controlled schedules reproduce both decisions with zero reads during playback.

Use `abatch` for a fixed group of independent asyncio calls whose outcomes you collect before making a decision.

```python
from replayd.flight import Job

async def lookup(io, read):
    settled = await io.abatch([
        Job("resolve", {"source": "primary"}, lambda: read("primary")),
        Job("resolve", {"source": "replica"}, lambda: read("replica")),
    ])
    return [(item.index, item.value, item.error) for item in settled]
```

- Use a `Flight` or `Playback` as `io`. Pass zero-argument callbacks returning awaitables. Recording dispatches all jobs and waits for every result. Each completion carries the zero-based input index, the returned JSON value and an error label. A successful call has `error=None`. A handler exception produces a failure entry with `value=None`, without its message. Check errors before using values. Cancelling the batch cancels unfinished jobs and prevents saving the incomplete recording. Effects that already occurred remain.
- Playback matches the entire group in submission order and returns completions in recorded order without invoking callbacks. Include a stable source or other identifier in arguments when jobs have distinct meanings. Playback cannot distinguish requests with identical names, kinds and arguments. Separate `acall` invocations still return immediately during playback. Neither API simulates arbitrary task scheduling.
- In a raw flight, `batches` lists one-based call positions in completion order for each group. Durations include time since shared dispatch. Equal timestamps do not obscure the winner. Older files without batch evidence still work with `call` and `acall`. Replaying an ungrouped sequence as a batch or splitting a recorded batch raises `Mismatch`.
- Use `flight --baseline ... --fail-on-change` to catch grouping or finish-order changes. The **Changes** filter shows affected calls and their completion rank. Request-only `diff` ignores completion order. Timing exports omit batch metadata.

## Data handling

`live.save("session.flight.json", include_payloads=True)` stores **raw input and output** for playback. Use sanitized data, restrict file access and keep recordings outside source control. This checkout ignores `*.flight.json` and `*.flight.html`. Add those rules in your own repository. Other filenames and previously tracked files are not protected. A handler can already have changed external state if its return value fails validation. Never retry a write solely because recording failed. Use `Playback.open("session.flight.json")` to read it. File limits are 8 MiB and 1,000 calls. New files request mode 0600 on POSIX.

The `flight` command’s JSON and HTML omit argument values, argument keys, returned payloads and exception messages. By default, consistent aliases replace names across the pair. Use `--names` only with safe labels. Timing, usage, event order, outcomes and repetition can still be sensitive. HTML contains no external dependencies. Inspect it before sharing.

[Measure recording overhead and check the limits](../benchmarks/flight_cost) with scalar, nested and text workloads. The included benchmark separates capture, snapshot creation, reader construction and playback.

## Share timing without payloads

Use the current checkout to export a recording for [Runspan](https://runspan.publicmug1.chatgpt.site/). After the demo above, run

```bash
python -S -m replayd timing retry.flight.json retry.timing.json
```

Open **retry.timing.json** in Runspan. Keep the original flight private. Export works offline, writes one compact JSON line to a new file and refuses to overwrite. Exit 0 means success and exit 2 means a validation or file error.

The export retains the order and number of calls, model or tool kind, start relative to the first call, and duration in microseconds. All names become the same placeholder `_`, so tools appear as Other and model calls as Model. Arguments, results, errors, costs, token counts and extra metadata are excluded. The `replayd.flight/1` envelope includes `"projection":"timing-only"`. It works with the profiler but lacks the payloads required for playback. Patterns in the remaining timing and call counts can still identify a workload. Review the file before sharing.

### Compare repeated trials

A deployment can return the wrong build faster. A timing-only file would hide that difference. Run `timing-pairs` on **raw** recordings first. It checks each pair locally before stripping payloads, tool names and original filenames.

From the replayd checkout, try this Bash example with a fresh directory and a [Runspan checkout](https://github.com/TaimoorKhan10/agentops-control-tower/tree/0cfb67c95de8d5982c0c54d7ab67e46787b3817e) alongside replayd. It runs the same synthetic release six times to demonstrate the workflow. These short runs do not establish performance.

```bash
trials=$(mktemp -d)
mkdir "$trials/old" "$trials/new"
for i in 1 2 3; do
  for side in old new; do
    python -S -m replayd demo --out "$trials/$side-$i"
    cp "$trials/$side-$i/stable.flight.json" "$trials/$side/$i.flight.json"
  done
done
python -S -m replayd timing-pairs "$trials/old" "$trials/new" "$trials/timing"
(cd ../agentops-control-tower && python -S -m runspan.paired \
  "$trials/timing/baseline" "$trials/timing/candidate")
```

To reproduce a failure, replace **only the third synthetic candidate** and use a new destination. The command exits 2 at pair 3, call 2 because the deployment result changed. No partial comparison is written.

```bash
cp "$trials/new-3/drift.flight.json" "$trials/new/3.flight.json"
python -S -m replayd timing-pairs "$trials/old" "$trials/new" "$trials/rejected"
```

- Supply 3 to 1,000 matching top-level `*.flight.json` filenames per directory. Use distinct files. Symbolic links and reused files are rejected. Other filenames are ignored.
- Each pair must agree on call sequence, kinds, names, arguments, outcomes, batch grouping and finish order. Timing and usage may differ. This checks recorded boundaries only. Verify application outcomes separately.
- Output uses `baseline/` and `candidate/` with matching numbers in sorted filename order. The destination must be new. Review timing patterns before sharing. Keep the raw inputs private.

### Verify compatibility locally

Use a trusted [Runspan checkout](https://github.com/TaimoorKhan10/agentops-control-tower/tree/0cfb67c95de8d5982c0c54d7ab67e46787b3817e) with Python 3.10+ and Node 20+. Set the variable to the repository root, one level above the runspan package. From the replayd repository, run

```bash
RUNSPAN_ROOT=../agentops-control-tower python -S -m unittest discover -s tests -p test_timing.py -v
```

The integration test pipes the same synthetic export through the strict Python CLI and the JavaScript engine used by the browser. It compares the full reports, including overlaps and a zero-duration call. It also sends six numbered pairs through Runspan, checks the exact budget boundary and rejects a damaged candidate. [CI](../.github/workflows/tests.yml) pins the reader revision. Without the variable, only local checks run.

## Reading a comparison

The first change is positional and considers kind, name, JSON arguments, error class, result and batch metadata in that order. JSON `differences` lists every changed field at each position without its value. Insertions can shift all later positions. Use the HTML **Changes** filter to inspect them. Elapsed time spans the first invocation through the final completion, including intervening gaps. Repeats count each additional identical request, including intentional polls and reads.

Choose the evidence your check needs. The three commands below each exit 1 on the demo files.

```bash
python -S -m replayd diff lookup.flight.json retry.flight.json --fail-on-change
python -S -m replayd flight retry.flight.json --baseline lookup.flight.json --fail-on-change
python -S -m replayd flight retry.flight.json --baseline lookup.flight.json --max-extra-repeats 0 --json
```

- **Tool requests** — [diff and the Action](../README.md#compare-your-own-traces) align tool calls in invocation order, including failed attempts. They skip model calls. Tool 2 switches from `lookup` to another `post`. Local diff output includes tool names and changed argument paths. The Action reports counts only and enforces its own 2 MiB limit.
- **Requests and outcomes** — `flight --fail-on-change` checks the full sequence, including model calls and recorded results. Event 3 changes name here. Even with identical requests, a changed reply or exception class fails this check. Use deterministic fixtures because any change counts. Timing and usage are checked separately.
- **Allowed increases** — The demo has one extra repeated request. The third command reports `extra_repeats` with observed 1 and limit 0. Use `--max-extra-<metric> N` for candidate minus baseline, or `--max-<metric> N` for an absolute ceiling. Both can apply together. Metrics are `calls`, `failures`, `repeats`, `input-tokens`, `output-tokens`, `cost-microusd` and `span-us`. Equal values pass. Decreases pass the increase check. Choose a timing allowance that accounts for measurement noise.

Use raw recordings for both sides. Timing-only exports cannot establish request identity. With `flight`, missing a required baseline or supplying a negative ceiling exits 2. JSON includes every configured numeric check under `limits` and all failed checks under `violations`. Pair token and cost ceilings with a coverage requirement when missing data should fail the check.

The [demo](../examples/flight_demo.py) uses measured local timings. To generate a reproducible walkthrough with illustrative timing, run `python -S -m examples.flight_report`. To exercise the isolated test suite, run `python -S -m unittest discover -s tests -p test_flight.py -v`.

## Require model usage in CI

A cost ceiling can pass when a model adapter stops reporting cost. Run this command on the two demo files. It exits 0 because each model call reports both token counts and cost, and the reported cost stays the same.

```bash
python -S -m replayd flight retry.flight.json --baseline lookup.flight.json --require-model-usage all --max-extra-cost-microusd 0 --json
```

Choose `cost` for microUSD, `tokens` for both input and output, or `all` for all three fields. Each supplied recording needs at least one model call and every model call must report the requested fields. Failed model calls have no usage. Missing evidence exits 1 even if the numeric limit passes. Tool calls contribute to numeric totals when metered but cannot satisfy model coverage.

```python
from replayd.flight import Flight, Metered

io = Flight()
io.call("draft", {}, lambda: Metered("ok", 12, 0), kind="model")
io.call("review", {}, lambda: Metered("ok", 12, 0, 0), kind="model")
io.save("partial.flight.json", include_payloads=True)
```

Here `--require-model-usage tokens` passes. With `--require-model-usage cost`, the first call fails and the second reports an explicit zero. JSON lists one-based call positions in `candidate.model_usage.missing.cost_microusd`. Select **Usage gaps** in the HTML report to inspect incomplete model calls. Coverage checks what the handler supplied. Estimated amounts and incorrect values still count as supplied.

The recorder keeps numeric event fields for existing readers. New raw flights with model calls add a top-level `model_usage` list of supplied field names per model call in invocation order. Older flights remain replayable. For those files only positive amounts on successful model calls establish coverage because their zeros are ambiguous. Without the flag, numeric budgets retain their previous behavior and unreported fields contribute zero. Timing-only exports omit this metadata.

## OpenAI Agents SDK

[Example](../examples/agents_sdk.py) · [Integration workflow](../.github/workflows/agents-sdk.yml)

Use a fresh Python 3.12 environment from the repository root. The optional SDK dependency is isolated from the core package.

```sh
python -m pip install 'openai-agents==0.30.0'
python -m examples.agents_sdk
```

The SDK's [ScriptedModel](https://openai.github.io/openai-agents-python/testing/) supplies two fixed turns. The real runner dispatches a preview tool and feeds the result into the second turn. The example checks that returned evidence, then tries to replay a request for a different build. Tracing is disabled. No model key or live provider is needed. This exercises tool wiring and playback behavior, not a model's choice of tools.

Place `@boundary(io)` immediately above the function and below the framework decorator. Use `@function_tool(failure_error_function=None)` to stop the runner on a mismatch. In SDK 0.30.0 the runner raises `UserError`. Check that its `__cause__` is a `Mismatch` and propagate unrelated errors. Keep clients and credentials outside the bound parameters. All parameters, including defaults, become part of the recorded request. Use ordinary synchronous or asynchronous functions with explicit JSON-compatible parameters and a single JSON result. Generators, variadic positional arguments and instance methods with a non-JSON receiver are unsupported.

## Import an MCP Inspector Protocol export

In Inspector Web, export **Protocol** for one server after the requests finish. Use a reviewed test export or save [this synthetic example](../examples/mcp-protocol.json) as `mcp-protocol.json`. The [GitHub build](../README.md#did-the-retry-create-a-duplicate) includes the importer. PyPI 0.1.3 does not. Neither the MCP SDK nor a running server is needed.

```sh
python -m replayd import-mcp mcp-protocol.json preview.flight.json --server preview
python -m replayd flight preview.flight.json --max-failures 0 --html review.html
```

The example sends build −1, then 17. The second command writes the report and exits **1**. Checking only the last reply misses the failed tool. To run the same controller against the saved calls, save this as `check.py` and run `python check.py`.

```python
import asyncio
from replayd.flight import Playback
from replayd.mcp_demo import exercise

with Playback.open("preview.flight.json") as reader:
    outcome = asyncio.run(exercise(reader))
assert outcome == {"text": ["17"], "structured": {"result": 17}}
```

Change `exercise(reader)` to `exercise(reader, build=18)` to see a mismatch at position 2. Playback cannot fall back to a live tool. For your own controller, pass the reader to [call_mcp](#adapt-a-client) with the same server alias, tool names and arguments.

**Check the repair.** In a fresh test session, validate the build locally and send only 17. Export as `fixed.json`. To simulate that change with the synthetic sample only, save its second entry alone in a JSON array. Keep the original fixture intact.

```sh
python -m replayd import-mcp fixed.json fixed.flight.json --server preview
python -m replayd flight fixed.flight.json --max-failures 0
```

The corrected sample exits **0**. For a change that should preserve behavior, add `--baseline preview.flight.json --fail-on-change` instead. That stricter check also catches deliberate removal of a failed call.

### What survives the import

- Each client `tools/call` request needs a unique JSON-RPC ID, a matching attached response, a UTC timestamp and a nonnegative integer duration in milliseconds. Times are relative to the first tool request. Converting to microseconds preserves Inspector’s millisecond resolution.
- The importer ignores initialization, tool discovery and notifications. It keeps tool arguments, successful text blocks in order and structured content. A tool result with `isError: true` becomes a recorded `RuntimeError` without its body. Metadata and annotations are omitted.
- Pending calls, standalone responses, client rejections, JSON-RPC errors, overlapping tool calls and non-text successes stop conversion with exit **2**. Use a complete sequential capture. The importer cannot recover entries already evicted from Inspector history.
- Choose a stable alias, never a URL or credential. Use fresh output paths. Input and output are limited to 8 MiB, with at most 1,000 tool calls. Validate and sanitize both files before sharing.

Format reference at Inspector commit `8c38942` — [Web export](https://github.com/modelcontextprotocol/inspector/blob/8c38942c060cb25176c90830fc7a6f2da37b3d08/clients/web/src/hooks/useExportActions.ts) and [response pairing](https://github.com/modelcontextprotocol/inspector/blob/8c38942c060cb25176c90830fc7a6f2da37b3d08/core/mcp/state/messageLogState.ts).

## MCP tool calls

An MCP server can return an error as a normal response. Wrapping the request without inspecting the result can make a failed tool look successful. The [MCP adapter](../replayd/mcp_tools.py) checks the response inside the recorded boundary. It turns a tool error into a generic `RuntimeError`, omits its body and counts the failure in `replayd flight --max-failures 0`.

### Run the packaged example

Use Python 3.12 in a fresh virtual environment. The GitHub archive includes the [demo](../replayd/mcp_demo.py). The PyPI 0.1.3 wheel predates it. The SDK is optional for replayd and required here only to record.

```sh
python -m pip install "https://github.com/TaimoorKhan10/replayd/archive/refs/heads/main.zip" "mcp==2.4.1"
python -m replayd demo --scenario mcp --out preview
```

The demo starts two independent in-memory queues. No live credentials or remote tools are involved. Each queue accepts exactly one write. In the first run, the agent submits −1, gets a tool error and retries with 17. In the second, the agent skips the invalid build locally. Each saved flight contains the final text and structured result for build 17. Open `preview/review.html` to compare them.

**Catch the failure.** The first command exits 1. The second exits 0 under the same budget. Run them separately in a shell that stops on error.

```sh
python -m replayd flight preview/retry.flight.json --max-failures 0
python -m replayd flight preview/validated.flight.json --max-failures 0
```

**Replay after shutdown.** Copy just the two synthetic JSON files into a `preview` directory in an environment with the GitHub build of replayd. This check runs the example controllers without importing MCP. It verifies both results and rejects a deliberately changed request for build 18 at position 2.

```sh
python -c 'import asyncio; from replayd.mcp_demo import verify; asyncio.run(verify("preview"))'
```

A missing SDK during recording, an existing output directory or an invalid command gives exit 2. Select a fresh output directory to record again. From a checkout, `python -m examples.mcp_playback` runs the same check with temporary files.

### Adapt a client

The [adapter](../replayd/mcp_tools.py) reads the 1.x Python SDK’s `isError` and `structuredContent` (tested with 1.29.0) and the 2.x SDK’s `is_error` and `structured_content` (2.4.1). It inspects the returned object once the call completes. It never sends a second request to identify the SDK. Older adapters could raise `AttributeError` after a successful 1.x write. Check committed state before retrying such a request.

```python
from replayd.flight import Flight, Playback
from replayd.mcp_tools import call_mcp


async def publish(io, client=None):
    return await call_mcp(io, "preview", "publish", {"build": 17}, client=client)


async def check(connected_test_client):
    tape = Flight()
    live = await publish(tape, connected_test_client)  # executes the tool once
    with Playback(tape.snapshot()) as offline:
        replayed = await publish(offline)
        assert replayed == live
```

Use a connected client with `Flight()`. With a `Playback` reader, omit the client. A different server alias, name or argument object causes a mismatch. Choose a stable alias for each deployment and tool contract. The adapter cannot detect a changed endpoint hidden behind the same alias.

Successful results contain a list of text strings under `text` and a JSON value under `structured`. Tool inputs and both fields are captured in full. Use synthetic or sanitized data. Metadata and annotations are omitted. A response with non-text blocks raises `ValueError` after the call, which may already have changed state. This adapter records the final tool outcome only. It does not reproduce transport traffic, intermediate callbacks or remote side effects.
