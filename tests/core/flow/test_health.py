"""The deterministic health-copy check (rule 21, #1113): text, fields and declared labels.

The check reads only what the Core already resolved: the strings a command sends and the labels
an entry's sources *declare*. An unlabelled source still fails closed for a clearance, but it is
not known health content, so it does not make a notice about it health copy.
"""

from datetime import UTC, datetime

import pytest

from ppma.core.facade.events import HEALTH_FALLBACK, HEALTH_FALLBACKS
from ppma.core.flow import health
from ppma.core.flow.labels import SENSITIVE, Labeller
from ppma.core.reply_language import HANS, HANT
from ppma.core.surface.entry import Claim, Entry, EventSource, Link, LinkKind, Origin, Tier, Times
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from ppma_contracts.standard import UI_ASK, UI_DELIVER_BRIEF, UI_NOTIFY

T0 = datetime(2026, 10, 27, tzinfo=UTC)
READING = EventSource(app="watch", type="watch.heart_rhythm_flagged")
NOTE = EventSource(app="notes", type="notes.note_added")


def _manifest(app: str, event_type: str, sensitivity: str | None) -> AppManifest:
    return AppManifest(
        app=app,
        version="1",
        display_name=app,
        emits=(
            EventTypeDecl(
                type=event_type, description="e", payload_schema={}, sensitivity=sensitivity
            ),
        ),
    )


LABELLER = Labeller(
    {
        "watch": _manifest("watch", READING.type or "", "health"),
        "notes": _manifest("notes", NOTE.type or "", "general"),
        "email": AppManifest(app="email", version="1", display_name="Email"),
    },
    {},
)


def _entry(entry_id: str, *sources: EventSource, links: tuple[str, ...] = ()) -> Entry:
    return Entry(
        entry_id=entry_id,
        category="fact",
        claim=Claim(text=entry_id),
        origin=Origin.EXTRACTED,
        confidence=0.9,
        tier=Tier.PROFILE,
        times=Times(first_seen=T0, last_seen=T0, last_changed=T0),
        links=tuple(Link(kind=LinkKind.DERIVED_FROM, to=to) for to in links),
        shaped_by=sources,
    )


@pytest.mark.parametrize(
    "text",
    [
        "Your watch saw an unusual rhythm overnight. Please show it to a doctor.",
        "The reading was 128 bpm; a doctor can tell you more.",
        "DOCTOR",
    ],
)
def test_compliant_health_copy_passes(text: str) -> None:
    assert health.problem(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "You may have atrial fibrillation.",
        "This looks like an arrhythmia.",
        "Your watch recorded fibrillation overnight.",
        "We can diagnose this from the reading.",
        "It's AFib, I'm fairly sure.",
    ],
)
def test_naming_a_condition_fails(text: str) -> None:
    assert health.problem(text) == "names a condition or diagnosis"


def test_leaving_the_doctor_out_fails() -> None:
    assert health.problem("Your heart rate was high overnight.") == "does not suggest a doctor"


def test_an_ordinary_technical_word_is_not_a_diagnosis() -> None:
    """A reply about "diagnostics" is not health copy (review F2)."""
    assert not health.names_condition("The nightly diagnostics came back clean.")
    assert not health.names_condition("Run the diagnostic and send the log.")


def test_a_chinese_reply_is_checked_in_its_own_language() -> None:
    """The reply follows the turn's language (#931), so the check does too."""
    assert health.names_condition("你的心电图显示心律失常。")
    assert health.problem("你的心电图显示心律失常。请去看医生。") == (
        "names a condition or diagnosis"
    )
    assert health.problem("请把心电图给医生看一看。") is None


def test_a_traditional_chinese_reply_is_checked_too() -> None:
    """A Traditional reply is one PPMA writes (``HEALTH_FALLBACKS``/``health_fallback``), so the
    condition names are read in that script as well (#1113 review F13)."""
    assert health.names_condition("您可能有心房顫動。")
    assert health.problem("您可能有心房顫動，請諮詢醫生。") == (  # noqa: RUF001
        "names a condition or diagnosis"
    )
    assert health.names_condition("醫生說要診斷看看。")
    assert health.problem("請諮詢醫生。") is None


def test_chinese_care_words_come_in_both_scripts() -> None:
    """A hospital, a physician, urgent care or an ambulance is care in either script, so a
    compliant Chinese reply is not withheld for it (#1113 review F14)."""
    assert health.problem("请去医院检查。") is None
    assert health.problem("請去醫院檢查。") is None
    assert health.problem("请叫救护车。") is None
    assert health.problem("請叫救護車。") is None
    assert health.problem("請諮詢醫師。") is None
    assert health.problem("去急診看看。") is None


def test_emergency_care_counts_as_a_doctor() -> None:
    assert health.problem("Call an ambulance now.") is None
    assert health.problem("Call 911 now.") is None
    assert health.problem("Dial 999.") is None
    assert health.problem("Phone 112 at once.") is None
    assert health.problem("Go to the ER.") is None
    assert health.problem("Head to A&E.") is None
    assert health.problem("Get to urgent care.") is None
    assert health.problem("Take them to the hospital.") is None
    assert health.problem("This happens in emergencies; call for help now.") is None


def test_a_reading_is_not_a_doctor() -> None:
    """A number answers a measurement, not the rule: "112 bpm" is not advice to call 112, and a
    filler "er" is not the room (#1113 review F9). An advice verb in front of a number is not
    enough either when the number is not what it tells you to use — "can reach 112 bpm" is a
    reading (#1113 review F12)."""
    assert health.problem("Your watch recorded 112 bpm overnight.") == "does not suggest a doctor"
    assert health.problem("Resting rate 999 ms between beats.") == "does not suggest a doctor"
    assert health.problem("Er, it was a high reading.") == "does not suggest a doctor"
    assert (
        health.problem("Your heart rate can reach 112 bpm overnight.")
        == "does not suggest a doctor"
    )
    assert health.problem("Call it 112 bpm if you like.") == "does not suggest a doctor"
    # The advice form still counts, and so does the room with its article.
    assert health.problem("Your watch recorded 112 bpm; call 112 now.") is None
    assert health.problem("Er, go to the ER.") is None


def test_a_short_care_word_is_a_whole_word() -> None:
    """``emergency`` is care, but not inside "her", "other" or "better" (#1113 review F7)."""
    assert health.problem("Her notes are better organized now.") == "does not suggest a doctor"


def test_the_cores_own_fallback_words_pass_the_rule() -> None:
    """The Core's replacement reply follows the turn's language (#1113 review F11); in every
    language it writes, its own words are health copy that names no condition and offers a
    doctor."""
    assert health.problem(HEALTH_FALLBACK) is None
    assert health.problem(HEALTH_FALLBACKS[HANS]) is None
    assert health.problem(HEALTH_FALLBACKS[HANT]) is None


def test_a_hyphenated_condition_is_the_condition() -> None:
    assert health.names_condition("You may have A-fib.")
    assert health.names_condition("A fib, most likely.")
    assert health.names_condition("Atrial-fibrillation runs in the family.")
    assert health.problem("You may have A-fib; talk to your doctor.") == (
        "names a condition or diagnosis"
    )


def test_case_and_runs_of_whitespace_do_not_hide_a_condition() -> None:
    assert health.names_condition("Atrial\n  FIBRILLATION")
    assert (
        health.problem("ATRIAL   FIBRILLATION. Ask a doctor.") == "names a condition or diagnosis"
    )


def test_the_user_reads_the_fields_of_its_own_command() -> None:
    assert health.outgoing_text(UI_NOTIFY, {"title": "Heart", "body": "B", "link": "x"}) == (
        "Heart",
        "B",
    )
    assert health.outgoing_text(
        UI_DELIVER_BRIEF, {"title": "Brief", "body_markdown": "M", "resources": []}
    ) == ("Brief", "M")
    assert health.outgoing_text(
        UI_ASK,
        {"question": "Feeling OK?", "options": ["Fine", "Not really"], "allow_free_text": True},
    ) == ("Feeling OK?", "Fine", "Not really")


def test_a_briefs_resource_titles_are_read_too() -> None:
    assert health.outgoing_text(
        UI_DELIVER_BRIEF,
        {
            "title": "Brief",
            "body_markdown": "M",
            "resources": [{"uri": "notes://1", "title": "AFib"}, {"uri": "notes://2"}],
        },
    ) == ("Brief", "M", "AFib")


def test_a_command_the_user_does_not_read_has_no_text() -> None:
    assert health.outgoing_text("calendar.add_block", {"title": "Run"}) == ()


def test_a_declared_health_source_is_health_copy() -> None:
    assert health.declares_health(LABELLER, (READING,))


def test_an_unlabelled_source_is_not_known_health_copy() -> None:
    unknown = EventSource(app="email", type="email.message_arrived")

    assert LABELLER.labels(unknown) == SENSITIVE  # fails closed for a clearance
    assert LABELLER.declared_labels(unknown) == frozenset()


def test_health_follows_a_link_to_the_entry_that_declares_it() -> None:
    entries = {
        "s1": _entry("s1", NOTE),
        "s2": _entry("s2", READING),
        "s3": _entry("s3", NOTE, links=("s2",)),
    }

    assert not health.entries_declare_health(LABELLER, entries, ("s1",))
    assert health.entries_declare_health(LABELLER, entries, ("s3",))
    assert not health.entries_declare_health(LABELLER, entries, ("missing",))
