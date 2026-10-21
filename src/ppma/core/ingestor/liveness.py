"""The deterministic stream rule: a reconnect retires what a disconnect surfaced (#603).

A confirmed outage and its recovery go through ordinary memory intake, so the entry that says
"<app> command stream disconnected" is the model's, created when the disconnect event was
ingested. Whether it still holds is not the model's to judge: the stream state is PPMA's own
trusted observation. When a disconnect's intake runs, the rule records the entries that event
created (they carry its evidence) under ``streams/outages/<app>``; when an ``ok`` for the same
app is ingested — a reconnect, initial or not — the rule retires those still-active entries as
the Core actor, with the reconnect event as provenance. Both changes ride the proposal the
facade commits (AGENTS.md invariant 3): nothing here writes storage or deletes rows.
"""

from collections.abc import Sequence
from datetime import datetime

from ppma.core.decisions import Delta
from ppma.core.ingestor.applying import core_actor
from ppma.core.ingestor.surfaces import Surfaces
from ppma.core.liveness import stream_status
from ppma.core.records import outage_key
from ppma.core.surface.primitives import SurfaceError, retire
from ppma.storage.ports.read import StateReader
from ppma_contracts.envelope import Message


def _shaped_by_disconnect(surfaces: Surfaces, event_id: str) -> list[str]:
    """The entries this run created with ``event_id``'s evidence, in id order.

    Only entries the run itself created: an outage is a state of its own, so a pre-existing
    entry the model merely reinforced with its evidence keeps the model's judgment.
    """
    return sorted(
        entry.entry_id
        for entry_id, entry in surfaces.entries.items()
        if entry_id not in surfaces.before
        and entry.active
        and any(replica.event_id == event_id for replica in entry.evidence)
    )


async def apply_stream_liveness(
    state: StateReader,
    space: str,
    events: Sequence[Message],
    surfaces: Surfaces,
    *,
    now: datetime,
) -> tuple[list[str], tuple[Delta, ...]]:
    """The stream rule over one run's events: record a disconnect's entries, retire on recovery.

    Returns the rule's rationale lines and its record deltas, for the proposal the run builds.
    Idempotent under a re-apply: the record is rebuilt from the working copy as it then stands,
    and an entry already retired is left alone.
    """
    lines: list[str] = []
    deltas: tuple[Delta, ...] = ()
    for message in events:
        status = stream_status(message)
        if status is None:
            continue
        if status.state == "disconnected":
            shaped = _shaped_by_disconnect(surfaces, message.id)
            if shaped:
                deltas = (
                    Delta(
                        outage_key(status.app),
                        {
                            "app": status.app,
                            "event": message.id,
                            "since": status.since.isoformat(),
                            "entries": shaped,
                        },
                    ),
                )
                lines.append(f"stream outage: {', '.join(shaped)} holds {status.app}'s disconnect")
            continue
        record = await state.get(space, outage_key(status.app))
        if record is None:
            continue
        actor = core_actor(message.id, at=now)
        retired: list[str] = []
        for entry_id in record.value.get("entries", ()):
            if not isinstance(entry_id, str):
                continue
            entry = surfaces.entries.get(entry_id)
            if entry is None or not entry.active:
                continue
            reason = f"{status.app}'s command stream reconnected"
            try:
                retire(surfaces.entries, actor, entry_id, reason)
            except SurfaceError as exc:
                lines.append(f"stream reconnect: could not retire {entry_id}: {exc}")
                continue
            retired.append(entry_id)
        if retired:
            lines.append(
                f"stream reconnect: retired {', '.join(retired)}: "
                f"{status.app}'s command stream is ok again"
            )
    return lines, deltas
