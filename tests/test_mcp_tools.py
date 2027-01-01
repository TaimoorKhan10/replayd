import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from replayd.flight import Flight, Playback, Mismatch
from replayd.inspect_flight import report
from replayd.mcp_tools import call_mcp


class Client:
    def __init__(self, reply):
        self.events = []
        self.reply = reply

    async def call_tool(self, name, arguments):
        self.events.append((name, arguments))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_offline_after_capture(self):
        reply = SimpleNamespace(is_error=False, meta={"CANARY": 1}, structured_content={"id": 7},
                                content=[SimpleNamespace(type="text", text=s) for s in ["a", "b"]])
        client = Client(reply)
        io = Flight()
        args = ("track", "write", {"id": 7})
        got = await call_mcp(io, *args, client=client)
        self.assertEqual(got, {"structured": {"id": 7}, "text": ["a", "b"]})
        tape = io.snapshot()
        self.assertNotIn("CANARY", str(tape))
        with Playback(tape) as reader:
            self.assertEqual(await call_mcp(reader, *args), got)
        for change in (("prod", "write", {"id": 7}), ("track", "read", {"id": 7}),
                       ("track", "write", {"id": 8})):
            with self.assertRaises(Mismatch):
                await call_mcp(Playback(tape), *change, client=client)
        self.assertEqual(client.events, [("write", {"id": 7})])

    async def test_tool_error_counts_and_replays_without_body(self):
        client = Client(SimpleNamespace(is_error=True, content=["CANARY"]))
        tape = Flight()
        args = ("local", "check", {})
        with self.assertRaises(RuntimeError):
            await call_mcp(tape, *args, client=client)
        snapshot = tape.snapshot()
        self.assertNotIn("CANARY", str(snapshot))
        self.assertEqual(report(snapshot)["candidate"]["failures"], 1)
        with Playback(snapshot) as reader:
            with self.assertRaises(RuntimeError):
                await call_mcp(reader, *args)

    async def test_preserve_timeout_and_reject_partial_content(self):
        image = SimpleNamespace(is_error=False, content=[SimpleNamespace(type="image")])
        for exc, response in [(TimeoutError, TimeoutError("CANARY")), (ValueError, image)]:
            f = Flight()
            with self.assertRaises(exc):
                await call_mcp(f, "local", "read", {}, client=Client(response))
            with self.assertRaises(exc):
                await call_mcp(Playback(f.snapshot()), "local", "read", {})

    async def test_require_live_client_and_identity(self):
        io = Flight()
        with self.assertRaises(ValueError):
            await call_mcp(io, "local", "go", {})
        client = Client(None)
        for args in [("", "go", {}), ("local", " ", {}), ("local", "go", [])]:
            with self.assertRaises(ValueError):
                await call_mcp(io, *args, client=client)
        self.assertEqual(client.events, [])

    async def test_sdk_one_and_two_record_the_same_result(self):
        args = ("preview", "publish", {"build": 17})
        content = [SimpleNamespace(type="text", text="17")]
        for value in (None, {}, {"result": 17, "rows": [[1, 2], [3, 4]]}):
            tapes = []
            for fields in (dict(isError=False, structuredContent=value),
                           dict(is_error=False, structured_content=value)):
                client = Client(SimpleNamespace(content=content, **fields))
                io = Flight()
                expected = {"text": ["17"], "structured": value}
                self.assertEqual(await call_mcp(io, *args, client=client), expected)
                tapes.append(io.snapshot())
                with Playback(tapes[-1]) as reader:
                    self.assertEqual(await call_mcp(reader, *args), expected)
                self.assertEqual(client.events, [("publish", {"build": 17})])
            self.assertIsNone(report(*tapes)["first_difference"])

    async def test_error_body_never_reaches_recording_under_either_spelling(self):
        for fields in (dict(isError=True), dict(isError=True, is_error=False),
                       dict(isError=False, is_error=True)):
            reply = SimpleNamespace(content=[SimpleNamespace(type="text", text="CANARY")],
                                    structuredContent={"CANARY": 17}, **fields)
            client = Client(reply)
            io = Flight()
            with self.assertRaisesRegex(RuntimeError, "^MCP tool returned an error$"):
                await call_mcp(io, "local", "write", {}, client=client)
            self.assertEqual(len(client.events), 1)
            self.assertNotIn("CANARY", str(io.snapshot()))
            with Playback(io.snapshot()) as offline, self.assertRaises(RuntimeError):
                await call_mcp(offline, "local", "write", {})

    async def test_invalid_reply_is_not_a_success_or_a_reason_to_retry(self):
        for fields in ({}, dict(isError=0), dict(is_error="false"),
                       dict(isError=False, structured_content={}, structuredContent={"x": 1})):
            client = Client(SimpleNamespace(content=[], **fields))
            io = Flight()
            with self.assertRaises(ValueError):
                await call_mcp(io, "local", "write", {}, client=client)
            self.assertEqual(len(client.events), 1)
            self.assertEqual(io.snapshot()["calls"][0]["error"], "ValueError")


class MCPDemoTests(unittest.IsolatedAsyncioTestCase):
    async def test_portable_recordings_and_changed_request(self):
        from replayd.mcp_demo import generate, verify

        class Server:
            def __init__(self, alias):
                self.events = []

            def tool(self):
                def register(fn):
                    self.handler = fn
                    return fn
                return register

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                self.handler = None

            async def call_tool(self, name, arguments):
                self.events.append(arguments)
                try:
                    result = self.handler(**arguments)
                except ValueError:
                    return SimpleNamespace(isError=True, content=["PRIVATE"])
                return SimpleNamespace(isError=False, structuredContent={"result": result},
                                       content=[SimpleNamespace(type="text", text=str(result))])

        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "mcp"
            with patch("replayd.mcp_demo._transport", return_value=(Server, lambda s: s)):
                await generate(root)
                with self.assertRaises(FileExistsError):
                    await generate(root)
            with patch("replayd.mcp_demo._transport", side_effect=AssertionError):
                await verify(root)
            self.assertIn("mcp/publish", (root / "review.html").read_text(encoding="utf-8"))
            path = root / "retry.flight.json"
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("PRIVATE", raw)
            data = json.loads(raw)
            data["calls"][0]["arguments"]["server"] = "other"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(Mismatch, "position 1"):
                await verify(root)
