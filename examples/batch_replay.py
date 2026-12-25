"""Two build lookups return the same answers in different orders."""
import asyncio

from replayd.flight import Flight, Job, Playback
from replayd.inspect_flight import report


async def resolve(io, replica_first, effects):
    ready = asyncio.Event()

    async def read(replica):
        effects.append(replica)
        if replica == replica_first:
            ready.set()
        else:
            await ready.wait()
        return "old" if replica else "tested"

    results = await io.abatch([
        Job("resolve", {"source": "primary"}, lambda: read(False)),
        Job("resolve", {"source": "replica"}, lambda: read(True)),
    ])
    # Deliberately unsafe policy. The first successful reply may be stale.
    return next(item.value for item in results if item.error is None)


async def main():
    tapes = []
    for replica_first in (False, True):
        io, effects = Flight(), []
        selected = await resolve(io, replica_first, effects)
        if sorted(effects) != [False, True] or selected != ("old" if replica_first else "tested"):
            raise AssertionError("unexpected live lookup")
        tape = io.snapshot()
        tapes.append(tape)
        effects.clear()
        with Playback(tape) as offline:
            # Invert the live schedule. Neither callback should run.
            replayed = await resolve(offline, not replica_first, effects)
        if effects or replayed != selected:
            raise AssertionError("playback changed the decision or repeated a read")
        print(f"order={tape['batches'][0]} selected={selected} replayed={replayed} live reads on replay=0")
    comparison = report(tapes[1], tapes[0])
    if comparison["first_difference"] != {"position": 1, "field": "batch"}:
        raise AssertionError("expected a completion order change")


if __name__ == "__main__":
    asyncio.run(main())
