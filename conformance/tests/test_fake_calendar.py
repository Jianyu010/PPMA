"""The offline Calendar fake serves the same routes over its loopback mode as a mock transport."""

import httpx
import pytest

from ppma_conformance.fake_calendar import FAKE_TOKEN, FakeCalendar


@pytest.mark.anyio
async def test_the_loopback_mode_answers_a_conditional_patch() -> None:
    """A connector process reaches the move's PATCH, not a 501 (#1001 F2)."""
    upstream = FakeCalendar()
    upstream.edit("a", summary="Test block")
    base = upstream.start()
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            path = base + "/calendars/primary/events/a"
            token = {"Authorization": f"Bearer {FAKE_TOKEN}"}
            stale = await client.patch(
                path, json={"summary": "moved"}, headers={**token, "If-Match": '"stale"'}
            )
            assert stale.status_code == 412
            etag = str(upstream.records["a"]["etag"])
            moved = await client.patch(
                path, json={"summary": "moved"}, headers={**token, "If-Match": etag}
            )
            assert moved.status_code == 200
        assert upstream.records["a"]["summary"] == "moved"
    finally:
        upstream.close()
