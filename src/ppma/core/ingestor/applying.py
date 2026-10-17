"""Applying what a model answered to a working copy of the entries (spec §6.3, plan §7).

The actor of every change is derived from the event by the Core, never from the answer: a
``user.*`` event acts as the user, an app event as that app, a PPMA-sourced event (a mission
report) as nobody in particular, and the Core itself (an ``until`` timer, a trim) as the Core
actor. Each verb application is applied atomically with ``apply_verb``; a dropped one is named
in the rationale and the rest still apply. The fixed rule 2 fallback (spec §14) runs after the
verbs: a ``user.request`` that left no entry with evidence from its event gets an ``episode``.
Rule 12 (#262) runs there too: an app event jurisdiction found responding to something PPMA has
no record of marks the entries it created ``unplaced``, or gets an ``episode`` that carries it,
and changes no existing entry: a verb that takes one is dropped (``new_only``).
The pending applications are kept so the facade can replay them on fresh entries after a stale
commit, without a new model call (``Ingestor.reapply``). One deterministic rule runs before a verb
is applied: an ``observe`` whose record names an existing entry's identity is redirected to
``reinforce`` (#389), so the same thing is never observed twice (not under ``new_only``).
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ppma.core.surface.categories import Category
from ppma.core.surface.entry import (
    Claim,
    Entries,
    Entry,
    EventSource,
    JsonValue,
    Origin,
    Tier,
    Unplaced,
)
from ppma.core.surface.identity import find_same
from ppma.core.surface.primitives import Actor, add_evidence, create_entry, derive_origin
from ppma.core.surface.verb_types import (
    Applied,
    ArgSpec,
    Dropped,
    Effect,
    ExtractRecord,
    Verb,
    VerbApplication,
)
from ppma.core.surface.verbs import apply_verb
from ppma_contracts.envelope import Message

PPMA_APP = "ppma"
"""The source app of a PPMA-internal ledger event (a mission report); it vouches for no app."""

USER_REQUEST = "user.request"
USER_REQUEST_TTL = timedelta(hours=24)
"""How long the rule 2 fallback episode of a ``user.request`` stays a situation (plan §7)."""

COMMAND_OUTCOME = "command.outcome"
UNPLACED_TTL = timedelta(days=3)
"""How long the rule 12 episode of an unplaced response stays a situation (#262)."""

RULE_12_DROP = "core rule 12: a response PPMA cannot place changes no existing entry"
"""Why a verb that takes an existing entry is dropped for an unplaced event (#262)."""


_ENTRY = ArgSpec(name="entry", type="entry_id", description="The entry's id.")
_REASON = ArgSpec(name="reason", type="string", description="Why, in one line.")

CORE_VERBS: dict[str, Verb] = {
    "core.let_go": Verb(
        name="core.let_go",
        description="The Core lets a situation go after its exit check: retired with the reason.",
        args=(_ENTRY, _REASON),
        preconditions=("active:$entry",),
        effects=(Effect(primitive="retire", args={"entry_id": "$entry", "reason": "$reason"}),),
    ),
    "core.keep": Verb(
        name="core.keep",
        description="The Core keeps a situation after its exit check: its until moves.",
        args=(
            _ENTRY,
            ArgSpec(name="until", type="time", description="The new until."),
            _REASON,
        ),
        preconditions=("active:$entry", "situation:$entry"),
        effects=(Effect(primitive="set_until", args={"entry_id": "$entry", "until": "$until"}),),
    ),
}
"""Verbs only the Core actor applies (``let_go``, ``keep``): never offered to a model."""


def is_user_event(message: Message) -> bool:
    """``user.*`` events act as the user."""
    return message.type.startswith("user.")


def event_source(message: Message) -> EventSource:
    """The app and type an entry this event shapes records (flow policy, ADR-0033)."""
    return EventSource(app=message.source.app, type=message.type)


def actor_for(
    message: Message, *, at: datetime, sources: Sequence[EventSource] | None = None
) -> Actor:
    """The actor an event's changes are made as: the user, the source app, or nobody (PPMA).

    Its ``sources`` are the event's own unless the caller knows better: a mission report carries
    the sources its dispatch was decided on.
    """
    carried = (event_source(message),) if sources is None else tuple(sources)
    if is_user_event(message):
        return Actor(event_id=message.id, at=at, source_app=None, user=True, sources=carried)
    app = None if message.source.app == PPMA_APP else message.source.app
    return Actor(event_id=message.id, at=at, source_app=app, user=False, sources=carried)


def core_actor(trigger: str, *, at: datetime, sources: Sequence[EventSource] = ()) -> Actor:
    """The Core acting on its own (an ``until`` timer, a trim), ``trigger`` as its event id.

    ``sources`` is what it read that a change may carry: a trimming pass saw both surfaces.
    """
    return Actor(
        event_id=trigger, at=at, source_app=None, user=False, core=True, sources=tuple(sources)
    )


@dataclass(frozen=True)
class Pending:
    """One verb application with the actor it applies as and the records it indexes into."""

    actor: Actor
    application: VerbApplication
    records: tuple[ExtractRecord, ...]


@dataclass(frozen=True)
class UnplacedEvent:
    """An app event jurisdiction found responding to something PPMA has no record of (rule 12)."""

    message: Message
    actor: Actor
    presupposes: tuple[str, ...]
    """What the event takes for granted that PPMA has no record of, one line each."""
    said: str
    """What the event says (its records, else its summary): the claim of the rule 12 episode."""


@dataclass(frozen=True)
class Applications:
    """What applying a set of pending applications did."""

    results: tuple[Applied | Dropped, ...]
    relied_on: tuple[str, ...]
    """The existing entries the applications named (``entry_id`` arguments), in order."""

    @property
    def applied(self) -> tuple[Applied, ...]:
        """The applications that applied."""
        return tuple(result for result in self.results if isinstance(result, Applied))

    @property
    def dropped(self) -> tuple[Dropped, ...]:
        """The applications that were dropped, with their reasons."""
        return tuple(result for result in self.results if isinstance(result, Dropped))

    def lines(self) -> list[str]:
        """Rationale lines: ``<verb>: <reason>`` and ``dropped <verb>: <reason>``."""
        found: list[str] = []
        for result in self.results:
            if isinstance(result, Applied):
                touched = ", ".join((*result.created, *result.changed)) or "nothing"
                found.append(f"{result.verb} ({touched}): {result.reason or 'no reason given'}")
            else:
                found.append(f"dropped {result.verb}: {result.reason}")
        return found


def touches_existing(verb: Verb) -> bool:
    """Whether ``verb`` may change an entry other than the one it creates: it takes an entry, or
    one of its effects targets anything but ``$new`` (rule 12 keeps only verbs that do neither)."""
    if any(spec.type == "entry_id" for spec in verb.args):
        return True
    return any(
        "entry_id" in effect.args and effect.args["entry_id"] != "$new" for effect in verb.effects
    )


def apply_all(
    entries: Entries,
    pending: Sequence[Pending],
    *,
    verbs: Mapping[str, Verb],
    categories: Mapping[str, Category],
    ids: Callable[[], str],
    new_only: bool = False,
) -> Applications:
    """Apply every pending application in order; an unknown verb is dropped like a bad one.

    With ``new_only`` (rule 12) a verb that takes an existing entry is dropped too.
    """
    before = dict(entries)
    results: list[Applied | Dropped] = []
    relied: list[str] = []
    for item in pending:
        verb = verbs.get(item.application.verb)
        if verb is None and item.actor.core:
            verb = CORE_VERBS.get(item.application.verb)
        if verb is None:
            results.append(Dropped(item.application.verb, "not a registered verb"))
            continue
        if new_only and touches_existing(verb):
            results.append(Dropped(item.application.verb, RULE_12_DROP))
            continue
        application = item.application
        # Rule 12 keeps an unplaced response off existing entries, so no redirect then.
        if application.verb == "observe" and "reinforce" in verbs and not new_only:
            redirect = _same_identity_redirect(
                application, item.actor, item.records, entries, categories
            )
            if redirect is not None:
                application = redirect
                verb = verbs["reinforce"]
        for spec in verb.args:
            if spec.type != "entry_id":
                continue
            value = application.args.get(spec.name)
            if isinstance(value, str) and value in before and value not in relied:
                relied.append(value)
        results.append(
            apply_verb(
                entries,
                item.actor,
                verb,
                application,
                records=item.records,
                ids=ids,
                categories=categories,
            )
        )
    return Applications(tuple(results), tuple(relied))


_ORIGIN_RANK = {Origin.INFERRED: 0, Origin.EXTRACTED: 1, Origin.APP: 2, Origin.USER: 3}
"""How much an origin vouches for, for the #389 redirect: a stronger app or user record keeps its
own entry (an extracted record over an inference drops no authority, so it reinforces)."""


def _same_identity_redirect(
    application: VerbApplication,
    actor: Actor,
    records: Sequence[ExtractRecord],
    entries: Entries,
    categories: Mapping[str, Category],
) -> VerbApplication | None:
    """An ``observe`` of a record naming a held entry's identity becomes a ``reinforce`` (#389).

    The effective category and data are the application's own when given, else the bound record's;
    a record index that is not in range leaves the application unchanged for ``apply_verb`` to
    drop. Returns the replacement, or None to apply the observe as it stands. The observe's links
    are dropped: the record is not a new thing to relate, it is evidence for one already held.

    Two cases keep the observe. A category whose default tier is not profile (``episode``,
    ``commitment``, ``decision``, ``fact``): its hint names a kind of thing, so two lunches share
    it. And a record that would get a stronger origin than the held entry's (an app's own record
    of what PPMA only inferred): folding it in as evidence would drop the app's authority.
    """
    args = application.args
    index = args.get("record")
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(records):
        return None
    record = records[index]
    category_name = args.get("category")
    if not isinstance(category_name, str):
        category_name = record.category
    category = categories.get(category_name)
    if category is None or category.default_tier is not Tier.PROFILE:
        return None
    data = args.get("data")
    if not isinstance(data, dict):
        data = record.data
    entry = find_same(entries.values(), category, data)
    if entry is None:
        return None
    origin, _ = derive_origin(actor, from_record=True, asserted=record.asserted)
    if origin in (Origin.APP, Origin.USER) and _ORIGIN_RANK[origin] > _ORIGIN_RANK[entry.origin]:
        return None
    redirected: dict[str, JsonValue] = {"entry": entry.entry_id, "record": index}
    confidence = args.get("confidence")
    if (
        entry.origin in (Origin.INFERRED, Origin.EXTRACTED)
        and not isinstance(confidence, bool)
        and isinstance(confidence, int | float)
        and confidence > entry.confidence
    ):
        redirected["confidence"] = confidence
    until = args.get("until")
    if until is not None and entry.tier is Tier.SITUATION:
        redirected["until"] = until
    hint = ", ".join(category.identity_hint)
    reason = f"same {category_name} as {entry.entry_id} by identity ({hint}); {application.reason}"
    return VerbApplication(verb="reinforce", args=redirected, reason=reason)


def has_evidence_from(entries: Entries, event_id: str) -> bool:
    """Whether any active entry carries evidence from ``event_id``."""
    return any(
        entry.active and any(replica.event_id == event_id for replica in entry.evidence)
        for entry in entries.values()
    )


def user_request_fallback(
    entries: Entries, message: Message, actor: Actor, *, ids: Callable[[], str], now: datetime
) -> Entry | None:
    """Rule 2: a ``user.request`` the verbs left without an entry gets an ``episode`` situation.

    ``User asked: <text>``, origin user (confidence 1), ``until`` now + 24 h, with the event as
    evidence. Returns the entry, or ``None`` when the rule did not apply.
    """
    if message.type != USER_REQUEST or has_evidence_from(entries, message.id):
        return None
    raw = message.payload.get("text")
    text = raw.strip() if isinstance(raw, str) and raw.strip() else message.type
    entry = create_entry(
        entries,
        actor,
        entry_id=ids(),
        category="episode",
        claim=Claim(text=f"User asked: {text}", data={"request": text}),
        confidence=1.0,
        tier=Tier.SITUATION,
        until=now + USER_REQUEST_TTL,
        origin=Origin.USER,
        source_app=None,
    )
    return add_evidence(entries, actor, entry.entry_id, text)


def may_be_unplaced(message: Message) -> bool:
    """Rule 12 applies to app events only: an outcome or a mission report answers PPMA's own
    work by construction, and the user's own words are never a response PPMA must place."""
    return not (
        is_user_event(message) or message.type == COMMAND_OUTCOME or message.source.app == PPMA_APP
    )


def mark_unplaced(
    entries: Entries,
    before: Mapping[str, Entry],
    event: UnplacedEvent,
    *,
    ids: Callable[[], str],
    now: datetime,
) -> tuple[Entry, ...]:
    """Rule 12: the entries ``message`` created carry ``unplaced``; with none, an ``episode`` does.

    Only entries created in this run are marked (the Core's own judgment on its own new entry,
    so no other actor's entry is touched). Returns the marked entries.
    """
    message, actor = event.message, event.actor
    lines = [line.strip() for line in event.presupposes if line.strip()]
    if not lines or not may_be_unplaced(message):
        return ()
    marker = Unplaced(presupposes="; ".join(lines), app=message.source.app)
    created = [
        entry_id
        for entry_id, entry in entries.items()
        if entry_id not in before
        and entry.active
        and any(replica.event_id == message.id for replica in entry.evidence)
    ]
    if not created:
        origin, source_app = derive_origin(actor, from_record=True, asserted=False)
        text = event.said.strip() or f"{message.type} from {message.source.app}"
        entry = create_entry(
            entries,
            actor,
            entry_id=ids(),
            category="episode",
            claim=Claim(text=text, data={"presupposes": marker.presupposes}),
            confidence=0.9,
            tier=Tier.SITUATION,
            until=now + UNPLACED_TTL,
            origin=origin,
            source_app=source_app,
        )
        add_evidence(entries, actor, entry.entry_id, marker.presupposes)
        created = [entry.entry_id]
    for entry_id in created:
        entries[entry_id] = entries[entry_id].model_copy(update={"unplaced": marker})
    return tuple(entries[entry_id] for entry_id in created)
