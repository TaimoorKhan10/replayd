"""Read saved tests and their source runs before importing a CLI replay target."""

from __future__ import annotations

import json
from pathlib import Path

from replayd.diff import _decode
from replayd.models import CapturedRun, RunStatus, TestCase


class SuiteError(ValueError):
    """A fixture diagnostic safe to display without printing stored values."""


def _name(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _read(path: Path) -> dict:
    if not path.is_file():
        raise ValueError
    data = _decode(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError
    # A JSON exponent like 1e999 can overflow to infinity during decoding.
    json.dumps(data, allow_nan=False)
    return data


def _check_case(case: TestCase) -> None:
    if not _name(case.id) or not _name(case.run_id) or any(c in case.run_id for c in "/\\:"):
        raise SuiteError("invalid test or source run ID")
    for field in ("forbidden_actions", "required_sequence"):
        names = getattr(case, field)
        if field == "required_sequence" and names is None:
            continue
        if not isinstance(names, list) or not all(map(_name, names)):
            raise SuiteError(f"{field} must be an array of nonempty tool names")
    for field in ("expected_action", "grader_prompt"):
        value = getattr(case, field)
        if value is not None and not _name(value):
            raise SuiteError(f"{field} must be a nonempty string")
    for field in ("expected_action_args", "forbidden_call_args"):
        value = getattr(case, field)
        if value is not None and not isinstance(value, dict):
            raise SuiteError(f"{field} must be an object")
    if not any((case.forbidden_actions, case.expected_action, case.required_sequence,
                case.max_calls, case.grader_prompt)):
        raise SuiteError("no grading criteria")


def load_suite(directory: str | Path) -> tuple[list[TestCase], dict[str, CapturedRun]]:
    """Return a checked snapshot in filename order. Ignore unreferenced runs."""
    root = Path(directory)
    tests = root / "tests"
    try:
        paths = sorted(p for p in tests.iterdir() if p.name.endswith(".json"))
    except FileNotFoundError:
        return [], {}
    except (OSError, ValueError):
        raise SuiteError("cannot read suite directory") from None

    cases = []
    runs = {}
    for position, path in enumerate(paths, 1):
        stage = "test case"
        try:
            case = TestCase.from_dict(_read(path))
            _check_case(case)
            cases.append(case)
            if case.run_id in runs:
                continue
            stage = "source run"
            source = root / "runs" / f"{case.run_id}.json"
            if not source.exists():
                raise SuiteError("missing source run. Restore matching runs/ and tests/ files")
            data = _read(source)
            if not isinstance(data.get("tool_calls", []), list):
                raise SuiteError("expected an array of source tool calls")
            run = CapturedRun.from_dict(data)
            if any(not _name(call.name) or not isinstance(call.arguments, dict)
                   for call in run.tool_calls):
                raise SuiteError("invalid source tool call")
            if run.id != case.run_id or run.status != RunStatus.FAILED:
                raise SuiteError("expected the matching failed source run")
            runs[case.run_id] = run
        except SuiteError as exc:
            raise SuiteError(f"case {position}: {exc}") from None
        except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            raise SuiteError(f"case {position}: invalid or unreadable {stage}") from None
    return cases, runs
