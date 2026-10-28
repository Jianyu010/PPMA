"""Open work: the ``surface/work/<id>`` records (plan §9.3) and how they reach the model.

A work record is one issued command or dispatch with its answer so far: ``open`` (no answer
yet), ``answered`` (an outcome or report came back), ``silent`` (its deadline passed with no
outcome, ADR-0011) or ``settled`` (closed). It renders into the ``OPEN_WORK`` block, into
``WOKE_BY`` when its answer or silence woke the Commander, and into each ``about`` entry's
``open_work`` until it is settled. A finished record (``answered`` or ``silent``) is settled by
the Commander decision that saw it (:func:`closed`), once no work of the decision that issued it
is still open: the answers a held mission waits for stay together (#252, #377). The facade writes
these records; the Commander only reads them.
"""

import logging
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from ppma.core.calibration import NORMAL
from ppma.core.surface.entry import AwareUtc, EventSource, JsonValue
from ppma.core.surface.render import OpenWorkItem
from ppma.storage.ports.read import StateReader, StateRecord
from ppma_contracts.standard import COMMAND_OUTCOME

logger = logging.getLogger(__name__)

WORK_PREFIX = "surface/work/"
"""Prefix of every work record in a space."""


FINISHED = ("answered", "silent")
"""The statuses of a record whose answer or silence is in."""


def work_key(work_id: str) -> str:
    """``surface/work/<id>``: the record of one issued command or dispatch."""
    return f"{WORK_PREFIX}{work_id}"


class WorkRecord(BaseModel):
    """The stored shape of one piece of open work (plan §9.3)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    kind: Literal["command", "dispatch"]
    id: str
    about: tuple[str, ...] = ()
    target: str | None = None
    type: str | None = None
    goal: str | None = None
    title: str = ""
    issued_at: AwareUtc
    status: Literal["open", "answered", "silent", "settled"] = "open"
    answer: JsonValue | None = None
    answered_at: AwareUtc | None = None
    decision_id: str = ""
    expires_at: AwareUtc | None = None
    settled_at: AwareUtc | None = None
    asks_in_row: int = 0
    """For a ``ui.ask``: its place in a chain of asks each decided on the previous one's answer
    (``CommandDraft.asks_in_row``, #494); ``0`` on records written before it."""
    answers_to: tuple[str, ...] = ()
    """The answered ``ui.ask`` work ids the issuing decision woke on (``CommandDraft.answers_to``,
    #1091); ``()`` on records written before it, and for every decision no answer woke."""
    proposed_by: tuple[str, ...] = ()
    """The dispatch work ids whose reports the issuing decision answered (the ``mission_report``
    wakes it woke on, #774): the missions that proposed this work. ``()`` for work no mission
    proposed, and on records written before it."""
    event_ids: tuple[str, ...] = ()
    event_sources: tuple[EventSource, ...] = ()
    phase: str = "normal"
    """What the command was decided on: ``calibration.FAST`` for an early wake, decided before the
    event's content was read (#405). Provenance the next wake reads, so an early notice is never
    mistaken for a considered one; ``"normal"`` on records written before it."""
    question: str = ""
    """For a ``ui.ask``: its question, kept for the ``ASKED`` block once it is settled (#690)."""
    options: tuple[str, ...] = ()
    """For a ``ui.ask``: the options it offered, so an answer can be checked to be one of them
    (#1119 F15); ``()`` for a free-text ask and on records written before it."""
    shown: bool = False
    """Answered by a plain "shown" outcome: a notice or brief the app reported ``executed`` on its
    own with no result or detail (#688, spec §6.1). A decision taken while it was open still holds
    (#834). Not rendered."""

    @property
    def key(self) -> str:
        """The record's state key."""
        return work_key(self.id)

    @property
    def open(self) -> bool:
        """True while the record renders (``status != "settled"``)."""
        return self.status != "settled"

    @property
    def finished(self) -> bool:
        """True once an answer or the silence is in (``answered`` or ``silent``)."""
        return self.status in FINISHED

    def rendered(self) -> dict[str, JsonValue]:
        """The record as the ``OPEN_WORK`` block shows it."""
        rendered: dict[str, JsonValue] = {
            "kind": self.kind,
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "about": list(self.about),
            "issued_at": self.issued_at.isoformat(),
        }
        if self.kind == "command":
            rendered["target"] = self.target
            rendered["type"] = self.type
        else:
            rendered["goal"] = self.goal
        if self.phase != NORMAL:
            # An early wake's command says so; a normal one says nothing (the common case).
            rendered["phase"] = self.phase
        rendered["answer"] = self.answer
        rendered["answered_at"] = None if self.answered_at is None else self.answered_at.isoformat()
        rendered["expires_at"] = None if self.expires_at is None else self.expires_at.isoformat()
        return rendered

    def item(self) -> OpenWorkItem:
        """The record as one entry's ``open_work`` item."""
        return OpenWorkItem(
            kind=self.kind,
            id=self.id,
            title=self.title,
            status=self.status,
            answer=self.answer,
            since=self.issued_at,
        )


def parse_all(records: Iterable[StateRecord]) -> dict[str, WorkRecord]:
    """Every work record among ``records`` (settled ones included), by id; one that does not
    parse is skipped."""
    found: dict[str, WorkRecord] = {}
    for record in records:
        try:
            work = WorkRecord.model_validate(record.value)
        except ValidationError as exc:
            logger.warning("Work record %r does not parse; skipped: %s", record.key, exc)
            continue
        found[work.id] = work
    return found


def parse_work(records: Iterable[StateRecord]) -> dict[str, WorkRecord]:
    """The open work records among ``records``, by id; one that does not parse is skipped."""
    return {work_id: work for work_id, work in parse_all(records).items() if work.open}


async def load_work(state: StateReader, space: str) -> dict[str, WorkRecord]:
    """Every open work record of ``space``, by id."""
    return parse_work(await state.list(space, prefix=WORK_PREFIX))


def open_work_items(
    work: Mapping[str, WorkRecord], plan_items: Mapping[str, Sequence[OpenWorkItem]] | None = None
) -> dict[str, list[OpenWorkItem]]:
    """Per entry id, the open work items hanging on it (commands, dispatches, then plans)."""
    by_entry: dict[str, list[OpenWorkItem]] = {}
    for record in work.values():
        for entry_id in record.about:
            by_entry.setdefault(entry_id, []).append(record.item())
    for entry_id, items in (plan_items or {}).items():
        by_entry.setdefault(entry_id, []).extend(items)
    return by_entry


def closed(
    seen: Iterable[WorkRecord], work: Mapping[str, WorkRecord], *, at: datetime
) -> list[WorkRecord]:
    """The finished records among ``seen`` that a Commander decision closes, as ``settled``.

    A record stays while work of the decision that issued it is still ``open``: a mission held
    for its decision's queries is dispatched on the wake that shows all their answers (#252).
    """
    still_open = {record.decision_id for record in work.values() if record.status == "open"}
    return [
        record.model_copy(update={"status": "settled", "settled_at": at})
        for record in seen
        if record.finished and not (record.decision_id and record.decision_id in still_open)
    ]


def render_work(work: Mapping[str, WorkRecord]) -> list[dict[str, Any]]:
    """The open work records as the ``OPEN_WORK`` block lists them, by id."""
    return [work[work_id].rendered() for work_id in sorted(work)]


def answer_sources(
    work: Iterable[WorkRecord], *, about: Iterable[str] = ()
) -> tuple[EventSource, ...]:
    """The apps whose answers the Commander sees (``WOKE_BY``, ``OPEN_WORK``): an answered
    command's target replied with its own information (unlabelled, so sensitive). Rule 13 counts
    them in every flow of the wake. A settled record is no longer shown, so it no longer counts.

    ``about`` names the work the wake is *about* (the refs in ``WOKE_BY``): only those open records
    contribute their ``event_sources`` (#405). Scoping matters because the flow of a decision is
    the union of everything counted here — an unrelated open record's event would otherwise widen
    every later wake's flow, and rule 13 would withhold commands that are fine.
    """
    work = tuple(work)
    named = set(about)
    found = [
        EventSource(app=record.target, type=COMMAND_OUTCOME)
        for record in work
        if record.open and record.answer is not None and record.kind == "command" and record.target
    ]
    found.extend(
        source
        for record in work
        if record.open and record.id in named
        for source in record.event_sources
    )
    return tuple(dict.fromkeys(found))
