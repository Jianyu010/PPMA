"""``asked``: how a ``ui.ask`` ended, whether its answer accounts for what it asked about
(ADR-0032 Amendment 2), which new ask repeats one left unanswered (#690), and
which past answers a similar question offers as quick choices (#1045)."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.core.commander.asked import (
    ANSWER_CHARS,
    ASKED_LIMIT,
    accounted_entries,
    accounts_for,
    past_asks,
    recent,
    repeated,
    similar,
    suggested_answers,
)
from ppma.core.commander.work import WorkRecord
from ppma_contracts.standard import UI_ASK, UI_NOTIFY

NOW = datetime(2026, 10, 18, 12, tzinfo=UTC)

WHO = "Who should I assign to review issue 685?"
WHO_NEXT = "Who should I assign to review issue 701?"


def _ask(work_id: str, status: str, answer: Any = None, **fields: Any) -> WorkRecord:
    return WorkRecord(
        kind="command",
        id=work_id,
        target="inbox",
        type=fields.pop("type", UI_ASK),
        issued_at=fields.pop("issued_at", NOW - timedelta(hours=1)),
        answered_at=fields.pop("answered_at", NOW - timedelta(minutes=10) if answer else None),
        status=status,
        answer=answer,
        question=fields.pop("question", "Which dispatch did issue 685 mean?"),
        **fields,
    )


def _answered(
    work_id: str,
    question: str,
    answer: str,
    *,
    days: float = 1.0,
    about: tuple[str, ...] = (),
    option: int | None = 0,
) -> WorkRecord:
    """A settled, answered ``ui.ask`` of ``days`` ago: a picked option unless ``option`` is
    ``None`` (free text)."""
    return _ask(
        work_id,
        "settled",
        {"status": "executed", "result": {"answer": answer, "option_index": option}},
        question=question,
        options=() if option is None else (*(f"other {i}" for i in range(option)), answer),
        issued_at=NOW - timedelta(days=days),
        about=about,
    )


def test_how_an_ask_ended() -> None:
    answered_at = NOW - timedelta(minutes=10)
    asks = past_asks(
        [
            _ask("a", "open"),
            _ask("b", "silent"),
            _ask("c", "settled"),
            _ask("d", "answered", {"status": "dismissed", "result": None}),
            _ask("e", "settled", {"status": "expired", "result": None}),
            _ask("f", "settled", {"status": "executed", "result": {"answer": "later"}}),
            _ask("g", "settled", type=UI_NOTIFY),
        ]
    )
    assert {ask.id: ask.ended for ask in asks} == {
        "b": "silent",
        "c": "silent",
        "d": "dismissed",
        "e": "expired",
        "f": "answered",
    }
    # the answer text is kept only on an ask that ended answered (#1045)
    assert {ask.id: ask.answer for ask in asks} == {
        "b": None,
        "c": None,
        "d": None,
        "e": None,
        "f": "later",
    }
    by_id = {ask.id: ask for ask in asks}
    assert by_id["f"].answered_at == answered_at, "when the answer came in (#1046, rule 17)"
    assert by_id["b"].answered_at is None


def test_recent_keeps_the_window_and_the_limit_newest_first() -> None:
    old = _ask("old", "silent", issued_at=NOW - timedelta(days=15))
    many = [_ask(f"n{i:02d}", "silent", issued_at=NOW - timedelta(minutes=i)) for i in range(12)]
    kept = recent(past_asks([old, *many]), NOW)
    assert [ask.id for ask in kept] == [f"n{i:02d}" for i in range(ASKED_LIMIT)]


def test_a_repeat_asks_nearly_the_same() -> None:
    asks = past_asks(
        [
            _ask("silent", "silent", about=("e1",)),
            _ask("answered", "settled", {"status": "executed"}, about=("e2",), question="Sat?"),
        ]
    )
    found = repeated("Which dispatch does issue 685 refer to, please?", [], asks)
    assert found is not None
    assert found.id == "silent"
    # an answered ask is not withheld by the Core: a follow-up on its answer is fine (#494)
    assert repeated("Sat?", ["e2"], asks) is None
    assert repeated("Shall I book the court for Friday?", [], asks) is None


def test_sharing_an_entry_alone_is_not_a_repeat() -> None:
    # review F1: one dismissal must not close every question about a busy entry
    asks = past_asks([_ask("silent", "silent", about=("e1",), question="Move the run to Friday?")])
    assert repeated("Is the knee still sore?", ["e1"], asks) is None
    on_entry = repeated("Move Friday's swim instead?", ["e1"], asks)
    assert on_entry is not None
    assert on_entry.id == "silent"
    assert repeated("Move Friday's swim instead?", ["e9"], asks) is None


def test_short_different_questions_are_not_repeats() -> None:
    # review F2: two content words in common is not the same question
    assert not similar("Should I book the court?", "Should I book the room?")
    assert similar("Which dispatch did you mean?", "Which dispatch did you mean here?") is False
    assert similar(
        "Issue 685 names a dispatch I have no record of. Which dispatch did you mean?",
        "Which dispatch does issue 685 refer to? I have no record of it.",
    )
    assert not similar("", "anything")


def test_suggested_answers_rank_recency_over_old_frequency() -> None:
    """#1045: an answer used once this week beats one used often half a year ago, and one prior
    similar answer is enough."""
    older = [
        _answered(
            f"old{i}",
            f"Who should I assign to review issue {issue}?",
            "Sam",
            days=181 - i,
        )
        for i, issue in enumerate((600, 601, 602))
    ]
    past = past_asks([_answered("new", WHO, "me", days=2), *older])
    assert suggested_answers(past, WHO_NEXT, (), NOW) == ("me", "Sam")


def test_only_a_similar_answered_ask_suggests() -> None:
    past = past_asks(
        [
            _answered("elsewhere", "What heart rate is too high?", "92 bpm", days=1),
            _ask(
                "dismissed",
                "settled",
                {"status": "dismissed", "result": None},
                question=WHO,
            ),
            _ask("silent", "silent", question=WHO),
        ]
    )
    assert suggested_answers(past, WHO_NEXT, (), NOW) == ()


def test_a_shared_entry_loosens_the_similarity_a_suggested_answer_needs() -> None:
    on_entry = _answered("on_entry", "Who should take over issue 685?", "me", about=("e1",))
    past = past_asks([on_entry])
    # shares "issue" and "685" but not its shape: similar only on the shared entry
    looser = "Is issue 685 ready for review?"
    assert suggested_answers(past, looser, (), NOW) == ()
    assert suggested_answers(past, looser, ("e1",), NOW) == ("me",)


def test_suggested_answers_group_by_wording_and_keep_the_latest() -> None:
    past = past_asks(
        [
            _answered("lower", WHO, "me", days=10),
            _answered("upper", WHO, "Me", days=1),
            _answered("other", WHO, " Sam ", days=5),
        ]
    )
    # "me" twice sums above "Sam" once, and the latest original wording is the one shown
    assert suggested_answers(past, WHO_NEXT, (), NOW) == ("Me", "Sam")


def test_suggested_answers_stop_at_the_limit_and_drop_decayed_away_ones() -> None:
    past = past_asks(
        [
            _answered(f"l{i}", WHO, answer, days=i + 1)
            for i, answer in enumerate(("me", "Sam", "Alex", "Kim"))
        ]
        + [_answered("ancient", WHO, "Robin", days=730)]
    )
    assert suggested_answers(past, WHO, (), NOW) == ("me", "Sam", "Alex")


def test_the_same_question_about_different_items_suggests() -> None:
    """#1045's own case: "who should I assign …" about two issues with different titles and
    numbers shares only the question's shape, which is what makes a past answer fit."""
    past = past_asks(
        [_answered("gmail", 'Who should I assign issue #1012 "Gmail import stalls" to?', "me")]
    )
    question = "Who should I assign issue #1020 “Calendar sync drops recurring events” to?"
    assert suggested_answers(past, question, (), NOW) == ("me",)
    unrelated = 'Should I close issue #1020 "Calendar sync drops recurring events"?'
    assert suggested_answers(past, unrelated, (), NOW) == ()


def test_a_different_verb_or_a_negation_is_not_the_same_shape() -> None:
    """#1066 review F2: shapes must contain each other, and agree on negation."""
    past = past_asks([_answered("book", "Should I book the flight to Paris?", "yes")])
    assert suggested_answers(past, "Should I cancel the flight to Paris?", (), NOW) == ()
    assert suggested_answers(past, "Should I not book the flight to Paris?", (), NOW) == ()
    assert suggested_answers(past, "Should I book the flight to Paris on 3 May?", (), NOW) == (
        "yes",
    )


def test_a_long_answer_is_no_quick_choice_and_asked_shows_it_short() -> None:
    """#1066 review F3: a pasted paragraph is not offered, and ``ASKED`` clips it."""
    long = "me, " + "and some reasons why " * 20
    past = past_asks([_answered("long", WHO, long), _answered("two", WHO, "first\nsecond")])
    assert suggested_answers(past, WHO_NEXT, (), NOW) == ()
    shown = next(ask for ask in past if ask.id == "long").rendered()["answer"]
    assert shown.endswith("…"), "the long answer itself is clipped (#1066 F6)"
    assert "\n" not in shown
    assert len(shown) <= ANSWER_CHARS


def test_a_negation_inside_an_items_title_is_not_a_negated_question() -> None:
    """#1066 review F4: negation is read on the shape, not the item's title."""
    past = past_asks(
        [_answered("n", 'Who should I assign issue #1012 "Notifications not delivered" to?', "me")]
    )
    question = 'Who should I assign issue #1020 "Calendar sync drops" to?'
    assert suggested_answers(past, question, (), NOW) == ("me",)


def test_the_filter_runs_before_the_cap() -> None:
    """#1066 review F7: an answer left out (e.g. not cleared) makes room for the next one."""
    past = past_asks(
        [
            _answered(f"l{i}", WHO, answer, days=i + 1)
            for i, answer in enumerate(("me", "Sam", "Alex", "Kim"))
        ]
    )
    kept = suggested_answers(past, WHO, (), NOW, allowed=lambda answer: answer != "Sam")
    assert kept == ("me", "Alex", "Kim")


def test_single_quoted_parenthesised_or_bracketed_titles_are_items_too() -> None:
    """#1066 review F8."""
    asked = "Who should I assign issue #1012 'Gmail import stalls' to?"
    past = past_asks([_answered("q", asked, "me")])
    titles = ("'Calendar sync drops recurring events'", "(Calendar sync drops)", "[Calendar sync]")
    for title in titles:
        assert suggested_answers(past, f"Who should I assign issue #1020 {title} to?", (), NOW) == (
            "me",
        ), title
    # an apostrophe inside a word is not a quote
    assert suggested_answers(past, "Who should I assign the team's issue to?", (), NOW) == ("me",)


def test_a_quoted_title_with_an_apostrophe_is_one_item() -> None:
    """#1066 review F9: the possessive's apostrophe does not close the quote."""
    past = past_asks(
        [_answered("q", "Who should I assign issue #1012 'Alex's onboarding guide' to?", "me")]
    )
    for title in ("'Bob's quarterly report'", "\u2018Bob\u2019s quarterly report\u2019"):
        question = f"Who should I assign issue #1020 {title} to?"
        assert suggested_answers(past, question, (), NOW) == ("me",), title


def test_a_plural_possessive_title_is_one_item() -> None:
    """#1066 review F10: "'students' rights'" ends at its last quote."""
    asked = "Who should I assign issue #1012 'students' rights' to?"
    past = past_asks([_answered("q", asked, "me")])
    question = "Who should I assign issue #1020 'workers' obligations' to?"
    assert suggested_answers(past, question, (), NOW) == ("me",)


def test_whether_or_not_negates_nothing() -> None:
    """#1066 review F11: "whether or not" asks both ways."""
    past = past_asks([_answered("q", "Should I book the flight to Paris?", "yes")])
    question = "Should I book the flight to Paris, whether or not it rains?"
    assert suggested_answers(past, question, (), NOW) == ("yes",)


def test_an_or_not_before_a_verb_still_negates() -> None:
    """#1066 review F12: only a both-ways "or not" (ending a clause) is set aside."""
    past = past_asks([_answered("q", "Should I include the invoice in the email?", "yes")])
    negated = "Should I include the invoice in the email, or not send it yet?"
    assert suggested_answers(past, negated, (), NOW) == ()
    both_ways = "Should I include the invoice in the email or not?"
    assert suggested_answers(past, both_ways, (), NOW) == ("yes",)


@pytest.mark.parametrize(
    "answer",
    [
        "Move tennis to 5:30\u20136:30 PM tonight",
        "Take the PPMA meeting; move or drop tennis",
        "Move tennis to 5:30, not 4:30",
        "No problem, book it",
        "No problems, book it",
        "No worries - go ahead",
        "Move it to 5:30. Not 4:30.",
        "Book 2. Not 3.",
        "Yes",
    ],
)
def test_an_answer_that_goes_ahead_accounts_for_the_entry(answer: str) -> None:
    """Only a reassuring idiom or a trailing contrast negates without denying (#1119 F2)."""
    (ask,) = past_asks([_answered("a1", "Book the 2pm slot?", answer, about=("e1",))])
    assert accounts_for(ask)


@pytest.mark.parametrize(
    "answer",
    [
        "No, I never sent that",
        "No",
        "Never",
        "don't book it",
        "Don't book it, thanks",
        "I didn't send that invite.",
        "Not me",
        "Don't move it to 5:30",
        "I can't at 5:30",
        "Of course not",
        "Of course not, thanks",
        "I can't, sorry",
        "Don't book it, thank you so much",
        "I didn't send it, I was away",
        "I can't do 2pm, move it to 5:30",
        "dont book it",
        "I didnt send that",
        "Nope",
        "Nah",
        "Nobody sent it",
        "I cant",
        "wont work",
    ],
)
def test_a_denial_accounts_for_nothing(answer: str) -> None:
    """Any negated clause refuses, courtesy, reason or time aside (#1119 F1, F3-F5); a mixed
    answer fails closed."""
    (ask,) = past_asks([_answered("a1", "Book the 2pm slot?", answer, about=("e1",))])
    assert not accounts_for(ask)


def test_an_ask_left_unanswered_accounts_for_nothing() -> None:
    (ask,) = past_asks([_ask("a1", "silent", about=("e1",))])
    assert not accounts_for(ask)


def test_the_latest_answer_about_an_entry_decides_it() -> None:
    """A later denial takes back an earlier go-ahead, and a later go-ahead an earlier denial
    (#1119 F7)."""
    yes = _answered("a1", "Book the 2pm slot?", "Yes, book it", days=2, about=("e1", "e2"))
    no = _answered("a2", "Book the 2pm slot after all?", "No, leave it", days=1, about=("e1",))
    assert accounted_entries(past_asks([no, yes])) == {"e2"}
    again = _answered("a3", "Book it now?", "Yes", days=0.5, about=("e1",))
    assert accounted_entries(past_asks([again, no, yes])) == {"e1", "e2"}


def test_answers_decide_in_the_order_they_came_in() -> None:
    """The ask issued later but answered first loses to the older ask answered last (#1119 F9)."""
    older = _answered("a1", "Book the 2pm slot?", "No, leave it", days=2, about=("e1",))
    older = older.model_copy(update={"answered_at": NOW - timedelta(minutes=1)})
    newer = _answered("a2", "Book it after all?", "Yes, book it", days=1, about=("e1",))
    newer = newer.model_copy(update={"answered_at": NOW - timedelta(hours=1)})
    assert accounted_entries(past_asks([newer, older])) == frozenset()


def test_an_answer_without_text_decides_nothing() -> None:
    """A click reported without an answer string neither places nor takes back (#1119 F10)."""
    yes = _answered("a1", "Book the 2pm slot?", "Yes, book it", days=2, about=("e1",))
    textless = _ask(
        "a2",
        "settled",
        {"status": "executed", "result": {"option_index": 0}},
        issued_at=NOW - timedelta(days=1),
        about=("e1",),
    )
    assert accounted_entries(past_asks([textless, yes])) == {"e1"}


@pytest.mark.parametrize(
    "answer", ["What invitation do you mean?", "Maybe", "I'll check and get back to you", "Yes"]
)
def test_free_text_never_accounts(answer: str) -> None:
    """Only a picked option can be a go-ahead; a typed reply fails closed (#1119 F12)."""
    (ask,) = past_asks([_answered("a1", "Book the 2pm slot?", answer, about=("e1",), option=None)])
    assert not accounts_for(ask)


def test_a_later_typed_answer_that_does_not_refuse_keeps_the_pick() -> None:
    """Free text cannot place, so it does not take back either; a typed refusal does (#1119
    F14)."""
    pick = _answered("a1", "Book the 2pm slot?", "Yes, book it", days=2, about=("e1",))
    typed = _answered("a2", "Which room?", "the big one", days=1, about=("e1",), option=None)
    assert accounted_entries(past_asks([typed, pick])) == {"e1"}
    refusal = _answered("a3", "Sure?", "No, leave it", days=0.5, about=("e1",), option=None)
    assert accounted_entries(past_asks([refusal, typed, pick])) == frozenset()


@pytest.mark.parametrize("answer", ["Cancel that", "Forget it", "I changed my mind", "Stop"])
def test_a_typed_take_back_without_a_negation_word_takes_back(answer: str) -> None:
    """An imperative take-back refuses as a negation does (#1119 F16)."""
    pick = _answered("a1", "Book the 2pm slot?", "Yes, book it", days=2, about=("e1",))
    back = _answered("a2", "Sure?", answer, days=1, about=("e1",), option=None)
    assert accounted_entries(past_asks([back, pick])) == frozenset()


def test_an_index_that_names_no_offered_option_is_no_pick() -> None:
    """An index on an ask that offered no options, out of range, or with other text is free
    text (#1119 F15)."""
    no_options = _ask(
        "a1",
        "settled",
        {"status": "executed", "result": {"answer": "Yes", "option_index": 0}},
        about=("e1",),
    )
    wrong_text = _ask(
        "a2",
        "settled",
        {"status": "executed", "result": {"answer": "Yes, and more", "option_index": 0}},
        about=("e1",),
        options=("Yes", "No"),
    )
    out_of_range = _ask(
        "a3",
        "settled",
        {"status": "executed", "result": {"answer": "Yes", "option_index": 5}},
        about=("e1",),
        options=("Yes", "No"),
    )
    for record in (no_options, wrong_text, out_of_range):
        (ask,) = past_asks([record])
        assert ask.option is None
        assert not accounts_for(ask)


def test_a_picked_take_back_option_refuses() -> None:
    """An offered option that takes back refuses like a denial (#1119 F18)."""
    (ask,) = past_asks(
        [_answered("a1", "Book the 2pm slot?", "Cancel that", about=("e1",), option=1)]
    )
    assert ask.option == 1
    assert not accounts_for(ask)


@pytest.mark.parametrize(
    "answer", ["the stop-loss page", "leave it at 5pm", "the bus stop", "stop by at 5"]
)
def test_a_take_back_word_inside_other_content_is_no_refusal(answer: str) -> None:
    """Typed content that only contains a take-back word does not take back (#1119 F19)."""
    pick = _answered("a1", "Book the 2pm slot?", "Yes, book it", days=2, about=("e1",))
    typed = _answered("a2", "Which page?", answer, days=1, about=("e1",), option=None)
    assert accounted_entries(past_asks([typed, pick])) == {"e1"}


def test_the_live_options_read_as_offered() -> None:
    """The options PPMA offered on 2026-10-22: going ahead places, leaving it refuses."""
    for answer, places in [
        ("Take the PPMA meeting; move or drop tennis", True),
        ("Move tennis to 5:30\u20136:30 PM tonight", True),
        ("Leave it \u2014 I'll handle it myself", False),
    ]:
        (ask,) = past_asks([_answered("a1", "Which way?", answer, about=("e1",))])
        assert accounts_for(ask) is places, answer
