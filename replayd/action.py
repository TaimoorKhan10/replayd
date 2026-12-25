"""GitHub Actions entry point. Expose only counts and fixed text to workflow logs."""

from collections import Counter
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    # With -I -S, import only from the action checkout and standard library.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from replayd.diff import compare, parse_trace

MAX_BYTES = 2 * 1024 * 1024
MAX_CALLS = 1000


def read_trace(root, name):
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
    calls = parse_trace(raw.decode("utf-8-sig"))
    if len(calls) > MAX_CALLS:
        raise ValueError
    return calls


def main():
    try:
        root = Path(os.environ["GITHUB_WORKSPACE"]).resolve(strict=True)
        strict = os.environ["FAIL_ON_CHANGE"].strip().lower()
        if strict not in ("true", "false"):
            print("::error::Set fail-on-change to true or false.")
            return 2
        before = read_trace(root, os.environ["BEFORE_TRACE"])
        after = read_trace(root, os.environ["AFTER_TRACE"])
        if not before and not after:
            print("::error::Both traces contain zero tool calls. Supply at least one call.")
            return 2
        changes = compare(before, after)["changes"]
    except (KeyError, ValueError, OSError, RuntimeError, OverflowError):
        print("::error::Cannot compare traces. Check paths, format and size limits. Flights require raw recordings.")
        return 2

    counts = Counter(item["kind"] for item in changes)
    verdict = "Changes detected" if changes else "No changes"
    outputs = {
        "changed": str(bool(changes)).lower(), "added": counts["added"],
        "removed": counts["removed"], "modified": counts["changed"],
    }
    summary = (
        f"### replayd · {verdict}\n\n"
        "| Baseline | Candidate | Added | Removed | Modified |\n"
        "| ---: | ---: | ---: | ---: | ---: |\n"
        f"| {len(before)} | {len(after)} | {counts['added']} | {counts['removed']} | "
        f"{counts['changed']} |\n\n"
        "Use `python -m replayd diff BEFORE.json AFTER.json` locally to see tool names "
        "and changed argument paths.\n"
    )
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
    if changes and strict == "true":
        print("::error::The sequence of tool calls or their arguments changed.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
