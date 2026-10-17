"""``Handled.dispatches``: every dispatch one ``handle`` queued reaches the Runtime.

A surface change runs several wake rounds and returns the last one; a dispatch an earlier
round queued rides along in ``queued`` so the Runtime still starts it (before, it was lost).
"""

from ppma.core.commit import Applied
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, DecisionKind, DispatchRequest
from ppma.hyper_agent.ports.harness import Budget

_APPLIED = Applied(version=1, commands=(), events=())
_REQUEST = DispatchRequest(
    title="t", goal="g", completion_criteria=(), context=(), budget=Budget(max_wall_seconds=60)
)


def _handled(decision_id: str, *, dispatch: bool) -> Handled:
    decision = ActivationDecision(
        decision_id=decision_id,
        kind=DecisionKind.DISPATCH if dispatch else DecisionKind.NOOP,
        rationale="r",
        dispatch=_REQUEST if dispatch else None,
    )
    return Handled(
        decision=decision, applied=_APPLIED, dispatch_id=f"d-{decision_id}" if dispatch else None
    )


def test_a_plain_handle_has_no_dispatches() -> None:
    assert _handled("a", dispatch=False).dispatches() == ()


def test_earlier_rounds_come_first_then_the_handles_own() -> None:
    first = _handled("a", dispatch=True)
    last = _handled("b", dispatch=True)
    combined = Handled(
        decision=last.decision, applied=_APPLIED, dispatch_id=last.dispatch_id, queued=(first,)
    )
    assert [h.dispatch_id for h in combined.dispatches()] == ["d-a", "d-b"]
    quiet = Handled(
        decision=_handled("c", dispatch=False).decision, applied=_APPLIED, queued=(first,)
    )
    assert [h.dispatch_id for h in quiet.dispatches()] == ["d-a"]
