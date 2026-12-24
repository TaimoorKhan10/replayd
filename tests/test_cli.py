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
