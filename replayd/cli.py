"""
Command-line interface for replayd.

    replayd run --agent module.path:agent_fn
    replayd diff BEFORE.json AFTER.json [--json] [--fail-on-change]
    replayd timing SOURCE DESTINATION
    replayd timing-pairs BASELINE CANDIDATE DESTINATION
    replayd demo [--out NEW_DIRECTORY]
    replayd --version

The --agent value must be an importable dotted path followed by a colon and
the callable name. The module must be on sys.path (i.e. the package is
installed, or the working directory contains it).

Exit codes:
    0  passed, empty suite by default, or informational diff
    1  test failed or requested CI gate triggered
    2  invalid arguments, input, or missing fixture
"""

from __future__ import annotations

import argparse
import importlib
import sys

from replayd import __version__


def _import_agent(spec: str):
    """Import 'module.path:callable_name'. Exits with code 2 on any error."""
    if ":" not in spec:
        print(
            f"error: --agent must be 'module.path:callable_name', got {spec!r}",
            file=sys.stderr,
        )
        sys.exit(2)
    module_path, _, attr = spec.partition(":")
    try:
        mod = importlib.import_module(module_path)
    except ImportError as exc:
        print(f"error: cannot import {module_path!r}: {exc}", file=sys.stderr)
        sys.exit(2)
    if not hasattr(mod, attr):
        print(f"error: {module_path!r} has no attribute {attr!r}", file=sys.stderr)
        sys.exit(2)
    return getattr(mod, attr)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="replayd",
        description="replayd — replay failed agent runs as regression tests",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"replayd {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command")

    run_parser = subparsers.add_parser(
        "run",
        help="replay all saved regression tests and exit 1 if any fail",
    )
    run_parser.add_argument(
        "--agent",
        required=True,
        metavar="module.path:fn",
        help="importable path to the agent callable",
    )
    run_parser.add_argument(
        "--storage",
        default=".replayd",
        metavar="DIR",
        help="storage directory (default: .replayd)",
    )

    run_parser.add_argument(
        "--fail-on-empty", action="store_true",
        help="exit 1 if the suite contains no tests",
    )

    diff_parser = subparsers.add_parser(
        "diff", help="compare two JSON traces offline without running the agent",
    )
    diff_parser.add_argument("traces", nargs="*", metavar="TRACE")
    diff_parser.add_argument("--demo", action="store_true", help="compare two sample traces")
    diff_parser.add_argument("--json", action="store_true", help="emit a JSON report")
    diff_parser.add_argument(
        "--fail-on-change", action="store_true", help="exit 1 on any tool call change",
    )

    from replayd import inspect_flight

    flight_parser = inspect_flight.add_command(subparsers)
    timing = subparsers.add_parser(
        "timing", help="export only relative call timings and kinds for Runspan",
    )
    timing.add_argument("source", help="local raw flight file")
    timing.add_argument("destination", help="new timing JSON file (cannot be replayed)")
    pairs = subparsers.add_parser(
        "timing-pairs", help="verify matching raw trials and export numbered timings for Runspan",
    )
    pairs.add_argument("baseline", help="directory of baseline *.flight.json files")
    pairs.add_argument("candidate", help="directory of matching candidate files")
    pairs.add_argument("destination", help="new directory for timing-only pairs")
    demo = subparsers.add_parser("demo", help="record and replay a synthetic release incident offline")
    demo.add_argument("--out", default="replayd-demo", help="new directory (default replayd-demo)")
    args = parser.parse_args(argv)

    if args.command == "demo":
        from replayd.demo import generate

        try:
            outcomes = generate(args.out)
        except FileExistsError:
            demo.error("destination exists, choose a new directory with --out")
        except (OSError, ValueError, RuntimeError):
            demo.error("could not write or verify the demo in a new directory")
        for name, result in outcomes.items():
            verdict = "passed" if result["passed"] else "failed"
            print(f"{name}: tested {result['tested']}, deployed {result['deployed']}, probe {verdict}")
        print("Three offline replays verified with zero deployments.")
        print("Open review.html and repair.html in " + ascii(args.out))
        sys.exit(0)

    if args.command == "timing-pairs":
        from replayd.timing import PairError, export_pairs

        try:
            count = export_pairs(args.baseline, args.candidate, args.destination)
        except PairError as exc:
            pairs.error(str(exc))
        except FileExistsError:
            pairs.error("destination exists, choose a new directory")
        except (OSError, ValueError, RecursionError, OverflowError):
            pairs.error("cannot read trials or write timing files")
        print(f"Exported {count} timing-only pairs.")
        sys.exit(0)

    if args.command == "timing":
        from replayd.timing import export

        try:
            export(args.source, args.destination)
        except FileExistsError:
            timing.error("destination exists, choose a new file")
        except (OSError, ValueError, RecursionError, OverflowError):
            timing.error("invalid flight or file access error")
        sys.exit(0)

    if args.command == "flight":
        try:
            sys.exit(inspect_flight.run(args))
        except inspect_flight.BudgetError as exc:
            flight_parser.error(str(exc))
        except (OSError, ValueError, RecursionError, OverflowError):
            flight_parser.error("invalid flight or budget, unreadable input, or output already exists")

    if args.command == "diff":
        from replayd.diff import run_diff

        try:
            sys.exit(run_diff(args))
        except (OSError, ValueError, RecursionError) as exc:
            diff_parser.error(str(exc))

    if args.command == "run":
        from replayd.core import Replayd
        from replayd.storage import MissingRunError

        agent = _import_agent(args.agent)
        rp = Replayd(storage_dir=args.storage)
        try:
            results = rp.replay_all(agent=agent)
        except MissingRunError:
            run_parser.error(
                "missing source run. Restore matching runs/ and tests/ files in the suite."
            )

        if not results:
            print(f"no tests found in {args.storage}")
            sys.exit(1 if args.fail_on_empty else 0)

        any_fail = False
        for r in results:
            tag = "PASS" if r else "FAIL"
            print(f"[{tag}] {r.reason}")
            if not r:
                any_fail = True

        sys.exit(1 if any_fail else 0)

    parser.print_help()
    sys.exit(0)
