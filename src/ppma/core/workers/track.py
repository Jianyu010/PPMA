"""The space's layered delta track (ADR-0041 point 3).

Every commit that changes the external surface while a Worker is live appends one delta to the
track: the change-stating text ``surface/delta.py`` renders, keyed to the commit's version, with
the sources of the entries it describes (copied-content provenance, #448; rule 13 resolves their
labels per ask, as it does for every other source). The Committer adds what :func:`track_deltas`
returns to the same state commit as the change itself, so the track and the state never disagree.

With no live Worker nothing is written: a new Worker's base is rendered at creation, with the
current version as its watermark. A delta is pruned once every live Worker's watermark is past it.
"""

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from ppma.core.decisions import Delta
from ppma.core.history import ENTRIES
from ppma.core.surface.delta import EntryDelta, entry_delta, render_delta
from ppma.core.surface.entry import Entry, EventSource
from ppma.core.surface.render import DEFAULT_THRESHOLD
from ppma.core.workers.keys import (
    LIVE_PREFIX,
    TRACK_PREFIX,
    parse_worker,
    track_key,
    track_sequence,
)
from ppma.storage.ports.read import StateReader

logger = logging.getLogger(__name__)

type Change = tuple[str, Mapping[str, Any] | None]
"""A state change the Committer is about to write: its key and new value (``None`` deletes)."""


def _entry(value: Mapping[str, Any] | None) -> Entry | None:
    if value is None:
        return None
    try:
        return Entry.model_validate(value)
    except ValidationError:
        logger.warning("a stored entry does not parse; the delta track skips it")
        return None


def _external(entry: Entry | None, thresholds: Mapping[str, float]) -> Entry | None:
    """``entry`` as it stands on the external surface: ``None`` if it is not on it.

    The threshold applies whether or not the entry is active, so both sides of a change are
    judged alike: a retired entry that stood on the surface is kept (the delta says it was
    retired), and retiring an entry that never stood on it is no delta (#944 F1)."""
    if entry is None:
        return None
    threshold = thresholds.get(entry.category, DEFAULT_THRESHOLD)
    return entry if entry.confidence >= threshold else None


def _sources(deltas: Sequence[EntryDelta], entries: Mapping[str, Entry]) -> list[EventSource]:
    found: dict[tuple[str | None, str | None, str | None], EventSource] = {}
    for delta in deltas:
        entry = entries.get(delta.entry_id)
        shaped = entry.shaped_by if entry is not None else None
        for source in shaped if shaped is not None else (EventSource(),):
            label = source.owner_label.value if source.owner_label is not None else None
            found[(source.app, source.type, label)] = source
    return [found[key] for key in sorted(found, key=lambda k: tuple(p or "" for p in k))]


async def live_watermarks(
    state: StateReader, space: str, changes: Sequence[Change] = ()
) -> list[int]:
    """The watermark of every live Worker in ``space`` once ``changes`` are written.

    A Worker this same commit creates, moves or retires counts as it will stand: one created
    here with the version as its watermark must see the delta this commit makes (#915)."""
    stored: dict[str, Mapping[str, Any] | None] = {
        record.key: record.value for record in await state.list(space, prefix=LIVE_PREFIX)
    }
    stored.update((key, value) for key, value in changes if key.startswith(LIVE_PREFIX))
    watermarks: list[int] = []
    for key, value in stored.items():
        if value is None:
            continue
        try:
            watermarks.append(parse_worker(value).watermark)
        except ValidationError:
            logger.warning("a stored Worker record does not parse: %s", key)
    return watermarks


async def track_deltas(
    state: StateReader,
    space: str,
    changes: Sequence[Change],
    *,
    sequence: int,
    trigger: str,
    thresholds: Callable[[], Awaitable[Mapping[str, float]]],
    stored: Mapping[str, Mapping[str, Any] | None] | None = None,
) -> list[Delta]:
    """The track record and the pruning a commit at version ``sequence`` adds, if any.

    ``changes`` is what the commit writes; entry keys are compared with the stored entries they
    replace, taken from ``stored`` when the caller already read them (``None``: not stored);
    ``thresholds`` gives the per-category surface thresholds, read only when a Worker is live
    and an entry changes. Nothing is returned when no Worker is live."""
    watermarks = await live_watermarks(state, space, changes)
    if not watermarks:
        return []
    entry_changes = [(key, value) for key, value in changes if key.startswith(ENTRIES)]
    by_category = await thresholds() if entry_changes else {}
    deltas: list[EntryDelta] = []
    shown: dict[str, Entry] = {}
    for key, value in entry_changes:
        if stored is not None and key in stored:
            old_value = stored[key]
        else:
            old = await state.get(space, key)
            old_value = old.value if old is not None else None
        before = _external(_entry(old_value), by_category)
        after = _external(_entry(value), by_category)
        delta = entry_delta(before, after)
        if delta is None:
            continue
        deltas.append(delta)
        entry = after if after is not None else before
        if entry is not None:
            shown[delta.entry_id] = entry
    out: list[Delta] = []
    if deltas:
        out.append(
            Delta(
                key=track_key(sequence),
                value={
                    "sequence": sequence,
                    "trigger": trigger,
                    "text": render_delta(sequence, deltas),
                    "entries": sorted(delta.entry_id for delta in deltas),
                    "sources": [
                        source.model_dump(mode="json") for source in _sources(deltas, shown)
                    ],
                },
            )
        )
    oldest = min(watermarks)
    for record in await state.list(space, prefix=TRACK_PREFIX):
        number = track_sequence(record.key)
        if number is not None and number <= oldest:
            out.append(Delta(key=record.key, value=None))
    return out
