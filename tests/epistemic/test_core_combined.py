"""A decision that issues commands may also queue a dispatch; neither is dropped."""

from collections.abc import Awaitable, Callable

import pytest

from ppma.epistemic import records
from ppma.epistemic.decisions import (
    ActivationDecision,
    CommandDraft,
    DecisionKind,
    DispatchRequest,
)
from ppma.epistemic.deliberation import Deliberation
from ppma.epistemic.triggers import BACKGROUND, EventTrigger, Profile, Trigger
from ppma.gateway.harness import Budget
from tests.epistemic.test_core import _core, _event, _manifest

_DECISION = ActivationDecision(
    "01J00000000000000000000099",
    DecisionKind.ISSUE_COMMAND,
    "act and review",
    commands=(CommandDraft("notes", "ui.notify", {"title": "t", "body": "b"}, 0.9, True, "tell"),),
    dispatch=DispatchRequest("Review", "Summarize", ("brief",), (), Budget(max_wall_seconds=60)),
)


class Combined(Deliberation):
    async def run(
        self,
        trigger: Trigger,
        profile: Profile,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> ActivationDecision:
        del trigger, profile, on_delta
        return _DECISION


@pytest.mark.anyio
@pytest.mark.parametrize("registered", [True, False])
async def test_commands_and_dispatch_commit_together(registered: bool) -> None:
    core, _, state, views = _core()
    core._deliberation = Combined.__new__(Combined)
    if registered:
        await core.register_manifest(_manifest())
    message = _event("notes.saved")
    handled = await core.handle(EventTrigger("space1", 1, message), BACKGROUND)
    assert handled.dispatch_id is not None
    record = await state.get("space1", records.dispatch_key(handled.dispatch_id))
    assert record is not None
    assert record.value["decision_id"] == _DECISION.decision_id
    if registered:
        assert handled.decision.kind is DecisionKind.ISSUE_COMMAND
        assert len(handled.applied.commands) == 1
    else:
        # The gate drops the command; the dispatch it was proposed with still runs.
        assert handled.decision.kind is DecisionKind.DISPATCH
        assert handled.applied.commands == ()
    assert await views.dispatch("space1", handled.dispatch_id) is not None
