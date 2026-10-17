"""Read-only Gmail acceptance uses HTTP across separate PPMA, Bridge and fake upstream."""

import json
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from ppma_conformance.fake_gmail import CONTROL, TOKEN

pytestmark = pytest.mark.skipif(
    os.environ.get("PPMA_CONFORMANCE_GMAIL") != "1",
    reason="requires the isolated fake Gmail conformance runner",
)


def wait(http: httpx.Client, path: str, predicate: Callable[[Any], bool]) -> Any:
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        response = http.get(path)
        assert response.status_code == 200
        value = response.json()
        if predicate(value):
            return value
        time.sleep(0.05)
    pytest.fail(f"condition not observed on {path}")


def test_gmail_incoming_mail_is_read_only_and_uses_north_ingress(
    base_url: str, owner_token: str
) -> None:
    with (
        httpx.Client(
            base_url=base_url,
            trust_env=False,
            timeout=10,
            headers={"Authorization": f"Bearer {owner_token}"},
        ) as owner,
        httpx.Client(
            base_url=os.environ["PPMA_TEST_GMAIL_UPSTREAM_URL"],
            trust_env=False,
            timeout=10,
            headers={"X-Test-Control-Key": CONTROL},
        ) as upstream,
        httpx.Client(
            base_url=os.environ["PPMA_TEST_BRIDGE_URL"],
            trust_env=False,
            timeout=10,
            headers={"Authorization": f"Bearer {os.environ['PPMA_TEST_BRIDGE_KEY']}"},
        ) as bridge,
    ):
        wait(
            owner,
            "/_local/apps/available",
            lambda apps: any(app["candidate_id"] == "gmail" for app in apps),
        )
        assert owner.post("/_local/apps", json={"candidate_id": "gmail"}).status_code == 201
        wait(
            owner,
            "/_local/apps",
            lambda apps: any(
                app["app_id"] == "gmail" and app["status"] == "connected" for app in apps
            ),
        )
        assert (
            upstream.post(
                "/_test/receive", json={"id": "testa", "subject": "Test incoming mail"}
            ).status_code
            == 200
        )
        ledger = wait(
            owner,
            "/_local/ledger?space=me",
            lambda value: any(
                entry.get("type") == "gmail.message_received" for entry in value["entries"]
            ),
        )
        mail = [
            entry for entry in ledger["entries"] if entry.get("type") == "gmail.message_received"
        ]
        assert len(mail) == 1
        assert mail[0]["payload"]["headers"]["subject"] == "Test incoming mail"
        assert mail[0]["payload"]["upstream_id"] == "testa"
        assert datetime.fromisoformat(mail[0]["occurred_at"]) == datetime(2026, 10, 17, tzinfo=UTC)
        state = upstream.get("/_test/state").json()
        assert all(method == "GET" for method, _ in state["requests"])
        assert "UNREAD" in state["messages"]["testa"]["labelIds"]
        assert TOKEN not in json.dumps(ledger)
        assert "fake-gmail-refresh" not in json.dumps(ledger)
        assert owner.delete("/_local/apps/gmail").status_code == 204
        wait(bridge, "/_test/gmail", lambda value: not value.get("linked"))
