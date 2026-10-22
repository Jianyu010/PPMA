"""The deterministic stream rule: a reconnect retires what a disconnect surfaced (#603).

A confirmed outage and its recovery go through ordinary memory intake, so the entry that says
"<app> command stream disconnected" is the model's, created when the disconnect event was
ingested. Whether it still holds is not the model's to judge: the stream state is PPMA's own
trusted observation. When a disconnect's intake runs, the rule records the entries that event
created (they carry its evidence) under ``outages/<app>``; when an ``ok`` for the same app is
ingested — a reconnect, initial or not, in the same run or a later one — the rule retires those
still-active entries as the Core actor, with the reconnect event as provenance. A disconnect
handled after its reconnect (a fast wake's continuation, a refusal re-read) never records: the
stream record the ok committed already says the stream is back, so the rule retires the new
entries at once. Both changes ride the proposal the facade commits (AGENTS.md invariant 3):
nothing here writes storage or deletes rows.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from ppma.core.decisions import Delta
from ppma.core.ingestor.applying import core_actor
from ppma.core.ingestor.surfaces import Surfaces
from ppma.core.liveness import stream_status
from ppma.core.records import outage_key, stream_key
from ppma.core.surface.primitives import Actor, SurfaceError, retire
from ppma.storage.ports.read import StateReader, StateRecord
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


def _named_by(record: Mapping[str, Any] | None) -> list[str]:
    """The entry ids an outage record names; a foreign shape is skipped, never fatal."""
    entries = record.get("entries") if record is not None else None
    if not isinstance(entries, list):
        return []
    return [entry_id for entry_id in entries if isinstance(entry_id, str)]


def _still_active(surfaces: Surfaces, entry_ids: Iterable[str]) -> list[str]:
    """Those of ``entry_ids`` still active on the working copy, in id order."""
    return sorted(
        entry_id
        for entry_id in entry_ids
        if (entry := surfaces.entries.get(entry_id)) is not None and entry.active
    )


def _stream_back(stream: StateRecord | None, disconnected_at: datetime) -> bool:
    """True when the committed stream record says ``ok`` from after ``disconnected_at``: this
    disconnect is being handled after its reconnect already committed, so no later ``ok``
    event will come to retire what it shapes."""
    if stream is None or stream.value.get("state") != "ok":
        return False
    since = stream.value.get("since")
    if not isinstance(since, str):
        return False
    try:
        return datetime.fromisoformat(since) > disconnected_at
    except (TypeError, ValueError):  # a malformed or naive stored ``since`` is not later
        return False


def _newer_outage(record: Mapping[str, Any], ok_since: datetime) -> bool:
    """True when the outage ``record`` began after this ``ok``: the ``ok`` is handled late (a
    refused event re-read, a lane retry) and must not retire a newer outage's entries. A record
    without a readable ``since`` is not newer (#603 review F1)."""
    since = record.get("since")
    if not isinstance(since, str):
        return False
    try:
        return datetime.fromisoformat(since) > ok_since
    except (TypeError, ValueError):  # a malformed or naive stored ``since`` is not later
        return False


def _retire_entries(
    surfaces: Surfaces,
    actor: Actor,
    entry_ids: Iterable[str],
    *,
    reason: str,
    note: str,
    lines: list[str],
) -> None:
    """Retire the still-active of ``entry_ids`` as the Core actor; each retirement is noted,
    and a primitive that refuses names the entry instead of failing the run."""
    retired: list[str] = []
    for entry_id in entry_ids:
        entry = surfaces.entries.get(entry_id)
        if entry is None or not entry.active:
            continue
        try:
            retire(surfaces.entries, actor, entry_id, reason)
        except SurfaceError as exc:
            lines.append(f"{note}: could not retire {entry_id}: {exc}")
            continue
        retired.append(entry_id)
    if retired:
        lines.append(f"{note}: retired {', '.join(retired)}: {reason}")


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
    One run can hold a disconnect and its reconnect (a burst, #859), so the records this run
    builds are kept per app and consulted before committed state: the reconnect then retires
    what the disconnect shaped in the same commit. A disconnect after its reconnect retires
    its entries at once and records nothing. Idempotent under a re-apply: the record is
    rebuilt from the working copy as it then stands, and an entry already retired is left
    alone.
    """
    lines: list[str] = []
    records: dict[str, dict[str, Any]] = {}
    for message in events:
        status = stream_status(message)
        if status is None:
            continue
        if status.state == "disconnected":
            shaped = _shaped_by_disconnect(surfaces, message.id)
            prior: Mapping[str, Any] | None = records.get(status.app)
            if prior is None:
                stored = await state.get(space, outage_key(status.app))
                prior = stored.value if stored is not None else None
            # A repeat disconnect inherits: what the record still names and is still active
            # rides the new record, or a later ok could never retire it.
            inherited = _still_active(surfaces, _named_by(prior))
            if not shaped and not inherited:
                continue
            stream = await state.get(space, stream_key(status.app))
            if _stream_back(stream, status.since):
                # Handled after its reconnect: what it shaped goes at once; the record, and
                # what it already names, is the reconnect's to settle.
                _retire_entries(
                    surfaces,
                    core_actor(message.id, at=now),
                    shaped,
                    reason=f"{status.app}'s command stream reconnected",
                    note="stream already ok",
                    lines=lines,
                )
                continue
            # The record's start is the latest outage's: a repeat disconnect moves it forward
            # even when it only reinforced the entry (review F6), and an older disconnect
            # handled late keeps the newer start and event (review F3). Either way, a late
            # ``ok`` from between two outages fails ``_newer_outage`` and retires nothing.
            start: Mapping[str, Any] = (
                prior
                if prior is not None and _newer_outage(prior, status.since)
                else {"event": message.id, "since": status.since.isoformat()}
            )
            records[status.app] = {
                "app": status.app,
                "event": start.get("event", message.id),
                "since": start["since"],
                "entries": sorted({*shaped, *inherited}),
            }
            held = ", ".join(shaped or inherited)
            lines.append(f"stream outage: {held} holds {status.app}'s disconnect")
            continue
        record: Mapping[str, Any] | None = records.get(status.app)
        if record is None:
            stored = await state.get(space, outage_key(status.app))
            record = stored.value if stored is not None else None
        if record is None or _newer_outage(record, status.since):
            continue
        _retire_entries(
            surfaces,
            core_actor(message.id, at=now),
            _named_by(record),
            reason=f"{status.app}'s command stream reconnected",
            note="stream reconnect",
            lines=lines,
        )
    deltas = tuple(Delta(outage_key(app), records[app]) for app in sorted(records))
    return lines, deltas
