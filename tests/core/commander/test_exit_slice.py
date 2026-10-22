"""The exit check's surface slice (#1169): the entry's neighbourhood under a token budget.

An exit check used to carry the whole external surface (150-226k tokens on the owner's install)
for every passing ``until``. It now carries the entries closest to the expiring one: what it links
to and what links to it, its open work's other entries, the same app's entries, within
``EXIT_SLICE_TOKENS``; a small surface still goes whole.
"""

import asyncio
import json
from typing import Any

from ppma.core.commander.exit_slice import EXIT_SLICE_TOKENS
from ppma.core.surface.entry import Entry, Link, LinkKind
from ppma.core.surface.render import estimate_tokens
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.manifest import EventTypeDecl
from tests.core.commander.helpers import (
    SPACE,
    clock,
    commander,
    entry,
    entry_delta,
    health_manifest,
    seed,
    seed_system,
    work_delta,
)

ANSWER = {"verdict": "let_go", "reason": "done"}


def _linked(entry_id: str, text: str, to: str) -> Entry:
    return entry(entry_id, text).model_copy(update={"links": (Link(kind=LinkKind.ABOUT, to=to),)})


UNRELATED = "Unrelated errand number {index} about groceries, parcels and the garden shed"


def _filler(count: int, text: str = UNRELATED) -> list[Entry]:
    """Untraced entries of another app: unrelated, and every sensitive label if they were shown."""
    return [
        entry(
            f"f{index:04d}",
            text.format(index=index),
        ).model_copy(update={"source_app": "notes", "shaped_by": ()})
        for index in range(count)
    ]


async def _ask(
    filler: int,
    *,
    answered: bool = False,
    claim: str = "Resting heart rate 92 bpm",
    filler_text: str = UNRELATED,
    work_title: str = "ECG",
) -> AskRequest:
    state = InMemoryStateStore(clock=clock)
    reading = EventTypeDecl(
        type="health.reading", description="r", payload_schema={}, sensitivity="general"
    )
    await seed_system(state, (health_manifest().model_copy(update={"emits": (reading,)}),))
    deltas: list[Any] = [
        entry_delta(_linked("s1", claim, to="t1")),
        entry_delta(entry("t1", "Cardiology referral sent")),
        entry_delta(_linked("b1", "Cardiologist asked for a week of readings", to="s1")),
        entry_delta(entry("w1", "Wearable strap needs charging")),
        entry_delta(
            entry("x1", "Some old unrelated thing").model_copy(
                update={"source_app": "notes", "shaped_by": ()}
            )
        ),
        work_delta(
            "c1",
            about=("s1", "w1"),
            status="answered" if answered else "open",
            answer={"status": "executed"} if answered else None,
            title=work_title,
        ),
        work_delta("c9", about=("x1",), status="answered", answer={"ok": True}, target="notes"),
    ]
    deltas.extend(entry_delta(item) for item in _filler(filler, filler_text))
    await seed(state, SPACE, deltas)
    agent = FakeAgent({"command.exit_check": ANSWER}, clock=clock)
    await commander(state, agent).exit_check(SPACE, "s1")
    return agent.requests[0]


def _surface(request: AskRequest) -> tuple[str, list[str]]:
    block = next(block for block in request.context if block.label == "SURFACE_EXTERNAL")
    return block.content, [row["id"] for row in json.loads(block.content)]


def test_a_large_surface_is_sliced_under_the_budget_with_the_entrys_neighbourhood() -> None:
    request = asyncio.run(_ask(filler=1500))
    content, ids = _surface(request)
    assert estimate_tokens(content) <= EXIT_SLICE_TOKENS
    # The entry itself, what it links to, what links to it, its open work's other entry.
    assert {"s1", "t1", "b1", "w1"} <= set(ids)
    assert len(ids) < 1500
    entry_block = json.loads(next(b for b in request.context if b.label == "ENTRY").content)
    assert entry_block["open_work"][0]["id"] == "c1"
    shown = {row["id"]: row for row in json.loads(content)}
    assert shown["w1"]["open_work"][0]["id"] == "c1"


def test_the_labels_count_only_what_the_slice_shows() -> None:
    """The untraced filler and ``x1`` (with ``c9``'s notes answer) are not shown, so they do
    not stamp the ask with every sensitive label; a small surface shows them and does."""
    sliced = asyncio.run(_ask(filler=1500))
    _, ids = _surface(sliced)
    assert "x1" not in ids
    assert not any(entry_id.startswith("f") for entry_id in ids)
    assert sliced.sensitivity == frozenset({"general"})
    whole = asyncio.run(_ask(filler=2))
    _, whole_ids = _surface(whole)
    assert {"x1", "f0000", "f0001"} <= set(whole_ids)
    assert whole.sensitivity is not None
    assert whole.sensitivity >= {"health", "financial", "personal"}


def test_a_shown_answer_still_labels_the_sliced_ask() -> None:
    request = asyncio.run(_ask(filler=1500, answered=True))
    assert request.sensitivity is not None
    assert request.sensitivity >= {"health", "financial", "personal"}


def test_the_slice_is_deterministic() -> None:
    first = asyncio.run(_ask(filler=1500))
    second = asyncio.run(_ask(filler=1500))
    assert _surface(first)[0] == _surface(second)[0]


def test_common_words_alone_do_not_pull_unrelated_entries_in() -> None:
    """#1177 F1: filler sharing only words like "from", "the", "its" with the claim stays out."""
    request = asyncio.run(
        _ask(
            filler=1500,
            claim="Package from the pharmacy is on its way",
            filler_text="Errand {index}: about the shed, from the garden, with its tools",
        )
    )
    _, ids = _surface(request)
    assert {"s1", "t1", "b1", "w1"} <= set(ids)
    assert not any(entry_id.startswith("f") for entry_id in ids)
    assert request.sensitivity == frozenset({"general"})


def test_the_expiring_entry_stays_even_alone_over_the_budget() -> None:
    """#1177 F2: its line (with a huge open work item) is over the budget, smaller ones fit."""
    request = asyncio.run(_ask(filler=0, work_title="step " * 8000))
    _, ids = _surface(request)
    assert "s1" in ids
    entry_block = json.loads(next(b for b in request.context if b.label == "ENTRY").content)
    assert entry_block["id"] == "s1"
