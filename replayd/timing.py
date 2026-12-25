"""Export a non-replayable timing projection compatible with Runspan."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .flight import FORMAT, load, write_new
from .inspect_flight import report


def _projection(tape):
    """Allowlist four fields. Only kind and relative timing come from the tape."""
    rows = tape["calls"]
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
    return json.dumps(data, separators=(",", ":")) + "\n"


def export(source, destination):
    write_new(destination, _projection(load(source)))


class PairError(ValueError):
    """Diagnostics contain only fixed labels and numeric pair positions."""


def _inputs(directory):
    root = Path(directory)
    if root.is_symlink() or not root.is_dir():
        raise PairError("expected two directories of raw recordings")
    files = {}
    for path in root.iterdir():
        if not path.name.endswith(".flight.json"):
            continue
        if path.is_symlink() or not path.is_file():
            raise PairError("trials must be regular files")
        files[path.name] = path
        if len(files) > 1000:
            raise PairError("at most 1000 pairs are supported")
    return files


def _read_trial(path, seen, index):
    try:
        stat = path.stat()
        key = stat.st_dev, stat.st_ino
        if key in seen:
            raise PairError(f"pair {index}: each trial needs a distinct file")
        seen.add(key)
        return load(path)
    except PairError:
        raise
    except (OSError, ValueError, RecursionError, OverflowError):
        raise PairError(f"pair {index}: unreadable or invalid raw flight") from None


def export_pairs(baseline, candidate, destination):
    """Check full flights before removing the information needed to match them."""
    left, right = _inputs(baseline), _inputs(candidate)
    if left.keys() != right.keys():
        raise PairError("trial filenames differ between directories")
    if len(left) < 3:
        raise PairError("provide at least three matching *.flight.json pairs")

    target = Path(destination)
    seen = set()
    # Stage only timing projections, one pair at a time. Invalid trials must
    # never leave a shorter, apparently valid set for a downstream timing gate.
    with TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp)
        for side in ("baseline", "candidate"):
            (stage / side).mkdir(mode=0o700)
        for index, name in enumerate(sorted(left), 1):
            old = _read_trial(left[name], seen, index)
            new = _read_trial(right[name], seen, index)
            first = report(new, old)["first_difference"]
            if first:
                raise PairError(f"pair {index}: call {first['position']} differs in {first['field']}")
            for side, tape in (("baseline", old), ("candidate", new)):
                write_new(stage / side / f"{index:04d}.json", _projection(tape))

        # Reserve the destination exclusively. Never replace a preexisting directory.
        target.mkdir(mode=0o700)
        try:
            (stage / "baseline").rename(target / "baseline")
            (stage / "candidate").rename(target / "candidate")
        except OSError:
            if not (stage / "baseline").exists():
                (target / "baseline").rename(stage / "baseline")
            target.rmdir()
            raise
    return len(left)
