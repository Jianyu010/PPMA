"""What woke the Commander: ``WokeBy`` and the ``WOKE_BY`` block (spec §8.1, plan §8).

The facade folds the space's ``surface/wake/*`` records (the Ingestor's ``WakeNote``s: kinds,
refs, at) and whatever else woke it (a due plan step and its question, an entry whose ``until``
passed, a mission report) into one ``WokeBy`` with :func:`woke_by_from`, and adds the plan
check's lines as ``must_answer`` (#909). The Commander then resolves the refs against what it
reads (entries, open work, plans) and renders the block with :func:`render_woke_by`, so the
facade never needs the surface in hand.

Ref conventions: an entry id, a work id (command or dispatch) or a plan id resolves to that
thing; ``app:<app id>`` names the app a ``user_request`` came from (the rule 2 fallback's
target); ``from:<app id>`` an app an event of the waking commit came in (``came_in``: where the
user may be told about it, ADR-0033 amendment 1; never an app no user sees, #508); anything
else (an event id, a timer ref) is listed as is.
"""

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict

from ppma.core.commander.plans import Plan
from ppma.core.commander.work import WorkRecord
from ppma.core.records import NO_USER_APPS
from ppma.core.surface.entry import Entry
from ppma.storage.ports.read import StateRecord

WAKE_PREFIX = "surface/wake/"
"""Prefix of the wake records a space holds while a Commander wake is due."""

APP_REF_PREFIX = "app:"

UNPLACED_REF_PREFIX = "unplaced:"
"""Prefix of a ref naming an entry that became unplaced in the commit that woke us (rule 12):
the Core's notice goes out on that wake only, never again on a later one (#262)."""
"""Prefix of a ref naming the app a ``user_request`` came from."""

FLOW_CLEARED = "flow_cleared"
"""The wake kind of a clearance to ``full`` on a pair PPMA held commands for (#437)."""

PLAN_CHECK = "plan_check"
"""The wake kind of the plan check (#909): plans out of step with what they are about, or a
user's dated commitment with nothing keeping it (spec §14 rule 16)."""

MISSION_REPORT = "mission_report"
"""The wake kind of a mission's report: the ref beside it is the answered dispatch's work id."""

EFFECT_CONTRADICTED = "effect_contradicted"
"""The wake kind of an app's record contradicting an effect a mission proposed (#774): the refs
are the proposing dispatches' work ids and the command whose item the app reports gone."""

EVENT_APP_REF_PREFIX = "from:"
"""Prefix of a ref naming an app an event of the waking commit came in."""

KINDS = frozenset(
    {
        "surface_change",
        "user_request",
        "answer",
        "outcome",
        "mission_report",
        "plan_step",
        "until",
        "batch_finished",
        "missed",
        "unplaced",
        "worker_retired",
        FLOW_CLEARED,
        "noise_pattern",
        "filter_probe",
        PLAN_CHECK,
        EFFECT_CONTRADICTED,
    }
)
"""The wake kinds (plan §8); an unknown kind in a record is kept as text."""


class WokeBy(BaseModel):
    """What woke the Commander: the kinds, the refs and any text the facade adds (a due
    review step's question, a mission report's summary)."""

    model_config = ConfigDict(frozen=True)

    kinds: tuple[str, ...]
    refs: tuple[str, ...]
    text: str = ""
    answered: tuple[str, ...] = ()
    """What the PPMA inbox already answered the waking requests from memory (ADR-0040): the
    user has read it, so the Commander neither repeats nor contradicts it (#810)."""
    answered_only: bool = False
    """Every event that woke the Commander is a request ``answered`` covers: only then is a lone
    notice to the inbox a repeat of that answer (#815 review F3)."""
    must_answer: tuple[str, ...] = ()
    """What the Core found out of step between plans and what they are about (#909): one line per
    due gap, each of which the decision must answer (spec §14 rule 16)."""

    @property
    def requesting_apps(self) -> tuple[str, ...]:
        """The apps named by ``app:<id>`` refs (the targets of a rule 2 acknowledgement)."""
        return tuple(
            ref.removeprefix(APP_REF_PREFIX)
            for ref in self.refs
            if ref.startswith(APP_REF_PREFIX) and len(ref) > len(APP_REF_PREFIX)
        )

    @property
    def newly_unplaced(self) -> tuple[str, ...]:
        """The entries named by ``unplaced:<id>`` refs (the targets of a rule 12 notice)."""
        return tuple(
            ref.removeprefix(UNPLACED_REF_PREFIX)
            for ref in self.refs
            if ref.startswith(UNPLACED_REF_PREFIX) and len(ref) > len(UNPLACED_REF_PREFIX)
        )

    @property
    def event_apps(self) -> tuple[str, ...]:
        """The apps named by ``from:<id>`` refs: the apps the waking events came in, but for
        the apps no user sees (the importer, #508)."""
        return tuple(
            app
            for ref in self.refs
            if ref.startswith(EVENT_APP_REF_PREFIX)
            and (app := ref.removeprefix(EVENT_APP_REF_PREFIX))
            and app not in NO_USER_APPS
        )

    @property
    def plain_refs(self) -> tuple[str, ...]:
        """The refs that are neither app, event-app nor unplaced refs."""
        return tuple(
            ref
            for ref in self.refs
            if not ref.startswith((APP_REF_PREFIX, EVENT_APP_REF_PREFIX, UNPLACED_REF_PREFIX))
        )


def wake_key(decision_id: str) -> str:
    """``surface/wake/<decision_id>``."""
    return f"{WAKE_PREFIX}{decision_id}"


def woke_by_from(
    records: Iterable[StateRecord],
    *,
    kinds: Iterable[str] = (),
    refs: Iterable[str] = (),
    text: str = "",
) -> WokeBy:
    """Fold wake records and extra kinds/refs into one ``WokeBy`` (ordered, no duplicates).

    A record's own ``text`` (a ``flow_cleared`` wake's, #437) joins the extra text.
    """
    found_kinds: list[str] = []
    found_refs: list[str] = []
    texts: list[str] = []
    for record in records:
        value = record.value
        own = value.get("text")
        if isinstance(own, str):
            _append(texts, own.strip())
        for kind in _strings(value.get("kinds")):
            _append(found_kinds, kind)
        for ref in _strings(value.get("refs")):
            _append(found_refs, ref)
    for kind in kinds:
        _append(found_kinds, kind)
    for ref in refs:
        _append(found_refs, ref)
    _append(texts, text.strip())
    return WokeBy(kinds=tuple(found_kinds), refs=tuple(found_refs), text="\n".join(texts))


def mission_report_ids(records: Iterable[StateRecord], work_ids: Iterable[str]) -> tuple[str, ...]:
    """The dispatch work ids the mission-report wakes among ``records`` answered (#774).

    ``Answering.finish`` puts the answered work's id on the report's wake record beside the
    entry and event refs the ingestion wrote, so only a ref naming one of ``work_ids`` is that
    id. The ids order as the records come and each appears once: a coalesced wake carrying two
    reports proposes both.
    """
    known = set(work_ids)
    if not known:
        return ()
    found: list[str] = []
    for record in records:
        if MISSION_REPORT not in _strings(record.value.get("kinds")):
            continue
        for ref in _strings(record.value.get("refs")):
            if ref in known:
                _append(found, ref)
    return tuple(found)


def dispatch_proposers(
    records: Iterable[StateRecord], work: Mapping[str, WorkRecord]
) -> tuple[str, ...]:
    """The dispatch work ids whose reports ``records`` answered (#774, #1808).

    Read from ``work`` — every work record, settled ones included — never from what a decision
    happened to hold in view when it asked: the Core wrote the wake's ref, so a ref naming a
    dispatch record is enough (§8.1). Only ``kind == "dispatch"`` counts: a folded wake also
    carries the ids of command records, and a command is not a mission.
    """
    return mission_report_ids(
        records, (record.id for record in work.values() if record.kind == "dispatch")
    )


def render_woke_by(
    woke_by: WokeBy,
    *,
    entries: Mapping[str, Entry],
    work: Mapping[str, WorkRecord],
    plans: Mapping[str, Plan],
) -> str:
    """The ``WOKE_BY`` block: JSON text with the kinds, the text, the changed entries, the
    answered work, the plans and the refs that resolve to nothing in view."""
    changed: list[dict[str, Any]] = []
    answered: list[dict[str, Any]] = []
    due_plans: list[dict[str, Any]] = []
    other: list[str] = []
    for ref in woke_by.plain_refs:
        entry = entries.get(ref)
        if entry is not None:
            changed.append(_entry_line(entry))
            continue
        record = work.get(ref)
        if record is not None:
            answered.append(record.rendered())
            continue
        plan = plans.get(ref)
        if plan is not None:
            due_plans.append(plan.rendered())
            continue
        other.append(ref)
    block: dict[str, Any] = {"kinds": list(woke_by.kinds)}
    if woke_by.text:
        block["text"] = woke_by.text
    if woke_by.must_answer:
        block["must_answer"] = list(woke_by.must_answer)
    if woke_by.requesting_apps:
        block["requesting_apps"] = list(woke_by.requesting_apps)
    if woke_by.event_apps:
        block["came_in"] = list(woke_by.event_apps)
    if woke_by.answered:
        block["answered_in_feed"] = list(woke_by.answered)
    block["entries"] = changed
    block["work"] = answered
    block["plans"] = due_plans
    block["refs"] = other
    return json.dumps(block, ensure_ascii=False, sort_keys=True)


def _entry_line(entry: Entry) -> dict[str, Any]:
    line: dict[str, Any] = {
        "id": entry.entry_id,
        "category": entry.category,
        "text": entry.claim.text,
        "state": entry.lifecycle.state,
        "confidence": entry.confidence,
    }
    if entry.until is not None:
        line["until"] = entry.until.isoformat()
    if entry.lifecycle.reason is not None:
        line["reason"] = entry.lifecycle.reason
    if entry.unplaced is not None:
        line["unplaced"] = entry.unplaced.presupposes
        if entry.unplaced.app is not None and entry.unplaced.app not in NO_USER_APPS:
            line["came_in"] = entry.unplaced.app
    return line


def _strings(value: Any) -> Sequence[str]:
    if not isinstance(value, list):
        return ()
    return [item for item in value if isinstance(item, str)]


def _append(items: list[str], item: str) -> None:
    if item and item not in items:
        items.append(item)
