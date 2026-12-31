"""Two identical retries, one lost acknowledgement and a read of committed state."""
from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path

from .flight import Flight, Playback, load, write_new
from .inspect_flight import html, report


def submit(io, db):
    """The same client runs against both schemas and again without a database."""
    job = "build-17"

    def enqueue(*, lose_ack):
        # The transaction ends before the acknowledgement can be lost.
        with db:
            db.execute("INSERT INTO jobs (job_id) VALUES (?) ON CONFLICT DO NOTHING", (job,))
        if lose_ack:
            raise TimeoutError("response lost after commit")
        return "accepted"

    try:
        io.call("enqueue", {"job": job}, lambda: enqueue(lose_ack=True))
    except TimeoutError:
        io.call("enqueue", {"job": job}, lambda: enqueue(lose_ack=False))

    return io.call("count_jobs", {"job": job}, lambda: db.execute(
        "SELECT count(*) FROM jobs WHERE job_id = ?", (job,)
    ).fetchone()[0])


def generate(directory):
    """Save comparable flights. No SQLite file or service survives recording."""
    try:
        import sqlite3
    except ImportError as exc:
        raise RuntimeError("this scenario requires Python with sqlite3") from exc

    root = Path(directory)
    root.mkdir(mode=0o700)
    tapes, counts = {}, {}
    for name, schema, expected in (
        ("guarded", "CREATE TABLE jobs (job_id TEXT NOT NULL UNIQUE)", 1),
        ("unsafe", "CREATE TABLE jobs (job_id TEXT NOT NULL)", 2),
    ):
        tape = Flight()
        try:
            with closing(sqlite3.connect(":memory:")) as db:
                db.execute(schema)
                count = submit(tape, db)
                if db.in_transaction or db.total_changes != expected or count != expected:
                    raise RuntimeError("unexpected committed job count")
        except sqlite3.Error as exc:
            raise RuntimeError("SQLite demo failed") from exc

        path = root / f"{name}.flight.json"
        tape.save(path, include_payloads=True)
        with Playback.open(path) as offline:
            if submit(offline, None) != count:
                raise RuntimeError("offline count diverged")
        tapes[name] = load(path)
        counts[name] = count

    summary = report(tapes["unsafe"], tapes["guarded"], names=True)
    if summary["differences"] != [{"position": 3, "fields": ["result"]}]:
        raise RuntimeError("only the read-back result should change")
    write_new(root / "review.html", html(summary))
    write_new(root / "counts.json", json.dumps(counts, indent=2) + "\n")
    return counts
