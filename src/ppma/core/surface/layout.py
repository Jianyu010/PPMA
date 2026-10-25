"""The stable, append-only surface layout: one remembered base plus its changes (#677).

``render_surface`` writes one JSON line per entry in creation order, and every line carries
mutable fields (confidence, open work, times, ...). An OLD entry touched in place changed its
line where it stood, so every token after it was a cache miss: on the owner's live install two
asks ten minutes apart shared 1% of the surface's prefix. :class:`StableSurface` keeps that from
happening: it remembers one rendered **base** and, while the base is fresh, emits the base text
exactly as rendered at base time, then — only when something differs — a fixed separator and a
second list of the lines that changed since. A provider's token-prefix cache then covers the base
on every ask.

The changes section is a log: lines are only ever appended, and a later line for an id
replaces every earlier one, so a second change to the same entry does not rewrite the section
either. The base rebases to the current surface (byte-identical to ``render_surface``) when
there is no base yet, when an entry left the surface (its line must not outlive the labels that
cover it), when the last render is older than ``idle_rebase`` (the provider cache is
cold anyway, so a rebase costs nothing), or when re-sending the log has cost as much as one
rebase (see :class:`StableSurface`). :class:`SurfaceLayouts` holds one layout per
``(space, label)`` for a whole Core.

Pure like the rest of ``core.surface``: entries and open work in, text out, no I/O and no clock
of its own (``now`` is passed in). Rendering is synchronous, so concurrent asks on one event
loop cannot interleave inside it.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ppma.core.surface.challenges import challenges
from ppma.core.surface.entry import Entry
from ppma.core.surface.render import OpenWorkItem, entry_line, estimate_tokens

SEPARATOR = (
    "CHANGED SINCE THE LIST ABOVE (a line here replaces every earlier line with the same id, "
    "above or in this list):"
)
"""The one fixed line between the base list and the changes list (prompts doc, #677)."""

SURFACE_EXTERNAL = "SURFACE_EXTERNAL"
SURFACE_INTERNAL = "SURFACE_INTERNAL"
"""The two block labels a layout is keyed by: one base per ``(space, label)``."""

IDLE_REBASE = timedelta(minutes=10)
"""After this long between renders the base rebases: the provider's cache is cold anyway."""

MAX_LAYOUTS = 256
"""The most layouts one registry keeps; past it the least recently rendered is dropped (#1056
F10). Two surfaces times a handful of full-surface tasks is about a dozen per space."""

PRICE_RATIO = 10.0
"""A provider's price of an uncached input token over a cached one: about 10 for OpenAI
(GPT-6 Luna $0.10 / $0.01 per million), about 50 for DeepSeek ($0.15 / $0.003)."""

Work = Mapping[str, Sequence[OpenWorkItem]]

APPENDED = "appended"
FIRST = "first"
IDLE = "idle"
LEFT = "left"
SETTLED = "settled"
COSTLY = "costly"
LONG_LOG = "long_log"
"""What a render did (#1380): appended to the changes log (``APPENDED``, perhaps nothing), or
rebased because there was no base (``FIRST``: a new layout or a restart), the last render was
idle past ``idle_rebase`` (``IDLE``, an evicted layout included), an entry shown left the
surface (``LEFT``), open work a shown line carried settled (``SETTLED``), the log had cost one
rebase (``COSTLY``) or outgrew the base (``LONG_LOG``)."""


@dataclass(frozen=True, slots=True)
class LayoutRender:
    """One render of a layout, for an observer: names and sizes only, never entry text."""

    label: str
    task: str
    reason: str
    appended: int
    """Lines this render added to the changes log (0 on a rebase)."""
    log_lines: int
    """Lines in the changes log after this render."""
    base_tokens: int


def _list(lines: Sequence[str]) -> str:
    """A JSON-lines array exactly as ``render_surface`` writes one."""
    if not lines:
        return "[]"
    return "[\n" + ",\n".join(lines) + "\n]"


def _work_keys(items: Sequence[OpenWorkItem]) -> frozenset[tuple[str, str]]:
    """The answered open work a line shows, by kind and id: an answer is the answering app's own
    information, which an ask's labels must keep covering. A plan or a command not yet answered
    carries none, so its settling changes no label and does not rebase (#1056 F8); one answered
    later is appended with its answer and tracked from then on."""
    return frozenset((item.kind, item.id) for item in items if item.answer is not None)


class StableSurface:
    """One surface's append-only layout: a remembered base plus a log of what changed since.

    The state is the base at base time (``base_lines`` with ``base_order`` and its
    ``base_tokens``), the changes log (``log``: lines only ever appended, a later line for an id
    replacing every earlier one), the line each id shows now (``shown``: its last log line, else
    its base line), the hit-priced tokens the log has cost so far (``carried``) and when the
    surface last rendered (``last_render_at``).

    **When to rebase (rent or buy).** Every ask re-sends the whole log, at the cached price on
    top of the base; a rebase sends everything once at the uncached price. So the base rebases
    once the log's accumulated cost reaches one rebase: ``carried + log >= price_ratio * base``,
    in cached-token units. For a log that grows by about the same amount per ask this is the
    cost-optimal point, a log of ``sqrt(2 * price_ratio * base * growth)``; it also never pays
    more than twice the optimum however the asks arrive. The log may also not outgrow the base
    (a context guard), and an idle surface rebases for free. Anything already sent that an ask's
    sensitivity labels no longer cover rebases at once (ADR-0033): an entry shown in the base or
    the log that left the surface, or open work a shown line carried that has since settled
    (#1056 F5-F7).
    """

    def __init__(
        self,
        *,
        idle_rebase: timedelta = IDLE_REBASE,
        price_ratio: float = PRICE_RATIO,
    ) -> None:
        self.base_lines: dict[str, str] = {}
        self.base_order: list[str] = []
        self.base_tokens = 0
        self.log: list[str] = []
        self.shown: dict[str, str] = {}
        self.shown_work: dict[str, frozenset[tuple[str, str]]] = {}
        self.carried = 0
        self.last_render_at: datetime | None = None
        self.idle_rebase = idle_rebase
        self.price_ratio = price_ratio
        self.last_reason = FIRST
        """What the last render did: ``APPENDED`` or why it rebased (#1380)."""
        self.last_appended = 0

    def render(self, entries: Sequence[Entry], open_work: Work, now: datetime) -> str:
        """The surface as the model reads it: the base, then what changed since, append-only.

        A rebase (first render, idle, or a log that has cost a rebase) returns exactly what
        ``render_surface`` returns for the same entries and makes that the new base.
        """
        ordered = sorted(entries, key=lambda entry: (entry.times.first_seen, entry.entry_id))
        marks = challenges(ordered)
        current = {
            entry.entry_id: entry_line(
                entry, open_work.get(entry.entry_id, ()), marks.get(entry.entry_id)
            )
            for entry in ordered
        }
        work = {entry_id: _work_keys(open_work.get(entry_id, ())) for entry_id in current}
        if self.last_render_at is None:
            return self._rebase(current, now, work, FIRST)
        if now - self.last_render_at > self.idle_rebase:
            return self._rebase(current, now, work, IDLE)
        uncovered = self._uncovered(current, work)
        if uncovered is not None:
            return self._rebase(current, now, work, uncovered)
        appended = self._appended(current)
        section = self._section(self.log + appended)
        size = estimate_tokens(section)
        if section and self.carried + size >= self.price_ratio * self.base_tokens:
            return self._rebase(current, now, work, COSTLY)
        if section and size > self.base_tokens:
            return self._rebase(current, now, work, LONG_LOG)
        self.last_reason = APPENDED
        self.last_appended = len(appended)
        self.log.extend(appended)
        for line in appended:
            entry_id = json.loads(line)["id"]
            self.shown[entry_id] = line
            self.shown_work[entry_id] = work[entry_id]
        self.carried += size
        self.last_render_at = now
        return _list([self.base_lines[entry_id] for entry_id in self.base_order]) + section

    def _appended(self, current: Mapping[str, str]) -> list[str]:
        """The lines this render adds to the log: each id whose line differs from what it
        shows now, in creation order. (An id that left the surface rebased instead.)"""
        return [line for entry_id, line in current.items() if self.shown.get(entry_id) != line]

    @staticmethod
    def _section(log: Sequence[str]) -> str:
        """The changes section as the ask carries it: the separator and the log, or nothing."""
        return f"\n{SEPARATOR}\n{_list(log)}" if log else ""

    def _uncovered(
        self, current: Mapping[str, str], work: Mapping[str, frozenset[tuple[str, str]]]
    ) -> str | None:
        """Whether something already sent is no longer covered by an ask's sensitivity labels,
        which count only what is on the surface now (ADR-0033): an entry shown in the base **or
        the log** left the surface (``LEFT``, #1056 F5, F6), or a shown line carried open work,
        with its answering app's information, that has since settled (``SETTLED``, #1056 F7).
        Either one rebases; ``None`` when neither happened."""
        if any(entry_id not in current for entry_id in self.shown_work):
            return LEFT
        if any(not shown <= work[entry_id] for entry_id, shown in self.shown_work.items()):
            return SETTLED
        return None

    def _rebase(
        self,
        current: Mapping[str, str],
        now: datetime,
        work: Mapping[str, frozenset[tuple[str, str]]],
        reason: str,
    ) -> str:
        """base := current; the log is cleared; the output is the plain rendering."""
        self.last_reason = reason
        self.last_appended = 0
        plain = _list(list(current.values()))
        self.base_lines = dict(current)
        self.base_order = list(current)
        self.base_tokens = estimate_tokens(plain)
        self.log = []
        self.shown = dict(current)
        self.shown_work = dict(work)
        self.carried = 0
        self.last_render_at = now
        return plain


class SurfaceLayouts:
    """One :class:`StableSurface` per ``(space, label, task)``: a Core's in-memory render bases.

    Keyed by task because a task's own instructions come before its surface, so two tasks never
    share a cached prefix anyway: each task's base, log, idle clock and rebase cost follow the
    prefix its own asks build. It also keeps two views of the same entry from alternating in one
    log (the Commander's open work carries plans, the Ingestor's does not; #1056 F1). One
    instance is held by a Core. A restart starts empty: each task's first ask rebases. Rendering
    is synchronous, so concurrent asks cannot interleave inside a render.

    Bounded (#1056 F10): a layout idle longer than ``idle_rebase`` would rebase on its next
    render anyway, so it is dropped at no cost whenever a render comes in; past ``max_layouts``
    the least recently rendered goes too.
    """

    def __init__(
        self,
        *,
        idle_rebase: timedelta = IDLE_REBASE,
        price_ratio: float = PRICE_RATIO,
        max_layouts: int = MAX_LAYOUTS,
        observer: Callable[[LayoutRender], None] | None = None,
    ) -> None:
        # Insertion order is recency: a render moves its key to the end.
        self._surfaces: dict[tuple[str, str, str], StableSurface] = {}
        self._idle_rebase = idle_rebase
        self._price_ratio = price_ratio
        self._max_layouts = max_layouts
        self._observer = observer
        # Layouts dropped as idle, so their next first render reports IDLE, not FIRST (#1380).
        self._evicted: set[tuple[str, str, str]] = set()

    def surface(self, space: str, label: str, task: str) -> StableSurface:
        """The layout of ``(space, label, task)``, created on first use."""
        key = (space, label, task)
        found = self._surfaces.pop(key, None)
        if found is None:
            found = StableSurface(idle_rebase=self._idle_rebase, price_ratio=self._price_ratio)
        self._surfaces[key] = found
        while len(self._surfaces) > self._max_layouts:
            del self._surfaces[next(iter(self._surfaces))]
        return found

    def __len__(self) -> int:
        return len(self._surfaces)

    def _evict(self, now: datetime) -> None:
        """Drop every layout idle past ``idle_rebase`` (the cap is kept in ``surface``)."""
        for key, layout in list(self._surfaces.items()):
            last = layout.last_render_at
            if last is not None and now - last > self._idle_rebase:
                del self._surfaces[key]
                if len(self._evicted) >= self._max_layouts:
                    self._evicted.clear()
                self._evicted.add(key)

    def render(
        self,
        space: str,
        label: str,
        entries: Sequence[Entry],
        open_work: Work,
        now: datetime,
        *,
        task: str,
    ) -> str:
        """``StableSurface.render`` of ``(space, label, task)``, told to the observer."""
        self._evict(now)
        layout = self.surface(space, label, task)
        text = layout.render(entries, open_work, now)
        key = (space, label, task)
        if key in self._evicted:
            self._evicted.discard(key)
            if layout.last_reason == FIRST:
                layout.last_reason = IDLE
        if self._observer is not None:
            self._observer(
                LayoutRender(
                    label=label,
                    task=task,
                    reason=layout.last_reason,
                    appended=layout.last_appended,
                    log_lines=len(layout.log),
                    base_tokens=layout.base_tokens,
                )
            )
        return text
