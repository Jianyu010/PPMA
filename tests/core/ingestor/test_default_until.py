"""A situation the model left without an ``until`` gets the Core's default end (#1279).

The spec says every situation carries an ``until`` and that only ``until`` lets it leave the
surfaces (§2, §9); a model that leaves it out would otherwise add an entry nothing can retire.
Held work (rule 9) and an app's own record (rule 10) keep their own end. The Core marks its default
``until_default``: it is attention, not a date someone stated, so rule 16 never reads it as the
user's deadline — including on a commitment the user stated.
"""

from datetime import timedelta

from ppma.core.ingestor.applying import DEFAULT_SITUATION_TTL, Pending, apply_all
from ppma.core.surface.categories import BUILTIN_CATEGORIES, by_name
from ppma.core.surface.entry import Entries, Origin, Tier
from ppma.core.surface.primitives import Actor
from ppma.core.surface.verb_types import ExtractRecord, VerbApplication
from ppma.core.surface.verbs import BUILTIN_VERBS
from tests.core.surface.helpers import T0, app_actor, counter_ids, user_actor

VERBS = {verb.name: verb for verb in BUILTIN_VERBS}
CATEGORIES = by_name(BUILTIN_CATEGORIES)
RECORDS = (
    ExtractRecord(
        category="fact",
        text="Lives in Berlin",
        data={"id": "9C1D2E3F", "subject": "home city"},
        asserted=True,
    ),
)


def model_actor() -> Actor:
    """The actor of an event the model read: not the user, not an app, not the Core."""
    return Actor(event_id="ev1", at=T0, source_app=None, user=False)


def _observe(actor: Actor, **args: object) -> Pending:
    application = VerbApplication(verb="observe", args={"record": 0, **args}, reason="new")
    return Pending(actor, application, RECORDS)


def test_a_situation_the_model_left_open_gets_the_default_end() -> None:
    entries: Entries = {}
    apply_all(
        entries, [_observe(model_actor(), confidence=0.9)], verbs=VERBS, categories=CATEGORIES,
        ids=counter_ids(),
    )  # fmt: skip
    [created] = entries.values()
    assert created.tier is Tier.SITUATION
    assert created.origin is Origin.EXTRACTED
    assert created.until == T0 + DEFAULT_SITUATION_TTL
    assert created.until_default, "the Core marks its own end, so rule 16 never reads it as a date"


def test_a_usable_model_until_is_kept() -> None:
    entries: Entries = {}
    ahead = T0 + timedelta(days=2)
    apply_all(
        entries,
        [_observe(model_actor(), confidence=0.9, until=ahead.isoformat())],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    [created] = entries.values()
    assert created.until == ahead, "the model's own end stands; the default only fills silence"
    assert not created.until_default, "an end the model stated is not the Core's default"


def test_an_apps_own_record_keeps_its_end_to_its_app() -> None:
    """Rule 10: only its app gives an app's record an ``until``, so the Core adds none."""
    entries: Entries = {}
    apply_all(
        entries,
        [_observe(app_actor("contacts"), confidence=0.9)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    [created] = entries.values()
    assert created.origin is Origin.APP
    assert created.until is None


def test_a_commitment_the_user_stated_gets_the_default_marked_as_the_cores() -> None:
    """Rule 16 reads a commitment's ``until`` as the deadline the user gave. The Core's default
    would invent one the user never said if the check could not tell them apart, so the default
    comes with ``until_default`` and rule 16 leaves it alone (#1279 review F1, F2)."""
    entries: Entries = {}
    apply_all(
        entries,
        [
            Pending(
                user_actor(),
                VerbApplication(
                    verb="observe", args={"record": 0, "confidence": 0.9}, reason="said"
                ),
                (
                    ExtractRecord(
                        category="commitment",
                        text="Ships the release on Friday",
                        data={"id": "7A2B", "due": "2026-10-17"},
                        asserted=True,
                    ),
                ),
            )
        ],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    [created] = entries.values()
    assert created.origin is Origin.USER
    assert created.tier is Tier.SITUATION
    assert created.until == T0 + DEFAULT_SITUATION_TTL
    assert created.until_default, "the Core marks it: the week is its own, not the user's date"


def test_a_models_own_until_clears_the_cores_mark() -> None:
    """Only the Core's default carries ``until_default``: once the model states an end, rule 16
    reads it as a date again."""
    entries: Entries = {}
    apply_all(
        entries, [_observe(model_actor(), confidence=0.9)], verbs=VERBS, categories=CATEGORIES,
        ids=counter_ids(),
    )  # fmt: skip
    [entry] = entries.values()
    assert entry.until_default
    ahead = T0 + timedelta(days=2)
    apply_all(
        entries,
        [
            Pending(
                model_actor(),
                VerbApplication(
                    verb="reinforce",
                    args={"entry": entry.entry_id, "until": ahead.isoformat()},
                    reason="said when",
                ),
                (),
            )
        ],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    assert entries[entry.entry_id].until == ahead
    assert not entries[entry.entry_id].until_default


def test_a_profile_entry_promoted_to_a_situation_gets_the_default_end() -> None:
    entries: Entries = {}
    actor = model_actor()
    apply_all(
        entries,
        [_observe(actor, confidence=0.6, tier=Tier.PROFILE.value)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    [entry] = entries.values()
    assert entry.until is None, "a profile carries no end"
    apply_all(
        entries,
        [
            Pending(
                actor,
                VerbApplication(
                    verb="promote",
                    args={
                        "entry": entry.entry_id,
                        "confidence": 0.7,
                        "tier": Tier.SITUATION.value,
                    },
                    reason="now current",
                ),
                (),
            )
        ],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    assert entries[entry.entry_id].tier is Tier.SITUATION
    assert entries[entry.entry_id].until == T0 + DEFAULT_SITUATION_TTL
