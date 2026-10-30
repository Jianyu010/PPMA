"""Rule 20 (#1318): an app's record whose binding verb was dropped lands as its own entry.

The system test (``tests/api/test_app_records_land.py``) covers the live burst; these cover the
edges: a record another application placed is not landed twice, and a record nobody bound stays
out (the model's judgment).
"""

from datetime import timedelta

from ppma.core.ingestor.applying import DEFAULT_SITUATION_TTL, LANDED_TTL, Pending, apply_all
from ppma.core.surface.categories import BUILTIN_CATEGORIES, by_name
from ppma.core.surface.entry import Entries, Origin, Tier
from ppma.core.surface.primitives import Actor
from ppma.core.surface.verb_types import ExtractRecord, VerbApplication
from ppma.core.surface.verbs import BUILTIN_VERBS
from tests.core.surface.helpers import T0, add, app_actor, counter_ids

VERBS = {verb.name: verb for verb in BUILTIN_VERBS}
CATEGORIES = by_name(BUILTIN_CATEGORIES)
UNKNOWN = "01M5M803E4ADZQ83V7ERSRT64X"
RECORDS = (
    ExtractRecord(
        category="fact",
        text="Tennis with friends",
        data={"id": "7A0F6AF9", "writable": True},
        asserted=True,
    ),
)


def _reinforce_unknown(actor: Actor) -> Pending:
    application = VerbApplication(
        verb="reinforce", args={"entry": UNKNOWN, "record": 0}, reason="same event"
    )
    return Pending(actor, application, RECORDS)


def test_a_dropped_reinforce_of_an_apps_record_observes_it() -> None:
    entries: Entries = {}
    outcome = apply_all(
        entries,
        [_reinforce_unknown(app_actor("eventkit"))],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    assert [result.verb for result in outcome.dropped] == ["reinforce"]
    [landed] = outcome.applied
    assert landed.verb == "observe"
    assert "rule 20: kept eventkit's record after dropped reinforce" in landed.reason
    [created] = entries.values()
    assert created.origin is Origin.APP
    assert created.source_app == "eventkit"
    assert created.claim.data == {"id": "7A0F6AF9", "writable": True}


def test_a_record_another_application_placed_is_not_landed_twice() -> None:
    entries: Entries = {}
    actor = app_actor("eventkit")
    observe = VerbApplication(verb="observe", args={"record": 0, "confidence": 0.9}, reason="new")
    outcome = apply_all(
        entries,
        [_reinforce_unknown(actor), Pending(actor, observe, RECORDS)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    assert len(entries) == 1
    assert all("rule 20" not in result.reason for result in outcome.applied)


def test_a_record_no_application_bound_stays_out() -> None:
    entries: Entries = {}
    outcome = apply_all(
        entries,
        [
            Pending(
                app_actor("eventkit"),
                VerbApplication(verb="reinforce", args={"entry": UNKNOWN}, reason="no record"),
                RECORDS,
            )
        ],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    assert entries == {}
    assert not outcome.applied


def test_a_record_an_unknown_verb_bound_lands() -> None:
    """#1321 review F1: a misspelt verb still names its record by ``record``."""
    entries: Entries = {}
    typo = VerbApplication(verb="reinforces", args={"entry": UNKNOWN, "record": 0}, reason="x")
    outcome = apply_all(
        entries,
        [Pending(app_actor("eventkit"), typo, RECORDS)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    assert [result.reason for result in outcome.dropped] == ["not a registered verb"]
    [created] = entries.values()
    assert created.claim.data == {"id": "7A0F6AF9", "writable": True}


def test_a_landed_situation_gets_an_until() -> None:
    """#1321 review F2: a situation always leaves the surfaces; with no usable ``until`` from
    the dropped application it gets ``LANDED_TTL``."""
    entries: Entries = {}
    actor = app_actor("eventkit")
    apply_all(
        entries, [_reinforce_unknown(actor)], verbs=VERBS, categories=CATEGORIES, ids=counter_ids()
    )
    [created] = entries.values()
    assert created.tier is Tier.SITUATION
    assert created.until == actor.at + LANDED_TTL


def test_a_record_landed_on_an_open_situation_gets_the_default_end() -> None:
    """#1279 review F3: rule 20's landed results go through the same default pass, so a record
    landed on an open situation leaves it no more endless than the model's own ``observe``."""
    entries: Entries = {}
    add(
        entries,
        Actor(event_id="ev0", at=T0, source_app=None, user=False),
        entry_id="d1",
        category="decision",
        text="Builds with uv",
        data={"owner": "user", "question": "build tool"},
        origin=Origin.EXTRACTED,
    )
    records = (
        ExtractRecord(
            category="decision",
            text="Builds with uv",
            data={"owner": "user", "question": "build tool"},
            asserted=True,
        ),
    )
    outcome = apply_all(
        entries,
        [
            Pending(
                app_actor("notes"),
                VerbApplication(verb="reinforce", args={"entry": UNKNOWN, "record": 0}, reason="x"),
                records,
            )
        ],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    [landed] = outcome.applied
    assert landed.verb == "reinforce", "the record reinforced the entry it is the same as"
    assert entries["d1"].until == T0 + DEFAULT_SITUATION_TTL
    assert entries["d1"].until_default


def test_a_landed_record_keeps_the_dropped_tier_and_until() -> None:
    """An out-of-range confidence drops the observe; the record still lands (at 1.0, rule 4)
    with the tier and ``until`` the model gave."""
    entries: Entries = {}
    actor = app_actor("eventkit")
    until = actor.at + timedelta(hours=5)
    situation = VerbApplication(
        verb="observe",
        args={
            "record": 0,
            "confidence": 2.0,
            "tier": "situation",
            "until": until.isoformat(),
        },
        reason="out of range",
    )
    profile = VerbApplication(
        verb="observe",
        args={
            "record": 1,
            "confidence": 2.0,
            "tier": "profile",
            "tier_reason": "lasting",
        },
        reason="out of range",
    )
    records = (*RECORDS, ExtractRecord(category="fact", text="Plays tennis", asserted=True))
    outcome = apply_all(
        entries,
        [Pending(actor, situation, records), Pending(actor, profile, records)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    assert len(outcome.dropped) == 2
    by_text = {entry.claim.text: entry for entry in entries.values()}
    assert by_text["Tennis with friends"].until == until
    assert by_text["Plays tennis"].tier is Tier.PROFILE
    assert by_text["Plays tennis"].until is None
    assert by_text["Plays tennis"].tier_reason == "lasting"
    assert all("rule 20" in result.reason for result in outcome.applied)
