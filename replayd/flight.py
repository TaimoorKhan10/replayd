"""Record explicit I/O boundaries and replay them without invoking their handlers."""
from __future__ import annotations

import asyncio
import contextvars
import json
import os
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from .diff import _canonical, _decode

FORMAT = "replayd.flight/1"
USAGE_FIELDS = ("input_tokens", "output_tokens", "cost_microusd")
MAX_CALLS = 1000
MAX_BYTES = 8 * 1024 * 1024
MAX_INT = (2**53 - 1) // MAX_CALLS
_ERRORS = {cls.__name__: cls for cls in (TimeoutError, ConnectionError, ValueError,
                                         FileNotFoundError, PermissionError, RuntimeError)}


class Mismatch(RuntimeError):
    """The local execution diverged from the tape."""


class RecordedError(Exception):
    """A handler raised an unsupported exception when recording."""


@dataclass(frozen=True)
class Metered:
    """Attach usage. None means unreported, including when a field is omitted."""
    value: object
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_microusd: int | None = None


@dataclass(frozen=True)
class Job:
    """One async leaf request. The handler is needed only when recording."""
    name: str
    arguments: dict
    handler: Callable[[], Awaitable[object]] | None = None
    kind: str = "tool"


@dataclass(frozen=True)
class Completion:
    """One settled job in observed order. Index is zero-based within the batch."""
    index: int
    value: object
    error: str | None


def _count(n):
    if type(n) is not int or not 0 <= n <= MAX_INT:
        raise ValueError("expected a bounded nonnegative integer")
    return n


def _amount(value):
    return 0 if value is None else _count(value)


def _json(value, depth=0):
    if depth > 64:
        raise ValueError("JSON nesting exceeds 64 levels")
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("expected string keys")
            _json(item, depth + 1)
    elif type(value) is list:
        for item in value:
            _json(item, depth + 1)
    elif value is not None and type(value) not in (str, bool, int, float):
        raise ValueError("use plain JSON values at the recording boundary")


def _copy(value):
    _json(value)
    # Keep insertion order for controllers that serialize or iterate results.
    # Request identity is canonicalized separately when matching.
    return _decode(json.dumps(value, allow_nan=False))


def _request(kind, name, arguments):
    if kind not in ("tool", "model") or not isinstance(name, str) or not name.strip():
        raise ValueError("expected tool or model and a nonempty name")
    if not isinstance(arguments, dict):
        raise ValueError("expected an argument object")
    return dict(kind=kind, name=name, arguments=_copy(arguments))


def _requests(jobs):
    if not 1 <= len(jobs) <= MAX_CALLS or not all(isinstance(j, Job) for j in jobs):
        raise ValueError("expected 1 to 1000 jobs")
    return [_request(j.kind, j.name, j.arguments) for j in jobs]


def _completed(rows, order):
    start = min(order)
    return [Completion(pos - start, _copy(rows[pos - 1]["result"]), rows[pos - 1]["error"])
            for pos in order]


def _validate(data):
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError("unsupported flight format")
    if "projection" in data:
        raise ValueError("a timing-only or projected flight cannot replace a raw recording")
    calls = data.get("calls")
    if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_CALLS:
        raise ValueError("expected 1 to 1000 calls")
    previous = 0
    for row in calls:
        if not isinstance(row, dict) or set(row) != {
            "kind", "name", "arguments", "result", "error", "start_us",
            "duration_us", "input_tokens", "output_tokens", "cost_microusd",
        }:
            raise ValueError("invalid flight event")
        _request(row["kind"], row["name"], row["arguments"])
        if row["error"] is not None:
            if row["error"] not in (*_ERRORS, "RecordedError") or row["result"] is not None:
                raise ValueError("invalid failure")
        _copy(row["result"])
        for field in ("start_us", "duration_us", "input_tokens", "output_tokens", "cost_microusd"):
            _count(row[field])
        if row["start_us"] < previous:
            raise ValueError("events out of invocation order")
        previous = row["start_us"]
    # Each batch covers a contiguous range of one-based call positions.
    batches = data.get("batches", [])
    if not isinstance(batches, list):
        raise ValueError("expected a list of batches")
    last = 0
    for order in batches:
        if (not isinstance(order, list) or not 1 <= len(order) <= len(calls) - last
                or any(type(pos) is not int or not last < pos <= len(calls) for pos in order)
                or sorted(order) != list(range(min(order), min(order) + len(order)))):
            raise ValueError("invalid batch completion order")
        last = max(order)
    if "model_usage" in data:
        models = [row for row in calls if row["kind"] == "model"]
        usage = data["model_usage"]
        if not isinstance(usage, list) or len(usage) != len(models):
            raise ValueError("expected one usage entry per model call")
        for row, fields in zip(models, usage):
            if (not isinstance(fields, list) or len(fields) > len(USAGE_FIELDS)
                    or any(k not in USAGE_FIELDS for k in fields)
                    or len(set(fields)) != len(fields)
                    or any(row[k] and k not in fields for k in USAGE_FIELDS)
                    or (row["error"] is not None and fields)):
                raise ValueError("invalid model usage declaration")
    return data


def load(path):
    """Read one local recording with bounded size and strict JSON decoding."""
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("flight exceeds 8 MiB")
    return _validate(_decode(raw.decode("utf-8")))


def write_new(path, content):
    """Create a private file on POSIX. Refuse to replace any existing file."""
    with open(path, "x", encoding="utf-8", newline="\n",
              opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
        stream.write(content)


class Flight:
    """Capture leaf I/O calls in start order, even when results arrive out of order."""

    def __init__(self):
        self._rows = []
        self._batches = []
        self._lock = threading.Lock()
        self._start = time.monotonic_ns()
        self._active = contextvars.ContextVar("flight_active", default=False)

    def _begin(self, kind, name, arguments):
        if self._active.get():
            raise ValueError("wrap leaf operations only")
        row = _request(kind, name, arguments)
        with self._lock:
            if len(self._rows) >= MAX_CALLS:
                raise ValueError("call limit reached")
            row["start_us"] = (time.monotonic_ns() - self._start) // 1000
            self._rows.append(row)
        return row, self._active.set(True)

    def _finish(self, row, value, error=None):
        end = (time.monotonic_ns() - self._start) // 1000
        usage = value if isinstance(value, Metered) else Metered(value)
        result = _copy(usage.value)
        with self._lock:
            if row["kind"] == "model":
                row["_reported"] = [k for k in USAGE_FIELDS if getattr(usage, k) is not None]
            row.update(duration_us=end - row["start_us"], error=error, result=result,
                       input_tokens=_amount(usage.input_tokens),
                       output_tokens=_amount(usage.output_tokens),
                       cost_microusd=_amount(usage.cost_microusd))
        return usage.value

    def _failed(self, row, exc):
        kind = type(exc)
        error = kind.__name__ if kind in _ERRORS.values() else "RecordedError"
        self._finish(row, None, error)

    def call(self, name, arguments, handler, *, kind="tool"):
        row, token = self._begin(kind, name, arguments)
        try:
            try:
                value = handler()
            except Exception as exc:
                self._failed(row, exc)
                raise
            return self._finish(row, value)
        finally:
            self._active.reset(token)

    async def acall(self, name, arguments, handler, *, kind="tool"):
        row, token = self._begin(kind, name, arguments)
        try:
            try:
                value = await handler()
            except Exception as exc:
                self._failed(row, exc)
                raise
            return self._finish(row, value)
        finally:
            self._active.reset(token)

    async def abatch(self, jobs):
        """Dispatch a fixed group together and collect all outcomes in finish order."""
        if self._active.get():
            raise ValueError("wrap leaf operations only")
        jobs = tuple(jobs)
        rows = _requests(jobs)
        if not all(callable(job.handler) for job in jobs):
            raise ValueError("recording requires a handler for every job")
        # Reserve the whole group before any handler can produce effects.
        with self._lock:
            offset = len(self._rows)
            if offset + len(rows) > MAX_CALLS:
                raise ValueError("call limit reached")
            start = (time.monotonic_ns() - self._start) // 1000
            for row in rows:
                row["start_us"] = start
            self._rows.extend(rows)
            slot = len(self._batches)
            self._batches.append(None)

        order = []

        async def run(i):
            token = self._active.set(True)
            try:
                try:
                    value = await jobs[i].handler()
                except Exception as exc:
                    self._failed(rows[i], exc)
                else:
                    self._finish(rows[i], value)
                order.append(offset + i + 1)
            finally:
                self._active.reset(token)

        tasks = [asyncio.create_task(run(i)) for i in range(len(jobs))]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        with self._lock:
            self._batches[slot] = order
            return _completed(self._rows, order)

    def snapshot(self):
        with self._lock:
            if None in self._batches or any("result" not in row for row in self._rows):
                raise ValueError("incomplete flight: pending, cancelled or invalid call")
            data = _copy({"format": FORMAT, "calls": self._rows})
            if self._batches:
                data["batches"] = _copy(self._batches)
        # Keep v1 event keys intact. Collect in start order even for concurrent calls.
        usage = [r.pop("_reported") for r in data["calls"] if r["kind"] == "model"]
        if usage:
            data["model_usage"] = usage
        return _validate(data)

    def save(self, path, *, include_payloads):
        """Explicit opt-in. Raw recordings can contain credentials and private data."""
        if include_payloads is not True:
            raise ValueError("raw playback requires include_payloads=True")
        content = json.dumps(self.snapshot(), allow_nan=False, separators=(",", ":")) + "\n"
        if len(content.encode("utf-8")) > MAX_BYTES:
            raise ValueError("flight exceeds 8 MiB")
        write_new(path, content)


class Playback:
    """Consume a tape once. A mismatch is sticky, and never falls back to live I/O."""

    def __init__(self, data):
        tape = _validate(_copy(data))
        self._calls = tape["calls"]
        self._batches = {min(order) - 1: order for order in tape.get("batches", [])}
        self._index = 0
        self._failed = False
        self._lock = threading.Lock()

    @classmethod
    def open(cls, path):
        return cls(load(path))

    def call(self, name, arguments, handler=None, *, kind="tool"):
        with self._lock:
            i = self._index
            if self._failed or i == len(self._calls) or i in self._batches:
                self._failed = True
                raise Mismatch(f"unexpected call at position {i + 1}")
            row = self._calls[i]
            self._failed = True
            request = _request(kind, name, arguments)
            if _canonical(request) != _canonical({k: row[k] for k in request}):
                raise Mismatch(f"request differs at position {i + 1}")
            self._failed = False
            self._index += 1
        if row["error"]:
            raise _ERRORS.get(row["error"], RecordedError)("recorded failure")
        return _copy(row["result"])

    async def acall(self, name, arguments, handler=None, *, kind="tool"):
        return self.call(name, arguments, kind=kind)

    async def abatch(self, jobs):
        """Match every request before returning any recorded completions."""
        jobs = tuple(jobs)
        with self._lock:
            offset = self._index
            order = self._batches.get(offset)
            if self._failed or order is None or len(jobs) != len(order):
                self._failed = True
                raise Mismatch(f"unexpected batch at position {offset + 1}")
            self._failed = True
            for i, request in enumerate(_requests(jobs), offset):
                row = self._calls[i]
                if _canonical(request) != _canonical({k: row[k] for k in request}):
                    raise Mismatch(f"request differs at position {i + 1}")
            self._index += len(order)
            self._failed = False
            return _completed(self._calls, order)

    def verify(self):
        if self._failed or self._index != len(self._calls):
            raise Mismatch(f"consumed {self._index} of {len(self._calls)} calls")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.verify()
