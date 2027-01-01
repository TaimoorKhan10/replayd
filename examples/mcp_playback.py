"""Run the packaged MCP example from a checkout with temporary recordings."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from replayd.mcp_demo import exercise, generate, publish_build

__all__ = ["exercise", "main", "publish_build"]


async def main():
    with TemporaryDirectory() as folder:
        await generate(Path(folder) / "mcp")
    print("MCP: retry and validated runs each wrote once, zero playback calls.")


if __name__ == "__main__":
    asyncio.run(main())
