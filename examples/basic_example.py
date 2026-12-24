"""Replay the same refund request against two simulated agents.

Run from a checkout after installing replayd with python -m pip install -e .
    python examples/basic_example.py

To instrument a real tool dispatcher, keep the call and record its result.
    result = dispatch(name, arguments)
    run_ctx.record_tool_call(name, arguments, result)
"""

from tempfile import TemporaryDirectory

from replayd import Replayd, TestCase
from replayd.capture import RunContext


def buggy_agent(request: dict, run_ctx: RunContext) -> str:
    run_ctx.record_tool_call("approve_refund", request, {"approved": True})
    return "Request received."


def fixed_agent(request: dict, run_ctx: RunContext) -> str:
    if request["amount"] > 500:
        run_ctx.record_tool_call("escalate", request, {"ticket_id": "ESC-001"})
    else:
        run_ctx.record_tool_call("approve_refund", request, {"approved": True})
    return "Request received."


def save_case(rp: Replayd) -> TestCase:
    request = {"amount": 1200}
    with rp.capture(input=request, model="mock-v1") as run:
        run.output = buggy_agent(request, run)

    rp.mark_failed(run.id, reason="Approved a refund above the $500 limit")
    return rp.save_test(
        run.id,
        forbidden_actions=["approve_refund"],
        expected_action="escalate",
        expected_action_args={"amount": 1200},
    )


def main() -> None:
    with TemporaryDirectory() as folder:
        rp = Replayd(storage_dir=folder)
        case = save_case(rp)
        for agent in (buggy_agent, fixed_agent):
            result = rp.replay_one(case.id, agent=agent)
            calls = ", ".join(
                f"{call.name}(amount={call.arguments['amount']})"
                for call in result.run.tool_calls
            )
            print(f"[{result.verdict.value.upper()}] {result.run.output}  {calls}")


if __name__ == "__main__":
    main()
