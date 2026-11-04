"""The surfaces: the external/internal split and the rendered blocks a model sees (spec §5).

The split is a derived view, never stored. An entry renders as its id, category, claim, origin,
confidence, tier, ``until``, links, ``challenged`` (#1143), ``unplaced`` (#262), ``holder``
(ADR-0039), ``handles`` (ADR-0046), open work, evidence count and times: never the evidence
list (spec §14 rule 6). The rendering is JSON text, one entry per line, in ascending creation
order (then id). A caller that carries each open record's answer once in its own block renders
the entry's open work as a pointer instead (``work_answers=False``, #2296).
"""

import json
import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ppma.core.surface.challenges import Challenge, challenges
from ppma.core.surface.entry import AwareUtc, Entry, Handle, JsonValue

DEFAULT_THRESHOLD = 0.5
"""Confidence at or above which an active entry is on the external surface (spec §5)."""


class OpenWorkItem(BaseModel):
    """A command, dispatch or plan hanging on an entry, with its answer so far."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["command", "dispatch", "plan"]
    id: str
    title: str
    status: str
    answer: JsonValue | None = None
    since: AwareUtc


HOLDER_REPORT = "app.holder"
"""The event type of an app's holder report (ADR-0039), the only shaping a bare hold has."""

UNHELD = frozenset({"none", "unknown"})
"""Holders that say nobody holds the work."""


PENDING_KINDS = frozenset({"command", "dispatch"})
"""Open work that keeps an entry off bare: a command or dispatch on it. A plan is not counted:
the Ingestor's view of open work holds no plans, and both sides must agree (#1112 F4)."""


def is_bare_hold(entry: Entry, open_work: Sequence[OpenWorkItem]) -> bool:
    """Whether ``entry`` is only an app's report that nobody holds a piece of its work (#1107).

    Such a commitment (an inbox thread, an unassigned issue) carries rule 15's gate, so it stays
    active and the Commander's rule 15 reads it, but it says nothing PPMA knows or has to do, so
    no surface shows it. It shows the moment anything else is true: an event other than
    ``app.holder`` shaped it, someone holds it, it was offered or handed over, PPMA claims it, or
    a command or dispatch is open on it (``open_work``, the entry's own items, required so no
    caller forgets it; #1112 F3, F5).
    """
    hold = entry.hold
    return (
        not any(item.kind in PENDING_KINDS for item in open_work)
        and hold is not None
        and hold.holder in UNHELD
        and not hold.offered
        and hold.handover is None
        and hold.claim is None
        and not entry.links
        and entry.unplaced is None
        and bool(entry.shaped_by)
        and all(source.type == HOLDER_REPORT for source in entry.shaped_by or ())
    )


def on_surface(entry: Entry, open_work: Sequence[OpenWorkItem]) -> bool:
    """Whether ``entry`` belongs on a surface at all: active and not a bare hold (#1107)."""
    return entry.active and not is_bare_hold(entry, open_work)


def split(
    entries: Iterable[Entry],
    thresholds: Mapping[str, float],
    open_work: Mapping[str, Sequence[OpenWorkItem]],
) -> tuple[list[Entry], list[Entry]]:
    """Entries on a surface by side, ``(external, internal)``: per-category or default
    threshold. Bare holds (``is_bare_hold``) are on neither (#1107); an entry with open work in
    ``open_work`` is never bare. ``open_work`` is required: pass ``{}`` only where none is
    loaded."""
    external: list[Entry] = []
    internal: list[Entry] = []
    for entry in entries:
        if not on_surface(entry, open_work.get(entry.entry_id, ())):
            continue
        threshold = thresholds.get(entry.category, DEFAULT_THRESHOLD)
        (external if entry.confidence >= threshold else internal).append(entry)
    return external, internal


def _render_open_work(item: OpenWorkItem, *, work_answer: bool) -> JsonValue:
    rendered: dict[str, JsonValue] = {
        "kind": item.kind,
        "id": item.id,
        "title": item.title,
        "status": item.status,
    }
    if work_answer:
        rendered["answer"] = item.answer
    rendered["since"] = item.since.isoformat()
    return rendered


def render_entry(
    entry: Entry,
    open_work: Sequence[OpenWorkItem] = (),
    challenge: Challenge | None = None,
    *,
    work_answers: bool = True,
) -> dict[str, JsonValue]:
    """One entry as the model sees it: never the evidence, only its count. ``challenge`` is the
    entry that prevails over it (``challenges`` over the entries shown with it).

    ``work_answers=False`` renders each open work item as a pointer (kind, id, title, status,
    since) and leaves its answer to the ask's own open-work block (#2296): a record whose ``about``
    names hundreds of entries would otherwise repeat one answer on every one of them.
    """
    rendered: dict[str, JsonValue] = {
        "id": entry.entry_id,
        "category": entry.category,
        "text": entry.claim.text,
        "data": dict(entry.claim.data),
        "origin": entry.origin.value,
    }
    if entry.source_app is not None:
        rendered["source_app"] = entry.source_app
    rendered["confidence"] = entry.confidence
    rendered["tier"] = entry.tier.value
    if entry.tier_reason is not None:
        rendered["tier_reason"] = entry.tier_reason
    if entry.until is not None:
        rendered["until"] = entry.until.isoformat()
        if entry.until_default:
            rendered["until_is_default"] = True
    rendered["links"] = [{"kind": link.kind.value, "to": link.to} for link in entry.links]
    if challenge is not None:
        rendered["challenged"] = challenge.rendered(entry)
    if entry.unplaced is not None:
        rendered["unplaced"] = {
            "presupposes": entry.unplaced.presupposes,
            "note": "PPMA has no record of this; only the user may be told or asked about it",
        }
    if entry.hold is not None:
        rendered["holder"] = render_hold(entry)
    if entry.handles:
        rendered["handles"] = [render_handle(handle) for handle in entry.handles]
    if open_work:
        rendered["open_work"] = [
            _render_open_work(item, work_answer=work_answers) for item in open_work
        ]
    rendered["evidence_count"] = entry.evidence_count
    rendered["first_seen"] = entry.times.first_seen.isoformat()
    rendered["last_seen"] = entry.times.last_seen.isoformat()
    rendered["last_changed"] = entry.times.last_changed.isoformat()
    return rendered


def render_handle(handle: Handle) -> dict[str, JsonValue]:
    """One app's address of the item (ADR-0046): what the Commander needs to command it."""
    shown: dict[str, JsonValue] = {"app": handle.app, "id": handle.item_id}
    if handle.container is not None and handle.kind is not None:
        shown[handle.kind] = handle.container
    if handle.changeable is not None:
        shown["changeable"] = handle.changeable
    return shown


def render_hold(entry: Entry) -> dict[str, JsonValue]:
    """Who holds the work a commitment names (ADR-0039): app facts and the Core's own state."""
    hold = entry.hold
    assert hold is not None
    shown: dict[str, JsonValue] = {
        "work": hold.work,
        "holder": hold.holder,
        "strength": hold.strength,
    }
    if hold.who is not None:
        shown["who"] = hold.who
    if hold.until is not None:
        shown["until"] = hold.until.isoformat()
    shown["held_since"] = hold.held_since.isoformat()
    if hold.handover_kind is not None:
        shown["handed_over"] = hold.handover_kind
    if hold.claim_state is not None:
        shown["claim"] = hold.claim_state
    if hold.claim_failure is not None:
        shown["claim_failure"] = hold.claim_failure
    shown["note"] = hold_note(hold.holder, hold.strength, hold.handover_kind is not None)
    return shown


def hold_note(holder: str, strength: str, handed_over: bool) -> str:
    """What core rule 15 lets the Commander do with this work, in words the model reads.

    A hand-over lets PPMA take work the user holds or nobody holds; never work someone else holds
    hard (ADR-0039 point 5), so the note says so only where the Core would allow it."""
    if holder == "ppma":
        return "core rule 15: PPMA holds this work; bind it in `about` when you act on it"
    if handed_over and not (holder == "other" and strength == "hard"):
        mine = " although they hold it" if holder == "user" else ""
        return (
            f"core rule 15: the user handed this work to PPMA, so you may take it{mine}; bind it "
            "in `about` when you act on it, and the Core claims it first"
        )
    return (
        "core rule 15: PPMA acts on this work only when it holds it; bind it in `about` when you "
        "act on it, and the Core claims it first"
    )


def entry_line(
    entry: Entry,
    open_work: Sequence[OpenWorkItem] = (),
    challenge: Challenge | None = None,
    *,
    work_answers: bool = True,
) -> str:
    """One entry's rendered line: exactly the line ``render_surface`` writes for it."""
    return json.dumps(
        render_entry(entry, open_work, challenge, work_answers=work_answers), ensure_ascii=False
    )


def render_surface(
    entries: Sequence[Entry],
    open_work: Mapping[str, Sequence[OpenWorkItem]],
    *,
    work_answers: bool = True,
) -> str:
    """JSON lines in creation order: an added entry does not reorder earlier entries.

    ``work_answers=False`` renders each entry's open work as a pointer, for a caller that carries
    the answers once in its own open-work block (#2296, ``render_entry``).
    """
    ordered = sorted(entries, key=lambda entry: (entry.times.first_seen, entry.entry_id))
    marks = challenges(ordered)
    lines = [
        entry_line(
            entry,
            open_work.get(entry.entry_id, ()),
            marks.get(entry.entry_id),
            work_answers=work_answers,
        )
        for entry in ordered
    ]
    if not lines:
        return "[]"
    return "[\n" + ",\n".join(lines) + "\n]"


def estimate_tokens(text: str) -> int:
    """A size estimate in tokens: ``ceil(chars / 4)`` (plan §12 deviation 4)."""
    return math.ceil(len(text) / 4)
