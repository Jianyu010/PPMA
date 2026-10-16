"""ADR-0011 end to end: a command's deadline passing turns into a silence label.

The committed expiry timer (Core) and the scheduler (Runtime) must meet: this proves they do.
"""

from datetime import timedelta
from pathlib import Path

import anyio
import pytest

from ppma.core import records
from ppma.core.expiry import ExpiryPolicy
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import COMMAND_OUTCOME, UI_NOTIFY
from tests.runtime import helpers

_SPACE = "silence"


async def _issue_notify(built: helpers.Built) -> str:
    """Register `notes`, send a request, and return the id of the `ui.notify` command."""
    await built.core.register_manifest(
        AppManifest(app="notes", version="1.0.0", display_name="Notes")
    )
    stream = built.runtime.delivery.stream(_SPACE, "notes")
    request = helpers.event(_SPACE, "user.request", payload={"text": "remind me"})
    await built.runtime.doorbell.ingest(_SPACE, MessageBatch(messages=[request]))
    entries = await helpers.collect_until(stream, lambda entry: entry.message.type == UI_NOTIFY)
    return entries[-1].message.id


async def _label(built: helpers.Built, command_id: str) -> dict[str, object]:
    """Wait for the command's calibration label (bounded by fail_after)."""
    with anyio.fail_after(5.0):
        while (record := await built.state.get(_SPACE, records.label_key(command_id))) is None:
            await anyio.sleep(0.01)
    return dict(record.value)


def _quick(tmp_path: Path, ttl_ms: int = 50) -> helpers.Built:
    return helpers.build_runtime(
        tmp_path,
        expiry=ExpiryPolicy(
            per_type={}, default=timedelta(milliseconds=ttl_ms), grace=timedelta(milliseconds=10)
        ),
    )


@pytest.mark.anyio
async def test_no_outcome_by_the_deadline_is_recorded_as_app_silence(tmp_path: Path) -> None:
    built = _quick(tmp_path)
    await built.runtime.start()
    try:
        command_id = await _issue_notify(built)
        label = await _label(built, command_id)
        assert label["status"] == "no_outcome"
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_dismissed_outcome_discards_the_expiry_timer_and_keeps_the_label(
    tmp_path: Path,
) -> None:
    # A longer deadline so the outcome is recorded before the timer fires.
    built = _quick(tmp_path, ttl_ms=300)
    await built.runtime.start()
    try:
        command_id = await _issue_notify(built)
        outcome = Message(
            id=new_ulid(),
            kind=Kind.EVENT,
            type=COMMAND_OUTCOME,
            space=_SPACE,
            source=Source(app="notes", app_version="1.0.0"),
            occurred_at=helpers.event(_SPACE, "notes.x").occurred_at,
            causation_id=command_id,
            payload={"status": "dismissed", "path": "asked"},
        )
        await built.runtime.doorbell.ingest(_SPACE, MessageBatch(messages=[outcome]))
        assert (await _label(built, command_id))["status"] == "dismissed"
        # The outcome settles the command: its committed expiry timer is discarded in the same
        # commit, so it never fires and can never overwrite the user's dismissal.
        timer_key = f"scheduler/timers/expiry:{command_id}"
        with anyio.fail_after(5.0):
            while (record := await built.state.get(_SPACE, timer_key)) is None or record.value[
                "status"
            ] != "discarded":
                await anyio.sleep(0.01)
        await anyio.sleep(0.4)  # past the deadline and the grace
        assert (await _label(built, command_id))["status"] == "dismissed"
        assert not any(
            r.value.get("trigger") == f"timer:expiry:{command_id}"
            for r in await built.state.list(_SPACE, prefix="decisions/")
        )
    finally:
        await built.runtime.stop()
