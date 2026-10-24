"""What the ask contract is, and what it deliberately is not (#773 §18.3, §20 E04).

§20 E04 asks that a change of ``model/quant/runtime/template/framing/schema`` retire the old profile
instead of inheriting another model's score. The engine identity on a pair covers the model and its
quantization; this module covers the rest — how the build asked — as one digest a profile row can be
bucketed by.

The two halves of these tests are the two ways such a digest can be wrong. One is too narrow: a
changed template or schema that leaves the digest alone, so a new build inherits an old score. The
other is too wide: folding the owner's question into the digest, so every turn is its own contract
and no score can ever be earned. Both failures look like "the profile works" from the outside, which
is why each side is pinned by name here rather than left to the profile's tests.
"""

from __future__ import annotations

from dataclasses import replace
from string import hexdigits
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents import contract
from ppma.hyper_agent.adapters.agents._render import FRAMING_VERSION
from ppma.hyper_agent.adapters.agents.contract import CONTRACT_HEX, contract_key
from ppma.hyper_agent.ports.ask import (
    AskBudget,
    AskRequest,
    Attachment,
    ContextBlock,
    HistoryMessage,
    JsonShape,
    OptionsShape,
    TextShape,
    ToolSpec,
)


def _request(**overrides: Any) -> AskRequest:
    base = AskRequest(
        task="converse.reply",
        instructions="reply",
        question="which one?",
        shape=TextShape(),
        budget=AskBudget(max_seconds=30),
    )
    return replace(base, **overrides) if overrides else base


def test_the_contract_is_one_short_hex_digest() -> None:
    # A digest long enough to tell two builds apart, short enough to spell into a profile row.
    key = contract_key(_request())
    assert len(key) == CONTRACT_HEX == 16
    assert set(key) <= set(hexdigits.lower())


def test_the_same_request_asked_twice_is_the_same_contract() -> None:
    assert contract_key(_request()) == contract_key(_request())


def test_the_owners_words_are_not_the_contract() -> None:
    """E04 read the other way: the digest covers how the build asks, never what it was asked.

    A question, a context block, a history message, an attachment and the tools offered are the
    sample. Folding any of them in would give every turn its own contract, and a profile whose rows
    all hold one pair can never reach the references §10.3 point 4 needs — the score would not be
    inherited, it would be unobtainable.
    """
    asked = _request(
        context=(ContextBlock(label="NOW", content="{}"),),
        history=(HistoryMessage(role="user", text="earlier"),),
        attachments=(Attachment(name="a.txt", mime_type="text/plain", data=b"hi"),),
        tools=(ToolSpec(name="t", description="d", schema={"type": "object"}),),
        question="a completely different question",
    )
    assert contract_key(asked) == contract_key(_request())


@pytest.mark.parametrize(
    "changed",
    [
        {"task": "ingest.gate"},
        {"instructions": "reply tersely"},
        {"instructions": "reply\n\nAnswer in 简体中文."},
    ],
    ids=["task", "instructions", "framing-text"],
)
def test_a_different_task_or_template_is_a_different_contract(changed: dict[str, Any]) -> None:
    # The template *is* the instructions and the task: an edit to a prompt builder's framing text
    # changes the digest without anyone having to remember a version number.
    assert contract_key(_request(**changed)) != contract_key(_request())


def test_a_different_shape_is_a_different_contract() -> None:
    # E04 names the schema explicitly: the same model asked for prose and asked for a JSON object
    # are two different conditions, and one's agreement rate is not the other's.
    text = contract_key(_request(shape=TextShape()))
    json_shape = contract_key(_request(shape=JsonShape(schema={"type": "object"})))
    options = contract_key(_request(shape=OptionsShape(options=("a", "b"))))
    assert len({text, json_shape, options}) == 3


def test_a_different_schema_or_option_list_is_a_different_contract() -> None:
    narrow = JsonShape(schema={"type": "object", "required": ["a"]})
    wider = JsonShape(schema={"type": "object", "required": ["a", "b"]})
    assert contract_key(_request(shape=narrow)) != contract_key(_request(shape=wider))
    # The option set is the shape's own schema: renaming one option changes what is asked for.
    assert contract_key(_request(shape=OptionsShape(options=("a", "b")))) != contract_key(
        _request(shape=OptionsShape(options=("a", "c")))
    )


def test_the_shape_being_in_the_instructions_is_part_of_the_contract() -> None:
    # ADR-0041 Amendment 1: a caller that already wrote the shape instruction gets a short pointer
    # instead of a repeat, so the rendered bytes differ and the digest has to say so.
    assert contract_key(_request(shape_in_instructions=True)) != contract_key(_request())


def test_a_framing_version_bump_changes_every_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """The half no request can express: an edit to a literal this build renders.

    ``FRAMING_VERSION`` is the only thing standing between a reworded section heading and an old
    profile being read as evidence about the new prompt, so the digest must follow it.
    """
    before = contract_key(_request())
    monkeypatch.setattr(contract, "FRAMING_VERSION", FRAMING_VERSION + 1)
    after = contract_key(_request())
    assert before != after


def test_a_schema_json_cannot_type_still_yields_a_contract() -> None:
    # A draw happens after the reply is published, so the digest's own bookkeeping must not be able
    # to fail the request: an unusual schema falls back to its text form, deterministically.
    odd = JsonShape(schema={"type": "object", "x": object()})
    first, second = contract_key(_request(shape=odd)), contract_key(_request(shape=odd))
    assert first == second
    assert len(first) == CONTRACT_HEX
