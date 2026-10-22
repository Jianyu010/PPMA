"""The exit check's surface slice (#1169): the entry's neighbourhood under a token budget.

An exit check used to carry the whole external surface (150-226k tokens on the owner's install)
for every passing ``until``. It now carries the entries closest to the expiring one: what it links
to and what links to it, its open work's other entries, the same app's entries, within
``EXIT_SLICE_TOKENS``; a small surface still goes whole.
"""

import asyncio
import json
from typing import Any

import pytest

from ppma.core.commander import exit_slice
from ppma.core.commander.exit_slice import EXIT_SLICE_TOKENS
from ppma.core.surface.entry import Entry, EventSource, Link, LinkKind
from ppma.core.surface.render import estimate_tokens, render_surface
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.manifest import EventTypeDecl
from tests.core.commander.helpers import (
    HEALTH,
    SPACE,
    at,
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
    claim_type: str = "health.reading",
    filler_text: str = UNRELATED,
    work_title: str = "ECG",
) -> AskRequest:
    state = InMemoryStateStore(clock=clock)
    reading = EventTypeDecl(
        type="health.reading", description="r", payload_schema={}, sensitivity="general"
    )
    symptom = EventTypeDecl(
        type="health.symptom", description="s", payload_schema={}, sensitivity="health"
    )
    await seed_system(state, (health_manifest().model_copy(update={"emits": (reading, symptom)}),))
    deltas: list[Any] = [
        entry_delta(
            _linked("s1", claim, to="t1").model_copy(
                update={"shaped_by": (EventSource(app=HEALTH, type=claim_type),)}
            )
        ),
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
    # What it links to, what links to it, its open work's other entry; the entry itself is in
    # ENTRY only (#1187), not repeated in SURFACE_EXTERNAL.
    assert {"t1", "b1", "w1"} <= set(ids)
    assert "s1" not in ids
    assert len(ids) < 1500
    entry_block = json.loads(next(b for b in request.context if b.label == "ENTRY").content)
    assert entry_block["id"] == "s1"
    assert entry_block["open_work"][0]["id"] == "c1"
    shown = {row["id"]: row for row in json.loads(content)}
    # c1 is about s1 as well, so ENTRY already shows it: w1's line does not repeat it (#1187 F1).
    assert "open_work" not in shown["w1"]


def test_a_sliced_check_renders_the_whole_surface_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1228: the check asked ``fits`` and then ``select`` asked it again at its top, so every
    sliced exit check rendered the whole external surface twice — huge on real spaces. The fit
    is computed once now; only the slice itself is rendered after it."""
    sizes: list[int] = []
    real = render_surface

    def counting(entries: Any, open_work: Any) -> str:
        sizes.append(len(entries))
        return real(entries, open_work)

    monkeypatch.setattr(exit_slice, "render_surface", counting)
    asyncio.run(_ask(filler=1500))
    whole = 5 + 1500  # s1, t1, b1, w1, x1 and the filler: every seeded entry is external
    assert sizes.count(whole) == 1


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
    assert {"t1", "b1", "w1"} <= set(ids)
    assert not any(entry_id.startswith("f") for entry_id in ids)
    assert request.sensitivity == frozenset({"general"})


def test_one_shared_common_word_does_not_admit_unrelated_entries() -> None:
    """#1187 F1: "has" is a common word, not a claim; sharing only it with the claim ("Package
    has not arrived" vs "Note … has no deadline") is not closeness."""
    request = asyncio.run(
        _ask(
            filler=1500,
            claim="Package has not arrived",
            filler_text="Note {index} has no deadline",
        )
    )
    _, ids = _surface(request)
    assert {"t1", "b1", "w1"} <= set(ids)
    assert not any(entry_id.startswith("f") for entry_id in ids)
    assert request.sensitivity == frozenset({"general"})


def test_an_over_budget_expiring_entry_is_sent_once_only_in_entry() -> None:
    """#1187 F2: its line (with a huge open work item) is over the budget and ENTRY already
    shows it, so SURFACE_EXTERNAL stays within budget without repeating it, and the entry's
    own labels still stamp the ask (rule 13)."""
    request = asyncio.run(_ask(filler=0, work_title="step " * 8000, claim_type="health.symptom"))
    content, ids = _surface(request)
    assert "s1" not in ids
    assert estimate_tokens(content) <= EXIT_SLICE_TOKENS
    entry_block = json.loads(next(b for b in request.context if b.label == "ENTRY").content)
    assert entry_block["id"] == "s1"
    assert entry_block["open_work"][0]["id"] == "c1"
    # The huge open work title is sent once: in ENTRY, not again in SURFACE_EXTERNAL.
    assert sum(block.content.count("step ") for block in request.context) == 8000
    # Rule 13: the entry's own labels count though the slice leaves it to ENTRY.
    assert request.sensitivity == frozenset({"general", "health"})


async def _shared_work_ask(confidence: float = 0.8) -> AskRequest:
    """s1 expiring with w1 its only neighbour: the two share one answered command c1 (#1187 F1).

    At ``confidence`` 0.2 s1 is internal, so w1 is the whole external surface."""
    state = InMemoryStateStore(clock=clock)
    reading = EventTypeDecl(
        type="health.reading", description="r", payload_schema={}, sensitivity="general"
    )
    await seed_system(state, (health_manifest().model_copy(update={"emits": (reading,)}),))
    await seed(
        state,
        SPACE,
        [
            entry_delta(
                entry("s1", "Resting heart rate 92 bpm", confidence=confidence, until=at(-1))
            ),
            entry_delta(entry("w1", "Wearable strap needs charging")),
            work_delta(
                "c1",
                about=("s1", "w1"),
                status="answered",
                answer={"status": "executed", "detail": "lead " * 8000},
            ),
        ],
    )
    agent = FakeAgent({"command.exit_check": ANSWER}, clock=clock)
    await commander(state, agent).exit_check(SPACE, "s1")
    return agent.requests[0]


@pytest.mark.parametrize("confidence", [0.8, 0.2], ids=["external", "internal"])
def test_the_only_neighbour_does_not_re_render_the_entrys_work(confidence: float) -> None:
    """#1187 F1: ``open_work`` maps c1 to every entry it is about, so w1 — the only neighbour,
    close through that shared work — re-rendered the huge answer ENTRY already carries; kept
    even alone over the budget, it blew SURFACE_EXTERNAL and sent the answer twice. The slice
    renders without the entry's own work; w1 stays (the shared work still makes it close) and
    c1's answer still stamps the ask, because ENTRY shows it (rule 13). An internal s1 is not on
    the surface at all, so the slice picks every external entry: that is still a slice, not the
    whole surface."""
    request = asyncio.run(_shared_work_ask(confidence))
    content, ids = _surface(request)
    assert ids == ["w1"]
    assert estimate_tokens(content) <= EXIT_SLICE_TOKENS
    shown = json.loads(content)[0]
    assert shown["id"] == "w1"
    assert "open_work" not in shown
    entry_block = json.loads(next(b for b in request.context if b.label == "ENTRY").content)
    assert entry_block["id"] == "s1"
    assert entry_block["open_work"][0]["id"] == "c1"
    assert entry_block["open_work"][0]["answer"]["detail"] == "lead " * 8000
    # The huge answer is sent once: in ENTRY, not again in SURFACE_EXTERNAL.
    assert sum(block.content.count("lead ") for block in request.context) == 8000
    # Rule 13: c1's answer is still shown (in ENTRY), so its labels still count.
    assert request.sensitivity == frozenset({"general", "health", "financial", "personal"})
