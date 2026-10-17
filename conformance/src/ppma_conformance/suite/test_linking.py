"""Owner GUI linking conformance, against real HTTP endpoints in an isolated runner."""

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from ppma_conformance.link_app import FakeLinkApp

pytestmark = pytest.mark.skipif(
    os.environ.get("PPMA_CONFORMANCE_LINKING") != "1",
    reason="local management conformance requires the isolated linking runner",
)


@pytest.fixture
def owner(base_url: str, owner_token: str) -> Iterator[httpx.Client]:
    with httpx.Client(
        base_url=base_url,
        headers={"Authorization": f"Bearer {owner_token}"},
        trust_env=False,
        timeout=5,
    ) as client:
        yield client


@pytest.fixture
def connector() -> Iterator[FakeLinkApp]:
    directory = os.environ["PPMA_CONFORMANCE_NATIVE_DIR"]
    app = FakeLinkApp(Path(directory))
    app.start()
    try:
        yield app
    finally:
        app.close()


def wait_for(owner: httpx.Client, path: str, predicate: Callable[[Any], bool]) -> Any:
    deadline = time.monotonic() + 45  # Includes the 30-second stream-loss grace.
    while time.monotonic() < deadline:
        response = owner.get(path)
        assert response.status_code == 200, response.text
        result = response.json()
        if predicate(result):
            return result
        time.sleep(0.05)
    pytest.fail(f"condition not observed on {path}")


def card(owner: httpx.Client, app: str, status: str, detail: str | None = None) -> Any:
    return wait_for(
        owner,
        "/_local/apps",
        lambda links: any(
            link["app_id"] == app
            and link["status"] == status
            and (detail is None or link["status_detail"] == detail)
            for link in links
        ),
    )


def test_fake_connector_link_status_disconnect_recover_unlink(
    owner: httpx.Client,
    connector: FakeLinkApp,
) -> None:
    available = wait_for(
        owner,
        "/_local/apps/available",
        lambda apps: any(app["candidate_id"] == connector.app_id for app in apps),
    )
    candidate = next(app for app in available if app["candidate_id"] == connector.app_id)
    assert candidate["compatible"]
    assert candidate["kind"] == "connector"
    linked = owner.post("/_local/apps", json={"candidate_id": connector.app_id})
    assert linked.status_code == 201, linked.text
    assert linked.json()["kind"] == "connector"
    card(owner, connector.app_id, "connected")
    assert connector.connection is not None
    old_token = connector.connection["token"]
    message, response = connector.status("degraded", "Fake upstream rate limited")
    assert response.status_code == 202
    assert response.json()["accepted"] == [message.id]
    card(owner, connector.app_id, "disconnected", "Fake upstream rate limited")
    wait_for(
        owner,
        "/_local/ledger?space=me",
        lambda ledger: any(
            entry.get("message_id") == message.id and entry.get("type") == "app.status"
            for entry in ledger["entries"]
        ),
    )
    _, response = connector.status("ok", "Fake upstream recovered")
    assert response.status_code == 202
    card(owner, connector.app_id, "connected")
    connector.disconnect()
    card(owner, connector.app_id, "disconnected")
    outage = wait_for(
        owner,
        "/_local/ledger?space=me",
        lambda ledger: any(
            entry.get("type") == "ppma.app_stream_status"
            and entry.get("payload", {}).get("app") == connector.app_id
            and entry["payload"]["state"] == "disconnected"
            for entry in ledger["entries"]
        ),
    )
    assert (
        sum(
            entry.get("type") == "ppma.app_stream_status"
            and entry.get("payload", {}).get("app") == connector.app_id
            and entry["payload"]["state"] == "disconnected"
            for entry in outage["entries"]
        )
        == 1
    )
    connector.connect()
    card(owner, connector.app_id, "connected")
    # The reader was healthy through the outage and the reconnect. Unlink revokes the credential
    # first, which ends the open stream on purpose, so a stream error after this point is the
    # teardown the test asked for, not a fixture failure.
    assert not connector.errors
    unlinked = owner.delete(f"/_local/apps/{connector.app_id}")
    assert unlinked.status_code == 204, unlinked.text
    assert all(link["app_id"] != connector.app_id for link in owner.get("/_local/apps").json())
    # Revocation, rather than deletion of a GUI tile, is the observable unlink guarantee.
    with httpx.Client(base_url=str(owner.base_url), trust_env=False, timeout=5) as app:
        response = app.post(
            "/v0/spaces/me/messages",
            headers={
                "Authorization": f"Bearer {old_token}",
            },
            json={"messages": [message.model_dump(mode="json")]},
        )
    assert response.status_code == 401
    assert connector.connection is None


def test_suite_native_app_links_reports_fact_and_unlinks(owner: httpx.Client) -> None:
    address = os.environ.get("PPMA_CONFORMANCE_SUITE_HEALTH_URL")
    if address is None:
        pytest.skip("suite App acceptance needs --suite on the linking runner (#391 step 3)")
    wait_for(
        owner,
        "/_local/apps/available",
        lambda apps: any(
            app["candidate_id"] == "health" and app["kind"] == "native" for app in apps
        ),
    )
    linked = owner.post("/_local/apps", json={"address": address})
    assert linked.status_code == 201, linked.text
    assert linked.json()["kind"] == "native"
    card(owner, "health", "connected")
    with httpx.Client(trust_env=False, timeout=5) as app:
        result = app.post(
            address + "/health/weight",
            json={
                "kg": 78,
                "measured_at": "2026-10-17T00:00:00Z",
            },
        )
    assert result.status_code == 201, result.text
    wait_for(
        owner,
        "/_local/ledger?space=me",
        lambda ledger: any(
            entry.get("source_app") == "health" and entry.get("type") == "health.weight_recorded"
            for entry in ledger["entries"]
        ),
    )
    assert owner.delete("/_local/apps/health").status_code == 204
    assert all(link["app_id"] != "health" for link in owner.get("/_local/apps").json())
