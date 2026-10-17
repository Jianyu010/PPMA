"""Calendar connector acceptance uses only HTTP, including restart and webhook notifications."""

import json
import os
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from ppma_conformance.builders import make_event
from ppma_conformance.fake_calendar import FAKE_CONTROL, FAKE_TOKEN, FAKE_WEBHOOK
from ppma_contracts.envelope import Source

pytestmark = pytest.mark.skipif(
    os.environ.get("PPMA_CONFORMANCE_CALENDAR") != "1",
    reason="requires the isolated fake Calendar conformance runner",
)


def wait(http: httpx.Client, path: str, predicate: Callable[[Any], bool]) -> Any:
    deadline = time.monotonic() + 25
    value: Any = None
    while time.monotonic() < deadline:
        response = http.get(path)
        assert response.status_code == 200, response.text
        value = response.json()
        if predicate(value):
            return value
        time.sleep(0.05)
    pytest.fail(f"condition not observed on {path}: {json.dumps(value)[-15000:]}")


def test_calendar_sync_execute_echo_restart_edit_and_unlink(
    base_url: str, owner_token: str
) -> None:
    with (
        httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {owner_token}"},
            timeout=10,
            trust_env=False,
        ) as owner,
        httpx.Client(
            base_url=os.environ["PPMA_TEST_BRIDGE_URL"],
            timeout=10,
            trust_env=False,
            headers={"Authorization": f"Bearer {os.environ['PPMA_TEST_BRIDGE_KEY']}"},
        ) as bridge,
        httpx.Client(
            base_url=os.environ["PPMA_TEST_UPSTREAM_URL"],
            timeout=25,
            trust_env=False,
            headers={"X-Test-Control-Key": FAKE_CONTROL},
        ) as upstream,
    ):
        wait(
            owner,
            "/_local/apps/available",
            lambda apps: any(app["candidate_id"] == "gcal" for app in apps),
        )
        assert owner.post("/_local/apps", json={"candidate_id": "gcal"}).status_code == 201
        wait(
            owner,
            "/_local/apps",
            lambda apps: any(
                app["app_id"] == "gcal" and app["status"] == "connected" for app in apps
            ),
        )
        assert (
            owner.put(
                "/v0/apps/driver/manifest",
                json={"app": "driver", "version": "1", "display_name": "Test driver"},
            ).status_code
            == 200
        )
        token = owner.post("/v0/apps/driver/token", json={}).json()["token"]
        # This isolated driver's input is synthetic. Use the public owner label API,
        # so the real Core flow check still runs before the Calendar command issues.
        assert (
            owner.put(
                "/v0/spaces/me/flow/labels/user.request", json={"sensitivity": "general"}
            ).status_code
            == 200
        )
        message = make_event(
            "me",
            "user.request",
            source=Source(app="driver", app_version="1"),
            payload={"text": "bridge-calendar-create: add the test block"},
        )
        assert (
            owner.post(
                "/v0/spaces/me/messages",
                json={"messages": [message.model_dump(mode="json")]},
                headers={"Authorization": f"Bearer {token}"},
            ).status_code
            == 202
        )
        ledger = wait(
            owner,
            "/_local/ledger?space=me",
            lambda value: any(
                entry.get("kind") == "outcome"
                and entry.get("command_type") == "gcal.add_block"
                and entry.get("status") == "executed"
                for entry in value["entries"]
            ),
        )
        outcome = next(
            entry
            for entry in ledger["entries"]
            if entry.get("command_type") == "gcal.add_block" and entry.get("kind") == "outcome"
        )
        identifier = outcome["result"]["upstream_id"]
        state = upstream.get("/_test/state").json()
        assert state["inserts"] == [identifier]
        assert state["events"][identifier]["summary"] == "PPMA bridge test block"
        hosted = wait(bridge, "/_test/gcal", lambda value: value.get("stream_connected"))
        assert (
            httpx.post(
                hosted["address"] + "/_upstream/changed",
                trust_env=False,
                headers={"X-Goog-Channel-Token": FAKE_WEBHOOK},
            ).status_code
            == 202
        )
        wait(
            bridge,
            "/_test/gcal",
            lambda value: any(
                echo["outcome_id"] == outcome["message_id"] for echo in value.get("echoes", [])
            ),
        )
        assert upstream.post("/_test/restart-bridge").status_code == 200
        hosted = wait(bridge, "/_test/gcal", lambda value: value.get("stream_connected"))
        assert (
            upstream.post(
                "/_test/edit", json={"id": identifier, "summary": "Test user changed Calendar"}
            ).status_code
            == 200
        )
        assert (
            httpx.post(
                hosted["address"] + "/_upstream/changed",
                trust_env=False,
                headers={"X-Goog-Channel-Token": FAKE_WEBHOOK},
            ).status_code
            == 202
        )
        ledger = wait(
            owner,
            "/_local/ledger?space=me",
            lambda value: any(
                entry.get("type") == "gcal.event_changed"
                and entry.get("payload", {}).get("title") == "Test user changed Calendar"
                for entry in value["entries"]
            ),
        )
        news = [entry for entry in ledger["entries"] if entry.get("type") == "gcal.event_changed"]
        assert len(news) == 1
        assert news[0]["payload"]["upstream_id"] == identifier
        assert upstream.get("/_test/state").json()["inserts"] == [identifier]
        assert FAKE_TOKEN not in json.dumps(ledger)
        assert "fake-refresh" not in json.dumps(ledger)
        assert owner.delete("/_local/apps/gcal").status_code == 204
        wait(bridge, "/_test/gcal", lambda value: not value.get("linked"))
        assert all(app["app_id"] != "gcal" for app in owner.get("/_local/apps").json())
