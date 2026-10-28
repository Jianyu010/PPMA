"""#1783: edge cases of the Core's "I did not go ahead" notice (#1765, #1772 review F1-F3)."""

from dataclasses import replace
from datetime import timedelta

import pytest

from ppma.core.asking import Cost
from ppma.core.commander.answers import CommandAnswer, CommanderAnswer
from ppma.core.commander.assemble import WITHHELD_EFFECT_TITLE, Settings, assemble
from ppma.core.commander.call import SpaceView
from ppma.core.commander.proposal import CommandProposal
from ppma.core.commander.wakes import WokeBy
from ppma.core.flow.state import FlowState
from ppma.core.records import INBOX_APP, OWNER_SPACE
from ppma.core.surface.entry import Claim, Hold
from ppma_contracts.manifest import AppManifest, ToolDecl
from tests.core.commander.helpers import NOW, entry, ids

WORK = "code://github/acme/app/issues/7"
TAKING_IT_ON = {"title": "Taking it on", "body": "I'm fixing it now.", "severity": "info"}


def _tool(name: str, holding: str | None = None) -> ToolDecl:
    return ToolDecl(
        name=name,
        description=name,
        input_schema={"type": "object"},
        effect="update",
        reversible=True,
        holding=holding,
    )


def _view(space: str = "space1") -> SpaceView:
    """Work the ``code`` app reports the user seems to be on: a soft user hold (rule 15)."""
    held = entry("c1", "The app crashes on start").model_copy(
        update={
            "source_app": "code",
            "claim": Claim(text="The app crashes on start", data={"work": WORK}),
            "hold": Hold(work=WORK, holder="user", strength="soft", event_id="e1", held_since=NOW),
        }
    )
    code = AppManifest(
        app="code",
        version="1",
        display_name="Code",
        tools=(_tool("code.fix_issue"), _tool("code.claim_issue", holding="claim")),
        ui_commands=("ui.ask", "ui.notify"),
    )
    inbox = AppManifest(app=INBOX_APP, version="1", display_name="PPMA")
    return SpaceView(
        space=space,
        entries={held.entry_id: held},
        external=(held,),
        open_work={},
        work={},
        plans={},
        usage={},
        guide="",
        plugin_refs=(),
        manifests={"code": code, INBOX_APP: inbox},
        flow=FlowState(),
    )


def _assemble(
    view: SpaceView, commands: list[CommandAnswer], woke_by: WokeBy | None = None
) -> CommandProposal:
    return assemble(
        view,
        woke_by or WokeBy(kinds=("surface",), refs=("c1",)),
        CommanderAnswer(review="Act.", commands=commands),
        cost=Cost(),
        settings=Settings(
            now=NOW, ids=ids(), default_deadline=timedelta(hours=1), mission_seconds=60
        ),
    )


def _fix(**fields: object) -> CommandAnswer:
    return CommandAnswer.model_validate(
        {"target": "code", "type": "code.fix_issue", "confidence": 0.9, **fields}
    )


def _notice(target: str = "code") -> CommandAnswer:
    return CommandAnswer(target=target, type="ui.notify", args=TAKING_IT_ON, confidence=0.9)


def test_the_core_notice_survives_the_feed_answer_dedupe() -> None:
    """F1: on a request's wake the Core's own notice is no model repeat of the feed's answer."""
    woke_by = WokeBy(
        kinds=("user_request",),
        refs=(f"app:{INBOX_APP}",),
        answered=("Looking at it.",),
        answered_only=True,
    )
    result = _assemble(
        replace(_view(OWNER_SPACE), entries={}, external=()),
        [_fix(args={"issue": "7"}, premises=["gone"]), _notice(INBOX_APP)],
        woke_by,
    )
    assert [draft.args["title"] for draft in result.commands] == [WITHHELD_EFFECT_TITLE]


@pytest.mark.parametrize(
    "named",
    [
        {"premises": ["c1"], "args": {"issue": "7"}},
        {"args": {"issue": WORK}},
    ],
    ids=["premises", "work-uri"],
)
def test_rule_15s_ask_is_not_doubled_by_the_core_notice(named: dict[str, object]) -> None:
    """F2: rule 15 binds the hold through premises and the work URI too; its hand-over ask is
    the one thing the user hears, not that and the Core's notice."""
    result = _assemble(_view(), [_fix(**named), _notice()])
    types = [draft.type for draft in result.commands]
    assert "ui.ask" in types
    assert not any(draft.args.get("title") == WITHHELD_EFFECT_TITLE for draft in result.commands)


def test_a_capped_ask_is_noted_once() -> None:
    """F3: only an effect's deadline decides whether it runs; a ``ui.ask`` is capped once."""
    ask = CommandAnswer(
        target="code",
        type="ui.ask",
        args={"question": "Want me to look at the crash?"},
        expires_at=NOW + timedelta(days=3),
        confidence=0.9,
    )
    result = _assemble(replace(_view(), entries={}, external=()), [ask])
    assert result.review.count("capped at") == 1
