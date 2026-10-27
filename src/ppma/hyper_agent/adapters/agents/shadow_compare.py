"""How two answers to one frozen request are compared, and what this build refuses to claim (§18).

A shadow pair is only useful if something reads it, and §18.2 fixes the order in which that
reading happens: a structured answer is judged mechanically first, because JSON and options carry
their own contract, and free text is judged last, because two paragraphs have no truth without a
rubric. This module is the mechanical half.

Three rules come straight from the doc, and each one is a way a comparison could lie.

*Schema first.* A JSON pair is compared as the object it is: the same keys, then each value, with a
tolerance for numbers — never as strings, because two encodings of the same object are the same
answer and §18.2 forbids reading them as different ones. An options pair is compared by the option
each side put on top, and only when both maps are over the question's own option set; a map over
other options answers something else.

*A difference is a difference.* §18.2 says a mismatch must not default to the API winning, so
nothing here returns "local is worse". It returns ``differs`` — the two targets disagreed — and the
question of which answer is better is left to the evaluation task that does not exist yet (§18.4).

*Free text is not judged by its length.* The one check that is available for free text is "both are
non-empty", and §18.4 names it as the thing a first version must not pass off as validation. So a
text pair is ``uncomparable`` with the reason ``needs_rubric``, and the report reads that as a gap
in this build rather than as a property of the model.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from ppma.hyper_agent.ports.ask import AskAnswer, JsonShape, OptionsShape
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

RELATIVE_TOLERANCE = 1e-9
"""How far two numbers may differ and still be the same answer (§18.2 "容差").

The Core's own contract decides the real tolerance for a field; this is the mechanical default, and
it is tight enough that a changed decision is never inside it. A contract that names a wider
tolerance tightens or widens this rather than replacing the comparison.
"""

ABSOLUTE_TOLERANCE = 1e-12
"""The floor beside the relative tolerance, so a value near zero is still compared sanely."""

MAX_DEPTH = 32
"""How deep an object is walked before the build says it cannot judge it rather than guess."""


def compare(pair: ShadowPair, answer: AskAnswer) -> Verdict:
    """Judge ``answer`` against the pair's frozen reference, mechanically and without a rubric.

    The shape comes from the frozen request, not from the answers: a pair asked for JSON is judged
    as JSON even if one side answered text, which is a difference to report rather than a shape to
    adopt. Free text is the one case with no mechanical judgement at all (§18.4).
    """
    shape = pair.request.shape
    if isinstance(shape, OptionsShape):
        return _compare_options(pair, answer, shape)
    if isinstance(shape, JsonShape):
        return _compare_json(pair, answer)
    return Verdict(UNCOMPARABLE, REASON_NEEDS_RUBRIC)


def _compare_json(pair: ShadowPair, answer: AskAnswer) -> Verdict:
    """Compare two schema-validated objects, key by key, with numbers compared as numbers."""
    if pair.api_json is None or answer.json is None:
        return Verdict(UNCOMPARABLE, REASON_NO_REFERENCE)
    same = _same_value(pair.api_json, answer.json, depth=0)
    if same is None:
        return Verdict(UNCOMPARABLE, REASON_TOO_DEEP)
    return Verdict(EQUIVALENT) if same else Verdict(DIFFERS)


def _compare_options(pair: ShadowPair, answer: AskAnswer, shape: OptionsShape) -> Verdict:
    """Compare which option each side chose, and only over the question's own option set."""
    if pair.api_options is None or answer.options is None:
        return Verdict(UNCOMPARABLE, REASON_NO_REFERENCE)
    wanted = set(shape.options)
    if set(pair.api_options) != wanted or set(answer.options) != wanted:
        # A probability map over other options is an answer to another question; comparing the two
        # top names would be a coincidence dressed up as agreement (H01: one frozen request).
        return Verdict(UNCOMPARABLE, REASON_DIFFERENT_SHAPE)
    chosen = _chosen(pair.api_options)
    local = _chosen(answer.options)
    if chosen is None or local is None:
        return Verdict(UNCOMPARABLE, REASON_AMBIGUOUS_CHOICE)
    return Verdict(EQUIVALENT) if chosen == local else Verdict(DIFFERS)


def _chosen(probabilities: Mapping[str, float]) -> str | None:
    """The option a probability map puts on top, or ``None`` when two of them tie for it.

    A tie is not resolved by dictionary order: whichever name happened to come first would become
    "the answer", and a comparison built on that would report agreement that was never chosen.
    """
    ranked = sorted(probabilities.items(), key=lambda item: item[1], reverse=True)
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None
    return ranked[0][0]


def _same_value(left: Any, right: Any, *, depth: int) -> bool | None:
    """Whether two JSON values are the same answer; ``None`` when this build cannot tell.

    ``bool`` is checked before numbers on purpose: in Python ``True == 1``, and a verdict that
    silently equated "yes" with "one" would hide exactly the kind of decision change this
    comparison exists to find. A list is compared in order — §18.2 leaves order semantics to the
    Core's contract per field, and until a field says its order is free, a reordered list is a
    different answer rather than the same one rearranged.
    """
    if depth > MAX_DEPTH:
        return None
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, int) and isinstance(right, int):
        return left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return math.isclose(
            float(left), float(right), rel_tol=RELATIVE_TOLERANCE, abs_tol=ABSOLUTE_TOLERANCE
        )
    if isinstance(left, str) or isinstance(right, str):
        return isinstance(left, str) and isinstance(right, str) and left == right
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        if set(left) != set(right):
            # A missing or extra key is a different answer, not a subset of the same one: the
            # schema allows optional fields, so "omitted" is a choice the model made (§18.2).
            return False
        for key in left:
            outcome = _same_value(left[key], right[key], depth=depth + 1)
            if outcome is not True:
                return outcome
        return True
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        if len(left) != len(right):
            return False
        for first, second in zip(left, right, strict=True):
            outcome = _same_value(first, second, depth=depth + 1)
            if outcome is not True:
                return outcome
        return True
    return False
