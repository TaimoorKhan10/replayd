"""Import sequential tools/call exchanges from MCP Inspector Web Protocol JSON."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from .diff import _decode
from .flight import FORMAT, MAX_BYTES, MAX_CALLS, _validate, write_new


class InspectorError(ValueError):
    """Safe diagnostics, never derived from message contents."""


def _require(condition, reason):
    if not condition:
        raise InspectorError(reason)


def _time(entry):
    # Date.toJSON() and Date.getTime() in Inspector have millisecond resolution.
    stamp = entry.get("timestamp")
    duration = entry.get("duration")
    _require(isinstance(stamp, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z", stamp
    ), "expected a UTC timestamp with milliseconds")
    _require(type(duration) is int and duration >= 0, "expected a nonnegative duration in ms")
    return datetime.fromisoformat(stamp[:-1]), duration * 1000


def _outcome(result):
    _require(isinstance(result, dict) and "is_error" not in result and
             "structured_content" not in result, "expected an MCP wire result")
    failed = result.get("isError", False)
    _require(type(failed) is bool, "invalid isError flag")
    blocks = result.get("content")
    _require(isinstance(blocks, list), "missing tool content")
    if failed:
        # Same public failure as call_mcp. Do not retain internal service details.
        return None, "RuntimeError"
    text = []
    for block in blocks:
        _require(isinstance(block, dict) and block.get("type") == "text" and
                 isinstance(block.get("text"), str), "expected text blocks only")
        text.append(block["text"])
    return {"text": text, "structured": result.get("structuredContent")}, None


def _exchange(entry, message, server):
    ident = message.get("id")
    _require(entry.get("direction") == "request" and entry.get("origin", "client") == "client"
             and type(ident) in (int, str), "expected a client request with an ID")
    _require("clientError" not in entry, "client rejected the exchange")
    reply = entry.get("response")
    _require(isinstance(reply, dict) and reply.get("jsonrpc") == "2.0",
             "expected an attached response")
    _require(type(reply.get("id")) is type(ident) and reply["id"] == ident,
             "response ID does not match the request")
    _require("error" not in reply and "method" not in reply, "expected a completed tool result")
    params = message.get("params")
    _require(isinstance(params, dict) and set(params) <= {"name", "arguments", "_meta"},
             "unsupported tool parameters")
    name, args = params.get("name"), params.get("arguments", {})
    _require(isinstance(name, str) and name.strip() and isinstance(args, dict),
             "expected a tool name and argument object")
    result, error = _outcome(reply.get("result"))
    return dict(kind="tool", name="mcp/" + name, arguments={"server": server, "arguments": args},
                result=result, error=error, input_tokens=0, output_tokens=0, cost_microusd=0)


def _convert(entries, server):
    _require(isinstance(entries, list), "expected an MCP Inspector Protocol array")
    _require(isinstance(server, str) and server.strip() and len(server) <= 128,
             "use a short nonempty server alias")
    calls = []
    ids = set()
    first = None
    end = 0
    for index, entry in enumerate(entries, 1):
        try:
            _require(isinstance(entry, dict) and entry.get("direction") in ("request", "notification"),
                     "expected a request or notification, no standalone responses")
            message = entry.get("message")
            _require(isinstance(message, dict) and message.get("jsonrpc") == "2.0"
                     and isinstance(message.get("method"), str) and message["method"], "expected a JSON-RPC method")
            if message["method"] != "tools/call":
                continue
            _require(len(calls) < MAX_CALLS, "too many tool calls")
            call = _exchange(entry, message, server)
            _require(message["id"] not in ids, "duplicate tools/call request ID")
            ids.add(message["id"])
            stamp, duration = _time(entry)
            if first is None:
                first = stamp
            delta = stamp - first
            start = (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds
            _require(start >= end, "overlapping or out-of-order tool calls")
            end = start + duration
            calls.append(dict(call, start_us=start, duration_us=duration))
        except InspectorError as exc:
            raise InspectorError(f"entry {index}: {exc}") from None
    _require(calls, "no tools/call requests found")
    return _validate({"format": FORMAT, "calls": calls})


def import_protocol(source, destination, *, server):
    """Write a new private flight only after validating the full export."""
    with Path(source).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    _require(len(raw) <= MAX_BYTES, "export exceeds 8 MiB")
    try:
        tape = _convert(_decode(raw.decode("utf-8")), server)
        payload = json.dumps(tape, allow_nan=False, separators=(",", ":")) + "\n"
    except InspectorError:
        raise
    except (ValueError, RecursionError, OverflowError):
        raise InspectorError("invalid JSON, timestamp or flight values") from None
    _require(len(payload) <= MAX_BYTES, "converted flight exceeds 8 MiB")
    write_new(destination, payload)
    return len(tape["calls"])
