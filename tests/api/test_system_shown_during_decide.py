"""A shown notice's outcome that lands while the Commander decides (#834).

The Commander relies on every open work record it saw. A notice or brief an app reports
``executed`` says only that it was shown, which the decision already assumed, so it does not make
the Commander ask again; a ``failed`` notice, or one with a result, still does.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma_contracts.envelope import Message
from tests.api import system_helpers as v0

DECIDE = "command.decide"
ADD_BLOCK = "notes.add_block"
NOTICE = {"title": "Noted", "body": "On record.", "severity": "info"}


def _command(request: AskRequest, type_: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "target": "notes",
        "type": type_,
        "args": args,
        "about": v0.external_ids(request)[:1],
        "confidence": 0.9,
        "reason": "test",
        "expires_at": None,
    }


class GatedAgent(FakeAgent):
    """The first decide notifies, the second adds a block once released, later ones are silent."""

    def __init__(self) -> None:
        self.decides = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        super().__init__(
            {"ingest.extract": v0.extract_title, DECIDE: self._decide}, clock=v0.utcnow
        )

    def _decide(self, request: AskRequest) -> dict[str, Any]:
        if self.decides == 1:
            return v0.decide([_command(request, "ui.notify", NOTICE)])
        if self.decides == 2:
            return v0.decide([_command(request, ADD_BLOCK, {"text": "x"})])
        return v0.SILENT_DECIDE

    async def ask(self, request: AskRequest) -> AskAnswer:
        if request.task == DECIDE:
            self.decides += 1
            if self.decides == 2:
                self.started.set()
                await self.release.wait()
        return await super().ask(request)


async def _outcome_during_second_decide(
    app: Any, agent: GatedAgent, status: str, result: dict[str, Any] | None = None
) -> None:
    await v0.register(app, v0.manifest("notes"))
    await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
    notice: Message = (await v0.stream_until(app, lambda m: m.type == "ui.notify"))[-1]

    await v0.post(app, v0.event("notes.page_saved", payload={"title": "Week"}))
    await asyncio.wait_for(agent.started.wait(), 10)
    await v0.post(app, v0.outcome(notice, status=status, result=result))

    async def labelled() -> bool:
        labels = await v0.records(app, "calibration/labels/")
        return labels.get(f"calibration/labels/{notice.id}", {}).get("status") == status

    await v0.wait_for(labelled)
    agent.release.set()


async def _added_blocks(app: Any) -> list[dict[str, Any]]:
    commands = await v0.records(app, "commands/")
    return [value for value in commands.values() if value.get("type") == ADD_BLOCK]


@pytest.mark.anyio
async def test_a_shown_notice_does_not_make_the_commander_ask_again(tmp_path: Path) -> None:
    agent = GatedAgent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await _outcome_during_second_decide(app, agent, "executed")

        added = await v0.wait_for(lambda: _added_blocks(app))
        assert len(added) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "result"), [("failed", None), ("executed", {"user_reply": "Not now"})]
)
async def test_a_notice_that_says_more_than_shown_still_makes_the_commander_ask_again(
    tmp_path: Path, status: str, result: dict[str, Any] | None
) -> None:
    agent = GatedAgent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await _outcome_during_second_decide(app, agent, status, result)

        # The second decide's answer is dropped; the rerun (the third decide) is silent.
        await v0.wait_for(lambda: agent.decides >= 3)
        await asyncio.sleep(0.3)
        assert await _added_blocks(app) == []
