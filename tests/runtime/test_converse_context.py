"""A greeting cannot carry an entire large surface into the local router (#1649)."""

from pathlib import Path

import pytest

from ppma.core.artifacts import MissionArtifacts
from ppma.core.flow.labels import SENSITIVE
from ppma.core.surface.entry import Tier
from ppma_contracts.converse import ConverseRequest
from tests.core.commander.helpers import NOW, SPACE, entry, entry_delta, seed
from tests.runtime import helpers


@pytest.mark.anyio
@pytest.mark.parametrize("app", ["notes", "inbox"])
async def test_a_greeting_keeps_the_surface_out_of_the_reply_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str
) -> None:
    async def no_artifact_lookup(*_args: object) -> list[dict[str, object]]:
        raise AssertionError("a standalone greeting read unrelated file artifacts")

    monkeypatch.setattr(MissionArtifacts, "recent", no_artifact_lookup)
    built = helpers.build_runtime(
        tmp_path,
        clock=lambda: NOW,
        agent=helpers.fake_agent({"converse.reply": "你好"}, clock=lambda: NOW),
    )
    monkeypatch.setattr(built.core._events, "_missions_enabled", True)
    await built.runtime.start()
    try:
        items = [
            entry(f"unrelated-{n}", "UNRELATED " * 120).model_copy(
                update={"tier": Tier.PROFILE, "until": None}
            )
            for n in range(120)
        ]
        await seed(built.state, SPACE, [entry_delta(item) for item in items])
        async for _ in built.runtime.converse(SPACE, ConverseRequest(app=app, text="你好")):
            pass
        ask = next(r for r in built.agent.requests if r.task == "converse.reply")
        assert sum(len(block.content) for block in ask.context) < 3000
        assert "UNRELATED" not in "".join(block.content for block in ask.context)
        assert ask.sensitivity == SENSITIVE
        # §8.3.3: the runtime stamps no reply deadline; the legs' own waits bound the turn.
        assert ask.deadline is None
        assert "TURN" in {block.label for block in ask.context}
        assert "MISSIONS" not in {block.label for block in ask.context}
        assert "COMMITTED_TASK_ARTIFACTS" not in {block.label for block in ask.context}
        assert len(await built.core._events._commit.entries(SPACE)) == len(items)
    finally:
        await built.runtime.stop()
