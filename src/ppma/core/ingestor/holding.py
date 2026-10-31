"""The holder intake step: who holds a piece of an app's work, model-free (ADR-0039 points 2-6).

It runs in every Ingestor run after the verbs, on the run's events, so a re-applied commit
repeats it on fresh entries with no model call:

- an ``app.holder`` report finds or creates the source app's ``commitment`` keyed by its
  ``work`` URI and sets its holder record (``surface.holding.apply_report``); ``closed`` retires
  it. Only the source app's own entry is touched: it is authoritative for its own work only;
- a ``user.request`` that names a held work's URI (in its text or resources) or its title hands
  that work to PPMA;
- a ``command.outcome`` of PPMA's claim settles the claim, and of rule 15's ask records the
  user's yes as a hand-over.

Nothing here reads a model's answer: the extractor can never set or change a holder.
"""

import re
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime

from pydantic import ValidationError

from ppma.core.surface import holding
from ppma.core.surface.entry import Claim, Entries, Entry, Origin, Tier
from ppma.core.surface.identity import WORK_FIELD
from ppma.core.surface.primitives import (
    Actor,
    SurfaceError,
    add_evidence,
    create_entry,
    retire,
    set_claim,
    set_holder,
)
from ppma_contracts.base import RESERVED_NAMESPACES
from ppma_contracts.envelope import Message
from ppma_contracts.standard import (
    APP_HOLDER,
    COMMAND_OUTCOME,
    USER_REQUEST,
    AppHolderPayload,
    CommandOutcomePayload,
    OutcomeStatus,
)

COMMITMENT = "commitment"
MIN_TITLE = 8
"""The shortest title a ``user.request`` may name a work by (shorter ones match by accident)."""

YES_OPTION = 0
"""Rule 15's ask lists "yes" first."""


def _same_work(entry: Entry, app: str, work: str) -> bool:
    return (
        entry.active
        and entry.category == COMMITMENT
        and entry.origin is Origin.APP
        and entry.source_app == app
        and str(entry.claim.data.get(WORK_FIELD, "")).strip() == work.strip()
    )


def held(entries: Entries) -> Iterator[Entry]:
    """The active entries that carry a holder record."""
    return (entry for entry in entries.values() if entry.active and entry.hold is not None)


def apply_holding(
    entries: Entries,
    events: Sequence[Message],
    actor_of: Callable[[Message], Actor],
    core: Callable[[Message], Actor],
    *,
    ids: Callable[[], str],
    now: datetime,
) -> list[str]:
    """Apply what ``events`` say about holders to ``entries``; one rationale line per change."""
    lines: list[str] = []
    for message in events:
        try:
            if message.type == APP_HOLDER:
                lines.extend(_report(entries, message, actor_of(message), ids=ids, now=now))
            elif message.type == USER_REQUEST:
                lines.extend(_request(entries, message, core(message), now=now))
            elif message.type == COMMAND_OUTCOME and message.causation_id:
                lines.extend(_outcome(entries, message, core(message), now=now))
        except SurfaceError as exc:
            lines.append(f"holder: {message.type} {message.id} not applied: {exc}")
    return lines


def _report(
    entries: Entries, message: Message, actor: Actor, *, ids: Callable[[], str], now: datetime
) -> list[str]:
    app = message.source.app
    if not app or app in RESERVED_NAMESPACES or actor.source_app != app:
        return [f"holder: {APP_HOLDER} from {app!r} names no app's own work; ignored"]
    try:
        report = AppHolderPayload.model_validate(message.payload)
    except ValidationError as exc:
        return [f"holder: invalid {APP_HOLDER} payload: {exc.errors()[0].get('msg', exc)}"]
    found = next((e for e in entries.values() if _same_work(e, app, report.work)), None)
    if found is None and report.closed:
        return []
    what = report.title or report.work
    if found is None:
        found = create_entry(
            entries,
            actor,
            entry_id=ids(),
            category=COMMITMENT,
            claim=Claim(text=what, data={WORK_FIELD: report.work, "what": what, "app": app}),
            confidence=1.0,
            tier=Tier.SITUATION,
            until=None,
            origin=Origin.APP,
            source_app=app,
        )
    elif report.title and found.claim.data.get("what") != report.title:
        data = {**found.claim.data, "what": report.title}
        found = set_claim(entries, actor, found.entry_id, Claim(text=report.title, data=data))
    if report.closed:
        retire(entries, actor, found.entry_id, f"{report.work} closed in {app}")
        return [f"holder: {found.entry_id} closed in {app}"]
    hold = holding.apply_report(
        found.hold,
        work=report.work,
        holder=report.holder.value,
        strength=report.strength.value,
        who=report.who,
        offered=report.offered,
        until=report.until,
        since=report.since,
        causation_id=message.causation_id,
        event_id=message.id,
        now=now,
    )
    if hold == found.hold:
        return []
    set_holder(entries, actor, found.entry_id, hold)
    add_evidence(entries, actor, found.entry_id, f"{app} reports holder {hold.holder}")
    return [f"holder: {found.entry_id} held by {_who(hold)}"]


def _who(hold: holding.Hold) -> str:
    named = f"{hold.holder} ({hold.who})" if hold.who else hold.holder
    return f"{named}, {hold.strength}" + (", handed over" if hold.handover else "")


def names_work(text: str, resources: Sequence[str], hold: holding.Hold, title: str) -> bool:
    """Whether a user's request names this work: its URI, or a long enough title."""
    folded = text.casefold()
    if hold.work in resources or hold.work.casefold() in folded:
        return True
    return len(title.strip()) >= MIN_TITLE and title.strip().casefold() in folded


def _request(entries: Entries, message: Message, core: Actor, *, now: datetime) -> list[str]:
    text = str(message.payload.get("text", ""))
    resources = [ref.uri for ref in message.resources]
    lines: list[str] = []
    candidates = list(held(entries))
    # A short item reference is usable only when it identifies one reported work URI in the
    # space. Never guess between the same item number in two repositories/apps.
    mentioned = set(re.findall(r"(?<![0-9A-Za-z_#])#([0-9]+)(?![0-9A-Za-z_])", text))
    numbered: dict[str, set[str]] = {}
    for entry in candidates:
        assert entry.hold is not None
        if match := re.search(r"/([0-9]+)$", entry.hold.work):
            numbered.setdefault(match[1], set()).add(entry.hold.work)
    short = {
        next(iter(works))
        for number, works in numbered.items()
        if number in mentioned and len(works) == 1
    }
    for entry in candidates:
        assert entry.hold is not None
        if entry.hold.work not in short and not names_work(
            text, resources, entry.hold, entry.claim.text
        ):
            continue
        hold = holding.handed_over(entry.hold, "request", message.id, now=now)
        if hold != entry.hold:
            set_holder(entries, core, entry.entry_id, hold)
            lines.append(f"holder: the user handed {entry.entry_id} to PPMA")
    return lines


def _outcome(entries: Entries, message: Message, core: Actor, *, now: datetime) -> list[str]:
    command_id = message.causation_id or ""
    try:
        payload = CommandOutcomePayload.model_validate(message.payload)
    except ValidationError:
        return []
    lines: list[str] = []
    for entry in list(held(entries)):
        hold = entry.hold
        assert hold is not None
        if hold.claim == command_id or command_id in hold.claims:
            result = _claim_result(payload.status)
            changed = holding.claim_answered(
                hold,
                command_id,
                result=result,
                event_id=message.id,
                now=now,
                failure=payload.detail,
            )
            lines.append(f"holder: claim {command_id} {result}")
        elif hold.asked == command_id:
            yes = payload.status is OutcomeStatus.EXECUTED and _yes(payload.result)
            changed = holding.ask_answered(hold, command_id, yes=yes, ref=message.id, now=now)
            lines.append(f"holder: rule 15 ask answered {'yes' if yes else 'no'}")
        else:
            continue
        if changed != hold:
            set_holder(entries, core, entry.entry_id, changed)
    return lines


def _claim_result(status: OutcomeStatus) -> holding.ClaimResult:
    """What a claim command's outcome settled (#2109).

    A handler that failed never said whether it wrote the claim — the app's report settles that
    later, so it is ``unsettled``, not ``lost``. Only a refusal, a dismissal or an expiry proves
    the claim is not PPMA's.
    """
    if status is OutcomeStatus.FAILED:
        return "unsettled"
    if status in (OutcomeStatus.EXECUTED, OutcomeStatus.MODIFIED):
        return "won"
    return "lost"


def _yes(result: object) -> bool:
    if not isinstance(result, dict):
        return False
    if result.get("option_index") == YES_OPTION:
        return True
    answer = str(result.get("answer", "")).strip().casefold()
    return answer.startswith("yes")


__all__ = ["COMMITMENT", "apply_holding", "held", "names_work"]
