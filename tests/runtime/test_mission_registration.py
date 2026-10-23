"""The doorbell's registration half: a wake-only hint, and where the Runtime composes it.

The pass itself is covered where it lives (``tests/core/facade/test_mission_inputs.py``) and end to
end from the doorbell (``tests/runtime/test_mission_story_ci.py``). What is left is the seam: the
signal carries no content and never blocks, and a Runtime that does not speak the mission protocol
composes no registrar at all (handoff 2026-10-22 §14.1, §14.2).
"""

import asyncio
from pathlib import Path

import pytest

from ppma.runtime.mission_registration import MissionRegistration
from ppma_contracts.envelope import Message
from tests.runtime import helpers

SPACE = "me"


def _event() -> Message:
    """One recorded app event, as the doorbell hands it to a mission consumer."""
    return helpers.event(SPACE, "code.ci_finished", app="code", payload={"repo": "A"})


@pytest.mark.anyio
async def test_the_hint_only_wakes_the_scan_and_is_consumed_once() -> None:
    """``ingest_recorded`` is synchronous and content-free; the wait is edge-triggered."""
    registrar = MissionRegistration()
    assert not asyncio.iscoroutinefunction(registrar.ingest_recorded), "never awaits the doorbell"

    waiting = asyncio.get_running_loop().create_task(registrar.wait_for_wake())
    for _ in range(10):
        await asyncio.sleep(0)
    assert not waiting.done(), "nothing has been recorded yet"

    registrar.ingest_recorded(SPACE, _event(), 7)
    await asyncio.wait_for(waiting, timeout=1.0)
    assert registrar.woken == 1

    again = asyncio.get_running_loop().create_task(registrar.wait_for_wake())
    for _ in range(10):
        await asyncio.sleep(0)
    assert not again.done(), "the consumed wake does not fire the next wait"
    again.cancel()


@pytest.mark.anyio
async def test_a_wake_before_the_first_wait_is_remembered() -> None:
    """The event exists from construction, so a recording made before any wait is not lost.

    The drain attempts what a restart owed and only then waits, so a message recorded inside that
    window has to wake it: with an event created on the first wait, that recording would be dropped
    and the pass would sleep through the events it announced.
    """
    registrar = MissionRegistration()

    registrar.ingest_recorded(SPACE, _event(), 3)

    await asyncio.wait_for(registrar.wait_for_wake(), timeout=1.0)
    assert registrar.woken == 1


def test_a_runtime_without_a_mission_committer_composes_no_registrar(tmp_path: Path) -> None:
    """The pass is composed where missions are; other Runtimes pay nothing for it.

    The bootstrap always passes the committer, so the pass runs in production. A Runtime built
    without one speaks no mission protocol: there is no route for it to scan, and starting a drain
    that read every space on every recorded message would be work with nothing behind it.
    """
    plain = helpers.build_runtime(tmp_path, missions=False)
    assert plain.runtime.mission_registration is None

    composed = helpers.build_runtime(tmp_path / "missions")
    assert composed.runtime.mission_registration is not None
