"""The Runtime's sleep seam: ``Sleeper`` and the default wall-clock ``default_sleep``.

Every timer is committed state (``runtime.timers.scheduler``); this module only names how a
component waits, so the demo can swap in its director-controlled clock and tests a fast one.
"""

import asyncio
from collections.abc import Awaitable, Callable

Sleeper = Callable[[float], Awaitable[None]]
"""Wait ``seconds`` and then return (``asyncio.sleep`` by default)."""


async def default_sleep(seconds: float) -> None:
    """Default sleeper: ``asyncio.sleep``."""
    await asyncio.sleep(seconds)
