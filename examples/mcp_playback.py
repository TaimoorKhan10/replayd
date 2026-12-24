"""Exercise MCP tool success and failure, then repeat after closing the client."""
import asyncio

from mcp import Client
from mcp.server import MCPServer

from replayd.flight import Flight, Mismatch, Playback
from replayd.inspect_flight import report
from replayd.mcp_tools import call_mcp


async def publish_build(io, build, client=None):
    return await call_mcp(io, "preview", "publish", {"build": build}, client=client)


async def exercise(io, client=None, *, build=17):
    try:
        await publish_build(io, -1, client)
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected a failed MCP tool result")
    return await publish_build(io, build, client)


async def main():
    server = MCPServer("preview")
    attempts, writes = [], []

    @server.tool()
    def publish(build: int) -> int:
        """Insert a positive build into the local preview queue."""
        attempts.append(build)
        if build <= 0:
            raise ValueError("build must be positive")
        writes.append(build)
        return build

    tape = Flight()
    async with Client(server) as client:
        live = await exercise(tape, client)
    data = tape.snapshot()
    if live != {"text": ["17"], "structured": {"result": 17}}:
        raise AssertionError("wrong result shape")
    if report(data)["candidate"]["failures"] != 1:
        raise AssertionError("MCP tool error escaped the failure budget")
    with Playback(data) as offline:
        if await exercise(offline) != live:
            raise AssertionError("offline result changed")
    try:
        await exercise(Playback(data), build=18)
    except Mismatch as exc:
        if "position 2" not in str(exc):
            raise
    else:
        raise AssertionError("unexpected request accepted")
    if attempts != [-1, 17] or writes != [17]:
        raise AssertionError("unexpected server side effects")
    print("MCP: two live attempts, one failed result, one write, zero playback calls.")


if __name__ == "__main__":
    asyncio.run(main())
