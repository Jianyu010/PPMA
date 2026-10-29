"""Core reply selection: relevant complete records, explicit omissions, no engine choice (#1649)."""

import json

import pytest

from ppma.core.facade.converse_context import REPLY_SURFACE_TOKENS, build
from ppma.core.surface.entry import Entry, Link, LinkKind
from ppma.core.surface.render import estimate_tokens, render_surface
from tests.core.commander.helpers import entry


def _crowded() -> list[Entry]:
    return [entry(f"record-{n:04}", "unrelated cabinet inventory " * 90) for n in range(90)]


@pytest.mark.parametrize("turn", ["你好", "您好", "hi", "Hello!", "HELLO", "hey"])
def test_standalone_greetings_do_not_read_memory(turn: str) -> None:
    selected = build(_crowded(), turn)
    assert selected.greeting
    assert selected.shown == 0
    assert selected.partial
    assert selected.tokens < 20
    assert selected.blocks[0].content == render_surface([], {})


@pytest.mark.parametrize(
    "turn", ["好", "好的", "OK", "do it", "你好请发通知", "hello, what is due?"]
)
def test_approvals_and_greetings_with_a_question_keep_their_memory(turn: str) -> None:
    item = entry("known-record", "Pending plan awaiting the user's confirmation")
    selected = build([item], turn)
    assert not selected.greeting
    assert selected.shown == 1
    assert "confirmation" in selected.blocks[0].content


def test_small_factual_views_stay_complete_and_unchanged() -> None:
    items = [entry("meeting", "Orchid meeting is on Friday")]
    selected = build(items, "When is the Orchid meeting?")
    assert not selected.partial
    assert selected.blocks[0].content == render_surface(items, {})
    assert len(selected.blocks) == 1


def test_a_large_view_selects_relevant_memory_and_declares_its_omissions() -> None:
    wanted = entry("wanted-record", "Orchid registration deadline is November 10")
    items = [*_crowded(), wanted]
    assert estimate_tokens(render_surface(items, {})) > REPLY_SURFACE_TOKENS
    selected = build(items, "When is the Orchid registration deadline?")
    assert selected.partial
    assert "wanted-record" in selected.blocks[0].content
    assert selected.tokens <= REPLY_SURFACE_TOKENS
    scope = json.loads(selected.blocks[1].content)
    assert scope["shown_entries"] < scope["total_entries"]
    assert scope["complete"] is False
    assert len(items) == 91  # selecting a view does not modify the actual memory


def test_an_explicit_large_record_and_its_link_are_never_cut_to_fit() -> None:
    words = "important evidence " * 2500
    target = entry("requested-record", words).model_copy(
        update={
            "links": (Link(kind=LinkKind.ABOUT, to="linked-record"),),
        }
    )
    linked = entry("linked-record", "Required linked date: November 12")
    selected = build([*_crowded(), target, linked], "Read requested-record")
    assert words in selected.blocks[0].content
    assert "linked-record" in selected.blocks[0].content
    assert selected.tokens > REPLY_SURFACE_TOKENS
    assert selected.partial


def test_a_relevant_oversized_document_is_kept_without_requiring_its_id() -> None:
    words = "Orchid cancellation terms. " + "complete source clause " * 2300
    target = entry("long-source", words)
    selected = build([*_crowded(), target], "What are the Orchid cancellation terms?")
    assert words in selected.blocks[0].content
    assert selected.tokens > REPLY_SURFACE_TOKENS


def test_relevant_records_keep_linked_context_even_without_an_explicit_id() -> None:
    target = entry("topic-record", "Orchid registration is pending").model_copy(
        update={
            "links": (Link(kind=LinkKind.CONTRADICTS, to="linked-old-record"),),
        }
    )
    linked = entry("linked-old-record", "The old date was superseded")
    selected = build([*_crowded(), target, linked], "What is the Orchid registration status?")
    assert "topic-record" in selected.blocks[0].content
    assert "linked-old-record" in selected.blocks[0].content


@pytest.mark.parametrize(
    "turn",
    [
        "今天有什么安排",
        "Summarize all my projects",
        "Summarize all records including record-0001",
        "Where do I live?",
    ],
)
def test_broad_temporal_or_unmatched_turns_keep_the_complete_view(turn: str) -> None:
    items = _crowded()
    selected = build(items, turn)
    assert not selected.partial
    assert selected.blocks[0].content == render_surface(items, {})
    assert selected.shown == len(items)
