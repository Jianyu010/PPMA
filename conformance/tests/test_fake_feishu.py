"""The offline Feishu fake answers over loopback the way the provider does, faults included."""

import json
from datetime import timedelta
from typing import Any, cast

import httpx
import pytest

from ppma_conformance.fake_feishu import (
    APP_ID,
    APP_SECRET,
    CHAT_NOT_FOUND,
    CONTROL,
    NOW,
    TOKEN,
    FakeFeishu,
)


async def _token(client: httpx.AsyncClient, base: str) -> dict[str, str]:
    minted = await client.post(
        base + "/auth/v3/tenant_access_token/internal",
        json={"app_id": APP_ID, "app_secret": APP_SECRET},
    )
    assert minted.json()["tenant_access_token"] == TOKEN
    return {"Authorization": f"Bearer {TOKEN}"}


async def _send(
    client: httpx.AsyncClient, base: str, headers: dict[str, str], **body: Any
) -> dict[str, Any]:
    answer = await client.post(
        base + "/im/v1/messages",
        params={"receive_id_type": "chat_id"},
        headers=headers,
        json={
            "receive_id": "oc_chat",
            "msg_type": "text",
            "content": json.dumps({"text": "hi"}),
            **body,
        },
    )
    return cast(dict[str, Any], answer.json())


@pytest.mark.anyio
async def test_one_uuid_is_one_message_over_loopback() -> None:
    """The provider's own idempotency key collapses a retry, as a connector's recovery expects."""
    upstream = FakeFeishu()
    upstream.add_chat("oc_chat", "Chat")
    base = upstream.start()
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            headers = await _token(client, base)
            first = await _send(client, base, headers, uuid="01COMMAND")
            second = await _send(client, base, headers, uuid="01COMMAND")
        assert first["data"]["message_id"] == second["data"]["message_id"]
        assert len(upstream.sent) == 1
    finally:
        upstream.close()


@pytest.mark.anyio
async def test_a_lost_response_recorded_upstream_is_the_ambiguous_case() -> None:
    """The fake keeps the message and fails the answer: only history can decide what happened."""
    upstream = FakeFeishu()
    upstream.add_chat("oc_chat", "Chat")
    upstream.lose_response = 1
    base = upstream.start()
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            headers = await _token(client, base)
            answer = await _send(client, base, headers, uuid="01COMMAND")
        assert answer["code"] == 500
        assert upstream.sent_texts() == ["hi"]
    finally:
        upstream.close()


@pytest.mark.anyio
async def test_the_fault_knobs_and_the_window_match_the_provider() -> None:
    """429 carries ``Retry-After``; the history window is seconds against millisecond stamps."""
    upstream = FakeFeishu(page_size=1)
    upstream.add_chat("oc_chat", "Chat")
    upstream.receive("oc_chat", "first", create_time=NOW)
    upstream.receive("oc_chat", "second", create_time=NOW + timedelta(seconds=5))
    base = upstream.start()
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            upstream.rate_limited = 1
            upstream.retry_after = 7
            limited = await client.post(
                base + "/auth/v3/tenant_access_token/internal",
                json={"app_id": APP_ID, "app_secret": APP_SECRET},
            )
            assert limited.status_code == 429
            assert limited.headers["Retry-After"] == "7"

            headers = await _token(client, base)
            upstream.now = NOW + timedelta(seconds=10)  # the fake's own clock, as the provider's
            second_ms = int(upstream.history["oc_chat"][1]["create_time"])
            cut = await client.get(
                base + "/im/v1/messages",
                params={
                    "container_id_type": "chat",
                    "container_id": "oc_chat",
                    "start_time": str(second_ms // 1000),
                },
                headers=headers,
            )
            assert [item["body"] for item in cut.json()["data"]["items"]] == [
                upstream.history["oc_chat"][1]["body"]
            ]

            upstream.business_error = CHAT_NOT_FOUND
            missing = await client.get(
                base + "/im/v1/messages",
                params={"container_id_type": "chat", "container_id": "oc_chat"},
                headers=headers,
            )
            assert missing.json()["code"] == CHAT_NOT_FOUND

            # The control routes sit at the server root, outside the ``/open-apis`` prefix.
            root = base.removesuffix("/open-apis")
            refused = await client.get(
                root + "/_test/state", headers={"X-Test-Control-Key": "wrong"}
            )
            allowed = await client.get(
                root + "/_test/state", headers={"X-Test-Control-Key": CONTROL}
            )
        assert refused.status_code == 403
        assert allowed.status_code == 200
    finally:
        upstream.close()
