import pytest

from ppma.core.decisions import (
    ActivationDecision,
    CommandDraft,
    DecisionKind,
    Delta,
    DispatchRequest,
)
from ppma.hyper_agent.ports.harness import Budget

_DELTA = Delta(key="memory/about_me/statements/s1", value={"text": "prefers mornings"})
_COMMAND = CommandDraft(
    target="calendar",
    type="calendar.add_block",
    args={"title": "Review Gauss law"},
    confidence=0.9,
    calibrated=False,
    rationale="Midterm Thu; Gauss-law notes weakest",
)
_DISPATCH = DispatchRequest(
    title="Explore idea",
    goal="Survey prior work",
    completion_criteria=("brief written",),
    context=(),
    budget=Budget(max_wall_seconds=600),
)


def _decision(kind: DecisionKind, **fields: object) -> ActivationDecision:
    return ActivationDecision(decision_id="d1", kind=kind, rationale="why", **fields)  # type: ignore[arg-type]  # test passes heterogeneous fields


@pytest.mark.parametrize(
    ("kind", "fields"),
    [
        (DecisionKind.NOOP, {}),
        (DecisionKind.UPDATE_STATE, {"deltas": (_DELTA,)}),
        (DecisionKind.ISSUE_COMMAND, {"commands": (_COMMAND,)}),
        (DecisionKind.ISSUE_COMMAND, {"commands": (_COMMAND,), "deltas": (_DELTA,)}),
        (DecisionKind.DISPATCH, {"dispatch": _DISPATCH}),
        (DecisionKind.ISSUE_COMMAND, {"commands": (_COMMAND,), "dispatch": _DISPATCH}),
    ],
)
def test_well_formed_decisions_are_accepted(kind: DecisionKind, fields: dict[str, object]) -> None:
    assert _decision(kind, **fields).kind is kind


@pytest.mark.parametrize(
    ("kind", "fields", "match"),
    [
        (DecisionKind.NOOP, {"deltas": (_DELTA,)}, "NOOP"),
        (DecisionKind.UPDATE_STATE, {}, "UPDATE_STATE"),
        (DecisionKind.ISSUE_COMMAND, {}, "ISSUE_COMMAND"),
        (DecisionKind.DISPATCH, {}, "DISPATCH"),
        (DecisionKind.UPDATE_STATE, {"deltas": (_DELTA,), "commands": (_COMMAND,)}, "commands"),
        (
            DecisionKind.UPDATE_STATE,
            {"deltas": (_DELTA,), "dispatch": _DISPATCH},
            "dispatch request",
        ),
    ],
)
def test_malformed_decisions_are_rejected(
    kind: DecisionKind, fields: dict[str, object], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        _decision(kind, **fields)
