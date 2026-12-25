"""Summarize a tape without embedding payloads in reports."""
from __future__ import annotations

import json
from pathlib import Path

from .diff import _canonical
from .flight import load, write_new


def _summarize(tape, labels, names):
    events = []
    counts = {}
    rows = tape["calls"]
    for row in rows:
        key = row["kind"], row["name"]
        alias = labels.setdefault(key, f'{key[0]} {len(labels) + 1}')
        request = _canonical([*key, row["arguments"]])
        counts[request] = counts.get(request, 0) + 1
        visible = {k: row[k] for k in ("kind", "start_us", "duration_us", "error",
                                        "input_tokens", "output_tokens", "cost_microusd")}
        visible.update(label=key[1] if names else alias, attempt=counts[request])
        events.append(visible)
    return {
        "events": events, "calls": len(rows),
        "failures": sum(r["error"] is not None for r in rows),
        "repeats": len(rows) - len(counts),
        "span_us": max(r["start_us"] + r["duration_us"] for r in rows) - rows[0]["start_us"],
        **{k: sum(r[k] for r in rows) for k in ("input_tokens", "output_tokens", "cost_microusd")},
    }


def report(candidate, baseline=None, *, names=False):
    labels = {}
    ref = _summarize(baseline, labels, names) if baseline else None
    current = _summarize(candidate, labels, names)
    result = {"candidate": current}
    if ref:
        result["baseline"] = ref
        result["delta"] = {k: current[k] - ref[k] for k in ref if k != "events"}
        result["first_difference"] = None
        for i in range(max(ref["calls"], current["calls"])):
            why = "call count"
            if i < min(ref["calls"], current["calls"]):
                a, b = baseline["calls"][i], candidate["calls"][i]
                why = next((key for key in ("kind", "name", "arguments", "error", "result")
                            if _canonical(a[key]) != _canonical(b[key])), None)
                if not why:
                    continue
            result["first_difference"] = {"position": i + 1, "field": why}
            break
    return result


def html(summary):
    template = Path(__file__).with_name("flight.html").read_text(encoding="utf-8")
    payload = json.dumps(summary, allow_nan=False).replace("<", r"\u003c")
    return template.replace("__FLIGHT_DATA__", payload)


BUDGET_FIELDS = ("failures", "repeats", "cost_microusd", "span_us", "calls",
                 "input_tokens", "output_tokens")


class BudgetError(ValueError):
    """Fixed CLI diagnostics that reveal no recording contents."""


def add_command(commands):
    parser = commands.add_parser("flight", help="inspect recorded calls and check budgets")
    parser.add_argument("path")
    parser.add_argument("--baseline")
    parser.add_argument("--html", metavar="NEW_FILE")
    parser.add_argument("--names", action="store_true", help="include tool and model labels")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--fail-on-change", action="store_true",
                        help="fail on changed requests or outcomes (requires --baseline)")
    for key in BUDGET_FIELDS:
        field = key.replace("_", "-")
        parser.add_argument("--max-" + field, type=int, metavar="N",
                            help="candidate ceiling for " + field)
        parser.add_argument("--max-extra-" + field, type=int, metavar="N",
                            help="allowed increase in " + field + " over --baseline")
    return parser


def run(args):
    summary = report(load(args.path), load(args.baseline) if args.baseline else None,
                     names=args.names)
    run = summary["candidate"]
    violations = []
    limits = {}
    if args.fail_on_change:
        if "baseline" not in summary:
            raise BudgetError("--fail-on-change requires --baseline")
        if summary["first_difference"]:
            violations.append("behavior_change")
    for prefix, section in (("", "candidate"), ("extra_", "delta")):
        for key in BUDGET_FIELDS:
            label = prefix + key
            budget = getattr(args, "max_" + label)
            if budget is None:
                continue
            if section not in summary:
                raise BudgetError("--max-extra-* requires --baseline")
            if budget < 0:
                raise BudgetError("budgets must be nonnegative")
            observed = summary[section][key]
            limits[label] = {"observed": observed, "limit": budget}
            if observed > budget:
                violations.append(label)
    summary["violations"] = violations
    summary["limits"] = limits
    if args.html:
        write_new(args.html, html(summary))
    if args.json:
        print(json.dumps(summary, sort_keys=True))
    else:
        print("{calls} calls / {failures} failed / {repeats} repeated / "
              "{cost_microusd} microUSD / {span_us} us".format(**run))
        if args.baseline:
            diff = summary["first_difference"]
            print("First difference: " + ("#{position} {field}".format(**diff)
                                          if diff else "none"))
        for key in violations:
            if key in limits:
                print(f"Over budget: {key} {limits[key]['observed']} > {limits[key]['limit']}")
            else:
                print("Recorded behavior changed.")
    return int(bool(violations))
