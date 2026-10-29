"""Publication progression must retain evidence and refuse stale repair targets (#2003)."""

import pytest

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
