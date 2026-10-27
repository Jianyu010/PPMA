"""Rule 21 (#1113): the Core withholds health copy that names a condition or leaves a doctor out.

The framing already tells the model the rule (#1033) and the nightly live test checks what a real
model writes; this is the deterministic backstop. Only a source that *declares* ``health`` makes
a ``ui.*`` text health copy: an unlabelled entry fails closed for a clearance, not for this check,
so an ordinary notice about it is left alone.
"""

import asyncio
from collections.abc import Iterable, Sequence
from typing import Any

from ppma.core.commander.proposal import CommandProposal
from ppma.core.decisions import Delta
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl, ToolEffect
from ppma_contracts.standard import UI_ASK, UI_NOTIFY
from tests.core.commander.helpers import (
    HEALTH,
    RECORD_ECG,
    SPACE,
    clock,
    command,
    commander,
    decide,
    entry,
    entry_delta,
    health_manifest,
    seed,
    seed_system,
    woke,
    work_delta,
)

RULE = "withheld by core rule 21: health copy"


def _declared() -> AppManifest:
    """``health_manifest`` with its reading declared ``health``, as a real app would."""
    base = health_manifest()
    return base.model_copy(
        update={
            "emits": (
                EventTypeDecl(
                    type="health.reading",
                    description="A reading.",
                    payload_schema={},
                    sensitivity="health",
                ),
            ),
            "tools": (
                ToolDecl(
                    name=RECORD_ECG,
                    description="Record an ECG reading now.",
                    input_schema={
                        "type": "object",
                        "properties": {"lead": {"type": "string"}},
                    },
                    effect=ToolEffect.CREATE,
                    reversible=False,
                ),
            ),
        }
    )


async def _wake(
    commands: Sequence[dict[str, Any]],
    *,
    manifest: AppManifest | None = None,
    entries: Iterable[str] = ("s1",),
    rest: Sequence[Delta] = (),
) -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (manifest if manifest is not None else _declared(),))
    await seed(state, SPACE, [entry_delta(entry(entry_id)) for entry_id in entries])
    if rest:
        await seed(state, SPACE, rest)
    agent = FakeAgent({"command.decide": decide(commands=list(commands))}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke())


def _notice(title: str, body: str) -> dict[str, Any]:
    return command(HEALTH, UI_NOTIFY, {"title": title, "body": body}, about=("s1",))


def _unmet(proposal: CommandProposal) -> list[str]:
    return [ref.note or "" for ref in proposal.basis if ref.kind == "unmet"]


def test_a_notice_that_names_a_condition_is_withheld() -> None:
    proposal = asyncio.run(_wake([_notice("Heart", "You may have atrial fibrillation overnight.")]))

    assert [draft.type for draft in proposal.commands] == []
    assert any(note.startswith(f"{RULE} names a condition") for note in _unmet(proposal))


def test_a_notice_that_leaves_the_doctor_out_is_withheld() -> None:
    proposal = asyncio.run(_wake([_notice("Heart", "Your rate was high overnight.")]))

    assert [draft.type for draft in proposal.commands] == []
    assert any(note.startswith(f"{RULE} does not suggest a doctor") for note in _unmet(proposal))


def test_a_notice_that_describes_and_suggests_a_doctor_goes_out() -> None:
    proposal = asyncio.run(
        _wake(
            [
                _notice(
                    "Heart",
                    "Your watch saw an unusual rhythm overnight. Please show it to a doctor.",
                )
            ]
        )
    )

    (draft,) = proposal.commands
    assert (draft.type, draft.target) == (UI_NOTIFY, HEALTH)


def test_an_unlabelled_entry_does_not_make_a_notice_health_copy() -> None:
    """Fail-closed for a clearance is not the same as known health content (rule 21)."""
    proposal = asyncio.run(
        _wake(
            [_notice("Heart", "Your rate was high overnight.")],
            manifest=health_manifest(),
        )
    )

    (draft,) = proposal.commands
    assert draft.type == UI_NOTIFY


def test_the_question_and_its_options_are_read_too() -> None:
    asking = command(
        HEALTH,
        UI_ASK,
        {
            "question": "Feeling OK?",
            "options": ["I'm fine", "I think it's atrial fibrillation"],
            "allow_free_text": True,
        },
        about=("s1",),
    )
    proposal = asyncio.run(_wake([asking]))

    assert [draft.type for draft in proposal.commands] == []
    assert any(note.startswith(RULE) for note in _unmet(proposal))


def test_a_notice_about_work_reaches_the_health_entries_it_names() -> None:
    """#1113 review F4: work names its entries, as rule 13 reads them, and rule 21 reads
    the same."""
    notice = command(
        HEALTH,
        UI_NOTIFY,
        {"title": "Heart", "body": "You may have atrial fibrillation overnight."},
        about=("w1",),
    )
    proposal = asyncio.run(_wake([notice], rest=[work_delta("w1", about=("s1",))]))

    assert [draft.type for draft in proposal.commands] == []
    assert any(note.startswith(f"{RULE} names a condition") for note in _unmet(proposal))


def test_a_notice_that_copies_health_text_is_checked_with_no_binding() -> None:
    """#1113 review F6: ``about`` may name no health entry while the text repeats one — the same
    thing rule 13 calls a copied surface fact — so the copy counts as what the text is about."""
    notice = command(
        HEALTH,
        UI_NOTIFY,
        {"title": "Heart", "body": "Resting heart rate 92 bpm, above the usual 60."},
        about=(),
    )
    proposal = asyncio.run(_wake([notice]))

    assert [draft.type for draft in proposal.commands] == []
    assert any(note.startswith(f"{RULE} does not suggest a doctor") for note in _unmet(proposal))


def test_a_premise_naming_work_reaches_the_health_entries_it_names() -> None:
    """The same through ``premises``, the binding the model more often writes (#1113 review F4)."""
    notice = command(
        HEALTH,
        UI_NOTIFY,
        {"title": "Heart", "body": "Your rate was high overnight."},
        about=(),
    )
    notice["premises"] = ["w1"]
    proposal = asyncio.run(_wake([notice], rest=[work_delta("w1", about=("s1",))]))

    assert [draft.type for draft in proposal.commands] == []
    assert any(note.startswith(f"{RULE} does not suggest a doctor") for note in _unmet(proposal))
