import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from examples.flight_demo import publish, record
from replayd.flight import Flight, Job, Playback, RecordedError, Mismatch, Metered, load
from replayd.inspect_flight import report, html


class FlightTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "sample.json"

    def test_offline_no_side_effects(self):
        for retry in (True, False):
            tape, answer, writes = record(retry)
            self.assertEqual(len(writes), 2 if retry else 1)
            replayed = []
            with Playback(tape.snapshot()) as reader:
                self.assertEqual(publish(reader, replayed, retry=retry), answer)
            self.assertFalse(replayed)

    def test_changed_branch_never_falls_back(self):
        io = Playback(record()[0].snapshot())
        tracker = []
        with self.assertRaisesRegex(Mismatch, "position 3"):
            publish(io, tracker, retry=True)
        self.assertEqual(tracker, [])
        with self.assertRaises(Mismatch):
            io.call("lookup", {"body": "Build verified"})

    def test_snapshots_and_json_identity(self):
        f = Flight()
        args, result = {"b": 1, "a": [1]}, ["ok"]
        f.call("go", args, lambda: result)
        args.clear()
        result.clear()
        snapshot = f.snapshot()
        r = Playback(snapshot)
        snapshot["calls"].clear()
        self.assertEqual(r.call("go", {"a": [1], "b": 1}), ["ok"])
        r.verify()
        for val in (True, 1.0, "1"):
            with self.assertRaises(Mismatch):
                Playback(f.snapshot()).call("go", {"b": val, "a": [1]})

    def test_disk_playback_preserves_result_order(self):
        f = Flight()
        f.call("schema", {"x": 1, "a": 2}, lambda: {"z": 0, "a": {"y": 1, "b": 2}})
        f.save(self.file, include_payloads=True)
        with Playback.open(self.file) as reader:
            result = reader.call("schema", {"a": 2, "x": 1})
        self.assertEqual(list(result), ["z", "a"])
        self.assertEqual(list(result["a"]), ["y", "b"])

    def test_repeated_io_in_order(self):
        f = Flight()
        for i in (4, 9):
            f.call("read", {}, lambda: i)
        with Playback(f.snapshot()) as r:
            self.assertEqual([r.call("read", {}) for _ in range(2)], [4, 9])
        with self.assertRaises(Mismatch):
            r.call("read", {})
        with self.assertRaises(Mismatch):
            with Playback(f.snapshot()):
                pass

    def test_failure_messages_are_not_stored(self):
        f = Flight()

        def custom():
            raise LookupError("secret")
        with self.assertRaises(LookupError):
            f.call("attempt", {}, custom)
        self.assertNotIn("secret", str(f.snapshot()))
        with self.assertRaises(RecordedError):
            Playback(f.snapshot()).call("attempt", {})

    def test_invalid_types_and_unfinished(self):
        for invalid in ({"a": (1,)}, {2: "k"}, {"a": float("inf")}, []):
            with self.assertRaises(ValueError):
                Flight().call("read", invalid, lambda: self.fail("ran"))
        f = Flight()
        with self.assertRaises(ValueError):
            f.call("read", {}, lambda: Metered("result", -1))
        with self.assertRaises(ValueError):
            f.snapshot()

    def test_no_nested_recording(self):
        f = Flight()
        with self.assertRaises(ValueError):
            f.call("outer", {}, lambda: f.call("inner", {}, lambda: None))

    def test_save_requires_opt_in_and_new_file(self):
        f = record()[0]
        with self.assertRaises(ValueError):
            f.save(self.file, include_payloads=False)
        self.assertFalse(self.file.exists())
        f.save(self.file, include_payloads=True)
        if os.name == "posix":
            self.assertEqual(0, self.file.stat().st_mode & 0o077)
        with self.assertRaises(FileExistsError):
            f.save(self.file, include_payloads=True)
        self.assertEqual(load(self.file), f.snapshot())

    def test_bad_files(self):
        for content in ('{"a":0,"a":1}', '{"calls":[]}', 'null', '[0]', 'x' * 8388609):
            self.file.write_text(content)
            with self.assertRaises(ValueError):
                load(self.file)
        for key, bad in (("duration_us", -1), ("output_tokens", True), ("kind", "other"),
                         ("error", "arbitrary"), ("result", float("nan"))):
            tape = record()[0].snapshot()
            tape["calls"][0][key] = bad
            with self.assertRaises(ValueError):
                Playback(tape)

    def test_diff_cli_flights_and_legacy_traces(self):
        from replayd.timing import export

        other = self.file.with_name("other.json")
        record()[0].save(self.file, include_payloads=True)
        record(True)[0].save(other, include_payloads=True)

        def diff(code):
            cmd = [sys.executable, "-S", "-m", "replayd", "diff", str(self.file),
                   str(other), "--json", "--fail-on-change"]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            self.assertEqual(res.returncode, code, res.stderr)
            self.assertNotIn("Build verified", res.stdout + res.stderr)
            if code == 2:
                self.assertEqual(res.stdout, "")
                return res.stderr
            return json.loads(res.stdout)["changes"]

        self.assertEqual(diff(1), [
            dict(kind="removed", tool="lookup", before=2),
            dict(kind="added", tool="post", after=2),
        ])
        calls = [dict(name=name, input={"body": "Build verified"}) for name in ("post", "lookup")]
        other.write_text(json.dumps({"tool_calls": calls}))
        self.assertEqual(diff(0), [])
        calls[0]["input"]["body"] = "different"
        other.write_text(json.dumps({"tool_calls": calls}))
        self.assertEqual(diff(1), [
            dict(kind="changed", tool="post", before=1, after=1, paths=["/body"])
        ])
        other.unlink()
        export(self.file, other)
        self.assertIn("timing-only", diff(2))
        for extra in ({"tool_calls": calls}, {"format": "replayd.flight/2"}):
            other.write_text(json.dumps(dict(load(self.file), **extra)))
            diff(2)

    def test_relative_limits_and_outcome_gate(self):
        base = self.file.with_name("base.json")
        original = record()[0].snapshot()
        rows = original["calls"]
        for i, row in enumerate(rows):
            row.update(start_us=i * 100, duration_us=10)
        base.write_text(json.dumps(original))
        rows[0].update(input_tokens=290, cost_microusd=92)
        rows[-1]["duration_us"] += 1000

        def check(code, *args, baseline=True):
            self.file.write_text(json.dumps(original))
            cmd = [sys.executable, "-S", "-m", "replayd", "flight", str(self.file), "--json"]
            if baseline:
                cmd.extend(["--baseline", str(base)])
            res = subprocess.run([*cmd, *args], capture_output=True, text=True, timeout=10)
            self.assertEqual(res.returncode, code, res.stderr)
            self.assertNotIn("Build verified", res.stdout + res.stderr)
            if code == 2:
                self.assertFalse(res.stdout)
                return res.stderr
            return json.loads(res.stdout)

        gate = "--fail-on-change"
        check(0, gate, "--max-extra-input-tokens", "10", "--max-extra-cost-microusd", "2")
        result = check(1, "--max-cost-microusd", "91", "--max-extra-cost-microusd", "1",
                       "--max-extra-span-us", "0", "--max-extra-input-tokens", "9")
        self.assertEqual(set(result["violations"]), {
            "cost_microusd", "extra_cost_microusd", "extra_span_us", "extra_input_tokens"})
        self.assertEqual(result["limits"]["extra_cost_microusd"], {"observed": 2, "limit": 1})
        rows[0]["input_tokens"] = 0
        self.assertEqual(check(0, "--max-extra-input-tokens", "0")["delta"]["input_tokens"], -280)
        rows[-1]["result"] = 1  # true and 1 must remain distinct
        check(0)
        result = check(1, gate)
        self.assertEqual(result["first_difference"], {"field": "result", "position": 3})
        self.assertEqual(result["violations"], ["behavior_change"])
        rows[-1].update(result=None, error="TimeoutError")
        result = check(1, gate, "--max-extra-failures", "0")
        self.assertEqual(result["violations"], ["behavior_change", "extra_failures"])
        rows.pop()
        self.assertEqual(check(1, gate)["first_difference"]["field"], "call count")
        check(2, "--max-extra-repeats", "-1")
        for args in [(gate,), ("--max-extra-calls", "0")]:
            self.assertIn("--baseline", check(2, *args, baseline=False))

    def test_position_and_budgets(self):
        a, b = [record(retry)[0].snapshot() for retry in (False, True)]
        s = report(b, a)
        self.assertEqual(s["first_difference"], {"position": 3, "field": "name"})
        self.assertEqual(s["delta"]["repeats"], 1)
        self.assertEqual(s["candidate"]["cost_microusd"], 90)
        self.assertIsNone(report(b, b)["first_difference"])
        a["calls"][0]["result"] = 0
        self.assertEqual(report(a, b)["first_difference"]["field"], "result")

    def test_report_privacy(self):
        f = Flight()
        f.call("</script><img>", {"private_key": "hidden"}, lambda: "secret")
        page = html(report(f.snapshot()))
        for text in ("private_key", "secret", "hidden_payload", "</script><img>", "__FLIGHT_DATA__"):
            self.assertNotIn(text, page)
        self.assertNotIn("</script><img>", html(report(f.snapshot(), names=True)))

    def test_cli(self):
        record(True)[0].save(self.file, include_payloads=True)
        page = self.file.with_suffix(".html")
        cmd = [sys.executable, "-S", "-m", "replayd", "flight", str(self.file), "--json"]
        for args, code in ((["--max-repeats", "0", "--html", str(page)], 1),
                           (["--max-cost-microusd", "90"], 0),
                           (["--max-cost-microusd", "89"], 1),
                           (["--max-failures", "-1"], 2), (["--html", str(page)], 2)):
            res = subprocess.run(cmd + args, capture_output=True, text=True)
            self.assertEqual(res.returncode, code, res.stderr)
            if code != 2:
                self.assertEqual(bool(json.loads(res.stdout)["violations"]), bool(code))
        self.assertIn("Flight review", page.read_text(encoding="utf-8"))


class SQLiteDemoTests(unittest.TestCase):
    def test_duplicate_is_only_visible_after_read_back(self):
        from replayd.sqlite_demo import generate, submit

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "retry"
            self.assertEqual(generate(root), {"guarded": 1, "unsafe": 2})
            data = {}
            for name, count in (("guarded", 1), ("unsafe", 2)):
                path = root / f"{name}.flight.json"
                data[name] = load(path)
                rows = data[name]["calls"]
                self.assertEqual([r["name"] for r in rows], ["enqueue", "enqueue", "count_jobs"])
                self.assertEqual(rows[0]["error"], "TimeoutError")
                self.assertEqual(rows[1]["result"], "accepted")
                self.assertEqual(rows[2]["result"], count)
                with Playback.open(path) as player:
                    self.assertEqual(submit(player, None), count)

            result = report(data["unsafe"], data["guarded"])
            for side in ("baseline", "candidate"):
                self.assertEqual(result[side]["repeats"], 1)
                self.assertEqual(result[side]["failures"], 1)
            self.assertEqual(result["differences"], [{"position": 3, "fields": ["result"]}])
            for tape in data.values():
                tape["calls"].pop()
            self.assertIsNone(report(data["unsafe"], data["guarded"])["first_difference"])
            page = (root / "review.html").read_text(encoding="utf-8")
            self.assertIn("count_jobs", page)
            self.assertNotIn("build-17", page)

    def test_sqlite_cli_and_recovery(self):
        def run(status, *args):
            p = subprocess.run([sys.executable, "-S", "-m", "replayd", *args],
                               capture_output=True, text=True, timeout=10)
            self.assertEqual(p.returncode, status, (p.stdout, p.stderr))
            return p

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "first attempt"
            other = Path(folder) / "after repair"
            for path in (root, other):
                run(0, "demo", "--scenario", "sqlite", "--out", path)
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            run(2, "demo", "--scenario", "sqlite", "--out", root)
            self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir()})
            expected = root / "guarded.flight.json"
            actual = other / "unsafe.flight.json"
            run(0, "diff", expected, actual, "--fail-on-change")
            flags = ("--baseline", expected, "--fail-on-change", "--json")
            failed = run(1, "flight", actual, *flags)
            self.assertEqual(json.loads(failed.stdout)["violations"], ["behavior_change"])
            run(0, "flight", other / "guarded.flight.json", *flags)


class ReleaseDemoTests(unittest.TestCase):
    def test_offline_release_drift_and_repair(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "release demo"
            cmd = [sys.executable, "-S", "-m", "replayd", "demo", "--out", root]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("zero deployments", result.stdout)
            results = json.loads((root / "outcomes.json").read_bytes())
            self.assertEqual(results["stable"], results["pinned"])
            self.assertEqual(results["stable"]["order"], ["urgent", "first", "later"])
            self.assertEqual(results["drift"], {
                "tested": "v2", "deployed": "v1", "order": ["urgent", "later", "first"],
                "passed": False,
            })
            stable, drift, pinned = [load(root / f"{name}.flight.json")
                                     for name in ("stable", "drift", "pinned")]
            self.assertEqual(report(drift, stable)["differences"], [
                {"position": 2, "fields": ["result"]}, {"position": 3, "fields": ["result"]}])
            self.assertEqual(report(pinned, drift)["differences"][0],
                             {"position": 2, "fields": ["arguments", "result"]})
            self.assertEqual(pinned["calls"][1]["arguments"]["ref"], "v2")
            for page in ("review", "repair"):
                body = (root / f"{page}.html").read_text(encoding="utf-8")
                self.assertNotIn("__FLIGHT_DATA__", body)
                self.assertIn(f'"release_demo": "{page}"', body)
            timing = json.loads((root / "drift.timing.json").read_bytes())
            self.assertEqual(timing["projection"], "timing-only")
            self.assertTrue(all(row["name"] == "_" for row in timing["calls"]))
            saved = {file.name: file.read_bytes() for file in root.iterdir()}
            self.assertEqual(subprocess.run(cmd, capture_output=True, timeout=10).returncode, 2)
            self.assertEqual(saved, {file.name: file.read_bytes() for file in root.iterdir()})

    def test_all_changed_fields_without_values(self):
        a, b = Flight(), Flight()
        a.call("CANARY", {"CANARY": True}, lambda: "CANARY")
        a.call("extra", {}, lambda: None)
        b.call("other", {"CANARY": 1}, lambda: 42, kind="model")
        summary = report(b.snapshot(), a.snapshot())
        self.assertNotIn("CANARY", json.dumps(summary))
        self.assertEqual(summary["first_difference"], {"position": 1, "field": "kind"})
        self.assertEqual(summary["differences"], [
            {"position": 1, "fields": ["kind", "name", "arguments", "result"]},
            {"position": 2, "fields": ["call count"]},
        ])
        self.assertEqual(report(a.snapshot(), a.snapshot())["differences"], [])


class ModelUsageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "model.json"

    def check(self, tape, code, *flags, baseline=None):
        self.path.write_text(json.dumps(tape))
        cmd = [sys.executable, "-S", "-m", "replayd", "flight", self.path, "--json", *flags]
        if baseline is not None:
            other = self.path.with_name("baseline.json")
            other.write_text(json.dumps(baseline))
            cmd.extend(["--baseline", other])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, code, res.stderr)
        self.assertNotIn("CANARY", res.stdout + res.stderr)
        if code == 2:
            self.assertEqual(res.stdout, "")
            return
        return json.loads(res.stdout)

    def model(self, value):
        f = Flight()
        f.call("CANARY", {}, lambda: "ok")
        f.call("CANARY", {"prompt": "CANARY"}, lambda: value, kind="model")
        return f.snapshot()

    def test_explicit_zero_and_partial_measurements(self):
        zero = self.model(Metered("CANARY", 12, 0, 0))
        partial = self.model(Metered("CANARY", 12, 0))
        self.assertEqual(self.check(zero, 0, "--require-model-usage", "all",
                                    "--max-cost-microusd", "0")["violations"], [])
        self.check(partial, 0, "--require-model-usage", "tokens")
        result = self.check(partial, 1, "--require-model-usage", "cost",
                            "--max-extra-cost-microusd", "0", "--fail-on-change", baseline=zero)
        self.assertEqual(result["violations"], ["candidate_missing_cost_microusd"])
        self.assertEqual(result["candidate"]["model_usage"]["missing"]["cost_microusd"], [2])
        self.assertIsNone(result["first_difference"])
        self.assertNotIn("CANARY", html(result))
        reverse = self.check(zero, 1, "--require-model-usage", "all", baseline=partial)
        self.assertEqual(reverse["violations"], ["baseline_missing_cost_microusd"])
        self.check(self.model(Metered("ok", cost_microusd=1)), 0, "--require-model-usage", "cost")
        self.check(self.model("ok"), 0, "--max-cost-microusd", "0")

    def test_legacy_replay_and_conservative_zeros(self):
        tape = self.model(Metered("ok", 3, 0, 7))
        del tape["model_usage"]
        with Playback(tape) as reader:
            reader.call("CANARY", {})
            self.assertEqual(reader.call("CANARY", {"prompt": "CANARY"}, kind="model"), "ok")
        self.check(tape, 0, "--require-model-usage", "cost")
        result = self.check(tape, 1, "--require-model-usage", "tokens")
        self.assertEqual(result["violations"], ["candidate_missing_output_tokens"])

    def test_failed_missing_and_invalid_usage(self):
        f = Flight()
        f.call("tool", {}, lambda: Metered("ok", 1, 1, 1))
        result = self.check(f.snapshot(), 1, "--require-model-usage", "all")
        self.assertEqual(result["violations"], ["candidate_no_model_calls"])

        def fail():
            raise TimeoutError("CANARY")

        with self.assertRaises(TimeoutError):
            f.call("model", {}, fail, kind="model")
        self.check(f.snapshot(), 1, "--require-model-usage", "cost")
        self.check(dict(f.snapshot(), model_usage=[["cost_microusd"]]), 2)
        tape = self.model(Metered("ok", 2))
        for bad in (None, [], [None], [[]], [["CANARY"]], [["input_tokens"] * 2], [[{}]]):
            with self.assertRaises(ValueError):
                Playback(dict(tape, model_usage=bad))
        with self.assertRaises(ValueError):
            self.model(Metered("ok", cost_microusd=False))


class AsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_usage_follows_invocation_order(self):
        f = Flight()
        ready = asyncio.Event()

        async def first():
            await ready.wait()
            return Metered("a", cost_microusd=0)

        async def second():
            ready.set()
            return Metered("b", 0, 1)

        await asyncio.gather(f.acall("a", {}, first, kind="model"),
                             f.acall("b", {}, second, kind="model"))
        tape = f.snapshot()
        self.assertEqual(tape["model_usage"], [["cost_microusd"], ["input_tokens", "output_tokens"]])
        tape["model_usage"].clear()
        missing = report(f.snapshot())["candidate"]["model_usage"]["missing"]
        self.assertEqual(missing, {"input_tokens": [1], "output_tokens": [1], "cost_microusd": [2]})

    async def test_out_of_order(self):
        io = Flight()
        lock = asyncio.Event()

        async def first():
            await lock.wait()
            return 1

        async def second():
            lock.set()
            return 2

        a = asyncio.create_task(io.acall("A", {}, first))
        await asyncio.sleep(0)
        with self.assertRaises(ValueError):
            io.snapshot()
        self.assertEqual(await io.acall("B", {}, second), 2)
        self.assertEqual(await a, 1)
        with Playback(io.snapshot()) as reader:
            self.assertEqual(await reader.acall("A", {}, second), 1)
            self.assertEqual(await reader.acall("B", {}, first), 2)

    async def test_cancelled(self):
        f = Flight()
        task = asyncio.create_task(f.acall("wait", {}, asyncio.Event().wait))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        with self.assertRaises(ValueError):
            f.snapshot()


class BatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_requests_different_winner(self):
        from examples.batch_replay import resolve

        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for replica_first in (False, True):
                f = Flight()
                effects = []
                selected = await asyncio.wait_for(resolve(f, replica_first, effects), timeout=5)
                self.assertEqual(selected, "old" if replica_first else "tested")
                self.assertEqual(sorted(effects), [False, True])
                path = Path(tmp) / f"{replica_first}.json"
                f.save(path, include_payloads=True)
                paths.append(path)
                effects.clear()
                with Playback.open(path) as reader:
                    self.assertEqual(await resolve(reader, not replica_first, effects), selected)
                self.assertFalse(effects)

            # All timings can tie at microsecond resolution. Never infer the winner.
            for path in paths:
                tape = load(path)
                for row in tape["calls"]:
                    row.update(start_us=0, duration_us=0)
                path.write_text(json.dumps(tape))
            self.assertEqual(load(paths[0])["calls"], load(paths[1])["calls"])
            page = Path(tmp) / "compare.html"
            cmd = [sys.executable, "-S", "-m", "replayd", "flight", paths[1], "--baseline",
                   paths[0], "--fail-on-change", "--json", "--html", page]
            result = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 1, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data["differences"], [{"position": i, "fields": ["batch"]} for i in (1, 2)])
            self.assertEqual(data["candidate"]["events"][0]["batch"], {"start": 1, "size": 2, "finish": 2})
            self.assertNotIn("replica", page.read_text(encoding="utf-8"))
            with Playback.open(paths[1]) as reader:
                self.assertEqual(await resolve(reader, False, []), "old")

    async def test_partial_failure_and_repeated_requests(self):
        async def fail():
            raise TimeoutError("CANARY")

        async def answer():
            return Metered({"items": [5]}, 3, 2, 0)

        f = Flight()
        f.call("start", {}, lambda: None)
        jobs = [Job("same", {}, fail), Job("same", {}, answer, kind="model")]
        settled = await f.abatch(jobs)
        self.assertEqual([(c.index, c.error) for c in settled], [(0, "TimeoutError"), (1, None)])
        await f.abatch([Job("read", {}, answer), Job("read", {}, answer)])
        f.call("end", {}, lambda: True)
        settled[1].value["items"].clear()
        tape = f.snapshot()
        self.assertNotIn("CANARY", json.dumps(tape))
        self.assertEqual(tape["batches"], [[2, 3], [4, 5]])
        self.assertEqual(report(tape)["candidate"]["failures"], 1)
        with Playback(tape) as p:
            p.call("start", {})
            values = await p.abatch([Job("same", {}), Job("same", {}, kind="model")])
            self.assertEqual(values[0].error, "TimeoutError")
            self.assertEqual(values[1].value, {"items": [5]})
            self.assertEqual([c.index for c in await p.abatch([Job("read", {})] * 2)], [0, 1])
            self.assertTrue(p.call("end", {}))

    async def test_fail_closed_on_changed_group_and_malformed_metadata(self):
        async def ok():
            return True

        jobs = [Job("a", {}, ok), Job("b", {}, ok)]
        f = Flight()
        await f.abatch(jobs)
        tape = f.snapshot()
        for bad in (None, [[]], [[True, 2]], [[1, 1]], [[1, 3]], [[2], [1]], [[1], [1, 2]]):
            with self.assertRaises(ValueError):
                Playback(dict(tape, batches=bad))
        for other in (jobs[:1], jobs[::-1], [jobs[0], Job("b", {"changed": True})]):
            reader = Playback(tape)
            with self.assertRaises(Mismatch):
                await reader.abatch(other)
            with self.assertRaises(Mismatch):
                await reader.abatch(jobs)
        with self.assertRaises(Mismatch):
            Playback(tape).call("a", {})
        del tape["batches"]
        with self.assertRaises(Mismatch):
            await Playback(tape).abatch(jobs)

    async def test_invalid_result_drains_sibling_and_limit_is_atomic(self):
        async def invalid():
            return object()

        closed = asyncio.Event()

        async def wait():
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()

        f = Flight()
        with self.assertRaises(ValueError):
            await asyncio.wait_for(f.abatch([Job("wait", {}, wait), Job("invalid", {}, invalid)]), 5)
        self.assertTrue(closed.is_set())
        with self.assertRaises(ValueError):
            f.snapshot()

        full = Flight()
        full.call("already", {}, lambda: True)
        with self.assertRaisesRegex(ValueError, "limit"):
            await full.abatch([Job("write", {}, invalid)] * 1000)
        self.assertEqual(len(full.snapshot()["calls"]), 1)

    async def test_preflight_and_cancel(self):
        f = Flight()
        effects = []
        started = asyncio.Event()
        cleaned = asyncio.Event()

        async def wait():
            effects.append(1)
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

        job = Job("wait", {}, wait)
        for jobs in ([], [job, Job("missing", {})], [job, Job("bad", {"x": object()}, wait)]):
            with self.assertRaises(ValueError):
                await f.abatch(jobs)
        self.assertFalse(effects)
        task = asyncio.create_task(f.abatch([job]))
        await asyncio.wait_for(started.wait(), timeout=5)
        with self.assertRaises(ValueError):
            f.snapshot()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(cleaned.is_set())
        with self.assertRaises(ValueError):
            f.snapshot()
