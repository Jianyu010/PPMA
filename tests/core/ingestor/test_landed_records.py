"""Rule 20 (#1318): an app's record whose binding verb was dropped lands as its own entry.

The system test (``tests/api/test_app_records_land.py``) covers the live burst; these cover the
edges: a record another application placed is not landed twice, and a record nobody bound stays
out (the model's judgment).
"""

from ppma.core.ingestor.applying import Pending, apply_all
from ppma.core.surface.categories import BUILTIN_CATEGORIES, by_name
from ppma.core.surface.entry import Entries, Origin
from ppma.core.surface.primitives import Actor
from ppma.core.surface.verb_types import ExtractRecord, VerbApplication
from ppma.core.surface.verbs import BUILTIN_VERBS
from tests.core.surface.helpers import app_actor, counter_ids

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
