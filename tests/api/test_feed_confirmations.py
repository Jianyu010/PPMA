"""A linked app's own confirmations are listed and answered in the PPMA Feed (#1650)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from ppma.api.app_links import ConfirmationAnswer, ConfirmationResult, PendingConfirmation
from ppma.api.bridge_proxy import BridgeError, BridgeProxy
from ppma.api.feed import feed_router
from ppma.bootstrap.bridge import BridgeProcess
from ppma.core.views import Views

NOW = datetime(2026, 10, 27, 8, tzinfo=UTC)
DIGEST = "d" * 64


class NoCommands:
    """Views with nothing PPMA issued: only the apps' confirmations are in the Feed."""

    async def feed_items(self, space: str) -> list[dict[str, Any]]:
        return []


class Apps:
    """The bridge as PPMA sees it: what waits, and the answers handed back."""

    def __init__(self) -> None:
        self.waiting = [
            PendingConfirmation(
                app="obsidian",
                command_id="01ASKED",
                tool="obsidian.update_note",
                heading="PPMA wants to: replace the note plan.md in the vault Notes",
                prompt="-Thursday\n+Friday",
                choices=[{"label": "Allow", "effect": "writes it"}, {"label": "Don't allow"}],
                decision_id="01DECISION",
                occurred_at=NOW,
                expires_at=NOW + timedelta(hours=1),
                digest=DIGEST,
            )
        ]
        self.answered: list[tuple[str, str, ConfirmationAnswer]] = []
        self.refuse: BridgeError | None = None
        self.down = False

    async def confirmations(self) -> list[PendingConfirmation]:
        if self.down:
            raise BridgeError("Bridge is unavailable or returned an invalid response.")
        return list(self.waiting)

    async def confirm(
        self, app_id: str, command_id: str, answer: ConfirmationAnswer
    ) -> ConfirmationResult:
        if self.refuse is not None:
            raise self.refuse
        self.answered.append((app_id, command_id, answer))
        self.waiting = []
        status = {"allow": "executed", "dont_allow": "rejected", "dismiss": "dismissed"}
        return ConfirmationResult(command_id=command_id, status=status[answer.action])


def _client(apps: Apps | None) -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(feed_router(cast(Views, NoCommands()), [], confirmations=apps))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1")


@pytest.mark.anyio
async def test_an_apps_confirmation_is_a_feed_item_naming_the_app() -> None:
    async with _client(Apps()) as http:
        [item] = (await http.get("/_local/feed")).json()

    assert item["kind"] == "confirmation"
    assert (item["id"], item["app"], item["status"]) == ("01ASKED", "obsidian", "pending")
    assert item["title"] == "PPMA wants to: replace the note plan.md in the vault Notes"
    assert item["body"] == "-Thursday\n+Friday"
    assert item["options"] == ["Allow", "Don't allow"]
    assert item["decision_id"] == "01DECISION"
    assert item["digest"] == DIGEST
    assert item["created_at"] == NOW.isoformat()


@pytest.mark.anyio
async def test_the_owners_answer_goes_back_to_the_app_with_the_digest() -> None:
    apps = Apps()
    async with _client(apps) as http:
        answered = await http.post(
            "/_local/feed/01ASKED/confirm", json={"action": "allow", "digest": DIGEST}
        )
        assert answered.status_code == 200
        assert answered.json()["status"] == "executed"
        assert (await http.get("/_local/feed")).json() == []  # settled: gone from the Feed
        again = await http.post(
            "/_local/feed/01ASKED/confirm", json={"action": "allow", "digest": DIGEST}
        )
        assert again.status_code == 404

    [(app_id, command_id, answer)] = apps.answered
    assert (app_id, command_id, answer.action, answer.digest) == (
        "obsidian",
        "01ASKED",
        "allow",
        DIGEST,
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "said"), [(409, 409), (404, 404), (422, 422), (502, 502), (500, 502)]
)
async def test_an_app_refusal_says_which_one(status: int, said: int) -> None:
    apps = Apps()
    apps.refuse = BridgeError("refused", status)
    async with _client(apps) as http:
        refused = await http.post(
            "/_local/feed/01ASKED/confirm", json={"action": "allow", "digest": DIGEST}
        )
    assert refused.status_code == said
    assert "refused" not in refused.text  # the bridge's text never reaches the browser


@pytest.mark.anyio
async def test_ambiguous_confirmation_error_does_not_claim_the_action_was_not_sent() -> None:
    apps = Apps()
    apps.refuse = BridgeError("private transport error", 502)
    async with _client(apps) as http:
        response = await http.post(
            "/_local/feed/01ASKED/confirm", json={"action": "allow", "digest": DIGEST}
        )
    assert response.status_code == 502
    assert "may already have run" in response.json()["detail"]
    assert "private" not in response.text


@pytest.mark.anyio
async def test_a_malformed_answer_never_reaches_the_app() -> None:
    apps = Apps()
    async with _client(apps) as http:
        for body in ({"action": "maybe", "digest": DIGEST}, {"action": "allow", "digest": "x"}):
            assert (await http.post("/_local/feed/01ASKED/confirm", json=body)).status_code == 422
    assert apps.answered == []


@pytest.mark.anyio
async def test_without_the_bridge_the_feed_still_lists_and_shows_nothing_stale() -> None:
    apps = Apps()
    apps.down = True
    async with _client(apps) as http:
        assert (await http.get("/_local/feed")).json() == []
        refused = await http.post(
            "/_local/feed/01ASKED/confirm", json={"action": "allow", "digest": DIGEST}
        )
        assert refused.status_code == 404
    async with _client(None) as http:
        assert (await http.get("/_local/feed")).json() == []


@pytest.mark.anyio
async def test_a_feed_read_never_starts_the_bridge(tmp_path: Path) -> None:
    """The Feed reads on every refresh: with no Bridge up it asks nobody and starts nothing."""
    started: list[str] = []

    async def endpoint() -> tuple[str, str]:
        started.append("endpoint")
        raise AssertionError("a Feed read must not start the Bridge")

    bridge = BridgeProcess(tmp_path / "data")
    assert await bridge.running() is None
    proxy = BridgeProxy(endpoint, running=bridge.running)
    assert await proxy.confirmations() == []
    assert started == []
