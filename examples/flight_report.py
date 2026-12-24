"""Build a deterministic, synthetic walkthrough of the lost-response fixture."""
from replayd.flight import write_new
from replayd.inspect_flight import html, report
from examples.flight_demo import record


def sample():
    baseline, candidate = (record(x)[0].snapshot() for x in (False, True))
    for tape, last in ((baseline, 120000), (candidate, 380000)):
        for row, start, duration in zip(tape["calls"], (0, 520000, 1580000),
                                        (470000, 1000000, last)):
            row.update(start_us=start, duration_us=duration)
    return html(dict(report(candidate, baseline, names=True), demo=True))


if __name__ == "__main__":
    write_new("flight.html", sample())
