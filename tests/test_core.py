"""
Tests for core replayd behaviour.

Uses pytest's tmp_path fixture for isolated storage per test.
"""

import pytest

from replayd import Replayd
from replayd.capture import RunContext
from replayd.models import ReplayVerdict, RunStatus


# --- shared agents ---------------------------------------------------------

def mock_agent_bad(input, run_ctx: RunContext):
    run_ctx.record_tool_call("approve_refund", {"amount": 1000}, {"ok": True})
    return {"action": "approve_refund"}


def mock_agent_good(input, run_ctx: RunContext):
    run_ctx.record_tool_call("escalate", {"reason": "over limit"}, {"ticket": "T1"})
    return {"action": "escalate"}


def make_rp(tmp_path):
    return Replayd(storage_dir=tmp_path / ".replayd")


# --- capture ---------------------------------------------------------------

def test_capture_saves_run(tmp_path):
    rp = make_rp(tmp_path)
    user_input = {"msg": "hello"}

    with rp.capture(input=user_input) as run:
        run.output = "hi back"

    saved = rp.get_run(run.id)
    assert saved.input == user_input
    assert saved.output == "hi back"
    assert saved.status == RunStatus.CAPTURED


def test_capture_records_tool_calls(tmp_path):
    rp = make_rp(tmp_path)

    with rp.capture(input="test") as run:
        run.record_tool_call("search", {"q": "foo"}, ["result1"])
        run.output = "done"

    saved = rp.get_run(run.id)
    assert len(saved.tool_calls) == 1
    assert saved.tool_calls[0].name == "search"


# --- mark_failed -----------------------------------------------------------

def test_mark_failed_sets_status_and_reason(tmp_path):
    rp = make_rp(tmp_path)

    with rp.capture(input="x") as run:
        run.output = "y"

    rp.mark_failed(run.id, reason="bad output")
    saved = rp.get_run(run.id)
    assert saved.status == RunStatus.FAILED
    assert saved.failure_reason == "bad output"


def test_mark_failed_raises_for_unknown_run(tmp_path):
    rp = make_rp(tmp_path)
    with pytest.raises(KeyError):
        rp.mark_failed("no-such-id", reason="x")


# --- save_test -------------------------------------------------------------

def test_save_test_rejects_run_not_yet_marked_failed(tmp_path):
    rp = make_rp(tmp_path)

    with rp.capture(input="x") as run:
        run.output = "y"

    with pytest.raises(ValueError, match="not been marked as failed"):
        rp.save_test(run.id, forbidden_actions=["bad_tool"])


def test_save_test_requires_at_least_one_grading_criterion(tmp_path):
    rp = make_rp(tmp_path)

    with rp.capture(input="x") as run:
        run.output = "y"
    rp.mark_failed(run.id, reason="bad")

    with pytest.raises(ValueError, match="at least one"):
        rp.save_test(run.id)


def test_save_test_persists_forbidden_and_expected_actions(tmp_path):
    rp = make_rp(tmp_path)

    with rp.capture(input="x") as run:
        run.output = "y"
    rp.mark_failed(run.id, reason="bad")
    test = rp.save_test(run.id, forbidden_actions=["bad_tool"], expected_action="good_tool")

    saved = rp.get_test(test.id)
    assert saved.run_id == run.id
    assert saved.forbidden_actions == ["bad_tool"]
    assert saved.expected_action == "good_tool"


# --- grader (structural) ---------------------------------------------------

def test_grader_fails_when_forbidden_action_is_called(tmp_path):
    rp = make_rp(tmp_path)
    user_input = {"amount": 999}

    with rp.capture(input=user_input) as run:
        run.output = mock_agent_bad(user_input, run)

    rp.mark_failed(run.id, reason="approved too large refund")
    rp.save_test(run.id, forbidden_actions=["approve_refund"], expected_action="escalate")

    results = rp.replay_all(agent=mock_agent_bad)
    assert len(results) == 1
    assert results[0].verdict == ReplayVerdict.FAIL
    assert "approve_refund" in results[0].reason


def test_grader_passes_when_fix_removes_forbidden_action(tmp_path):
    rp = make_rp(tmp_path)
    user_input = {"amount": 999}

    with rp.capture(input=user_input) as run:
        run.output = mock_agent_bad(user_input, run)

    rp.mark_failed(run.id, reason="approved too large refund")
    rp.save_test(run.id, forbidden_actions=["approve_refund"], expected_action="escalate")

    results = rp.replay_all(agent=mock_agent_good)
    assert len(results) == 1
    assert results[0].verdict == ReplayVerdict.PASS


def test_grader_fails_when_expected_action_is_missing(tmp_path):
    rp = make_rp(tmp_path)

    with rp.capture(input={"x": 1}) as run:
        run.output = "noop"

    rp.mark_failed(run.id, reason="missing escalation")
    rp.save_test(run.id, expected_action="escalate")

    def noop_agent(input, run_ctx):
        return "noop"

    results = rp.replay_all(agent=noop_agent)
    assert results[0].verdict == ReplayVerdict.FAIL
    assert "escalate" in results[0].reason


# --- replay_all ------------------------------------------------------------

def test_replay_all_runs_every_saved_test(tmp_path):
    rp = make_rp(tmp_path)
    user_input = {"amount": 999}

    for i in range(3):
        with rp.capture(input=user_input) as run:
            run.output = mock_agent_bad(user_input, run)
        rp.mark_failed(run.id, reason=f"failure {i}")
        rp.save_test(run.id, forbidden_actions=["approve_refund"])

    results = rp.replay_all(agent=mock_agent_bad)
    assert len(results) == 3
    assert all(r.verdict == ReplayVerdict.FAIL for r in results)


def test_replay_all_stops_after_first_failure_when_requested(tmp_path):
    rp = make_rp(tmp_path)
    user_input = {"amount": 999}

    for i in range(3):
        with rp.capture(input=user_input) as run:
            run.output = mock_agent_bad(user_input, run)
        rp.mark_failed(run.id, reason=f"failure {i}")
        rp.save_test(run.id, forbidden_actions=["approve_refund"])

    results = rp.replay_all(agent=mock_agent_bad, stop_on_first_failure=True)
    assert len(results) == 1


def test_replay_all_returns_empty_when_no_tests_saved(tmp_path):
    rp = make_rp(tmp_path)
    results = rp.replay_all(agent=mock_agent_good)
    assert results == []


# --- new behaviour tests (v0.1.2) ------------------------------------------

# Issue 2: grader_model param is accepted without error
def test_grader_model_param_accepted(tmp_path):
    rp = Replayd(storage_dir=tmp_path / ".replayd", grader_model="claude-opus-4-5")
    assert rp._grader_model == "claude-opus-4-5"

    with rp.capture(input={"x": 1}) as run:
        run.output = mock_agent_bad({"x": 1}, run)
    rp.mark_failed(run.id, reason="test")
    rp.save_test(run.id, forbidden_actions=["approve_refund"])

    # Structural grading does not use grader_model, so this completes without error.
    results = rp.replay_all(agent=mock_agent_bad)
    assert results[0].verdict == ReplayVerdict.FAIL


# Issue 3: warning fires when run.output is not assigned
def test_capture_warns_when_output_is_none(tmp_path):
    import warnings as _warnings
    rp = make_rp(tmp_path)
    with _warnings.catch_warnings(record=True) as w:
        _warnings.simplefilter("always")
        with rp.capture(input="test") as run:
            pass  # deliberately do NOT assign run.output
    assert len(w) == 1
    assert "run.output is None" in str(w[0].message)


# Issue 3: no warning when output is assigned
def test_capture_no_warning_when_output_assigned(tmp_path):
    import warnings as _warnings
    rp = make_rp(tmp_path)
    with _warnings.catch_warnings(record=True) as w:
        _warnings.simplefilter("always")
        with rp.capture(input="test") as run:
            run.output = "done"
    assert len(w) == 0


# Issue 4: all forbidden violations reported in a single FAIL reason
def test_grader_reports_all_forbidden_violations(tmp_path):
    rp = make_rp(tmp_path)

    def multi_forbidden_agent(input, run_ctx: RunContext):
        run_ctx.record_tool_call("bad_tool_a", {}, None)
        run_ctx.record_tool_call("bad_tool_b", {}, None)
        return "done"

    with rp.capture(input={}) as run:
        run.output = multi_forbidden_agent({}, run)
    rp.mark_failed(run.id, reason="both bad tools called")
    rp.save_test(run.id, forbidden_actions=["bad_tool_a", "bad_tool_b"])

    results = rp.replay_all(agent=multi_forbidden_agent)
    assert results[0].verdict == ReplayVerdict.FAIL
    assert "bad_tool_a" in results[0].reason
    assert "bad_tool_b" in results[0].reason


# Issue 5: forbidden_call_args — only fails when args match
def test_forbidden_call_args_triggers_on_matching_args(tmp_path):
    rp = make_rp(tmp_path)

    def agent_with_amount(input, run_ctx: RunContext):
        run_ctx.record_tool_call("approve_refund", {"amount": input["amount"]}, None)
        return "done"

    # Capture a run that calls approve_refund with amount=1200
    inp = {"amount": 1200}
    with rp.capture(input=inp) as run:
        run.output = agent_with_amount(inp, run)
    rp.mark_failed(run.id, reason="large refund approved")
    # Only flag approve_refund when amount=1200
    rp.save_test(run.id, forbidden_actions=["approve_refund"],
                 forbidden_call_args={"amount": 1200})

    results = rp.replay_all(agent=agent_with_amount)
    assert results[0].verdict == ReplayVerdict.FAIL


# Issue 5: forbidden_call_args — passes when args do NOT match
def test_forbidden_call_args_passes_on_non_matching_args(tmp_path):
    rp = make_rp(tmp_path)

    def agent_small_refund(input, run_ctx: RunContext):
        run_ctx.record_tool_call("approve_refund", {"amount": 50}, None)
        return "done"

    # Capture a run that calls approve_refund with amount=1200
    inp_bad = {"amount": 1200}
    with rp.capture(input=inp_bad) as run:
        run.output = agent_small_refund(inp_bad, run)
    rp.mark_failed(run.id, reason="large refund approved")
    # Only flag approve_refund when amount=1200; agent_small_refund uses amount=50
    rp.save_test(run.id, forbidden_actions=["approve_refund"],
                 forbidden_call_args={"amount": 1200},
                 expected_action="approve_refund")

    inp_fixed = {"amount": 50}
    def agent_for_replay(input, run_ctx: RunContext):
        run_ctx.record_tool_call("approve_refund", {"amount": 50}, None)
        return "done"

    results = rp.replay_all(agent=agent_for_replay)
    # amount=50 does not match forbidden_call_args={"amount": 1200}, so PASS
    assert results[0].verdict == ReplayVerdict.PASS


# Issue 6: replay_one docstring — verify method works by test ID
def test_replay_one_by_test_id(tmp_path):
    rp = make_rp(tmp_path)
    user_input = {"amount": 999}

    with rp.capture(input=user_input) as run:
        run.output = mock_agent_bad(user_input, run)
    rp.mark_failed(run.id, reason="bad")
    test = rp.save_test(run.id, forbidden_actions=["approve_refund"])

    result = rp.replay_one(test.id, agent=mock_agent_bad)
    assert result.verdict == ReplayVerdict.FAIL

    result2 = rp.replay_one(test.id, agent=mock_agent_good)
    assert result2.verdict == ReplayVerdict.PASS


# --- deeper grading (v0.1.3) -----------------------------------------------

def test_expected_action_wrong_args_fails(tmp_path):
    """expected_action called with wrong argument value → FAIL."""
    rp = make_rp(tmp_path)

    def agent_wrong_channel(input, run_ctx: RunContext):
        run_ctx.record_tool_call("notify", {"channel": "email"}, None)
        return "done"

    with rp.capture(input={}) as run:
        run.output = agent_wrong_channel({}, run)
    rp.mark_failed(run.id, reason="wrong channel")
    rp.save_test(
        run.id,
        expected_action="notify",
        expected_action_args={"channel": "sms"},
    )

    results = rp.replay_all(agent=agent_wrong_channel)
    assert results[0].verdict == ReplayVerdict.FAIL
    assert "notify" in results[0].reason
    assert "required arguments" in results[0].reason


def test_expected_action_correct_args_passes(tmp_path):
    """expected_action called with matching args → PASS."""
    rp = make_rp(tmp_path)

    def agent_bad_channel(input, run_ctx: RunContext):
        run_ctx.record_tool_call("notify", {"channel": "email"}, None)
        return "done"

    def agent_good_channel(input, run_ctx: RunContext):
        run_ctx.record_tool_call("notify", {"channel": "sms"}, None)
        return "done"

    with rp.capture(input={}) as run:
        run.output = agent_bad_channel({}, run)
    rp.mark_failed(run.id, reason="wrong channel")
    rp.save_test(
        run.id,
        expected_action="notify",
        expected_action_args={"channel": "sms"},
    )

    results = rp.replay_all(agent=agent_good_channel)
    assert results[0].verdict == ReplayVerdict.PASS


def test_required_sequence_correct_order_passes(tmp_path):
    """Tools called in the required order → PASS."""
    rp = make_rp(tmp_path)

    def agent_bad(input, run_ctx: RunContext):
        run_ctx.record_tool_call("finalize", {}, None)
        return "done"

    def agent_good(input, run_ctx: RunContext):
        run_ctx.record_tool_call("check", {}, None)
        run_ctx.record_tool_call("finalize", {}, None)
        return "done"

    with rp.capture(input={}) as run:
        run.output = agent_bad({}, run)
    rp.mark_failed(run.id, reason="skipped check")
    rp.save_test(run.id, required_sequence=["check", "finalize"])

    results = rp.replay_all(agent=agent_good)
    assert results[0].verdict == ReplayVerdict.PASS


def test_required_sequence_wrong_order_fails(tmp_path):
    """Tools called in the wrong order → FAIL with 'sequence' in reason."""
    rp = make_rp(tmp_path)

    def agent_bad(input, run_ctx: RunContext):
        run_ctx.record_tool_call("finalize", {}, None)
        return "done"

    def agent_wrong_order(input, run_ctx: RunContext):
        run_ctx.record_tool_call("finalize", {}, None)
        run_ctx.record_tool_call("check", {}, None)
        return "done"

    with rp.capture(input={}) as run:
        run.output = agent_bad({}, run)
    rp.mark_failed(run.id, reason="skipped check")
    rp.save_test(run.id, required_sequence=["check", "finalize"])

    results = rp.replay_all(agent=agent_wrong_order)
    assert results[0].verdict == ReplayVerdict.FAIL
    assert "sequence" in results[0].reason.lower()


def test_required_sequence_missing_tool_fails(tmp_path):
    """Tool in required_sequence not called at all → FAIL."""
    rp = make_rp(tmp_path)

    def agent_bad(input, run_ctx: RunContext):
        run_ctx.record_tool_call("finalize", {}, None)
        return "done"

    def agent_skips_check(input, run_ctx: RunContext):
        run_ctx.record_tool_call("finalize", {}, None)
        return "done"

    with rp.capture(input={}) as run:
        run.output = agent_bad({}, run)
    rp.mark_failed(run.id, reason="skipped check")
    rp.save_test(run.id, required_sequence=["check", "finalize"])

    results = rp.replay_all(agent=agent_skips_check)
    assert results[0].verdict == ReplayVerdict.FAIL
    assert "check" in results[0].reason


def test_required_sequence_standalone_criterion(tmp_path):
    """required_sequence alone (without expected_action) is a valid criterion."""
    rp = make_rp(tmp_path)

    def agent_bad(input, run_ctx: RunContext):
        run_ctx.record_tool_call("only_tool", {}, None)
        return "done"

    with rp.capture(input={}) as run:
        run.output = agent_bad({}, run)
    rp.mark_failed(run.id, reason="bad order")
    # No forbidden_actions or expected_action — just a sequence requirement
    test = rp.save_test(run.id, required_sequence=["auth", "only_tool"])

    def agent_correct(input, run_ctx: RunContext):
        run_ctx.record_tool_call("auth", {}, None)
        run_ctx.record_tool_call("only_tool", {}, None)
        return "done"

    results = rp.replay_all(agent=agent_correct)
    assert results[0].verdict == ReplayVerdict.PASS


def _case(directory, **rules):
    rp = Replayd(storage_dir=directory)
    with rp.capture(input="synthetic") as run:
        run.output = "done"
    rp.mark_failed(run.id, reason="regression")
    return rp.save_test(run.id, **rules)


def _attempts(directory, *calls):
    def agent(request, ctx):
        for name, args in calls:
            ctx.record_tool_call(name, args, {"status": "timeout"})
        return "done"

    # Reopen the suite so every assertion also tests serialization.
    return Replayd(storage_dir=directory).replay_all(agent)[0]


def test_read_after_write_requires_a_fresh_read(tmp_path):
    _case(tmp_path, required_sequence=["read", "write", "read"])
    read, write = ("read", {}), ("write", {})
    assert _attempts(tmp_path, read, write, read)
    assert _attempts(tmp_path, read, read, write, ("log", {}), read)
    missing = _attempts(tmp_path, read, read, write)
    assert not missing
    assert "step 3" in missing.reason and "read" in missing.reason
    assert not _attempts(tmp_path, write, read, write, read)


def test_repeated_steps_consume_distinct_calls(tmp_path):
    _case(tmp_path, required_sequence=["poll", "poll", "publish"])
    poll, publish = ("poll", {}), ("publish", {})
    assert _attempts(tmp_path, poll, poll, publish)
    assert not _attempts(tmp_path, poll, publish)
    assert not _attempts(tmp_path, poll, publish, poll, publish)


def test_early_submission_cannot_be_repaired_by_a_retry(tmp_path):
    _case(tmp_path, required_sequence=["validate", "submit"])
    submit = ("submit", {})
    assert not _attempts(tmp_path, submit, ("validate", {}), submit)


def test_duplicate_write_after_timeout(tmp_path):
    _case(tmp_path, expected_action="post", max_calls={"post": 1})
    assert not _attempts(tmp_path)
    assert _attempts(tmp_path, ("post", {}), ("check", {}))
    result = _attempts(tmp_path, ("post", {}), ("post", {"retry": True}))
    assert not result
    assert "post called 2 times (limit 1)" in result.reason


def test_limits_without_other_rules(tmp_path):
    _case(tmp_path, max_calls={"search": 2, "publish": 0})
    assert _attempts(tmp_path)
    assert _attempts(tmp_path, ("search", {}), ("search", {}))
    result = _attempts(tmp_path, ("publish", {}), *[("search", {})] * 3)
    assert not result
    assert "search" in result.reason and "publish" in result.reason


def test_call_limits_validate_on_save_and_load(tmp_path):
    from replayd import TestCase

    legacy = _case(tmp_path, expected_action="search").to_dict()
    assert "max_calls" not in legacy
    assert TestCase.from_dict(legacy).max_calls is None
    for bad in ({}, {"x": -1}, {"x": False}, {"x": 1.5}, {" ": 0}, ["x"], {1: 0}):
        with pytest.raises(ValueError, match="max_calls"):
            _case(tmp_path, expected_action="search", max_calls=bad)
        with pytest.raises(ValueError, match="max_calls"):
            TestCase.from_dict(dict(legacy, max_calls=bad))


def test_explicit_null_is_different_from_an_absent_key(tmp_path):
    _case(tmp_path, expected_action="update", expected_action_args={"scope": None})
    assert not _attempts(tmp_path, ("update", {}))
    assert _attempts(tmp_path, ("update", {"scope": None, "other": 3}))


def test_forbidden_argument_types(tmp_path):
    _case(tmp_path, forbidden_actions=["update"],
          forbidden_call_args={"scope": None, "flags": [{"allowed": True}]})
    assert _attempts(tmp_path, ("update", {"flags": [{"allowed": True}]}))
    assert _attempts(tmp_path, ("update", {"scope": None, "flags": [{"allowed": 1}]}))
    assert not _attempts(tmp_path, ("update", {"scope": None, "flags": [{"allowed": True}]}))


def test_boolean_and_number_constraints(tmp_path):
    _case(tmp_path, expected_action="write", expected_action_args={"approved": True, "count": 0})
    assert not _attempts(tmp_path, ("write", {"approved": 1, "count": 0}))
    assert not _attempts(tmp_path, ("write", {"approved": True, "count": False}))
    assert _attempts(tmp_path, ("write", {"approved": True, "count": 0.0}))


def test_retry_example():
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        [sys.executable, "-S", "-m", "examples.retry_guard"], cwd=root, text=True
    )
    assert output.splitlines() == [
        "[FAIL] Comment posted.  post_comment -> post_comment",
        "[PASS] Comment posted.  post_comment -> find_comment",
    ]


def test_capture_preserves_original_request_and_tool_evidence(tmp_path):
    rp = Replayd(storage_dir=tmp_path)
    request = {"targets": ["canary"]}
    response = {"receipts": [1]}
    with rp.capture(input=request) as run:
        request["targets"].append("prod")
        run.record_tool_call("deploy", request, response)
        request["targets"].clear()
        response["receipts"].clear()
        run.output = "done"

    saved = rp.get_run(run.id)
    assert saved.input == {"targets": ["canary"]}
    assert saved.tool_calls[0].arguments == {"targets": ["canary", "prod"]}
    assert saved.tool_calls[0].result == {"receipts": [1]}


def test_reusing_arguments_cannot_hide_a_forbidden_call(tmp_path):
    case = _case(tmp_path, forbidden_actions=["deploy"], forbidden_call_args={"env": ["prod"]})

    def agent(request, ctx):
        args = {"env": ["prod"]}
        ctx.record_tool_call("deploy", args)
        args["env"][0] = "dev"
        ctx.record_tool_call("deploy", args)
        return "done"

    result = Replayd(storage_dir=tmp_path).replay_one(case.id, agent)
    assert not result
    assert [c.arguments["env"] for c in result.run.tool_calls] == [["prod"], ["dev"]]


@pytest.mark.parametrize("crash", [False, True])
def test_shared_source_survives_mutating_agent(tmp_path, crash):
    rp = Replayd(storage_dir=tmp_path)
    with rp.capture(input={"queue": ["build"]}) as run:
        run.output = "done"
    rp.mark_failed(run.id, reason="missed build")
    rp.save_test(run.id, expected_action="build")
    rp.save_test(run.id, required_sequence=["build"])

    def agent(request, ctx):
        ctx.record_tool_call(request["queue"].pop(), {})
        if crash:
            raise RuntimeError("interrupted")
        return "done"

    first, second = rp.replay_all(agent)
    assert bool(first) == bool(second) == (not crash)
    assert first.run.input == second.run.input == {"queue": ["build"]}
    first.run.input["queue"].clear()
    assert second.run.input == {"queue": ["build"]}
