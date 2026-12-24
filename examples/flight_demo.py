"""An issue publisher loses the response to a write. Run offline from a checkout."""
from replayd.flight import Flight, Metered, Playback


def publish(io, tracker, *, retry=False):
    topic = io.call("draft", {"ticket": 17},
                    lambda: Metered("Build verified", 280, 16, 90), kind="model")

    def post():
        tracker.append(topic)
        if len(tracker) == 1:
            raise TimeoutError("response lost after commit")
        return "accepted"

    try:
        io.call("post", {"body": topic}, post)
    except TimeoutError:
        if retry:
            io.call("post", {"body": topic}, post)
        elif not io.call("lookup", {"body": topic}, lambda: topic in tracker):
            return "unconfirmed"
    return "published"


def record(retry=False):
    tape, tracker = Flight(), []
    answer = publish(tape, tracker, retry=retry)
    return tape, answer, tracker


def main():
    for retry in (False, True):
        tape, answer, tracker = record(retry)
        path = "retry.flight.json" if retry else "lookup.flight.json"
        tape.save(path, include_payloads=True)
        offline = []
        with Playback.open(path) as player:
            if publish(player, offline, retry=retry) != answer or offline:
                raise RuntimeError("playback did not isolate the tracker")
        print(f"{path}  {answer}  writes={len(tracker)}  playback writes={len(offline)}")


if __name__ == "__main__":
    main()
