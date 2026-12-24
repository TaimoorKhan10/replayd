"""Record a final text/JSON MCP tool response through the async flight boundary."""
from __future__ import annotations

from typing import Any, Protocol

from .flight import Flight, Playback


class ToolClient(Protocol):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any: ...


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
        if reply.is_error:
            # Error bodies can contain internal service details.
            raise RuntimeError("MCP tool returned an error")
        text = []
        for block in reply.content:
            if block.type != "text":
                raise ValueError("expected text blocks only")
            text.append(block.text)
        return {"text": text, "structured": reply.structured_content}

    return await io.acall("mcp/" + name, {"server": server, "arguments": arguments}, invoke)
