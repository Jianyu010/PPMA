"""The mechanical comparison of two answers to one frozen request (#773 §18.2, §18.3, §18.4).

The §20 cases this file carries by name: Q02 (a semantically equivalent answer whose wording or
JSON key order differs is compared by the task's contract, never marked down for a string
difference), Q05 (no evidence or an uncertain comparator is `unknown`, counted as coverage and never
as a positive example), and the mechanical half of Q03 (a one-character difference in a number or a
name is a real difference, whatever a similarity score would say). It also carries §18.2's ordering
rule — the schema first, the Core's tolerance for numbers, and never "the API wins" when the two
disagree — and §18.4's refusal to pass a non-empty check off as free-text validation.

The point of these tests is the honesty of the verdict, not its cleverness. A comparison that
called two encodings of one object different would report a disagreement that never happened; one
that called a changed decision the same would miss the only thing it exists to find; and one that
answered "the API is better" would be claiming something the doc explicitly forbids a mechanical
check from claiming.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ppma.hyper_agent.adapters.agents.shadow_compare import MAX_DEPTH, compare
from ppma.hyper_agent.ports.ask import (
    AskAnswer,
    AskBudget,
    AskRequest,
    JsonShape,
    OptionsShape,
    TextShape,
)
from ppma.hyper_agent.ports.shadow_pair import (
    DIFFERS,
    EQUIVALENT,
    REASON_AMBIGUOUS_CHOICE,
    REASON_DIFFERENT_SHAPE,
    REASON_NEEDS_RUBRIC,
    REASON_NO_REFERENCE,
    REASON_TOO_DEEP,
    UNCOMPARABLE,
    ShadowPair,
    Verdict,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

NOW = datetime(2026, 10, 24, 9, 0, tzinfo=UTC)


def _request(shape: Any) -> AskRequest:
    return AskRequest(
        task="converse.reply",
        instructions="reply",
        question="which one?",
        shape=shape,
        budget=AskBudget(max_seconds=30),
    )


def _pair(shape: Any, *, api_json: Any = None, api_options: Any = None) -> ShadowPair:
    return ShadowPair(
        request_id="req-1",
        task="converse.reply",
        probability=1.0,
        window="warmup",
        created_at=NOW,
        request=_request(shape),
        api_text=None,
        api_json=api_json,
        api_options=api_options,
    )


def _answer(*, json: Any = None, options: Any = None, text: str | None = None) -> AskAnswer:
    return AskAnswer(
        text=text,
        json=json,
        options=options,
        calibrated=False,
        provenance=ModelProvenance(adapter="local", model="qwen", at=NOW),
        usage=Usage(input_tokens=1, output_tokens=1),
    )


def _verdict(pair: ShadowPair, answer: AskAnswer) -> Verdict:
    verdict = compare(pair, answer)
    assert isinstance(verdict, Verdict)
    return verdict


def test_the_same_object_is_equivalent_whatever_the_key_order() -> None:
    # §18.2: JSON is compared as the object it is, never as a string. Two encodings of the same
    # decision are the same answer, and reporting them as a disagreement would be a false alarm
    # about a model that agreed.
    pair = _pair(
        JsonShape(schema={"type": "object"}),
        api_json={"decision": "approve", "reason": "fits", "steps": ["a", "b"]},
    )
    answer = _answer(json={"steps": ["a", "b"], "reason": "fits", "decision": "approve"})
    assert _verdict(pair, answer) == Verdict(EQUIVALENT)


def test_a_number_is_compared_as_a_number_within_the_contract_tolerance() -> None:
    # §18.2 names tolerances: a float that differs only in its last bits is the same value, while a
    # changed decision is not — and neither comparison may be done on the rendered strings.
    pair = _pair(JsonShape(schema={"type": "object"}), api_json={"score": 0.30000000000000004})
    assert _verdict(pair, _answer(json={"score": 0.3})) == Verdict(EQUIVALENT)
    assert _verdict(pair, _answer(json={"score": 0.31})) == Verdict(DIFFERS)


def test_a_boolean_is_not_the_number_one() -> None:
    # In Python True == 1; a verdict that equated them would hide exactly the kind of decision
    # change this comparison exists to find.
    pair = _pair(JsonShape(schema={"type": "object"}), api_json={"urgent": True})
    assert _verdict(pair, _answer(json={"urgent": 1})) == Verdict(DIFFERS)


def test_an_omitted_key_is_a_different_answer() -> None:
    # An optional field the schema allows is still a choice: leaving it out is not the same
    # decision as filling it in, so a subset is not the same object (§18.2 key fields).
    pair = _pair(
        JsonShape(schema={"type": "object"}), api_json={"decision": "approve", "reason": "fits"}
    )
    assert _verdict(pair, _answer(json={"decision": "approve"})) == Verdict(DIFFERS)


def test_a_reordered_list_is_a_different_answer() -> None:
    # Order semantics belong to the Core's contract per field; until a field says its order is
    # free, the same items in another order are another answer (§18.2 "顺序语义").
    pair = _pair(JsonShape(schema={"type": "object"}), api_json={"steps": ["a", "b"]})
    assert _verdict(pair, _answer(json={"steps": ["b", "a"]})) == Verdict(DIFFERS)
    assert _verdict(pair, _answer(json={"steps": ["a", "b"]})) == Verdict(EQUIVALENT)


def test_a_one_character_difference_is_a_difference_not_a_similarity_score() -> None:
    # Q03: a negation, a date, a name or a number that differs by one character is a different
    # decision, and no amount of surface similarity may hide it. Here the comparison is exact, so
    # there is no similarity to be fooled by — which is the property the case asks for.
    pair = _pair(JsonShape(schema={"type": "object"}), api_json={"name": "Ana", "due": 20261024})
    assert _verdict(pair, _answer(json={"name": "Anna", "due": 20261024})) == Verdict(DIFFERS)
    assert _verdict(pair, _answer(json={"name": "Ana", "due": 20261025})) == Verdict(DIFFERS)
    assert _verdict(pair, _answer(json={"name": "Ana", "due": 20261024})) == Verdict(EQUIVALENT)


def test_an_object_deeper_than_the_build_walks_is_uncomparable_rather_than_different() -> None:
    # A build that stopped walking has not found a difference; saying "differs" would report a
    # disagreement it never established, so the verdict names the limit instead.
    deep_api: Any = "leaf"
    deep_local: Any = "leaf"
    for _ in range(MAX_DEPTH + 2):
        deep_api = {"next": deep_api}
        deep_local = {"next": deep_local}
    pair = _pair(JsonShape(schema={"type": "object"}), api_json=deep_api)
    assert _verdict(pair, _answer(json=deep_local)) == Verdict(UNCOMPARABLE, REASON_TOO_DEEP)


def test_a_pair_without_its_api_side_is_uncomparable_not_different() -> None:
    # A defensive case, and the honest one: with no reference there is nothing to disagree with.
    pair = _pair(JsonShape(schema={"type": "object"}))
    assert _verdict(pair, _answer(json={"decision": "approve"})) == Verdict(
        UNCOMPARABLE, REASON_NO_REFERENCE
    )


def test_an_options_pair_is_compared_by_the_option_on_top() -> None:
    # A System-1 answer is the option the probability map puts first; two maps that agree on it
    # agreed on the decision, whatever the spread around it was.
    shape = OptionsShape(options=("approve", "reject"))
    pair = _pair(shape, api_options={"approve": 0.9, "reject": 0.1})
    assert _verdict(pair, _answer(options={"approve": 0.4, "reject": 0.6})) == Verdict(DIFFERS)
    assert _verdict(pair, _answer(options={"approve": 0.6, "reject": 0.4})) == Verdict(EQUIVALENT)


def test_an_options_map_over_other_options_is_a_different_question() -> None:
    # H01: the pair froze one request, so a probability map over another option set answers
    # something else. Comparing the two top names would be a coincidence dressed up as agreement.
    shape = OptionsShape(options=("approve", "reject"))
    pair = _pair(shape, api_options={"approve": 0.9, "reject": 0.1})
    verdict = _verdict(pair, _answer(options={"yes": 0.9, "no": 0.1}))
    assert verdict == Verdict(UNCOMPARABLE, REASON_DIFFERENT_SHAPE)


def test_a_tie_has_no_chosen_option() -> None:
    # Resolving a tie by dictionary order would make "the answer" whichever name came first, and a
    # comparison built on that would report agreement nobody chose.
    shape = OptionsShape(options=("approve", "reject"))
    pair = _pair(shape, api_options={"approve": 0.5, "reject": 0.5})
    assert _verdict(pair, _answer(options={"approve": 0.5, "reject": 0.5})) == Verdict(
        UNCOMPARABLE, REASON_AMBIGUOUS_CHOICE
    )


def test_free_text_is_never_judged_by_being_non_empty() -> None:
    # §18.4: two non-empty paragraphs are not a validated comparison, and the doc names that check
    # as the thing a first version must not pass off as one. So the verdict is the missing rubric.
    pair = ShadowPair(
        request_id="req-1",
        task="converse.reply",
        probability=1.0,
        window="warmup",
        created_at=NOW,
        request=_request(TextShape()),
        api_text="from the api",
    )
    verdict = _verdict(pair, _answer(text="from the local"))
    assert verdict == Verdict(UNCOMPARABLE, REASON_NEEDS_RUBRIC)


def test_a_json_question_answered_in_text_is_uncomparable() -> None:
    # The shape comes from the frozen request, not from the answers: adopting whichever shape a
    # reply happened to use would compare two different questions (§18.2 "通用 schema 先验证").
    pair = _pair(JsonShape(schema={"type": "object"}), api_json={"decision": "approve"})
    assert _verdict(pair, _answer(text="approve")) == Verdict(UNCOMPARABLE, REASON_NO_REFERENCE)
