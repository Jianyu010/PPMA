"""What the user's own words do to memory beyond the verbs (spec §14 rule 14, #691).

Three deterministic rules, none of them a model call:

- ``supersede_contradicted``: a new entry the user's event made that ``contradicts`` an entry
  PPMA held replaces it (retired, ``replaced_by`` the new one). The user's newer word wins over
  an older instruction or a belief PPMA inferred; an app's own record is kept (the app holds it,
  rule 5), and a lasting entry is never retired for a situation (a one-week exception does not
  end a standing preference).
- ``merge_restatements``: two new entries one user event made that say the same thing in other
  words ("Stop checking X" and "The user told PPMA to stop checking X") become one: the lasting
  one, else the first, is kept and the other retired as replaced by it.
- ``answered_requests``: the rule 2 episode that holds a ``user.request`` (``User asked: …``) is
  retired once a Commander decision on the wake that request's intake left commits. A question
  or a one-off ask is disposable: kept until answered, never left on the surface for every
  later wake to answer again. A failed ask decides nothing, so the episode stays until its
  ``until``.
"""

import re
from collections.abc import Collection, Mapping, Sequence

from ppma.core.surface.entry import Entries, Entry, Link, LinkKind, Origin, Tier
from ppma.core.surface.primitives import Actor, add_link, retire

REQUEST_FIELD = "request"
"""The ``claim.data`` field of the rule 2 episode: the request's text (``applying``)."""

_FILLER_WORDS = (
    "a an and as at be by for from i in is it me my of on or our please ppma said says so that "
    "the their they this to told user user's was we with you your"
)
_FILLER = frozenset(_FILLER_WORDS.split())
"""Words that carry no claim of their own: who said it, articles, prepositions."""

RESTATES = 0.8
"""The share of the shorter claim's words the longer one must hold to restate it."""


def _words(text: str) -> frozenset[str]:
    return frozenset(word for word in re.findall(r"[\w']+", text.casefold()) if word not in _FILLER)


def restates(one: str, other: str) -> bool:
    """Whether two claims say the same thing in other words.

    The shorter claim's content words (at least three, filler left out) are, for the most part
    (``RESTATES``), all in the longer one.
    """
    a, b = _words(one), _words(other)
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if len(shorter) < 3:
        return False
    return len(shorter & longer) / len(shorter) >= RESTATES


def made_by(entries: Entries, before: Mapping[str, Entry], event_id: str) -> list[Entry]:
    """The active entries created in this run with evidence from ``event_id``, in id order."""
    return [
        entries[entry_id]
        for entry_id in sorted(entries)
        if entry_id not in before
        and entries[entry_id].active
        and any(replica.event_id == event_id for replica in entries[entry_id].evidence)
    ]


def challenge_links(entries: Entries, old: Entry) -> tuple[Link, ...]:
    """The ``contradicts`` links from the user's ``old`` entry to an app's active record.

    They carry the user's challenge of that record (#1143): an entry that replaces ``old`` takes
    them over, or the record would be left unchallenged when the user restates the correction.
    """
    if old.origin is not Origin.USER:
        return ()
    return tuple(
        link
        for link in old.links
        if link.kind is LinkKind.CONTRADICTS
        and (record := entries.get(link.to)) is not None
        and record.active
        and record.origin is Origin.APP
    )


def supersede_contradicted(
    entries: Entries, before: Mapping[str, Entry], actor: Actor
) -> list[str]:
    """Retire what the user's new entries contradict; rationale lines, one per retirement."""
    if not actor.user:
        return []
    lines: list[str] = []
    for new in made_by(entries, before, actor.event_id):
        for link in new.links:
            old = entries.get(link.to)
            if (
                link.kind is not LinkKind.CONTRADICTS
                or link.to not in before
                or old is None
                or not old.active
                or old.origin is Origin.APP
                or (old.tier is Tier.PROFILE and new.tier is not Tier.PROFILE)
            ):
                continue
            for carried in challenge_links(entries, old):
                # #1143 review F1: the newer word keeps challenging the app's record.
                if not entries[new.entry_id].has_link(carried.kind, carried.to):
                    add_link(entries, actor, new.entry_id, carried.kind, carried.to)
            reason = f"superseded by the user's newer word ({new.entry_id})"
            retire(entries, actor, old.entry_id, reason, replaced_by=new.entry_id)
            lines.append(f"rule 14: {new.entry_id} supersedes {old.entry_id}")
    return lines


def merge_restatements(entries: Entries, before: Mapping[str, Entry], actor: Actor) -> list[str]:
    """One entry per thing the user said: a new entry restating another is retired into it."""
    if not actor.user:
        return []
    made = made_by(entries, before, actor.event_id)
    # The lasting entry is the one kept: the standing instruction, not the episode of saying it.
    made.sort(key=lambda entry: (entry.tier is not Tier.PROFILE, entry.entry_id))
    lines: list[str] = []
    kept: list[Entry] = []
    for entry in made:
        same = next((held for held in kept if restates(held.claim.text, entry.claim.text)), None)
        if same is None:
            kept.append(entry)
            continue
        for carried in challenge_links(entries, entry):
            # #1162 F4: the entry kept keeps challenging the app's record.
            if not entries[same.entry_id].has_link(carried.kind, carried.to):
                add_link(entries, actor, same.entry_id, carried.kind, carried.to)
        retire(entries, actor, entry.entry_id, f"restates {same.entry_id}", same.entry_id)
        lines.append(f"rule 14: {entry.entry_id} restates {same.entry_id}; one entry kept")
    return lines


def is_request_episode(entry: Entry) -> bool:
    """The rule 2 episode of a ``user.request``: an active user ``episode`` holding its text."""
    return (
        entry.active
        and entry.category == "episode"
        and entry.tier is Tier.SITUATION
        and entry.origin is Origin.USER
        and REQUEST_FIELD in entry.claim.data
    )


def answered_requests(
    entries: Entries,
    named: Collection[str],
    actor: Actor,
    *,
    decision_id: str,
    keep: Collection[str] = (),
) -> tuple[Entry, ...]:
    """Retire the request episodes among ``named`` (a ``user_request`` wake's refs) a decision
    answered.

    Only an episode with its one replica (the request's): one the user's later words reinforced
    holds more than the question. ``keep`` are entries the decision's plans are bound to (a plan
    step reads them later). ``actor`` is the Core actor.
    """
    retired: list[Entry] = []
    for entry_id in dict.fromkeys(named):
        entry = entries.get(entry_id)
        if (
            entry is None
            or entry_id in keep
            or not is_request_episode(entry)
            or max(entry.evidence_count, len(entry.evidence)) > 1
        ):
            continue
        retired.append(retire(entries, actor, entry_id, f"answered by decision {decision_id}"))
    return tuple(retired)


def user_actors(actors: Sequence[Actor]) -> list[Actor]:
    """The distinct user actors among ``actors`` (one per event), in order."""
    seen: dict[str, Actor] = {}
    for actor in actors:
        if actor.user and actor.event_id not in seen:
            seen[actor.event_id] = actor
    return list(seen.values())
