from types import SimpleNamespace
import unittest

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
