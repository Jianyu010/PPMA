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
either. An entry that left the surface, whatever took it off, gets a removal marker in the
log (``{"id": …, "removed": true}``, #1387) while its old line stays in the cached base: an
ask's labels count every id the layout still carries (:meth:`SurfaceLayouts.held`), so that line
stays covered (ADR-0033). The base rebases to the current surface (byte-identical to
``render_surface``) when there is no base yet, when a departed line carried an answer, when the
last render is older than ``idle_rebase`` (the provider cache is cold anyway, so a rebase costs
nothing), when re-sending the log and the dead lines has cost as much as one rebase, or when the
dead lines pass ``FLUSH_SHARE`` of the base (see :class:`StableSurface`). :class:`SurfaceLayouts`
holds one layout per ``(space, label, task)`` for a whole Core.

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
    'above or in this list; a line with "removed": true means that entry left the surface):'
)
"""The one fixed line between the base list and the changes list (prompts doc, #677)."""

SURFACE_EXTERNAL = "SURFACE_EXTERNAL"
SURFACE_INTERNAL = "SURFACE_INTERNAL"
"""The two block labels a layout is keyed by: one base per ``(space, label)``."""

SURFACE_MENU_EXTERNAL = "SURFACE_MENU_EXTERNAL"
SURFACE_DETAILS_EXTERNAL = "SURFACE_DETAILS_EXTERNAL"
"""The two blocks a menu-first decide ask carries instead of ``SURFACE_EXTERNAL`` (#1767).

``SURFACE_MENU_EXTERNAL`` is the bounded catalogue — one short line per visible entry — and
``SURFACE_DETAILS_EXTERNAL`` the entries the Core expanded, rendered in full with their open
work. Labels here, never layout keys: a menu window and one wake's expanded entries differ per
ask, so there is no base for a layout to extend, and a menu-first ask renders plain."""

IDLE_REBASE = timedelta(minutes=10)
"""After this long between renders the base rebases: the provider's cache is cold anyway."""

MAX_LAYOUTS = 256
"""The most layouts one registry keeps; past it the least recently rendered is dropped (#1056
F10). Two surfaces times a handful of full-surface tasks is about a dozen per space."""

PRICE_RATIO = 10.0
"""A provider's price of an uncached input token over a cached one: about 10 for OpenAI
(GPT-6 Luna $0.10 / $0.01 per million), about 50 for DeepSeek ($0.15 / $0.003)."""

FLUSH_SHARE = 0.25
"""Once the lines of departed entries pass this share of the base's tokens, the base rebases
(``FLUSH``): every ask reads them at the cached price, and the model reads past them (#1387)."""

Work = Mapping[str, Sequence[OpenWorkItem]]

APPENDED = "appended"
FIRST = "first"
IDLE = "idle"
LEFT = "left"
SETTLED = "settled"
COSTLY = "costly"
LONG_LOG = "long_log"
FLUSH = "flush"
MODE = "mode"
"""What a render did (#1380): appended to the changes log (``APPENDED``, perhaps nothing, perhaps
removal markers), or rebased because there was no base (``FIRST``: a new layout or a restart),
the last render was idle past ``idle_rebase`` (``IDLE``, an evicted layout included), an entry
that left the surface had carried an answer (``LEFT``), open work a shown line carried settled
(``SETTLED``), the log and the dead lines had cost one rebase (``COSTLY``), the log outgrew the
base (``LONG_LOG``), the dead lines passed ``FLUSH_SHARE`` of it (``FLUSH``, #1387), or the
open-work answer mode changed (``MODE``)."""


def removal_marker(entry_id: str) -> str:
    """The changes-log line saying ``entry_id`` left the surface: it replaces the entry's earlier
    lines, as any later line for an id does (#1387)."""
    return json.dumps({"id": entry_id, "removed": True})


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
    its base line, or its removal marker), the departed ids whose old lines the base still
    holds with their tokens (``dead``; a departed line in the log is counted with the log), the
    hit-priced tokens the log and the dead lines have cost so far (``carried``) and when the
    surface last rendered (``last_render_at``).

    **When to rebase (rent or buy).** Every ask re-sends the whole log, at the cached price on
    top of the base; a rebase sends everything once at the uncached price. So the base rebases
    once the log's accumulated cost reaches one rebase: ``carried + log + dead >= price_ratio *
    base``, in cached-token units. For a log that grows by about the same amount per ask this is
    the cost-optimal point, a log of ``sqrt(2 * price_ratio * base * growth)``; it also never pays
    more than twice the optimum however the asks arrive. The log may also not outgrow the base
    (a context guard), the dead lines may not pass ``FLUSH_SHARE`` of it, and an idle surface
    rebases for free.

    **Departures (#1387).** An entry that left the surface, by any path, appends its removal
    marker; its old line stays where the base or log has it. The ask's labels keep covering that
    line because every stable-layout ask counts the ids :meth:`held` names, departed ones
    included (ADR-0033). What the labels cannot keep covering rebases at once: a departed line
    that showed an answered command or dispatch (its answer is counted as open work, which has
    settled), and open work a shown line carried that has since settled (#1056 F5-F7).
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
        self.dead: dict[str, int] = {}
        self.carried = 0
        self.last_render_at: datetime | None = None
        self.work_answers: bool | None = None
        self.idle_rebase = idle_rebase
        self.price_ratio = price_ratio
        self.last_reason = FIRST
        """What the last render did: ``APPENDED`` or why it rebased (#1380)."""
        self.last_appended = 0

    def render(
        self,
        entries: Sequence[Entry],
        open_work: Work,
        now: datetime,
        *,
        work_answers: bool = True,
    ) -> str:
        """The surface as the model reads it: the base, then what changed since, append-only.

        A rebase (first render, idle, or a log that has cost a rebase) returns exactly what
        ``render_surface`` returns for the same entries and makes that the new base.
        """
        ordered = sorted(entries, key=lambda entry: (entry.times.first_seen, entry.entry_id))
        marks = challenges(ordered)
        current = {
            entry.entry_id: entry_line(
                entry,
                open_work.get(entry.entry_id, ()),
                marks.get(entry.entry_id),
                work_answers=work_answers,
            )
            for entry in ordered
        }
        work = {
            entry_id: _work_keys(open_work.get(entry_id, ())) if work_answers else frozenset()
            for entry_id in current
        }
        mode_changed = self.work_answers is not None and self.work_answers != work_answers
        self.work_answers = work_answers
        if self.last_render_at is None:
            return self._rebase(current, now, work, FIRST)
        if mode_changed:
            return self._rebase(current, now, work, MODE)
        if now - self.last_render_at > self.idle_rebase:
            return self._rebase(current, now, work, IDLE)
        uncovered = self._uncovered(current, work)
        if uncovered is not None:
            return self._rebase(current, now, work, uncovered)
        departed = [entry_id for entry_id in self.shown_work if entry_id not in current]
        appended = self._appended(current)
        markers = [removal_marker(entry_id) for entry_id in departed]
        section = self._section(self.log + appended + markers)
        size = estimate_tokens(section)
        # Dead lines carried on: the earlier departures still gone, then this render's own. Only
        # a base line counts: a departed line in the log is already in ``size`` (#1393).
        dead = {gone: tokens for gone, tokens in self.dead.items() if gone not in current}
        dead.update(
            (entry_id, estimate_tokens(self.base_lines[entry_id]))
            for entry_id in departed
            if entry_id in self.base_lines
        )
        dead_tokens = sum(dead.values())
        if dead_tokens > FLUSH_SHARE * self.base_tokens:
            return self._rebase(current, now, work, FLUSH)
        if section and self.carried + size + dead_tokens >= self.price_ratio * self.base_tokens:
            return self._rebase(current, now, work, COSTLY)
        if section and size > self.base_tokens:
            return self._rebase(current, now, work, LONG_LOG)
        self.last_reason = APPENDED
        self.last_appended = len(appended) + len(markers)
        self.log.extend(appended + markers)
        for line in appended:
            entry_id = json.loads(line)["id"]
            self.shown[entry_id] = line
            self.shown_work[entry_id] = work[entry_id]
        for entry_id, line in zip(departed, markers, strict=True):
            self.shown[entry_id] = line
            del self.shown_work[entry_id]
        self.dead = dead
        self.carried += size + dead_tokens
        self.last_render_at = now
        return _list([self.base_lines[entry_id] for entry_id in self.base_order]) + section

    def held(self) -> frozenset[str]:
        """Every id whose line the next render may still carry: the base's, the log's and the
        departed ones whose old lines stay until a rebase (#1387). An ask's labels count them all,
        so nothing it carries is uncovered (ADR-0033); a superset of what it sends is safe."""
        return frozenset(self.shown)

    def _appended(self, current: Mapping[str, str]) -> list[str]:
        """The lines this render adds to the log: each id whose line differs from what it
        shows now, in creation order; an id back after a removal marker appends again. (An id
        that left the surface gets a marker after these.)"""
        return [line for entry_id, line in current.items() if self.shown.get(entry_id) != line]

    @staticmethod
    def _section(log: Sequence[str]) -> str:
        """The changes section as the ask carries it: the separator and the log, or nothing."""
        return f"\n{SEPARATOR}\n{_list(log)}" if log else ""

    def _uncovered(
        self, current: Mapping[str, str], work: Mapping[str, frozenset[tuple[str, str]]]
    ) -> str | None:
        """Whether something already sent is no longer covered by an ask's sensitivity labels
        (ADR-0033): an entry shown in the base **or the log** whose line carried an answered
        command or dispatch left the surface (``LEFT``, #1056 F5, F6), or a shown line carried
        open work, with its answering app's information, that has since settled (``SETTLED``,
        #1056 F7). Either one rebases; ``None`` when neither happened. Any other departure keeps
        the base: the ask's labels still count the departed id (``held``, #1387)."""
        if any(entry_id not in current and shown for entry_id, shown in self.shown_work.items()):
            return LEFT
        if any(
            entry_id in current and not shown <= work[entry_id]
            for entry_id, shown in self.shown_work.items()
        ):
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
        self.dead = {}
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
        # Layouts dropped as idle, oldest first, so their next first render reports IDLE, not
        # FIRST (#1380); past ``max_layouts`` the oldest marker goes (#1382 F4).
        self._evicted: dict[tuple[str, str, str], None] = {}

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

    def held(self, space: str, label: str, task: str) -> frozenset[str]:
        """The ids ``(space, label, task)``'s next render may still carry (``StableSurface.held``),
        departed ones included; empty when there is no layout. Read before rendering, without
        creating or touching one, so a caller can stamp the ask's labels first (#1387)."""
        found = self._surfaces.get((space, label, task))
        return found.held() if found is not None else frozenset()

    def __len__(self) -> int:
        return len(self._surfaces)

    def _evict(self, now: datetime) -> None:
        """Drop every layout idle past ``idle_rebase`` (the cap is kept in ``surface``)."""
        for key, layout in list(self._surfaces.items()):
            last = layout.last_render_at
            if last is not None and now - last > self._idle_rebase:
                del self._surfaces[key]
                self._evicted[key] = None
                while len(self._evicted) > self._max_layouts:
                    del self._evicted[next(iter(self._evicted))]

    def render(
        self,
        space: str,
        label: str,
        entries: Sequence[Entry],
        open_work: Work,
        now: datetime,
        *,
        task: str,
        work_answers: bool = True,
    ) -> str:
        """``StableSurface.render`` of ``(space, label, task)``, told to the observer."""
        self._evict(now)
        layout = self.surface(space, label, task)
        text = layout.render(entries, open_work, now, work_answers=work_answers)
        key = (space, label, task)
        if key in self._evicted:
            del self._evicted[key]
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
