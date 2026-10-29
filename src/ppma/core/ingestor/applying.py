"""Applying what a model answered to a working copy of the entries (spec §6.3, plan §7).

The actor of every change is derived from the event by the Core, never from the answer: a
``user.*`` event acts as the user, an app event as that app, a PPMA-sourced event (a mission
report) as nobody in particular, and the Core itself (an ``until`` timer, a trim) as the Core
actor. Each verb application is applied atomically with ``apply_verb``; a dropped one is named
in the rationale and the rest still apply. The fixed rule 2 fallback (spec §14) runs after the
verbs: a ``user.request`` that left no entry with evidence from its event gets an ``episode``.
Rule 12 (#262) runs there too: an app event jurisdiction found responding to something PPMA has
no record of marks the entries it created ``unplaced``, or gets an ``episode`` that carries it.
The pending applications are kept so the facade can replay them on fresh entries after a stale
commit, without a new model call (``Ingestor.reapply``). One deterministic rule runs before a verb
is applied: an ``observe`` whose record names an existing entry's identity is redirected to
``reinforce`` (#389), so the same thing is never observed twice; one naming held work (ADR-0039)
always is, so the work keeps one entry and its holder (#792). An ``observe`` of an item the app's
handle already names on an active entry, which is not a restatement of that entry, becomes that
entry's update (``replace``, or ``supersede`` for a profile entry) instead of a second entry for
one item (#697). An entry id that is a near miss of exactly one existing entry (a stripped ``:n``
suffix, case, or edit distance at most two) is repaired before the verb applies and the repair is
named in the rationale (#961). A user's
``supersede`` of an app's own record becomes a ``contradict`` (primitives rule 10, #1122): the
user's words are kept as a new entry, and the app's record stays until the app changes it; a
user's ``until`` that would give an app record an end or bring it forward is left out and the
rest applies. A situation a pass leaves without an ``until`` gets the Core's default end, so none
stays on the surfaces forever — every one but a commitment the user stated, whose ``until`` rule
16 would read as the user's own deadline (#1279 direction 4). Rule 20 (#1318) runs last: an app
event's record whose every binding application was dropped (an unknown entry, a failed
precondition) is observed as its own entry, so a model's bad verb never loses the app's facts.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from ppma.core.ingestor import record_refs
from ppma.core.ingestor.entry_ids import repair_application
from ppma.core.ingestor.user_words import REQUEST_FIELD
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
from ppma.core.surface.handles import find_holder
from ppma.core.surface.identity import differs, find_held, find_same, identity_key
from ppma.core.surface.primitives import (
    Actor,
    SurfaceError,
    add_evidence,
    create_entry,
    derive_origin,
    set_until,
)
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
COMMITMENT = "commitment"
"""The category of a thing the user said they would do (spec §2). Rule 16 reads such a
commitment's ``until`` as the deadline the user gave, so the Core's default leaves it alone."""
UNPLACED_TTL = timedelta(days=3)
"""How long the rule 12 episode of an unplaced response stays a situation (#262)."""

OVERWRITE_REASON = "overwrite:"
"""What a creation the Core turned into the app's own update says first in its reason (#697).

The ``size`` basis ref leaves such a creation out of ``model_created``: the model did not add an
entry, so counting it would read as resistance to the ``new:`` admission rule it never faced."""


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


def apply_all(
    entries: Entries,
    pending: Sequence[Pending],
    *,
    verbs: Mapping[str, Verb],
    categories: Mapping[str, Category],
    ids: Callable[[], str],
    items: Mapping[str, tuple[str, str]] | None = None,
) -> Applications:
    """Apply every pending application in order; an unknown verb is dropped like a bad one.

    ``items`` maps an event id to the ``(app, item id)`` its payload names (ADR-0046): an observe
    of that item goes to the entry holding the app's handle.
    """
    before = dict(entries)
    items = items or {}
    refers = [record_refs.refers(item.application, _verb_of(item, verbs)) for item in pending]
    # #1330: an application naming an entry as ``record:<n>`` waits for the one placing record n.
    pending = [pending[i] for i in record_refs.ordered(pending, refers)]
    results: list[Applied | Dropped] = []
    relied: list[str] = []
    placed_on: dict[int, str] = {}
    for item in pending:
        verb = _verb_of(item, verbs)
        if verb is None:
            results.append(Dropped(item.application.verb, "not a registered verb"))
            continue
        application = item.application
        if record_refs.refers(application, verb):
            resolved = record_refs.resolve(application, verb, placed_on)
            if isinstance(resolved, Dropped):
                results.append(resolved)
                continue
            application = resolved
        # Only the model's own ids are repaired (#961): a redirect's target is the Core's.
        application, repairs = repair_application(application, verb, before)
        if application.verb == "observe" and "reinforce" in verbs:
            redirect = (
                _handle_redirect(
                    application, items.get(item.actor.event_id), item.records, entries, categories
                )
                or _handle_update_redirect(
                    application,
                    items.get(item.actor.event_id),
                    item.actor,
                    item.records,
                    entries,
                    categories,
                    verbs,
                )
                or _same_identity_redirect(
                    application, item.actor, item.records, entries, categories
                )
            )
            if redirect is not None:
                # The redirect keeps only the record, so no repaired id reaches the verb.
                application, repairs = redirect, ()
                verb = verbs[redirect.verb]
        if application.verb == "supersede" and "contradict" in verbs:
            kept = _user_contradicts_app(application, item.actor, entries, verbs["contradict"])
            if kept is not None:
                application, verb = kept, verbs["contradict"]
        application = _user_keeps_app_until(application, item.actor, entries, verb)
        for spec in verb.args:
            if spec.type != "entry_id":
                continue
            value = application.args.get(spec.name)
            if isinstance(value, str) and value in before and value not in relied:
                relied.append(value)
        result = apply_verb(
            entries,
            item.actor,
            verb,
            application,
            records=item.records,
            ids=ids,
            categories=categories,
        )
        if repairs and isinstance(result, Applied):
            result = replace(result, reason="; ".join(p for p in (result.reason, *repairs) if p))
        elif repairs:
            result = Dropped(result.verb, f"{result.reason} ({'; '.join(repairs)})")
        if isinstance(result, Applied):
            _bound_open_situation(entries, item.actor, result)
        placed = record_refs.landed_on(_bound_index(verb, item.application), result)
        if placed is not None:
            placed_on.setdefault(*placed)
        results.append(result)
    landed = _land_dropped_records(
        entries, pending, results, verbs=verbs, categories=categories, ids=ids, items=items
    )
    results.extend(landed)
    return Applications(tuple(results), tuple(relied))


def _bound_open_situation(entries: Entries, actor: Actor, result: Applied) -> None:
    """Give a situation this pass created or changed without an ``until`` the default end.

    The Core acts as itself (rule 4: an ``until`` is attention, not truth). Held work keeps its
    own end (rule 9) and an app's record gets one only from its app (rule 10), so those are left
    as they are. A commitment the user stated is left open too: rule 16 reads a commitment's
    ``until`` as the deadline the user gave, so a default there would have the Core say the user
    set a date they never said, and wake the Commander about it on every plan check. The model's
    own ``until``, or a plan keeping it, is what ends that one."""
    for entry_id in (*result.created, *result.changed):
        entry = entries.get(entry_id)
        if (
            entry is None
            or not entry.active
            or entry.tier is not Tier.SITUATION
            or entry.until is not None
            or (entry.category == COMMITMENT and entry.origin is Origin.USER)
        ):
            continue
        try:
            set_until(
                entries,
                core_actor(actor.event_id, at=actor.at, sources=actor.sources),
                entry_id,
                actor.at + DEFAULT_SITUATION_TTL,
            )
        except SurfaceError:
            continue


def _verb_of(item: Pending, verbs: Mapping[str, Verb]) -> Verb | None:
    """The verb ``item`` applies: a registered one, else a Core verb when the Core acts."""
    verb = verbs.get(item.application.verb)
    if verb is None and item.actor.core:
        verb = CORE_VERBS.get(item.application.verb)
    return verb


LANDED_CONFIDENCE = 0.9
"""The confidence of a rule 20 entry when the dropped application named none (an app's asserted
record still gets 1.0, rule 4)."""
LANDED_TTL = timedelta(days=3)
"""How long a rule 20 situation stays when the dropped application gave no usable ``until``: it
reaches the exit check like every situation, as rule 12's episode does (#1321 review F2)."""
DEFAULT_SITUATION_TTL = timedelta(days=7)
"""How long a situation stays that entered or changed without an ``until`` (#1279 direction 4).

The spec says every situation carries one and only ``until`` lets it go (§2, §9), so one the model
left out would never leave the surfaces; the prompts already demand one (#1148, #1158), and the
Core gives the default only where the model gave none. A week is the horizon the episode backfill
uses (#1148), and the exit check may keep it longer."""
RECORD_ARG = "record"
"""The record argument's name when the dropped verb is unknown or declares none (#1321 F1)."""


def _bound_index(verb: Verb | None, application: VerbApplication) -> object:
    """The record index an application names: by its verb's record argument, else ``record``."""
    name = verb.record_arg.name if verb is not None and verb.record_arg is not None else RECORD_ARG
    return application.args.get(name)


def _landed_placement(
    application: VerbApplication, category: Category | None, at: datetime
) -> dict[str, JsonValue]:
    """The tier and ``until`` a rule 20 observe carries: the dropped application's when usable,
    and a situation always gets an ``until`` so it leaves the surfaces in time (#1321 F2)."""
    placement: dict[str, JsonValue] = {}
    tier = application.args.get("tier")
    if tier not in (Tier.PROFILE.value, Tier.SITUATION.value):
        tier = None
    default = category.default_tier if category is not None else None
    effective = Tier(tier) if isinstance(tier, str) else default or Tier.SITUATION
    if isinstance(tier, str):
        placement["tier"] = tier
        reason = application.args.get("tier_reason")
        if isinstance(reason, str) and reason.strip():
            placement["tier_reason"] = reason
    if effective is not Tier.SITUATION:
        return placement
    until = None
    raw = application.args.get("until")
    if isinstance(raw, str):
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.tzinfo is not None and parsed > at:
            until = parsed
    placement["until"] = (until or at + LANDED_TTL).isoformat()
    return placement


def _land_dropped_records(
    entries: Entries,
    pending: Sequence[Pending],
    results: Sequence[Applied | Dropped],
    *,
    verbs: Mapping[str, Verb],
    categories: Mapping[str, Category],
    ids: Callable[[], str],
    items: Mapping[str, tuple[str, str]],
) -> list[Applied | Dropped]:
    """Rule 20 (#1318): an app event's record whose every binding application was dropped is
    observed as its own entry, so the app's facts never vanish with a model's bad verb.

    An unknown verb binds by its ``record`` argument. Held work (ADR-0039) keeps its one entry:
    the record reinforces it. A situation keeps the dropped application's tier and ``until``,
    else gets ``LANDED_TTL``. A record no application bound was left out by the model's
    judgment, and stays out.
    """
    observe = verbs.get("observe")
    if observe is None:
        return []
    placed: set[tuple[str, int]] = set()
    orphans: dict[tuple[str, int], tuple[Pending, Dropped]] = {}
    for item, result in zip(pending, results, strict=False):
        index = _bound_index(verbs.get(item.application.verb), item.application)
        if isinstance(index, bool) or not isinstance(index, int):
            continue
        if not 0 <= index < len(item.records):
            continue
        key = (item.actor.event_id, index)
        if isinstance(result, Applied):
            placed.add(key)
        elif item.actor.source_app is not None and not item.actor.user and not item.actor.core:
            orphans.setdefault(key, (item, result))
    landed: list[Applied | Dropped] = []
    for key, (item, dropped) in orphans.items():
        if key in placed:
            continue
        index = key[1]
        record = item.records[index]
        reason = f"rule 20: kept {item.actor.source_app}'s record after dropped {dropped.verb}"
        category = categories.get(record.category)
        held = find_held(entries.values(), category, record.data) if category else None
        if held is None and category is not None:
            # ADR-0046 point 4: the entry holding the app's handle, else one of the same
            # identity, takes the record (its handle joins after the verbs) instead of a duplicate.
            held = _holder_of(items.get(item.actor.event_id), category, record, entries)
            held = held or find_same(entries.values(), category, record.data)
        if held is not None and "reinforce" in verbs:
            verb = verbs["reinforce"]
            args: dict[str, JsonValue] = {"entry": held.entry_id, "record": index}
        else:
            verb = observe
            confidence = item.application.args.get("confidence")
            if (
                isinstance(confidence, bool)
                or not isinstance(confidence, int | float)
                or not 0.0 <= confidence <= 1.0
            ):
                confidence = LANDED_CONFIDENCE  # a confidence that broke the verb breaks this too
            args = {
                "record": index,
                "confidence": confidence,
                **_landed_placement(item.application, category, item.actor.at),
            }
        application = VerbApplication(verb=verb.name, args=args, reason=reason)
        landed.append(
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
    return landed


def _restates(category: Category, record: ExtractRecord, holder: Entry) -> bool:
    """Whether ``record`` restates ``holder``: nothing both carry differs and the identity is
    the same (#1143).

    An unusable identity (a category without a hint, or a record missing one of its fields) can
    neither confirm nor deny sameness, so only the fields decide."""
    if differs(category, record.data, holder.claim.data):
        return False
    mine, held = identity_key(category, record.data), identity_key(category, holder.claim.data)
    return not (mine is not None and held is not None and mine != held)


def _holder_of(
    item: tuple[str, str] | None,
    category: Category,
    record: ExtractRecord,
    entries: Entries,
) -> Entry | None:
    """The active entry holding ``item``'s handle, when the record restates it: the same
    category and identity, and no field both carry differs (a changed report is a new claim,
    #1143)."""
    if item is None:
        return None
    holder = find_holder(entries.values(), *item)
    if holder is None or holder.category != category.name:
        return None
    return holder if _restates(category, record, holder) else None


def _handle_redirect(
    application: VerbApplication,
    item: tuple[str, str] | None,
    records: Sequence[ExtractRecord],
    entries: Entries,
    categories: Mapping[str, Category],
) -> VerbApplication | None:
    """ADR-0046 point 3: an observe of an item whose app's handle an entry holds reinforces it."""
    index = application.args.get("record")
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(records):
        return None
    record = records[index]
    name = application.args.get("category")
    category = categories.get(name if isinstance(name, str) else record.category)
    if category is None or item is None:
        return None
    links = application.args.get("links")
    if isinstance(links, list) and any(
        isinstance(link, dict) and link.get("kind") == "contradicts" for link in links
    ):
        return None  # rule 11 needs the link, as the identity redirect keeps it (#697, #1333 F4)
    holder = _holder_of(item, category, record, entries)
    if holder is None:
        return None
    reason = f"the entry holding {item[0]}'s handle {item[1]}; {application.reason}"
    return VerbApplication(
        verb="reinforce", args={"entry": holder.entry_id, "record": index}, reason=reason
    )


def _handle_update_redirect(
    application: VerbApplication,
    item: tuple[str, str] | None,
    actor: Actor,
    records: Sequence[ExtractRecord],
    entries: Entries,
    categories: Mapping[str, Category],
    verbs: Mapping[str, Verb],
) -> VerbApplication | None:
    """#697: a creation about an item this app already holds the handle for updates that entry.

    The handle is the app's own word that the new record is the item it already reported: a
    creation for it the restatement check let through would leave one item on the surface twice,
    the older claim with no handle left to it once the handle moves. The application becomes the
    app's own update instead — ``replace`` overwrites a situation's claim in place, ``supersede``
    retires a profile entry into the new one — so the item keeps one entry.

    Narrow on purpose. Only an app event naming an item, only with the app's own attested record
    (another app's changed report is a new record, ADR-0046 point 5), only an entry no other app
    addresses (two apps reporting one item differently disagree, and that is for rule 11 to
    settle, ADR-0046 point 4), only an entry of the record's category and the tier its creation
    would have had, and never with links: a contradiction keeps both entries for rule 11 to mark
    the challenge (#766), and neither verb carries a link.
    """
    index = application.args.get("record")
    if item is None:
        return None
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(records):
        return None
    record = records[index]
    app = item[0]
    if actor.user or actor.core or actor.source_app != app or not record.asserted:
        return None
    if application.args.get("links"):
        return None
    holder = find_holder(entries.values(), *item)
    if holder is None or holder.origin is not Origin.APP or holder.source_app != app:
        return None  # not this app's own record (rule 5), or nothing to update
    if holder.hold is not None:
        return None  # held work keeps its one entry by reinforcing it (rule 15)
    if any(handle.app != app for handle in holder.handles):
        return None  # another app addresses the item too: two apps disagree, not one item
    name = application.args.get("category")
    category = categories.get(name if isinstance(name, str) else record.category)
    if category is None or category.name != holder.category or _restates(category, record, holder):
        return None
    tier = application.args.get("tier")
    if tier not in (None, Tier.PROFILE.value, Tier.SITUATION.value):
        return None
    wanted = Tier(tier) if isinstance(tier, str) else category.default_tier or Tier.SITUATION
    if wanted is not holder.tier:
        return None  # the creation would move it between tiers: the model's judgment stands
    verb = verbs.get("replace" if holder.tier is Tier.SITUATION else "supersede")
    if verb is None:
        return None
    text = application.args.get("text")
    data = application.args.get("data")
    args: dict[str, JsonValue] = {
        "entry": holder.entry_id,
        "text": text if isinstance(text, str) and text.strip() else record.text,
        "data": data if isinstance(data, dict) else record.data,
        "record": index,
    }
    until = application.args.get("until")
    if holder.tier is Tier.SITUATION and isinstance(until, str):
        args["until"] = until
    if holder.tier is Tier.PROFILE:
        confidence = application.args.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, int | float):
            confidence = holder.confidence
        args["category"] = holder.category
        args["tier"] = holder.tier.value
        args["confidence"] = confidence
    reason = (
        f"{OVERWRITE_REASON} {app}'s handle {item[1]} on {holder.entry_id}; "
        f"{application.reason or 'the app reported a change'}"
    )
    return VerbApplication(verb=verb.name, args=args, reason=reason)


def _user_contradicts_app(
    application: VerbApplication, actor: Actor, entries: Entries, contradict: Verb
) -> VerbApplication | None:
    """A user's ``supersede`` of an app's own record, as the ``contradict`` that keeps both.

    Rule 10 forbids the retirement, which would drop the whole application and the user's words
    with it; ``contradict`` keeps the arguments it takes and links the two entries instead.
    """
    target = entries.get(str(application.args.get("entry")))
    if not actor.user or target is None or target.origin is not Origin.APP:
        return None
    names = {spec.name for spec in contradict.args}
    args = {name: value for name, value in application.args.items() if name in names}
    reason = f"{application.reason}; rule 10: kept {target.source_app}'s record, contradicted"
    return VerbApplication(verb=contradict.name, args=args, reason=reason)


def _user_keeps_app_until(
    application: VerbApplication, actor: Actor, entries: Entries, verb: Verb
) -> VerbApplication:
    """A user's application without the ``until`` only an app record's own app may set.

    Rule 10 refuses an ``until`` that gives the record an end it did not have or brings its end
    forward (the next let-go would retire it early), which would drop the whole application and
    the user's correction with it; the rest still applies.
    """
    target = entries.get(str(application.args.get("entry")))
    if not actor.user or target is None or target.origin is not Origin.APP:
        return application
    names = [
        str(effect.args["until"]).removeprefix("$")
        for effect in verb.effects
        if effect.primitive == "set_until"
        and effect.args.get("entry_id") == "$entry"
        and str(effect.args.get("until", "")).startswith("$")
    ]
    args = dict(application.args)
    stripped = False
    for name in names:
        value = args.get(name)
        try:
            until = datetime.fromisoformat(str(value)) if isinstance(value, str) else None
        except ValueError:
            continue  # apply_verb names a malformed until
        if until is None or until.tzinfo is None:
            continue
        if target.until is None or until <= actor.at or until < target.until:
            del args[name]
            stripped = True
    if not stripped:
        return application
    reason = f"{application.reason}; rule 10: kept {target.source_app}'s until"
    return application.model_copy(update={"args": args, "reason": reason})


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
    """Reinforce an entry of the same identity and tier, unless observation intent differs.

    A held work item always reinforces its holder-bearing entry (#792), even if the observation
    carries a contradiction: user or other app observations must not bypass the holder invariant.
    Otherwise explicit contradictions retain their link for user supersession (rule 14, #697);
    benign links are still ordinary duplicate evidence (#389). Profile and situation observations
    never reinforce across tiers, and same-tier situations may refresh their expiry.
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
    data = args.get("data")
    if not isinstance(data, dict):
        data = record.data
    if category is None:
        return None

    # ADR-0039: held work must never split into a second entry or lose its holder.
    held = find_held(entries.values(), category, data)
    if held is not None:
        return VerbApplication(
            verb="reinforce",
            args={"entry": held.entry_id, "record": index},
            reason=f"the work {held.entry_id} holds; {application.reason}",
        )

    links = args.get("links")
    if links is not None and not isinstance(links, list):
        return None
    if isinstance(links, list) and any(
        isinstance(link, dict) and link.get("kind") == "contradicts" for link in links
    ):
        return None

    tier = args.get("tier")
    if tier not in (None, Tier.PROFILE.value, Tier.SITUATION.value):
        return None
    wanted_tier = Tier.SITUATION if tier == Tier.SITUATION.value else Tier.PROFILE
    # Explicit profile + until is invalid; let the original observe report its validation error.
    if wanted_tier is Tier.PROFILE and args.get("until") is not None:
        return None
    if category.default_tier is not Tier.PROFILE:
        return None
    entry = find_same(
        (candidate for candidate in entries.values() if candidate.tier is wanted_tier),
        category,
        data,
    )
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
    if until is not None and wanted_tier is Tier.SITUATION:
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
        claim=Claim(text=f"User asked: {text}", data={REQUEST_FIELD: text}),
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
