"""Wrap ordinary tool functions before registering them with an agent framework."""

from functools import wraps
from inspect import isasyncgenfunction, iscoroutinefunction, isgeneratorfunction, signature


def boundary(io, *, name=None, kind="tool"):
    """Preserve a function schema and bind defaults before recording or replay.

    Use on free functions with JSON inputs and outputs. The bound argument map
    is recorded in full. Keep credentials and service objects in closures.
    """
    def decorate(fn):
        if isgeneratorfunction(fn) or isasyncgenfunction(fn):
            raise TypeError("streaming tools require a separate recording strategy")
        spec = signature(fn)
        label = fn.__name__ if name is None else name

        def request(args, kwargs):
            bound = spec.bind(*args, **kwargs)
            bound.apply_defaults()
            return bound.arguments

        if iscoroutinefunction(fn):
            @wraps(fn)
            async def asynchronous(*args, **kwargs):
                return await io.acall(label, request(args, kwargs),
                                      lambda: fn(*args, **kwargs), kind=kind)
            return asynchronous

        @wraps(fn)
        def synchronous(*args, **kwargs):
            return io.call(label, request(args, kwargs), lambda: fn(*args, **kwargs), kind=kind)
        return synchronous

    return decorate
