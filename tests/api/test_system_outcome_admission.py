"""Which outcomes of PPMA's own commands reach memory (#297).

An outcome lives on its command's work record, which the Commander sees. It becomes an entry only
when it can change a belief about the user or their world: the answer to one of PPMA's own
queries (``effect: none``, ``resources.read``), an ``expired`` or ``failed`` outcome and a
notice or brief an app showed on its own with nothing to add (#688) never go to the model; any
other outcome goes to extract with the command it answers (``COMMAND``), and jurisdiction runs
only when extract found something beyond the command having run.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.manifest import AppManifest, ToolDecl
from tests.api import system_helpers as v0

DECIDE = "command.decide"
COUNT = "notes.count_pages"
ADD_BLOCK = "notes.add_block"


def _manifest() -> AppManifest:
    """``notes`` with an effect tool and a query tool (``effect: none``)."""

    def tool(name: str, effect: str) -> ToolDecl:
        return ToolDecl(
            name=name,
            description=f"Tool {name}",
            input_schema={"type": "object"},
            effect=effect,
            reversible=True,
        )

    return AppManifest(
        app="notes",
        version="1.0.0",
        display_name="Notes",
        tools=(tool(ADD_BLOCK, "create"), tool(COUNT, "none")),
    )


def _issue_once(type_: str, args: dict[str, Any]) -> Any:
    """The first decision issues one ``type_`` command; every later one does nothing."""
    calls = 0

    def answer(request: AskRequest) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls > 1:
            return v0.SILENT_DECIDE
        command = {
            "target": "notes",
            "type": type_,
            "args": args,
            "about": v0.external_ids(request)[:1],
            "confidence": 0.9,
            "reason": "test",
            "expires_at": None,
        }
        return v0.decide([command])

    return answer


def _is_outcome(request: AskRequest) -> bool:
    event = v0.block(request, "EVENT")
    return isinstance(event, dict) and event.get("type") == "command.outcome"


def _outcome_asks(agent: FakeAgent, task: str) -> list[AskRequest]:
    return [request for request in v0.requests_for(agent, task) if _is_outcome(request)]


async def _issued(app: Any, type_: str) -> Message:
    return (await v0.stream_until(app, lambda m: m.type == type_))[-1]


async def _answer_wake(app: Any, agent: FakeAgent, command: Message) -> dict[str, Any]:
    """The ``WOKE_BY`` of the decision the outcome woke, once it ran."""
    await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 2)
    woke_by: dict[str, Any] = v0.block(v0.requests_for(agent, DECIDE)[1], "WOKE_BY")
    assert [item["id"] for item in woke_by["work"]] == [command.id]
    return woke_by


@pytest.mark.anyio
async def test_a_query_answer_stays_on_its_work_record(tmp_path: Path) -> None:
    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, DECIDE: _issue_once(COUNT, {})}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = await _issued(app, COUNT)
        entries_before = await v0.records(app, "surface/entries/")

        await v0.post(app, v0.outcome(command, result={"pages": 3}))
        woke_by = await _answer_wake(app, agent, command)
        assert woke_by["work"][0]["answer"]["result"] == {"pages": 3}
        assert _outcome_asks(agent, "ingest.extract") == []
        assert _outcome_asks(agent, "ingest.jurisdiction") == []
        assert await v0.records(app, "surface/entries/") == entries_before
        labels = await v0.records(app, "calibration/labels/")
        assert labels[f"calibration/labels/{command.id}"]["status"] == "executed"


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["expired", "failed"])
async def test_an_expired_or_failed_outcome_reaches_no_model(tmp_path: Path, status: str) -> None:
    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, DECIDE: _issue_once(ADD_BLOCK, {"text": "x"})},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = await _issued(app, ADD_BLOCK)

        await v0.post(app, v0.outcome(command, status=status))
        woke_by = await _answer_wake(app, agent, command)
        assert woke_by["work"][0]["answer"]["status"] == status
        assert _outcome_asks(agent, "ingest.extract") == []


@pytest.mark.anyio
@pytest.mark.parametrize("type_", ["ui.notify", "ui.deliver_brief"])
async def test_a_shown_notice_reaches_no_model(tmp_path: Path, type_: str) -> None:
    """#721: a plain shown notice is recorded but does not make the Commander decide again."""
    args = (
        {"title": "Noted", "body": "On record.", "severity": "info"}
        if type_ == "ui.notify"
        else {"title": "Week", "body_markdown": "Three runs."}
    )
    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, DECIDE: _issue_once(type_, args)}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = await _issued(app, type_)
        entries_before = await v0.records(app, "surface/entries/")

        await v0.post(app, v0.outcome(command))

        async def answered() -> dict[str, Any] | None:
            record = (await v0.records(app, "surface/work/")).get(f"surface/work/{command.id}")
            return record if record is not None and record["status"] == "answered" else None

        work = await v0.wait_for(answered)
        assert work["shown"] is True
        assert work["answer"]["status"] == "executed"
        assert await v0.records(app, "surface/wake/") == {}
        assert len(v0.requests_for(agent, DECIDE)) == 1
        assert _outcome_asks(agent, "ingest.extract") == []
        assert _outcome_asks(agent, "ingest.jurisdiction") == []
        assert await v0.records(app, "surface/entries/") == entries_before
        labels = await v0.records(app, "calibration/labels/")
        assert labels[f"calibration/labels/{command.id}"]["status"] == "executed"

        # The next real wake still observes and settles the answered work (#377).
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Next"}))
        await v0.work_settled(app, command.id)
        assert len(v0.requests_for(agent, DECIDE)) == 2


@pytest.mark.anyio
async def test_a_notice_outcome_with_something_to_say_is_extracted(tmp_path: Path) -> None:
    args = {"title": "Noted", "body": "On record.", "severity": "info"}
    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, DECIDE: _issue_once("ui.notify", args)},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = await _issued(app, "ui.notify")

        await v0.post(app, v0.outcome(command, result={"user_reply": "Thanks, but I quit"}))
        await _answer_wake(app, agent, command)
        assert len(_outcome_asks(agent, "ingest.extract")) == 1


@pytest.mark.anyio
async def test_an_effect_outcome_is_extracted_with_its_command(tmp_path: Path) -> None:
    agent = FakeAgent(
        {
            "ingest.extract": lambda r: v0.extract() if _is_outcome(r) else v0.extract_title(r),
            DECIDE: _issue_once(ADD_BLOCK, {"text": "deadline?"}),
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = await _issued(app, ADD_BLOCK)

        await v0.post(app, v0.outcome(command))
        await _answer_wake(app, agent, command)
        [extract] = _outcome_asks(agent, "ingest.extract")
        assert v0.block(extract, "COMMAND") == {
            "id": command.id,
            "target": "notes",
            "type": ADD_BLOCK,
            "args": {"text": "deadline?"},
        }
        assert "already on PPMA's open work" in extract.instructions
        # extract found nothing beyond the command having run: no jurisdiction ask
        assert _outcome_asks(agent, "ingest.jurisdiction") == []


@pytest.mark.anyio
async def test_a_record_from_an_outcome_still_reaches_jurisdiction(tmp_path: Path) -> None:
    """A rejection may show a preference: what extract finds goes on to jurisdiction."""

    def extract(request: AskRequest) -> dict[str, Any]:
        if _is_outcome(request):
            return v0.extract(v0.record("Prefers no blocks added to plans", category="preference"))
        return v0.extract_title(request)

    agent = FakeAgent(
        {"ingest.extract": extract, DECIDE: _issue_once(ADD_BLOCK, {"text": "x"})},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = await _issued(app, ADD_BLOCK)

        await v0.post(app, v0.outcome(command, status="rejected"))
        await _answer_wake(app, agent, command)
        assert len(_outcome_asks(agent, "ingest.jurisdiction")) == 1


@pytest.mark.anyio
async def test_an_answer_to_an_ask_is_the_users_words_and_is_extracted(tmp_path: Path) -> None:
    """``ui.ask`` awaits an answer like a query, but the answer is user input: always ingested."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            DECIDE: _issue_once("ui.ask", {"question": "Keep this page?"}),
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = await _issued(app, "ui.ask")

        await v0.post(app, v0.outcome(command, result={"answer": "yes, keep it"}))
        await _answer_wake(app, agent, command)
        [extract] = _outcome_asks(agent, "ingest.extract")
        assert v0.block(extract, "COMMAND")["type"] == "ui.ask"
        # the answer is what to extract, not something to leave on the work record
        assert "the user's answer to a question PPMA asked" in extract.instructions
        assert "already on PPMA's open work" not in extract.instructions
