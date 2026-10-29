"""Publication progression must retain evidence and refuse stale repair targets (#2003)."""

import asyncio
from collections.abc import Sequence

import pytest

from ppma.api.inbox_delivery import DeliveryArgs
from ppma.storage.ports.read import StateRecord
from tests.runtime.test_outbound import _DISPATCH, _SPACE, _TARGET, _Wired


@pytest.mark.anyio
async def test_feed_publication_retains_its_command_and_decision() -> None:
    wired = _Wired()
    await wired.add_dispatch()
    record = await wired.service.request(
        _SPACE, _DISPATCH, _TARGET, title="Fix", command_id="command-1", decision_id="decision-1"
    )
    assert record.command_id == "command-1"
    assert record.decision_id == "decision-1"
    assert record.requested_via == "feed_confirmation"


@pytest.mark.anyio
async def test_direct_api_publication_does_not_claim_commander_causation() -> None:
    record = await _Wired().request()
    assert record.requested_via == "owner_api"
    assert record.command_id is None


@pytest.mark.anyio
async def test_discovery_and_retry_adopt_a_legacy_mixed_case_repository_uri() -> None:
    wired = _Wired()
    first = await wired.request(target="github://Owner/Repo")
    again = await wired.request(target="github://owner/repo")
    assert again.delivery_id == first.delivery_id
    assert len(wired.target.requests) == 1
    candidates = await wired.service.candidates(_SPACE)
    assert candidates[0]["url"] == first.url
    assert candidates[0]["delivery_id"] == first.delivery_id


@pytest.mark.anyio
async def test_explicit_base_cannot_republish_an_unqualified_receipt() -> None:
    wired = _Wired()
    await wired.request()
    with pytest.raises(ValueError, match="another base target"):
        await wired.request(target=_TARGET + "?base=Release")
    assert len(wired.target.requests) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("target", ["github://Owner/Repo", "github://owner/repo?base=Release"])
async def test_failed_alias_preview_names_the_recorded_delivery(target: str) -> None:
    from ppma.common.delivery import DeliveryReceipt

    wired = _Wired()
    wired.target.receipt = DeliveryReceipt(ok=False, message="temporary failure", retryable=True)
    first = await wired.request(target=target)
    preview = await wired.service.preview(_SPACE, _DISPATCH, _TARGET, title="Retry")
    assert preview["delivery_id"] == first.delivery_id
    assert preview["target"] == first.target
    candidate = (await wired.service.candidates(_SPACE))[0]
    assert candidate["delivery_id"] == first.delivery_id
    DeliveryArgs(dispatch_id=_DISPATCH, target=candidate["target"], title="Retry")


@pytest.mark.anyio
async def test_inbox_discovery_adopts_base_qualified_publication_without_losing_base() -> None:
    wired = _Wired()
    first = await wired.request(target="github://owner/repo?base=Release")
    candidate = (await wired.service.candidates(_SPACE))[0]
    assert candidate["url"] == first.url
    assert candidate["delivery_id"] == first.delivery_id
    # Native inbox arguments remain query-free; the old receipt is still discoverable.
    DeliveryArgs(dispatch_id=_DISPATCH, target=candidate["target"], title="Publish")
    again = await wired.request()
    assert again.target == "github://owner/repo?base=Release"
    assert len(wired.target.requests) == 1


@pytest.mark.anyio
async def test_discovery_reads_the_delivery_history_once(monkeypatch: pytest.MonkeyPatch) -> None:
    wired = _Wired()
    await wired.add_dispatch()
    original = wired.state.list
    scans = 0

    async def counted(space: str, prefix: str = "") -> Sequence[StateRecord]:
        nonlocal scans
        if prefix == "deliveries/":
            scans += 1
        return await original(space, prefix=prefix)

    monkeypatch.setattr(wired.state, "list", counted)
    assert await wired.service.candidates(_SPACE)
    assert scans == 1


@pytest.mark.anyio
async def test_concurrent_base_aliases_share_one_publication_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ppma.common.delivery import DeliveryReceipt, DeliveryRequest

    wired = _Wired()
    await wired.add_dispatch()
    entered, release = asyncio.Event(), asyncio.Event()
    original = wired.target.deliver

    async def held(request: DeliveryRequest) -> DeliveryReceipt:
        entered.set()
        await release.wait()
        return await original(request)

    monkeypatch.setattr(wired.target, "deliver", held)
    first = asyncio.create_task(
        wired.service.request(_SPACE, _DISPATCH, _TARGET + "?base=Release", title="Publish")
    )
    await entered.wait()
    second = asyncio.create_task(wired.service.request(_SPACE, _DISPATCH, _TARGET, title="Publish"))
    await asyncio.sleep(0)
    release.set()
    left, right = await asyncio.gather(first, second)
    assert left.delivery_id == right.delivery_id
    assert len(wired.target.requests) == 1
