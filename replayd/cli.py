"""
Command-line interface for replayd.

    replayd validate [--storage DIR]
    replayd run --agent module.path:agent_fn
    replayd diff BEFORE.json AFTER.json [--json] [--fail-on-change]
    replayd import-mcp PROTOCOL_JSON NEW_FLIGHT --server ALIAS
    replayd timing SOURCE DESTINATION
    replayd timing-pairs BASELINE CANDIDATE DESTINATION
    replayd demo [--scenario release|sqlite|mcp] [--out NEW_DIRECTORY]
    replayd --version

The --agent value must be an importable dotted path followed by a colon and
the callable name. The module must be on sys.path (i.e. the package is
installed, or the working directory contains it).

Exit codes:
    0  passed, empty suite by default, or informational diff
    1  test failed, empty validation suite, or requested CI gate triggered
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
    validate_parser = subparsers.add_parser(
        "validate", help="check saved cases and source runs offline without an agent",
    )
    for command in (run_parser, validate_parser):
        command.add_argument(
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
    importer = subparsers.add_parser(
        "import-mcp", help="convert MCP Inspector Web Protocol JSON into a raw flight offline",
    )
    importer.add_argument("source", help="Protocol export for one server")
    importer.add_argument("destination", help="new raw flight file with tool payloads")
    importer.add_argument("--server", required=True, help="stable alias, never credentials or a URL")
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
    demo = subparsers.add_parser("demo", help="record and replay a synthetic incident offline")
    demo.add_argument("--scenario", choices=("release", "sqlite", "mcp"), default="release",
                      help="moving build tag (default), SQLite retry or in-memory MCP tools")
    demo.add_argument("--out", default="replayd-demo", help="new directory (default replayd-demo)")
    args = parser.parse_args(argv)

    if args.command == "demo" and args.scenario == "mcp":
        import asyncio
        from replayd.mcp_demo import generate

        try:
            asyncio.run(generate(args.out))
        except FileExistsError:
            demo.error("destination exists, choose a new directory with --out")
        except ImportError:
            demo.error("install the optional mcp SDK to record this demo (see docs/flight.md)")
        except (OSError, ValueError, RuntimeError):
            demo.error("could not record or verify the MCP demo")
        print("MCP: retry had 1 failed call, validated had 0. One write per server.")
        print("Both recordings replayed without a client. Changed build rejected at call 2.")
        print("Open review.html in " + ascii(args.out))
        sys.exit(0)

    if args.command == "demo":
        if args.scenario == "sqlite":
            from replayd.sqlite_demo import generate
        else:
            from replayd.demo import generate

        try:
            outcomes = generate(args.out)
        except FileExistsError:
            demo.error("destination exists, choose a new directory with --out")
        except RuntimeError as exc:
            if args.scenario == "sqlite":
                demo.error(str(exc))
            demo.error("could not verify the release demo")
        except (OSError, ValueError):
            demo.error("could not write or verify the demo in a new directory")
        if args.scenario == "sqlite":
            print(f"Committed jobs: guarded={outcomes['guarded']}, unsafe={outcomes['unsafe']}")
            print("Same retry, different result at call 3 (count_jobs).")
            print("Both recordings replayed without a database.")
            print("Open review.html in " + ascii(args.out))
            sys.exit(0)
        for name, result in outcomes.items():
            verdict = "passed" if result["passed"] else "failed"
            print(f"{name}: tested {result['tested']}, deployed {result['deployed']}, probe {verdict}")
        print("Three offline replays verified with zero deployments.")
        print("Open review.html and repair.html in " + ascii(args.out))
        sys.exit(0)

    if args.command == "import-mcp":
        from replayd.inspector import InspectorError, import_protocol

        try:
            count = import_protocol(args.source, args.destination, server=args.server)
        except InspectorError as exc:
            importer.error(str(exc))
        except FileExistsError:
            importer.error("destination exists, choose a new file")
        except OSError:
            importer.error("cannot read export or write flight")
        print(f"Imported {count} tool calls. Raw flight contains payloads. Keep private.")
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

    if args.command in ("validate", "run"):
        from replayd.suite import SuiteError, load_suite

        try:
            cases, runs = load_suite(args.storage)
        except SuiteError as exc:
            command_parser = validate_parser if args.command == "validate" else run_parser
            command_parser.error(str(exc))

        if args.command == "validate":
            print(f"Validated {len(cases)} cases from {len(runs)} distinct source runs.")
            sys.exit(0 if cases else 1)

        from replayd.replay import replay_loaded

        agent = _import_agent(args.agent)
        if not callable(agent):
            run_parser.error("agent must be callable")
        results = [replay_loaded(case, agent, runs[case.run_id]) for case in cases]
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
