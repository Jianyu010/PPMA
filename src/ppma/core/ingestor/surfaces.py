"""A space's surfaces as the Ingestor reads them: entries, open work, thresholds (plan §7, §9.3).

``load`` reads the active entries (``surface/entries/*``) and the open work records
(``surface/work/*``) through the ``StateReader``; ``Surfaces`` splits the entries by threshold and
renders the two blocks. A stored record that no longer parses is skipped with a WARNING, never
raised: one bad record must not stop intake (spec §14 rule 11).

``Surfaces.part`` renders the same blocks as one :class:`SurfacePart`, which the Core can show
with less when an engine refuses the ask (ADR-0033 decision 9, #447): a fresh rendering from the
entries whose own and linked provenance the engine's trust permits, naming what it left out.
"""

import logging
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from ppma.core.asking import Withheld
from ppma.core.flow.labels import (
    Labeller,
    active_sources,
    entry_labels,
    entry_sources,
    kept_labels,
    permitted,
    withheld_of,
)
from ppma.core.ingestor.prompts import stable_surface_blocks, surface_blocks
from ppma.core.surface.entry import Entries, Entry, ensure_utc
from ppma.core.surface.layout import SURFACE_EXTERNAL, SURFACE_INTERNAL, SurfaceLayouts
from ppma.core.surface.render import OpenWorkItem, on_surface, render_surface, split
from ppma.core.surface.size import DEFAULT_TRIM_THRESHOLD, measure, resistance_level
from ppma.hyper_agent.ports.ask import ContextBlock
from ppma.storage.ports.read import StateReader

logger = logging.getLogger(__name__)

ENTRIES_PREFIX = "surface/entries/"
WORK_PREFIX = "surface/work/"
WAKE_PREFIX = "surface/wake/"
SETTLED = "settled"


def entry_key(entry_id: str) -> str:
    """``surface/entries/<entry_id>``."""
    return f"{ENTRIES_PREFIX}{entry_id}"


def wake_key(decision_id: str) -> str:
    """``surface/wake/<decision_id>``."""
    return f"{WAKE_PREFIX}{decision_id}"


class Thresholds(Mapping[str, float]):
    """Per-category thresholds over a default: ``thresholds[category]`` always answers.

    Iteration and ``len`` cover the overrides only; ``split`` reads through ``get``.
    """

    def __init__(self, overrides: Mapping[str, float], default: float) -> None:
        self._overrides = dict(overrides)
        self.default = default

    def __getitem__(self, category: str) -> float:
        return self._overrides.get(category, self.default)

    def __iter__(self) -> Iterator[str]:
        return iter(self._overrides)

    def __len__(self) -> int:
        return len(self._overrides)


def _open_work_item(value: Mapping[str, Any]) -> OpenWorkItem | None:
    kind = value.get("kind")
    if kind not in ("command", "dispatch"):
        return None
    title = value.get("title") or value.get("type") or value.get("goal") or kind
    since = value.get("issued_at")
    if isinstance(since, str):
        since = datetime.fromisoformat(since)
    if not isinstance(since, datetime):
        raise ValueError("a work record needs an issued_at time")
    return OpenWorkItem(
        kind=kind,
        id=str(value.get("id", "")),
        title=str(title),
        status=str(value.get("status", "open")),
        answer=value.get("answer"),
        since=ensure_utc(since),
    )


async def load_entries(state: StateReader, space: str) -> Entries:
    """Every stored entry of the space (active and retired), by id."""
    entries: Entries = {}
    for record in await state.list(space, prefix=ENTRIES_PREFIX):
        try:
            entry = Entry.model_validate(record.value)
        except ValidationError as exc:
            logger.warning("Entry %r does not parse; skipped: %s", record.key, exc)
            continue
        entries[entry.entry_id] = entry
    return entries


async def load_open_work(state: StateReader, space: str) -> dict[str, list[OpenWorkItem]]:
    """The open work (commands, dispatches not yet settled) per entry it is ``about``."""
    return open_work_of(await state.list(space, prefix=WORK_PREFIX))


def open_work_of(records: Iterable[Any]) -> dict[str, list[OpenWorkItem]]:
    """``load_open_work`` over records already read (an export's snapshot); records outside
    ``surface/work/`` are skipped."""
    found: dict[str, list[OpenWorkItem]] = {}
    for record in records:
        if not str(record.key).startswith(WORK_PREFIX):
            continue
        value = record.value
        if value.get("status") == SETTLED:
            continue
        try:
            item = _open_work_item(value)
        except (ValidationError, ValueError, TypeError) as exc:
            logger.warning("Work record %r does not parse; skipped: %s", record.key, exc)
            continue
        if item is None:
            continue
        about = value.get("about")
        for entry_id in about if isinstance(about, list) else ():
            if isinstance(entry_id, str):
                found.setdefault(entry_id, []).append(item)
    return found


@dataclass
class Surfaces:
    """A working copy of the entries with what renders them: open work and thresholds."""

    entries: Entries
    open_work: Mapping[str, Sequence[OpenWorkItem]]
    thresholds: Thresholds
    size_base: int = DEFAULT_TRIM_THRESHOLD
    """The base trim threshold: the unit of the resistance levels (#953)."""
    space: str = ""
    """The space the copy was loaded from; keys its stable-layout base (#677)."""
    layouts: SurfaceLayouts | None = None
    """The Core's layout registry: a full surface renders through it, a slice does not (#677)."""
    before: Entries = field(init=False)
    asked: tuple[int, int] | None = field(init=False, default=None)
    """The size and resistance level the last creating framing was given (#953), or None."""
    measured: int | None = field(init=False, default=None)
    """The size the last slice was picked at (#1114, review F8). ``size()`` renders the whole
    surface, so the stage that just measured it to pick its slice leaves the value here and the
    resistance framing reads it rather than rendering the surface again."""

    def __post_init__(self) -> None:
        self.before = dict(self.entries)

    def split(self) -> tuple[list[Entry], list[Entry]]:
        """The active entries by surface, ``(external, internal)``."""
        return split(self.entries.values(), self.thresholds, self.open_work)

    def blocks(
        self, now: datetime | None = None, *, task: str = ""
    ) -> tuple[ContextBlock, ContextBlock]:
        """``SURFACE_EXTERNAL`` and ``SURFACE_INTERNAL`` as they stand now.

        A full surface with a layout registry renders through the stable, append-only layout
        (#677), so the base one ask carried is the prefix the next ask carries too. A view
        without one — a trim slice (``only``), a bare working copy — renders plain; ``now`` is
        the Core's clock and ``task`` the ask's, which keys the base (#1056 F1).
        """
        external, internal = self.split()
        if self.layouts is None or now is None:
            return surface_blocks(external, internal, self.open_work)
        return stable_surface_blocks(
            self.space, external, internal, self.open_work, self.layouts, now, task=task
        )

    def held(self, task: str) -> frozenset[str]:
        """The ids the stable layouts of ``task`` still carry on both surfaces, departed entries
        included (#1387); empty without a layout registry. An ask through those layouts counts
        their labels, so a departed entry's old line stays covered (ADR-0033)."""
        if self.layouts is None:
            return frozenset()
        return self.layouts.held(self.space, SURFACE_EXTERNAL, task) | self.layouts.held(
            self.space, SURFACE_INTERNAL, task
        )

    def size(self, *, work_answers: bool = True) -> int:
        """The rendered size of both surfaces, in estimated tokens.

        ``work_answers`` is the rendering measured: an ask that leaves each open record's answer
        to its own block renders a pointer and is measured on it (#2296).
        """
        external, internal = self.split()
        return measure(
            render_surface(external, self.open_work, work_answers=work_answers),
            render_surface(internal, self.open_work, work_answers=work_answers),
        )

    def resistance(self) -> int:
        """How firmly jurisdiction is told to update rather than add (#953), kept in ``asked``
        for the proposal. Measured on the plain surface, like the trim trigger: an ask may carry
        the stable layout's base plus its changes log, which is not the surface's size (#1056
        F2).

        A slice picked from this working copy already measured it (``measured``), and the stage
        slices before it asks, so the surface is not rendered again here (#1114, review F8)."""
        size = self.measured
        if size is None:
            size = self.size()
        level = resistance_level(size, self.size_base)
        self.asked = (size, level)
        return level

    def only(self, ids: Sequence[str]) -> "Surfaces":
        """A view of just the entries ``ids`` name, for a sliced trim's ask (#953).

        No layout registry: a slice is a partial view, never a base (#677)."""
        entries = {entry_id: self.entries[entry_id] for entry_id in ids}
        return Surfaces(entries, self.open_work, self.thresholds, self.size_base)

    def is_external(self, entry: Entry) -> bool:
        """Whether ``entry`` is (or was) on the external surface."""
        shown = on_surface(entry, self.open_work.get(entry.entry_id, ()))
        return shown and entry.confidence >= self.thresholds[entry.category]

    def changed_ids(self) -> tuple[str, ...]:
        """The ids created or changed since the working copy was taken, in id order."""
        return tuple(
            entry_id
            for entry_id, entry in sorted(self.entries.items())
            if self.before.get(entry_id) != entry
        )

    def part(self, labeller: Labeller, *, now: datetime, task: str) -> "SurfacePart":
        """The whole surface as a reducible part (#447): the blocks as they render now, and a
        re-render from the entries whose provenance the engine's trust permits.

        The re-render is plain, never the stable layout: its base and changes log were built
        from what a previous, differently cleared ask could see, so a reduced ask renders the
        permitted entries afresh. Open work stays: its answers are the ask's fixed material, and
        a refusal over them is never reduced away.
        """
        blocks = self.blocks(now=now, task=task)
        # Both surfaces, and the departed entries whose old lines the layout still carries
        # (#1387): rendered above, so ``held`` is exactly what these blocks hold.
        labels = labeller.sensitivity(
            active_sources(self.entries) | entry_sources(self.entries, self.held(task))
        )
        external, internal = self.split()
        shown = tuple(entry.entry_id for entry in (*external, *internal))
        # Each entry's transitive labels are only needed when a retry renders the view, so they
        # are worked out on the first ``less`` (review F5): the common, answered ask pays nothing.
        found: dict[str, frozenset[str]] = {}

        def every() -> dict[str, frozenset[str]]:
            if not found:
                found.update(entry_labels(self.entries, labeller))
            return found

        def less(
            allowed: frozenset[str],
        ) -> tuple[tuple[ContextBlock, ...], frozenset[str], Withheld]:
            kept = permitted(every(), allowed)
            entries = {entry_id: self.entries[entry_id] for entry_id in kept}
            external_kept, internal_kept = split(entries.values(), self.thresholds, self.open_work)
            return (
                surface_blocks(external_kept, internal_kept, self.open_work),
                kept_labels(kept),
                withheld_of(shown, every(), kept),
            )

        return SurfacePart(self, blocks, labels, less)


@dataclass(frozen=True, slots=True)
class SurfacePart:
    """One ask's surface blocks, and how to render them from permitted entries (#447).

    ``surfaces`` is the working copy the ask read (a stage reads its size and resistance);
    ``blocks`` what it carries now; ``labels`` what the surface adds to its stamp; ``render``
    re-renders it from the material whose labels are all in the set it is given. ``sliced`` says
    the blocks are one part of a larger surface (#1114): the stage tells the model so, and a
    slice never renders through the stable layout, whose base was built for a full surface.
    """

    surfaces: Surfaces
    blocks: tuple[ContextBlock, ...]
    labels: frozenset[str]
    render: Callable[[frozenset[str]], tuple[tuple[ContextBlock, ...], frozenset[str], Withheld]]
    sliced: bool = False
    size: int | None = None
    """The whole surface's measured size, when the part was picked by measuring it (#1114,
    review F8): the stage's resistance framing and the proposal's basis read it rather than
    render the surface again."""
    shown: frozenset[str] = frozenset()
    """The entries the blocks carry, by id (#1244): the decide ask stamps the labels of those,
    not of every external entry, so an engine is not asked to refuse a part that holds nothing
    it lacks clearance for. Empty when the part did not record them."""

    def less(
        self, allowed: frozenset[str]
    ) -> tuple[tuple[ContextBlock, ...], frozenset[str], Withheld]:
        """The blocks from material whose labels are all in ``allowed``, its labels and what it
        left out (an empty block tuple when nothing is permitted)."""
        return self.render(allowed)


async def load(
    state: StateReader,
    space: str,
    *,
    thresholds: Mapping[str, float],
    default: float,
    size_base: int = DEFAULT_TRIM_THRESHOLD,
    layouts: SurfaceLayouts | None = None,
) -> Surfaces:
    """The space's surfaces: its entries and open work, with the thresholds in force."""
    entries = await load_entries(state, space)
    open_work = await load_open_work(state, space)
    return Surfaces(
        entries,
        open_work,
        Thresholds(thresholds, default),
        size_base,
        space=space,
        layouts=layouts,
    )
