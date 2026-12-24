import inspect
import unittest
from replayd.boundary import boundary
from replayd.flight import Flight, Mismatch, Playback, Metered


class ToolBoundaries(unittest.IsolatedAsyncioTestCase):
    def test_equivalent_call_styles(self):
        effects = []

        def update(ticket: int, *, closed: bool = False) -> int:
            """Update one ticket."""
            effects.append(ticket)
            return ticket

        f = Flight()
        wrapped = boundary(f)(update)
        self.assertEqual(inspect.signature(wrapped), inspect.signature(update))
        self.assertEqual(wrapped.__doc__, update.__doc__)
        self.assertEqual(wrapped(5), 5)
        with Playback(f.snapshot()) as p:
            self.assertEqual(boundary(p)(update)(ticket=5, closed=False), 5)
        with self.assertRaises(Mismatch):
            boundary(Playback(f.snapshot()))(update)(5, closed=True)
        self.assertEqual(effects, [5])

    async def test_async_model(self):
        effects = []

        async def draft(prompt):
            effects.append(prompt)
            return Metered("ok", 5, 2, 8)

        def wrap(io):
            return boundary(io, name="mock-v1", kind="model")(draft)

        f = Flight()
        self.assertTrue(inspect.iscoroutinefunction(wrap(f)))
        self.assertEqual(await wrap(f)("draft"), "ok")
        self.assertEqual(f.snapshot()["calls"][0]["cost_microusd"], 8)
        with Playback(f.snapshot()) as p:
            self.assertEqual(await wrap(p)(prompt="draft"), "ok")
        self.assertEqual(effects, ["draft"])

    def test_invalid_calls_do_not_run(self):
        @boundary(Flight())
        def tool(x):
            self.fail("unexpected invocation")

        with self.assertRaises(TypeError):
            tool(y=7)
        with self.assertRaises(ValueError):
            tool(object())

    def test_reject_streams(self):
        def stream():
            yield "a"

        async def astream():
            yield "b"

        for fn in (stream, astream):
            with self.assertRaises(TypeError):
                boundary(Flight())(fn)
