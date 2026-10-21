"""The stable, append-only surface layout: one remembered base plus its changes (#677).

``render_surface`` writes one JSON line per entry in creation order, and every line carries
mutable fields (confidence, open work, times, ...). An OLD entry touched in place changed its
line where it stood, so every token after it was a cache miss: on the owner's live install two
asks ten minutes apart shared 1% of the surface's prefix. :class:`StableSurface` keeps that from
happening: it remembers one rendered **base** and, while the base is fresh, emits the base text
exactly as rendered at base time, then — only when something differs — a fixed separator and a
second list of the lines that changed since. A provider's token-prefix cache then covers the base
on every ask.

The base rebases to the current surface (byte-identical to ``render_surface``) when there is no
base yet, when the last render is older than ``idle_rebase`` (the provider cache is cold anyway,
so a rebase costs nothing), or when the changes section would exceed ``max_delta_ratio`` of the
base. :class:`SurfaceLayouts` holds one layout per ``(space, label)`` for a whole Core.

Pure like the rest of ``core.surface``: entries and open work in, text out, no I/O and no clock
of its own (``now`` is passed in). Rendering is synchronous, so concurrent asks on one event
loop cannot interleave inside it.
"""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from ppma.core.surface.entry import Entry
from ppma.core.surface.render import OpenWorkItem, entry_line, estimate_tokens

SEPARATOR = (
    "CHANGED SINCE THE LIST ABOVE (a line here replaces the line with the same id above; "
    "left_surface means it is no longer on this surface):"
)
"""The one fixed line between the base list and the changes list (prompts doc, #677)."""

SURFACE_EXTERNAL = "SURFACE_EXTERNAL"
SURFACE_INTERNAL = "SURFACE_INTERNAL"
"""The two block labels a layout is keyed by: one base per ``(space, label)``."""

IDLE_REBASE = timedelta(minutes=10)
"""After this long between renders the base rebases: the provider's cache is cold anyway."""

MAX_DELTA_RATIO = 0.25
"""The share of the base (in estimated tokens) the changes section may not exceed."""

Work = Mapping[str, Sequence[OpenWorkItem]]


def _list(lines: Sequence[str]) -> str:
    """A JSON-lines array exactly as ``render_surface`` writes one."""
    if not lines:
        return "[]"
    return "[\n" + ",\n".join(lines) + "\n]"


class StableSurface:
    """One surface's append-only layout: a remembered base plus the lines that changed since.

    The state is the base at base time (``base_lines`` with ``base_order`` and its
    ``base_tokens``), the ids that have diverged from it in the order they first diverged
    (``pending_order``), and when the surface last rendered (``last_render_at``).
    """

    def __init__(
        self,
        *,
        idle_rebase: timedelta = IDLE_REBASE,
        max_delta_ratio: float = MAX_DELTA_RATIO,
    ) -> None:
        self.base_lines: dict[str, str] = {}
        self.base_order: list[str] = []
        self.base_tokens = 0
        self.pending_order: list[str] = []
        self.last_render_at: datetime | None = None
        self.idle_rebase = idle_rebase
        self.max_delta_ratio = max_delta_ratio

    def render(self, entries: Sequence[Entry], open_work: Work, now: datetime) -> str:
        """The surface as the model reads it: the base, then what changed since, append-only.

        A rebase (first render, idle, or an over-large changes section) returns exactly what
        ``render_surface`` returns for the same entries and makes that the new base.
        """
        ordered = sorted(entries, key=lambda entry: (entry.times.first_seen, entry.entry_id))
        current = {
            entry.entry_id: entry_line(entry, open_work.get(entry.entry_id, ()))
            for entry in ordered
        }
        self._track(current)
        changes = self._section(current)
        # The changes section as the ask carries it: the separator and the second list.
        section = f"\n{SEPARATOR}\n{_list(changes)}" if changes else ""
        idle = self.last_render_at is None or now - self.last_render_at > self.idle_rebase
        oversize = (
            bool(section) and estimate_tokens(section) > self.max_delta_ratio * self.base_tokens
        )
        if idle or oversize:
            # base := current; pending cleared; the output is the plain rendering.
            plain = _list(list(current.values()))
            self.base_lines = dict(current)
            self.base_order = list(current)
            self.base_tokens = estimate_tokens(plain)
            self.pending_order = []
            self.last_render_at = now
            return plain
        self.last_render_at = now
        return self._base() + section

    def _track(self, current: Mapping[str, str]) -> None:
        """Append this render's new divergences to ``pending_order``, never reordering it.

        On-surface ids join in creation order (the order they are first seen), entries that
        left the surface after them; an id that no longer diverges simply stops being shown.
        """
        pending = set(self.pending_order)
        for entry_id, line in current.items():
            if entry_id not in pending and self.base_lines.get(entry_id) != line:
                self.pending_order.append(entry_id)
                pending.add(entry_id)
        for entry_id in self.base_order:
            if entry_id not in current and entry_id not in pending:
                self.pending_order.append(entry_id)
                pending.add(entry_id)

    def _section(self, current: Mapping[str, str]) -> list[str]:
        """The changed lines, in first-divergence order: current lines, departures marked."""
        lines: list[str] = []
        for entry_id in self.pending_order:
            if entry_id in current:
                line = current[entry_id]
                if self.base_lines.get(entry_id) != line:  # changed, or new since the base
                    lines.append(line)
                # else: back at exactly its base line, so dropped from the section
            elif entry_id in self.base_lines:
                lines.append(json.dumps({"id": entry_id, "left_surface": True}, ensure_ascii=False))
        return lines

    def _base(self) -> str:
        """The base text exactly as rendered at base time, unchanged entries and all."""
        return _list([self.base_lines[entry_id] for entry_id in self.base_order])


class SurfaceLayouts:
    """One :class:`StableSurface` per ``(space, label)``: a Core's in-memory render bases.

    One instance is held by a Core and shared by every task that shows a full surface, so the
    base one ask built is the base the next ask extends. A restart starts empty: the first ask
    rebases. Rendering is synchronous, so concurrent asks cannot interleave inside a render.
    """

    def __init__(
        self,
        *,
        idle_rebase: timedelta = IDLE_REBASE,
        max_delta_ratio: float = MAX_DELTA_RATIO,
    ) -> None:
        self._surfaces: dict[tuple[str, str], StableSurface] = {}
        self._idle_rebase = idle_rebase
        self._max_delta_ratio = max_delta_ratio

    def surface(self, space: str, label: str) -> StableSurface:
        """The layout of ``(space, label)``, created on first use."""
        key = (space, label)
        found = self._surfaces.get(key)
        if found is None:
            found = StableSurface(
                idle_rebase=self._idle_rebase, max_delta_ratio=self._max_delta_ratio
            )
            self._surfaces[key] = found
        return found

    def render(
        self,
        space: str,
        label: str,
        entries: Sequence[Entry],
        open_work: Work,
        now: datetime,
    ) -> str:
        """``StableSurface.render`` of ``(space, label)``."""
        return self.surface(space, label).render(entries, open_work, now)
