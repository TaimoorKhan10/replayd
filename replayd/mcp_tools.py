"""Record a final text/JSON MCP tool response through the async flight boundary."""
from __future__ import annotations

from typing import Any, Protocol

from .flight import Flight, Playback


class ToolClient(Protocol):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any: ...


def _normalize(reply: Any) -> dict:
    # SDK 1.x uses the wire names, 2.x uses snake case. Inspect one reply.
    # Never retry a potentially side-effecting call to identify a client.
    missing = object()
    flags = (getattr(reply, "is_error", missing), getattr(reply, "isError", missing))
    if any(flag is True for flag in flags):
        # Drop the body even if the other spelling disagrees.
        raise RuntimeError("MCP tool returned an error")
    if all(flag is missing for flag in flags) or any(
        flag is not missing and flag is not False for flag in flags
    ):
        raise ValueError("expected a boolean MCP error flag")

    structured = getattr(reply, "structured_content", missing)
    wire = getattr(reply, "structuredContent", missing)
    if structured is missing:
        structured = None if wire is missing else wire
    elif wire is not missing:
        raise ValueError("ambiguous MCP structured result")
    text = []
    for block in reply.content:
        if block.type != "text":
            raise ValueError("expected text blocks only")
        text.append(block.text)
    return {"text": text, "structured": structured}


async def call_mcp(io: Flight | Playback, server: str, name: str, arguments: dict,
                   *, client: ToolClient | None = None) -> dict:
    """Use a stable server alias, never a URL containing authentication details.

    The replay contract is a JSON object with 'text' and 'structured' fields.
    A tool-level error becomes RuntimeError so it counts against failure budgets.
    """
    if not isinstance(server, str) or not server.strip():
        raise ValueError("expected a nonempty server alias")
    if not isinstance(name, str) or not name.strip() or not isinstance(arguments, dict):
        raise ValueError("expected a tool name and argument object")
    if isinstance(io, Flight) and client is None:
        raise ValueError("recording requires a connected client")

    async def invoke():
        if client is None:
            raise RuntimeError("missing client")
        reply = await client.call_tool(name, arguments)
        return _normalize(reply)

    return await io.acall("mcp/" + name, {"server": server, "arguments": arguments}, invoke)
