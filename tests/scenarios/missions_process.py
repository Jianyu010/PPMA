"""Child service deliberately killed by the Missions crash/restart cadence case."""

import asyncio
import json
import sys
from pathlib import Path

from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness, _agent, _start


async def run(root: Path) -> None:
    """Publish readiness only after a real managed attempt reaches committed RUNNING."""
    async with v0.v0_backend(root, _agent()) as app:
        task = await _start(app, ControlledHarness())
        (root / "ready.json").write_text(json.dumps(task), encoding="utf-8")
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1])))
