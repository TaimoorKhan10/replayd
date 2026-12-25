"""Compare recorded tool calls offline. Never import or execute a target agent."""

from __future__ import annotations

import json
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, NamedTuple


class Call(NamedTuple):
    name: str
    arguments: dict[str, Any]


def _unique_pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _invalid_number(value):
    raise ValueError("non-finite JSON number")


def _decode(text: str):
    return json.loads(
        text, object_pairs_hook=_unique_pairs, parse_constant=_invalid_number,
    )


def _canonical(value) -> str:
    # Compare JSON types too. Python considers True == 1.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _call(raw: dict) -> Call:
    if not isinstance(raw, dict):
        raise ValueError("expected a tool call object")
    if "function" in raw:
        if raw.get("type", "function") != "function" or not isinstance(raw["function"], dict):
            raise ValueError("expected a Chat Completions function call")
        raw = raw["function"]
        args = raw.get("arguments")
        if not isinstance(args, str):
            raise ValueError("expected JSON-encoded function arguments")
        args = _decode(args)
    else:
        if "arguments" in raw and "input" in raw:
            raise ValueError("ambiguous tool arguments")
        args = raw.get("arguments", raw.get("input"))
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip() or not isinstance(args, dict):
        raise ValueError("expected a tool name and an arguments or input object")
    return Call(name, args)


def parse_trace(text: str) -> list[Call]:
    """Extract ordered tool requests from a flight, trace or provider message."""
    data = _decode(text)
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    fmt = data.get("format")
    if isinstance(fmt, str) and fmt.startswith("replayd.flight/"):
        # flight uses the same JSON helpers above for playback.
        from .flight import MAX_BYTES, _validate

        if "tool_calls" in data or ("role" in data and "content" in data):
            raise ValueError("ambiguous flight and message formats")
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise ValueError("flight exceeds 8 MiB")
        # Validate even the model rows we skip. Never silently drop a broken event.
        rows = _validate(data)["calls"]
        return [Call(row["name"], row["arguments"]) for row in rows if row["kind"] == "tool"]
    if "tool_calls" in data:
        raw = data["tool_calls"]
        if not isinstance(raw, list):
            raise ValueError("tool_calls must be a list")
    elif isinstance(data.get("content"), list) and data.get("role") == "assistant":
        raw = []
        for block in data["content"]:
            if not isinstance(block, dict):
                raise ValueError("expected a Messages content block")
            if block.get("type") == "tool_use":
                if "input" not in block:
                    raise ValueError("missing tool_use input")
                raw.append(block)
            elif block.get("type") not in ("text", "thinking", "redacted_thinking"):
                raise ValueError("unsupported Messages content block")
    else:
        raise ValueError("expected tool_calls or an assistant message with content blocks")
    return [_call(item) for item in raw]


def _paths(left, right, path=""):
    """Yield changed JSON pointers, omitting values and unchanged subtrees."""
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() | right.keys()):
            child = path + "/" + key.replace("~", "~0").replace("/", "~1")
            if key in left and key in right:
                yield from _paths(left[key], right[key], child)
            else:
                yield child
    elif isinstance(left, list) and isinstance(right, list):
        for i in range(max(len(left), len(right))):
            child = f"{path}/{i}"
            if i < min(len(left), len(right)):
                yield from _paths(left[i], right[i], child)
            else:
                yield child
    elif _canonical(left) != _canonical(right):
        yield path


def compare(before: list[Call], after: list[Call]) -> dict:
    """Anchor identical calls first, then pair changed calls by name within each gap."""
    def keys(calls):
        return [(c.name, _canonical(c.arguments)) for c in calls]

    changes = []
    matcher = SequenceMatcher(None, keys(before), keys(after), autojunk=False)
    for tag, a, b, x, y in matcher.get_opcodes():
        if tag == "equal":
            continue
        names = SequenceMatcher(
            None, [c.name for c in before[a:b]], [c.name for c in after[x:y]],
            autojunk=False,
        )
        for kind, i, j, k, end in names.get_opcodes():
            if kind == "equal":
                for old, new in zip(range(a + i, a + j), range(x + k, x + end)):
                    paths = list(_paths(before[old].arguments, after[new].arguments))
                    if paths:
                        changes.append({
                            "kind": "changed", "tool": before[old].name,
                            "before": old + 1, "after": new + 1, "paths": paths,
                        })
                continue
            for old in range(a + i, a + j):
                changes.append(dict(kind="removed", tool=before[old].name, before=old + 1))
            for new in range(x + k, x + end):
                changes.append(dict(kind="added", tool=after[new].name, after=new + 1))
    return {"before": len(before), "after": len(after), "changes": changes}


def _display(label: str) -> str:
    # Escape control characters from untrusted traces before printing to a terminal.
    return json.dumps(label, ensure_ascii=True)[1:-1]


def render(report: dict) -> str:
    lines = [f"Tool calls: {report['before']} -> {report['after']}"]
    for change in report["changes"]:
        name = _display(change["tool"])
        if change["kind"] == "changed":
            fields = ", ".join(map(_display, change["paths"]))
            lines.append(f"~ {name}  #{change['before']} -> #{change['after']}  {fields}")
        elif change["kind"] == "removed":
            lines.append(f"- {name}  #{change['before']}")
        else:
            lines.append(f"+ {name}  #{change['after']}")
    if not report["changes"]:
        lines.append("No tool call changes.")
    return "\n".join(lines)


def run_diff(args) -> int:
    if args.demo:
        if args.traces:
            raise ValueError("use --demo without file paths")
        lookup = Call("lookup_order", {"order_id": "demo"})
        refund = Call("issue_refund", {"amount": 120, "currency": "USD"})
        before = [lookup, Call("check_policy", {}), refund]
        after = [
            lookup, Call("issue_refund", {"amount": 1200, "currency": "USD"}),
            Call("send_receipt", {}),
        ]
    else:
        if len(args.traces) != 2:
            raise ValueError("provide BEFORE.json AFTER.json or use --demo")
        before, after = [parse_trace(Path(p).read_text(encoding="utf-8-sig")) for p in args.traces]
    report = compare(before, after)
    print(json.dumps(report) if args.json else render(report))
    return int(args.fail_on_change and bool(report["changes"]))
