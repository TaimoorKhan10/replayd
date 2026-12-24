"""A real Agents SDK runner with scripted model turns and isolated tool playback."""
import asyncio

from agents import Agent, RunConfig, Runner, function_tool
from agents.exceptions import UserError
from agents.testing import ScriptedModel, assistant_message, function_call

from replayd.boundary import boundary
from replayd.flight import Flight, Mismatch, Playback


async def exercise(io, effects, build):
    @function_tool(failure_error_function=None)
    @boundary(io)
    async def publish_preview(build_id: int) -> str:
        """Publish one build to an in-memory preview environment."""
        effects.append(build_id)
        return f"preview-{build_id}"

    model = ScriptedModel([
        [function_call("publish_preview", {"build_id": build}, call_id="publish_01")],
        [assistant_message("Preview available.")],
    ])
    agent = Agent(name="Preview publisher", model=model, tools=[publish_preview])
    result = await Runner.run(agent, "Publish the preview.", max_turns=2,
                              run_config=RunConfig(tracing_disabled=True))
    model.assert_complete()
    # Check what actually reached the second model turn, not just fixed final text.
    outputs = [item["output"] for item in model.last_call.input
               if item.get("type") == "function_call_output"]
    if outputs != [f"preview-{build}"]:
        raise AssertionError("missing or incorrect tool output")
    return result.final_output


async def main():
    tape, effects = Flight(), []
    original = await exercise(tape, effects, 17)
    if effects != [17]:
        raise AssertionError("expected one initial write")
    snapshot = tape.snapshot()
    if len(snapshot["calls"]) != 1:
        raise AssertionError("missing boundary")
    effects.clear()
    with Playback(snapshot) as offline:
        replayed = await exercise(offline, effects, 17)
    if original != replayed or effects:
        raise AssertionError("playback changed the result or invoked the handler")
    try:
        await exercise(Playback(snapshot), effects, 18)
    except UserError as exc:
        # The SDK wraps tool errors and preserves the original cause.
        if not isinstance(exc.__cause__, Mismatch):
            raise
    else:
        raise AssertionError("changed arguments must abort")
    if effects:
        raise AssertionError("divergent run touched the preview")
    print("Captured build 17. Replayed with zero writes. Blocked build 18.")


if __name__ == "__main__":
    asyncio.run(main())
