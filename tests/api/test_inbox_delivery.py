"""Chat-issued mission publication: explicit owner confirmation and real outcomes (#1952)."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.api.inbox_delivery import DELIVER, LIST, InboxDelivery
from ppma.common.delivery import DeliveryReceipt, DeliveryRequest, Withheld
from ppma.core.delivery import PromotionState
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.flow import Sensitivity
from ppma_contracts.standard import CommandOutcomePayload, OutcomeStatus
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.test_inbox import NOTES, _agent, _feed, _outcomes
from tests.runtime.test_outbound import _BASE, _DISPATCH, _SPACE, _TARGET, _Target, _Wired

_DRAFT = Withheld(kind="draft", url="https://github.com/owner/repo/pull/7")


async def _delivery_cards(wired: _Wired) -> list[dict[str, Any]]:
    """The Feed's cards for one wired service's committed records, with no inbox around them."""

    async def report(_command: Message, _outcome: CommandOutcomePayload) -> None:
        raise AssertionError("listing deliveries never reports an outcome")

    return await InboxDelivery(wired.service, _SPACE, report).items()


@pytest.mark.anyio
async def test_a_withheld_publication_waits_for_the_owner_in_the_feed() -> None:
    """Policy ``ask`` records ``pending``: the card says so, and names what would activate it."""
    wired = _Wired(target=_Target(withheld=_DRAFT))
    record = await wired.request()
    assert record.promotion is PromotionState.PENDING

    assert await _delivery_cards(wired) == [
        {
            "id": "delivery." + record.delivery_id,
            "kind": "notification",
            "app": "inbox",
            "tool": DELIVER,
            "decision_id": record.decision_id,
            "created_at": record.updated_at.isoformat(),
            "status": "pending",
            "severity": "warning",
            "title": "Publication waiting for you",
            "body": record.url,
            "delivery_url": record.url,
            "delivery_id": record.delivery_id,
            "target": _TARGET,
            "promotion": "pending",
            "promotion_kind": "draft",
            "options": None,
            "allow_free_text": False,
            "link": None,
            "answer": None,
        }
    ]


@pytest.mark.anyio
async def test_a_withheld_publication_names_the_artifact_the_target_withheld() -> None:
    """The receipt URL may name something else (ADR-0053 §1): the card shows what would be live."""
    withheld = Withheld(kind="draft", url="https://github.com/owner/repo/pull/9")
    wired = _Wired(target=_Target(withheld=withheld))
    wired.target.receipt = DeliveryReceipt(
        ok=True, url="https://github.com/owner/repo/commit/" + "b" * 40, commit="b" * 40
    )
    record = await wired.request()
    assert record.url != withheld.url, "this target names the publication by its own URL"
    assert record.promotion is PromotionState.PENDING

    (card,) = await _delivery_cards(wired)
    assert card["body"] == withheld.url, "the owner can read what they are asked to activate"
    assert card["delivery_url"] == withheld.url
    assert card["severity"] == "warning", "a request for the owner, not news"


@pytest.mark.anyio
async def test_a_settled_publication_reads_delivered_as_before() -> None:
    """Nothing is waiting on a target that published active: the card keeps its old shape."""
    wired = _Wired()
    record = await wired.request()

    (card,) = await _delivery_cards(wired)
    assert card["status"] == "delivered"
    assert card["title"] == "Mission publication"
    assert card["body"] == record.url
    assert card["promotion"] == "none"
    assert card["delivery_id"] == record.delivery_id
    assert card["delivery_url"] == record.url


@pytest.mark.anyio
async def test_a_failed_activation_is_shown_with_its_reason() -> None:
    """A refusal is not hidden behind the pull-request URL the delivery already has."""
    wired = _Wired(target=_Target(withheld=_DRAFT))
    wired.target.promotion_error = RuntimeError("the pull request is locked")
    record = await wired.request()
    failed = await wired.service.promote(_SPACE, record.delivery_id)
    assert failed.promotion is PromotionState.FAILED

    (card,) = await _delivery_cards(wired)
    assert card["status"] == "delivered", "nothing waits for the owner any more"
    assert card["promotion"] == "failed"
    assert card["title"] == "Publication could not be activated", "it names the wait (#2232 F1)"
    assert card["severity"] == "warning"
    assert "the pull request is locked" in card["body"]
    assert card["delivery_url"] == record.url, "where the publication is stays readable"


@pytest.mark.anyio
async def test_user_request_discovers_retained_patch_then_confirms_commander_publication(
    tmp_path: Path,
) -> None:
    """An assembled fake-model path, not a direct POST to the publication endpoint."""
    calls = 0

    def decide(request: AskRequest) -> dict[str, object]:
        nonlocal calls
        calls += 1
        if calls > 2:
            return v0.SILENT_DECIDE
        command = {
            "target": "inbox",
            "type": LIST if calls == 1 else DELIVER,
            "args": {} if calls == 1 else _command().payload,
            "about": [],
            "confidence": 0.9,
            "reason": "continue the requested PR deliverable",
        }
        return v0.decide([command])

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.intake": v0.intake_title,
            "command.decide": decide,
        },
        clock=v0.utcnow,
    )
    wired = _Wired()
    await wired.add_dispatch()
    async with v0.v0_backend(tmp_path, agent) as app:
        app.state.inbox.deliveries.outbound = wired.service
        response = await helpers.request(
            app,
            "POST",
            "/_local/requests",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=helpers.json_body({"text": "Publish my completed code mission as a PR"}),
        )
        assert response.status == 202

        async def pending() -> object:
            return next((i for i in await _feed(app) if i["kind"] == "confirmation"), None)

        card = await v0.wait_for(pending)
        assert wired.target.requests == []
        discoveries = await _outcomes(app)
        assert any(o.get("result", {}).get("missions") for o in discoveries)
        response = await helpers.request(
            app,
            "POST",
            f"/_local/feed/{card['id']}/confirm",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=helpers.json_body({"action": "allow", "digest": card["digest"]}),
        )
        assert response.status == 200
        publication = (await wired.service.list(_SPACE))[0]
        assert publication.requested_via == "feed_confirmation"
        assert publication.command_id == card["id"]
        assert publication.decision_id == card["decision_id"]
        assert len(wired.target.requests) == 1


def _command() -> Message:
    return helpers.command(_SPACE, DELIVER, "inbox").model_copy(
        update={
            "payload": {
                "dispatch_id": _DISPATCH,
                "target": _TARGET,
                "title": "Fix lock",
                "body": "Closes #7",
            }
        }
    )


@pytest.mark.anyio
@pytest.mark.parametrize("private", [False, True])
async def test_chat_command_is_confirmed_once_and_returns_actual_pr(
    tmp_path: Path, private: bool
) -> None:
    command = {
        "target": "inbox",
        "type": DELIVER,
        "args": _command().payload,
        "about": [],
        "confidence": 0.9,
        "reason": "owner requested publication",
    }
    agent = _agent(lambda: command)
    wired = _Wired()
    await wired.add_dispatch()
    async with v0.v0_backend(tmp_path, agent) as app:
        app.state.inbox.deliveries.outbound = wired.service
        manifest = NOTES.model_copy(
            update={
                "emits": tuple(
                    event.model_copy(update={"sensitivity": Sensitivity.PERSONAL})
                    if private
                    else event
                    for event in NOTES.emits
                )
            }
        )
        if private:
            await v0.register(app, manifest)
            await v0.post(
                app,
                v0.event("notes.page_saved", payload={"title": "Publish my mission"}, space=_SPACE),
                space=_SPACE,
            )
        else:
            accepted = await helpers.request(
                app,
                "POST",
                "/_local/requests",
                headers={**helpers.AUTH, **helpers.JSON_HEADERS},
                body=helpers.json_body({"text": f"Publish completed mission {_DISPATCH} as a PR"}),
            )
            assert accepted.status == 202, accepted.body

        async def confirmation() -> object:
            return next((i for i in await _feed(app) if i["kind"] == "confirmation"), None)

        card = await v0.wait_for(confirmation)
        assert wired.target.requests == []
        assert _BASE in card["body"]
        assert "mission.patch" in card["body"]
        tools = v0.block(v0.requests_for(agent, "command.decide")[0], "TOOLS")
        assert LIST in str(tools)
        assert DELIVER in str(tools)
        endpoint = f"/_local/feed/{card['id']}/confirm"
        answer = helpers.json_body({"action": "allow", "digest": card["digest"]})
        forged = await helpers.request(
            app, "POST", endpoint, headers=helpers.JSON_HEADERS, body=answer
        )
        assert forged.status in (401, 403)
        stale = await helpers.request(
            app,
            "POST",
            endpoint,
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=helpers.json_body({"action": "allow", "digest": "0" * 64}),
        )
        assert stale.status == 409
        assert not wired.target.requests
        for _ in range(2):
            response = await helpers.request(
                app, "POST", endpoint, headers={**helpers.AUTH, **helpers.JSON_HEADERS}, body=answer
            )
            assert response.status == 200, response.body
            assert response.json()["result"]["url"] == wired.target.receipt.url
        assert len(wired.target.requests) == 1
        publication = (await wired.service.list(_SPACE))[0]
        assert publication.requested_via == "feed_confirmation"
        assert publication.command_id == card["id"]
        assert publication.decision_id == card["decision_id"]
        assert publication.decision_id is not None
        committed = await wired.state.get(_SPACE, "deliveries/" + publication.delivery_id)
        assert committed is not None
        assert committed.provenance.decision_id == publication.decision_id
        outcomes = await v0.wait_for(lambda: _outcomes(app))
        assert outcomes[0]["status"] == "executed"
        assert outcomes[0]["path"] == "asked"
        assert outcomes[0]["result"]["url"] == wired.target.receipt.url
        assert any(i.get("delivery_url") == wired.target.receipt.url for i in await _feed(app))
        # Fresh app-owned state still lists the durable receipt, without republishing.
        fresh = InboxDelivery(wired.service, _SPACE, app.state.inbox._report)
        assert any(i.get("delivery_url") for i in await fresh.items())


@pytest.mark.anyio
@pytest.mark.parametrize("action", ["dont_allow", "dismiss", "expired", "changed"])
async def test_cancel_expiry_and_changed_patch_never_publish(action: str) -> None:
    wired = _Wired()
    await wired.add_dispatch()
    outcomes: list[CommandOutcomePayload] = []

    async def report(command: Message, outcome: CommandOutcomePayload) -> None:
        outcomes.append(outcome)

    manager = InboxDelivery(wired.service, _SPACE, report)
    command = _command()
    if action == "expired":
        command = command.model_copy(
            update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
        )
    await manager.receive(command)
    card = manager._card(command, manager.pending[command.id][1])
    if action == "changed":
        wired.patch = b"diff --git a/changed b/changed\n+changed\n"
        await wired.add_dispatch()
    await manager.confirm(
        command.id, action if action in ("dont_allow", "dismiss") else "allow", card["digest"]
    )
    assert not wired.target.requests
    assert outcomes[-1].status is not OutcomeStatus.EXECUTED


@pytest.mark.anyio
async def test_list_and_bad_or_incomplete_proposal_do_not_publish() -> None:
    wired = _Wired(status="running")
    await wired.add_dispatch()
    outcomes: list[CommandOutcomePayload] = []

    async def report(command: Message, outcome: CommandOutcomePayload) -> None:
        outcomes.append(outcome)

    manager = InboxDelivery(wired.service, _SPACE, report)
    await manager.receive(_command())
    assert outcomes[-1].status is OutcomeStatus.REJECTED
    await manager.receive(helpers.command(_SPACE, LIST, "inbox"))
    assert outcomes[-1].result == {"missions": []}
    assert not wired.target.requests
    assert not manager.pending


@pytest.mark.anyio
async def test_parallel_confirmations_call_target_once() -> None:
    wired = _Wired()
    await wired.add_dispatch()

    async def report(command: Message, outcome: CommandOutcomePayload) -> None:
        pass

    manager = InboxDelivery(wired.service, _SPACE, report)
    command = _command()
    await manager.receive(command)
    card = (await manager.items())[0]
    await asyncio.gather(*(manager.confirm(command.id, "allow", card["digest"]) for _ in range(3)))
    assert len(wired.target.requests) == 1


@pytest.mark.anyio
async def test_slow_publish_does_not_block_feed_or_another_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wired = _Wired()
    await wired.add_dispatch()
    outcomes: list[tuple[str, OutcomeStatus]] = []
    started, finish = asyncio.Event(), asyncio.Event()
    original = wired.target.deliver

    async def slow(request: DeliveryRequest) -> DeliveryReceipt:
        started.set()
        await finish.wait()
        return await original(request)

    async def report(command: Message, outcome: CommandOutcomePayload) -> None:
        outcomes.append((command.id, outcome.status))

    monkeypatch.setattr(wired.target, "deliver", slow)
    manager = InboxDelivery(wired.service, _SPACE, report)
    first, second = _command(), _command()
    await manager.receive(first)
    await manager.receive(second)
    card = manager._card(first, manager.pending[first.id][1])
    publishing = asyncio.create_task(manager.confirm(first.id, "allow", card["digest"]))
    try:
        await asyncio.wait_for(started.wait(), 1)
        monkeypatch.setattr(manager, "_expired", lambda command: True)
        await asyncio.wait_for(manager.items(), 1)
        assert (second.id, OutcomeStatus.EXPIRED) in outcomes
        assert not publishing.done()
    finally:
        finish.set()
        await publishing


@pytest.mark.anyio
async def test_query_target_is_rejected_and_missing_patch_reason_is_actionable() -> None:
    wired = _Wired(patch=None)
    await wired.add_dispatch()
    outcomes: list[CommandOutcomePayload] = []

    async def report(command: Message, outcome: CommandOutcomePayload) -> None:
        outcomes.append(outcome)

    manager = InboxDelivery(wired.service, _SPACE, report)
    await manager.receive(_command())
    assert "mission.patch" in (outcomes[-1].detail or "")
    wired.patch = b"diff --git a/a b/a\n+fixed\n"
    await wired.add_dispatch()
    command = _command()
    command = command.model_copy(
        update={"payload": command.payload | {"target": _TARGET + "?base=main"}}
    )
    await manager.receive(command)
    assert not manager.pending
    assert outcomes[-1].status is OutcomeStatus.REJECTED
    assert not wired.target.requests
