import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from examples.flight_demo import publish, record
from replayd.flight import Flight, Playback, RecordedError, Mismatch, Metered, load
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


class AsyncTests(unittest.IsolatedAsyncioTestCase):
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
