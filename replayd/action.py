"""GitHub Actions entry point. Expose only counts and fixed text to workflow logs."""

from collections import Counter
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    # With -I -S, import only from the action checkout and standard library.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from replayd.diff import _decode, compare, parse_trace
from replayd.flight import _validate
from replayd.inspect_flight import report

MAX_BYTES = 2 * 1024 * 1024
MAX_CALLS = 1000


def read_trace(root, name, mode):
    path = Path(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError
    path = (root / path).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError
    text = raw.decode("utf-8-sig")
    if mode == "flight":
        tape = _validate(_decode(text))
        if "tool_calls" in tape or ("role" in tape and "content" in tape):
            raise ValueError
        return tape
    calls = parse_trace(text)
    if len(calls) > MAX_CALLS:
        raise ValueError
    return calls


def compare_flights(before, after):
    """Match the flight CLI's positional comparison and expose only fixed field labels."""
    result = report(after, before)
    old, new = result["baseline"]["calls"], result["candidate"]["calls"]
    first = result["first_difference"]
    shared = min(old, new)
    counts = {
        "added": new - shared, "removed": old - shared,
        "modified": sum(diff["position"] <= shared for diff in result["differences"]),
    }
    detail = {
        "first-position": first["position"] if first else 0,
        "first-field": first["field"].replace(" ", "-") if first else "none",
    }
    return old, new, counts, detail


def main():
    try:
        root = Path(os.environ["GITHUB_WORKSPACE"]).resolve(strict=True)
        strict = os.environ["FAIL_ON_CHANGE"].strip().lower()
        if strict not in ("true", "false"):
            print("::error::Set fail-on-change to true or false.")
            return 2
        mode = os.environ.get("REPLAYD_MODE", "tools")
        if mode not in ("tools", "flight"):
            print("::error::Set mode to tools or flight.")
            return 2
        before = read_trace(root, os.environ["BEFORE_TRACE"], mode)
        after = read_trace(root, os.environ["AFTER_TRACE"], mode)
        if mode == "flight":
            old, new, counts, detail = compare_flights(before, after)
        else:
            if not before and not after:
                print("::error::Both traces contain zero tool calls. Supply at least one call.")
                return 2
            old, new = len(before), len(after)
            changes = Counter(item["kind"] for item in compare(before, after)["changes"])
            counts = {"added": changes["added"], "removed": changes["removed"], "modified": changes["changed"]}
            detail = {}
    except (KeyError, ValueError, OSError, RuntimeError, OverflowError):
        print("::error::Cannot compare traces. Check paths, format and size limits. Flights require raw recordings.")
        return 2

    changed = any(counts.values())
    verdict = "Changes detected" if changed else "No changes"
    outputs = {"changed": str(changed).lower(), **counts, **detail}
    summary = (
        f"### replayd · {verdict} ({mode})\n\n"
        "| Baseline | Candidate | Added | Removed | Modified |\n"
        "| ---: | ---: | ---: | ---: | ---: |\n"
        f"| {old} | {new} | {counts['added']} | {counts['removed']} | {counts['modified']} |\n\n"
    )
    if mode == "flight":
        if changed:
            summary += f"First difference at call {detail['first-position']} in `{detail['first-field']}`.\n\n"
        summary += ("Calls are compared by position. Inspect locally with "
                    "`python -m replayd flight AFTER.json --baseline BEFORE.json --json`.\n")
    else:
        summary += ("Use `python -m replayd diff BEFORE.json AFTER.json` locally to see tool names "
                    "and changed argument paths.\n")
    try:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as target:
            for key, value in outputs.items():
                print(f"{key}={value}", file=target)
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as target:
            target.write(summary)
    except (OSError, KeyError):
        print("::error::Cannot write workflow output or summary.")
        return 2
    print(f"replayd · {verdict}. See the job summary for counts.")
    if changed and strict == "true":
        print("::error::Recorded requests, outcomes or batch order changed." if mode == "flight"
              else "::error::The sequence of tool calls or their arguments changed.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
