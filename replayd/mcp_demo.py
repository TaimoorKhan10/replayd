"""Exercise real MCP tools in memory. Only recording needs the optional SDK."""
from __future__ import annotations

from pathlib import Path

from .flight import Flight, Mismatch, Playback, load, write_new
from .inspect_flight import html, report
from .mcp_tools import call_mcp


def _transport():
    # Both clients support call_tool. The in-memory server APIs differ.
    try:
        import mcp
        if hasattr(mcp, "Client"):
            from mcp.server import MCPServer
            return MCPServer, mcp.Client
        from mcp.server.fastmcp import FastMCP
        from mcp.shared.memory import create_connected_server_and_client_session
        return FastMCP, create_connected_server_and_client_session
    except ImportError as exc:
        raise ImportError("the MCP demo needs the optional mcp SDK") from exc


async def publish_build(io, build, client=None):
    return await call_mcp(io, "preview", "publish", {"build": build}, client=client)


async def exercise(io, client=None, *, build=17):
    try:
        await publish_build(io, -1, client)
    except Mismatch:
        raise
    except RuntimeError:
        pass
    else:
        raise RuntimeError("expected the invalid build to be rejected")
    return await publish_build(io, build, client)


async def validated(io, client=None, *, builds=(-1, 17)):
    """Skip invalid build IDs locally instead of waiting for a server error."""
    for build in builds:
        if build > 0:
            return await publish_build(io, build, client)
    raise ValueError("no valid build")


async def verify(directory):
    """Replay the two synthetic controllers after the server is gone."""
    root = Path(directory)
    expected = {"text": ["17"], "structured": {"result": 17}}
    path = root / "retry.flight.json"
    with Playback.open(path) as player:
        if await exercise(player) != expected:
            raise RuntimeError("retry playback changed")
    with Playback.open(root / "validated.flight.json") as player:
        if await validated(player) != expected:
            raise RuntimeError("validated playback changed")
    try:
        await exercise(Playback.open(path), build=18)
    except Mismatch as exc:
        if "position 2" not in str(exc):
            raise
    else:
        raise RuntimeError("unexpected request accepted")


async def generate(directory):
    server_type, connect = _transport()
    root = Path(directory)
    root.mkdir(mode=0o700)
    tapes = {}
    scenarios = (("retry", exercise, [-1, 17]), ("validated", validated, [17]))
    for name, controller, expected_attempts in scenarios:
        server = server_type("preview")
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
        async with connect(server) as client:
            await controller(tape, client)
        if attempts != expected_attempts or writes != [17]:
            raise RuntimeError("unexpected server side effects")
        path = root / f"{name}.flight.json"
        tape.save(path, include_payloads=True)
        tapes[name] = load(path)

    summary = report(tapes["retry"], tapes["validated"], names=True)
    if (summary["candidate"]["failures"], summary["baseline"]["failures"]) != (1, 0):
        raise RuntimeError("unexpected MCP failure counts")
    await verify(root)
    write_new(root / "review.html", html(summary))
