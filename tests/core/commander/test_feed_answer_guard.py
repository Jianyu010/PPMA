"""#810: on a request's wake, a lone notice to the inbox repeats the feed's answer; on a folded
wake with another event it may not, so it is issued (#815 review F3)."""

from datetime import timedelta

import pytest

from ppma.core.asking import Cost
from ppma.core.commander.answers import CommandAnswer, CommanderAnswer
from ppma.core.commander.assemble import Settings, assemble
from ppma.core.commander.call import SpaceView
from ppma.core.commander.wakes import WokeBy
from ppma.core.flow.state import FlowState
from ppma.core.records import INBOX_APP, OWNER_SPACE
from ppma_contracts.manifest import AppManifest
from tests.core.commander.helpers import NOW, entry, ids


def _view() -> SpaceView:
    request = entry("asked", "The user asked about their latest achievement")
    return SpaceView(
        space=OWNER_SPACE,
        entries={request.entry_id: request},
        external=(request,),
        open_work={},
        work={},
        plans={},
        usage={},
        guide="",
        plugin_refs=(),
        manifests={INBOX_APP: AppManifest(app=INBOX_APP, version="1", display_name="PPMA")},
        flow=FlowState(),
    )


def _notice() -> CommandAnswer:
    return CommandAnswer(
        target=INBOX_APP,
        type="ui.notify",
        args={"title": "Your latest achievement", "body": "A newer citation.", "severity": "info"},
        about=["asked"],
        confidence=0.9,
    )


@pytest.mark.parametrize("answered_only", [True, False])
def test_a_lone_inbox_notice_is_held_only_when_every_waking_event_was_answered(
    answered_only: bool,
) -> None:
    woke_by = WokeBy(
        kinds=("user_request", "surface_change"),
        refs=("asked", f"app:{INBOX_APP}"),
        answered=("You run three times a week.",),
        answered_only=answered_only,
    )
    result = assemble(
        _view(),
        woke_by,
        CommanderAnswer(review="Tell them.", commands=[_notice()]),
        cost=Cost(),
        settings=Settings(
            now=NOW, ids=ids(), default_deadline=timedelta(hours=1), mission_seconds=60
        ),
    )
    if answered_only:
        assert result.commands == ()
        assert any("already answered this request" in item for item in result.unmet)
    else:
        assert [(c.target, c.type) for c in result.commands] == [(INBOX_APP, "ui.notify")]
