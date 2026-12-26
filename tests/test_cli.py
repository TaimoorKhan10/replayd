"""
Tests for the replayd CLI (replayd/cli.py).

Each test that needs an importable agent module writes a .py file into
tmp_path and prepends that directory to sys.path via monkeypatch. Unique
module names per test prevent sys.modules caching conflicts.
"""

from __future__ import annotations

import json
import sys
import pytest

from replayd import Replayd, __version__
from replayd.cli import main


# ---------------------------------------------------------------------------
# --version
# ---------------------------------------------------------------------------

def test_version_exits_0(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    captured = capsys.readouterr()
    assert __version__ in captured.out


# ---------------------------------------------------------------------------
# replayd run
# ---------------------------------------------------------------------------

def _make_agent_file(tmp_path, module_name: str, body: str) -> None:
    (tmp_path / f"{module_name}.py").write_text(body, encoding="utf-8")


def _setup_failing_test(rp: Replayd) -> None:
    """Save one test whose forbidden action is 'bad_tool'."""
    def agent_bad(inp, run_ctx):
        run_ctx.record_tool_call("bad_tool", {}, None)
        return "bad"

    with rp.capture(input="x") as run:
        run.output = agent_bad("x", run)
    rp.mark_failed(run.id, reason="called bad_tool")
    rp.save_test(run.id, forbidden_actions=["bad_tool"])


def test_run_exits_0_when_all_pass(tmp_path, monkeypatch):
    storage = tmp_path / ".replayd"
    rp = Replayd(storage_dir=storage)
    _setup_failing_test(rp)

    # Agent that does NOT call bad_tool — test should pass
    _make_agent_file(tmp_path, "agent_pass_a", "def agent(inp, run_ctx):\n    return 'ok'\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "agent_pass_a", raising=False)

    with pytest.raises(SystemExit) as exc:
        main(["run", "--agent", "agent_pass_a:agent", "--storage", str(storage)])
    assert exc.value.code == 0


def test_run_exits_1_when_any_fail(tmp_path, monkeypatch):
    storage = tmp_path / ".replayd"
    rp = Replayd(storage_dir=storage)
    _setup_failing_test(rp)

    # Agent that calls bad_tool — test should fail
    _make_agent_file(
        tmp_path,
        "agent_fail_b",
        "def agent(inp, run_ctx):\n"
        "    run_ctx.record_tool_call('bad_tool', {}, None)\n"
        "    return 'bad'\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "agent_fail_b", raising=False)

    with pytest.raises(SystemExit) as exc:
        main(["run", "--agent", "agent_fail_b:agent", "--storage", str(storage)])
    assert exc.value.code == 1


def test_run_exits_0_when_no_tests(tmp_path, monkeypatch):
    storage = tmp_path / ".replayd"
    # Storage dir with no tests
    (storage / "runs").mkdir(parents=True)
    (storage / "tests").mkdir(parents=True)

    _make_agent_file(tmp_path, "agent_noop_c", "def agent(inp, run_ctx):\n    return None\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "agent_noop_c", raising=False)

    with pytest.raises(SystemExit) as exc:
        main(["run", "--agent", "agent_noop_c:agent", "--storage", str(storage)])
    assert exc.value.code == 0


def test_run_bad_agent_spec_exits_2(tmp_path):
    """Missing colon in --agent should exit 2 without crashing."""
    with pytest.raises(SystemExit) as exc:
        main(["run", "--agent", "no_colon_here", "--storage", str(tmp_path)])
    assert exc.value.code == 2


def test_run_import_error_exits_2(tmp_path):
    """Nonexistent module in --agent should exit 2 with a readable message."""
    with pytest.raises(SystemExit) as exc:
        main(["run", "--agent", "nonexistent_xyz_module:fn", "--storage", str(tmp_path)])
    assert exc.value.code == 2


def test_run_output_shows_pass_and_fail(tmp_path, monkeypatch, capsys):
    storage = tmp_path / ".replayd"
    rp = Replayd(storage_dir=storage)
    _setup_failing_test(rp)

    _make_agent_file(tmp_path, "agent_pass_d", "def agent(inp, run_ctx):\n    return 'ok'\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "agent_pass_d", raising=False)

    with pytest.raises(SystemExit):
        main(["run", "--agent", "agent_pass_d:agent", "--storage", str(storage)])

    out = capsys.readouterr().out
    assert "[PASS]" in out


def test_strict_run_fails_on_empty_suite(tmp_path, monkeypatch):
    _make_agent_file(tmp_path, "strict_agent", "def agent(inp, ctx): return 'ok'\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main(["run", "--agent", "strict_agent:agent", "--storage", str(tmp_path),
              "--fail-on-empty"])
    assert exc.value.code == 1


def test_missing_source_run_is_an_input_error(tmp_path, monkeypatch, capsys):
    _make_agent_file(tmp_path, "orphan_agent", "def agent(inp, ctx): return 'ok'\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    _setup_failing_test(Replayd(storage_dir=tmp_path))
    for path in (tmp_path / "runs").glob("*.json"):
        path.unlink()
    with pytest.raises(SystemExit) as exc:
        main(["run", "--agent", "orphan_agent:agent", "--storage", str(tmp_path)])
    assert exc.value.code == 2
    assert "missing source run" in capsys.readouterr().err


def test_diff_demo_does_not_create_storage(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main(["diff", "--demo"])
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert "- check_policy" in output
    assert "~ issue_refund" in output and "/amount" in output
    assert "+ send_receipt" in output
    assert not list(tmp_path.iterdir())


def test_diff_ci_output_omits_values(tmp_path, capsys):
    paths = [tmp_path / "before.json", tmp_path / "after.json"]
    for path, secret in zip(paths, ["old-private", "new-private"]):
        call = {"name": "send", "arguments": {"in/box": [{"~to": secret}]}}
        path.write_text(json.dumps({"tool_calls": [call], "output": secret}))
    with pytest.raises(SystemExit) as exc:
        main(["diff", *map(str, paths), "--json", "--fail-on-change"])
    assert exc.value.code == 1
    output = capsys.readouterr().out
    assert "private" not in output
    assert json.loads(output)["changes"] == [
        {"kind": "changed", "tool": "send", "before": 1, "after": 1,
         "paths": ["/in~1box/0/~0to"]}
    ]


def test_diff_same_calls_across_formats():
    from replayd.diff import parse_trace

    expected = parse_trace('{"tool_calls":[{"name":"find","arguments":{"id":7}}]}')
    chat = {"type": "function", "function": {"name": "find", "arguments": '{"id":7}'}}
    assert parse_trace(json.dumps({"tool_calls": [chat]})) == expected
    block = {"type": "tool_use", "name": "find", "input": {"id": 7}}
    assert parse_trace(json.dumps({"role": "assistant", "content": [block]})) == expected
    assert parse_trace('{"tool_calls":[{"name":"find","input":{"id":7}}]}') == expected


def test_diff_duplicate_order_and_types():
    from replayd.diff import Call, compare

    a, b = Call("lookup", {"key": True}), Call("pay", {})
    assert compare([a, b], [a, a, b])["changes"] == [
        {"kind": "added", "tool": "lookup", "after": 1}
    ]
    assert compare([a, b], [b, a])["changes"]
    assert compare([a], [Call("lookup", {"key": 1})])["changes"][0]["paths"] == ["/key"]
    assert compare([a], [a])["changes"] == []


@pytest.mark.parametrize("invalid", [
    '{}', '{"tool_calls":null}', '{"tool_calls":[{"name":"pay"}]}',
    '{"tool_calls":[{"function":{"name":"pay","arguments":"oops"}}]}',
    '{"tool_calls":[],"tool_calls":[]}', '{"tool_calls":[true]}',
    '{"role":"assistant","content":[{"type":"unknown"}]}',
])
def test_diff_malformed_input_never_passes(invalid, tmp_path):
    path = tmp_path / "trace.json"
    path.write_text(invalid)
    with pytest.raises(SystemExit) as exc:
        main(["diff", str(path), str(path)])
    assert exc.value.code == 2


def test_validate_empty_does_not_create_storage(tmp_path, capsys):
    missing = tmp_path / "missing"
    with pytest.raises(SystemExit) as exc:
        main(["validate", "--storage", str(missing)])
    assert exc.value.code == 1
    assert "0 cases" in capsys.readouterr().out
    assert not missing.exists()


def test_validate_shared_run_ignores_unrelated_data(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    rp = Replayd()
    _setup_failing_test(rp)
    rp.save_test(rp.list_tests()[0].run_id, grader_prompt="private-prompt")
    # A run without a referencing test is outside the suite.
    (tmp_path / ".replayd/runs/other.json").write_text("invalid", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["validate"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == "Validated 2 cases from 1 distinct source runs.\n"


@pytest.mark.parametrize("change", [
    {"forbidden_actions": "bad_tool"},
    {"forbidden_actions": []},
    {"forbidden_actions": [None]},
    {"required_sequence": "first"},
    {"expected_action": 42},
    {"expected_action_args": []},
    {"forbidden_call_args": "private-value"},
    {"grader_prompt": True},
    {"max_calls": {"bad_tool": False}},
    {"run_id": "../other"},
])
def test_validate_invalid_rule_is_an_input_error(change, tmp_path, capsys):
    _setup_failing_test(Replayd(storage_dir=tmp_path))
    path = next((tmp_path / "tests").glob("*.json"))
    case = json.loads(path.read_bytes())
    case.update(change, failure_reason="private-value")
    path.write_text(json.dumps(case), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["validate", "--storage", str(tmp_path)])
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert "case 1" in output.err
    assert "private-value" not in output.out + output.err


@pytest.mark.parametrize("defect", ["missing", "wrong-id", "duplicate-key", "bad-call", "no-rule"])
def test_cli_checks_entire_suite_before_agent_import(defect, tmp_path, monkeypatch, capsys):
    rp = Replayd(storage_dir=tmp_path)
    _setup_failing_test(rp)
    _setup_failing_test(rp)
    second = sorted((tmp_path / "tests").glob("*.json"))[1]
    case = json.loads(second.read_bytes())
    source = tmp_path / "runs" / (case["run_id"] + ".json")
    if defect == "missing":
        source.unlink()
    elif defect == "duplicate-key":
        source.write_text('{"id":"private-value",' + source.read_text(encoding="utf-8")[1:],
                          encoding="utf-8")
    elif defect == "no-rule":
        second.write_text(json.dumps(dict(case, forbidden_actions=[])), encoding="utf-8")
    else:
        run = json.loads(source.read_bytes())
        if defect == "wrong-id":
            run["id"] = "private-value"
        else:
            run["tool_calls"][0]["arguments"] = "private-value"
        source.write_text(json.dumps(run), encoding="utf-8")
    monkeypatch.setattr("replayd.cli._import_agent", lambda _: pytest.fail("imported agent"))
    with pytest.raises(SystemExit) as exc:
        main(["run", "--storage", str(tmp_path), "--agent", "unused:agent"])
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert "case 2" in output.err
    assert "private-value" not in output.out + output.err


def test_run_uses_checked_snapshot_and_isolates_shared_inputs(tmp_path, monkeypatch):
    rp = Replayd(storage_dir=tmp_path)
    with rp.capture(input={"tasks": ["review"]}) as run:
        run.output = "duplicate"
    rp.mark_failed(run.id, reason="duplicate")
    rp.save_test(run.id, max_calls={"post": 1})
    rp.save_test(run.id, forbidden_actions=["post"])
    seen = []

    def agent(inp, ctx):
        seen.append(inp["tasks"].pop())

    def load_agent(_):
        (tmp_path / "runs" / (run.id + ".json")).unlink()
        return agent

    monkeypatch.setattr("replayd.cli._import_agent", load_agent)
    with pytest.raises(SystemExit) as exc:
        main(["run", "--storage", str(tmp_path), "--agent", "example:agent"])
    assert exc.value.code == 0
    assert seen == ["review", "review"]
