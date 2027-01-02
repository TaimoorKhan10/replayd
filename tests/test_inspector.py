"""Synthetic MCP Inspector Web exports. No server, network or MCP SDK needed."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from replayd.flight import Flight, Mismatch, Playback, load
from replayd.inspector import InspectorError, import_protocol
from replayd.inspect_flight import report
from replayd.mcp_tools import call_mcp


def entry(build=17, *, ident=1, stamp="2026-01-01T23:59:59.997Z", duration=3):
    return {
        "id": "entry-" + str(ident), "timestamp": stamp, "duration": duration,
        "direction": "request", "origin": "client",
        "message": {"jsonrpc": "2.0", "id": ident, "method": "tools/call",
                    "params": {"name": "publish", "arguments": {"build": build},
                               "_meta": {"token": "CANARY"}}},
        "response": {"jsonrpc": "2.0", "id": ident, "result": {
            "content": [{"type": "text", "text": str(build)}],
            "structuredContent": {"result": build}, "_meta": {"internal": "CANARY"},
        }},
    }


def sample():
    first = entry(-1)
    first["response"]["result"] = {
        "content": [{"type": "text", "text": "CANARY"}],
        "isError": True, "structuredContent": {"reason": "CANARY"},
    }
    second = entry(ident="2", stamp="2026-01-02T00:00:00.001Z", duration=0)
    return [
        {"direction": "request", "message": {"method": "tools/list", "jsonrpc": "2.0", "id": 0}},
        first,
        {"direction": "notification", "message": {"method": "notifications/progress",
                                                "jsonrpc": "2.0", "params": {"x": "CANARY"}}},
        second,
    ]


class InspectorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "CANARY source.json"
        self.out = Path(tmp.name) / "fixture.json"

    def convert(self, items):
        self.source.write_text(json.dumps(items), encoding="utf-8")
        return import_protocol(self.source, self.out, server="preview")

    async def test_matches_native_flight_and_replays_offline(self):
        self.assertEqual(self.convert(sample()), 2)
        data = load(self.out)
        self.assertNotIn(b"CANARY", self.out.read_bytes())
        if os.name == "posix":
            self.assertEqual(self.out.stat().st_mode & 0o077, 0)
        self.assertEqual([(r["start_us"], r["duration_us"]) for r in data["calls"]],
                         [(0, 3000), (4000, 0)])
        live = Flight()
        args = ("preview", "publish")
        expected = {"text": ["17"], "structured": {"result": 17}}

        class Client:
            async def call_tool(self, name, arguments):
                from types import SimpleNamespace
                if arguments["build"] < 0:
                    return SimpleNamespace(isError=True)
                return SimpleNamespace(isError=False, structuredContent={"result": 17},
                                       content=[SimpleNamespace(type="text", text="17")])

        reader = Playback(data)
        for io, client in ((live, Client()), (reader, None)):
            with self.assertRaises(RuntimeError):
                await call_mcp(io, *args, {"build": -1}, client=client)
            self.assertEqual(await call_mcp(io, *args, {"build": 17}, client=client), expected)
        reader.verify()
        self.assertEqual(report(data, live.snapshot())["differences"], [])
        with self.assertRaisesRegex(Mismatch, "position 1"):
            await call_mcp(Playback.open(self.out), *args, {"build": 18})

    def test_optional_arguments_and_text_order(self):
        row = entry()
        del row["message"]["params"]["arguments"]
        del row["origin"]
        row["response"]["result"] = {"content": [{"type": "text", "text": x}
                                                 for x in ("x", "y")]}
        self.convert([row])
        call, = load(self.out)["calls"]
        self.assertEqual(call["arguments"], {"server": "preview", "arguments": {}})
        self.assertEqual(call["result"], {"text": ["x", "y"], "structured": None})

    def test_bad_late_row_cannot_produce_a_partial_success(self):
        for mutate in (
            lambda r: r.pop("response"),
            lambda r: r.update(clientError="CANARY"),
            lambda r: r.update(duration=-1),
            lambda r: r.update(duration=True),
            lambda r: r.update(timestamp="2026-02-31T00:00:00.000Z"),
            lambda r: r.update(timestamp="2026-01-01T23:59:59.999Z"),
            lambda r: r.update(direction="response"),
            lambda r: r.update(origin="server"),
            lambda r: r["response"].update(id=2),
            lambda r: r["message"].update(id=True),
            lambda r: r["message"]["params"].update(arguments=[]),
            lambda r: r["message"]["params"].update(task={}),
            lambda r: r["response"].update(error={"message": "CANARY"}),
            lambda r: r["response"]["result"].update(isError="false"),
            lambda r: r["response"]["result"].update(content=[{"type": "image"}]),
            lambda r: r["response"]["result"].update(content=[{"type": "text", "text": 1}]),
        ):
            rows = sample()
            mutate(rows[-1])
            with self.subTest(mutate=mutate), self.assertRaises(InspectorError) as error:
                self.convert(rows)
            self.assertNotIn("CANARY", str(error.exception))
            self.assertFalse(self.out.exists())

    def test_duplicate_exchange_rejected_even_with_later_timestamp(self):
        rows = sample()
        rows[-1]["message"]["id"] = rows[-1]["response"]["id"] = 1
        with self.assertRaisesRegex(InspectorError, "duplicate"):
            self.convert(rows)
        self.assertFalse(self.out.exists())

    def test_empty_ambiguous_and_oversized(self):
        for value in (b'[]', b'{}', b'[{"id":1,"id":2}]', b'\xff', b' ' * (8*1024*1024+1)):
            self.source.write_bytes(value)
            with self.assertRaises(InspectorError):
                import_protocol(self.source, self.out, server="preview")
            self.assertFalse(self.out.exists())

    def test_cli_contract(self):
        def run(status, *args):
            proc = subprocess.run([sys.executable, "-S", "-m", "replayd", *args],
                                  capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, status, proc.stderr)
            self.assertNotIn("CANARY", proc.stdout + proc.stderr)
            return proc

        cmd = ("import-mcp", self.source, self.out, "--server", "preview")
        rows = sample()
        rows[-1]["clientError"] = "CANARY"
        self.source.write_text(json.dumps(rows), encoding="utf-8")
        self.assertIn("entry 4", run(2, *cmd).stderr)
        self.assertFalse(self.out.exists())
        self.source.write_text(json.dumps(sample()), encoding="utf-8")
        run(0, *cmd)
        before = self.out.read_bytes()
        run(2, *cmd)
        self.assertEqual(before, self.out.read_bytes())
        run(1, "flight", self.out, "--max-failures", "0")
        repaired = self.out.with_name("repaired.json")
        self.source.write_text(json.dumps([entry()]), encoding="utf-8")
        run(0, "import-mcp", self.source, repaired, "--server", "preview")
        run(0, "flight", repaired, "--max-failures", "0")
