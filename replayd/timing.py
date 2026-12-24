"""Export a non-replayable timing projection compatible with Runspan."""
import json

from .flight import FORMAT, load, write_new


def export(source, destination):
    """Allowlist four fields. Only kind and relative timing come from the tape."""
    rows = load(source)["calls"]
    origin = rows[0]["start_us"]
    calls = [
        {
            "kind": row["kind"],
            # Both Runspan readers require a nonempty name. No identity survives.
            "name": "_",
            "start_us": row["start_us"] - origin,
            "duration_us": row["duration_us"],
        }
        for row in rows
    ]
    data = {"format": FORMAT, "projection": "timing-only", "calls": calls}
    write_new(destination, json.dumps(data, separators=(",", ":")) + "\n")
