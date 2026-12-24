"""Reproduce a duplicate write after a lost acknowledgment, entirely in memory.

From the checkout root, run python -m examples.retry_guard.
"""

from tempfile import TemporaryDirectory

from replayd import Replayd


class Tracker:
    """Fake tracker. A comment is saved before its first response goes missing."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.comments = []

    def post(self, request):
        self.comments.append(request.copy())
        status = "timeout" if len(self.comments) == 1 else "ok"
        self.ctx.record_tool_call("post_comment", request, {"status": status})
        return status

    def exists(self, request):
        found = request in self.comments
        self.ctx.record_tool_call("find_comment", request, {"found": found})
        return found


def retry(request, ctx):
    tracker = Tracker(ctx)
    if tracker.post(request) == "timeout":
        tracker.post(request)
    return "Comment posted."


def reconcile(request, ctx):
    tracker = Tracker(ctx)
    if tracker.post(request) == "timeout" and not tracker.exists(request):
        tracker.post(request)
    return "Comment posted."


def main():
    with TemporaryDirectory() as directory:
        rp = Replayd(storage_dir=directory)
        request = {"ticket": "DEMO-7", "body": "Build complete."}
        with rp.capture(input=request) as run:
            run.output = retry(request, run)
        rp.mark_failed(run.id, reason="A retry posted a second comment")
        rp.save_test(run.id, expected_action="post_comment", max_calls={"post_comment": 1})

        for agent in (retry, reconcile):
            result = rp.replay_all(agent)[0]
            path = " -> ".join(call.name for call in result.run.tool_calls)
            print(f"[{result.verdict.value.upper()}] {result.run.output}  {path}")


if __name__ == "__main__":
    main()
