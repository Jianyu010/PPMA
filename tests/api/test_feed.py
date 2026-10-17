"""Local PPMA Feed is an owner-only read projection of executed UI commands."""

from datetime import UTC, datetime

import pytest

from ppma.bootstrap import build
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from tests.api import helpers

OWNER = "o" * 40
NOW = datetime(2026, 10, 17, 10, 0, tzinfo=UTC)
AUTH = {"authorization": f"Bearer {OWNER}"}


def command(id_: str, kind: str, *, target: str = "megaentrance") -> StateChange:
    return StateChange(
        key=f"commands/{id_}",
        value={
            "command_id": id_,
            "decision_id": f"decision-{id_}",
            "target": target,
            "type": kind,
            "issued_at": NOW.isoformat(),
            "args": {
                "title": "Lunch recorded",
                "body": "Diet estimated 630 kcal at lunch.",
                "body_markdown": "## A summary",
                "severity": "info",
            },
        },
    )


def outcome(id_: str, status: str) -> StateChange:
    return StateChange(
        key=f"calibration/labels/{id_}",
        value={"status": status, "path": "auto", "outcome_id": f"out-{id_}"},
    )


@pytest.mark.anyio
async def test_feed_renders_only_confirmed_notification_outcomes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PPMA_OWNER_TOKEN", OWNER)
    app = build("fake", auth="strict")
    async with app.router.lifespan_context(app):
        empty = await helpers.request(app, "GET", "/_local/feed", headers=AUTH)
        assert empty.status == 200
        assert empty.json() == []

        await app.state.views._state.commit(
            "me",
            [
                command("ok", "ui.notify"),
                outcome("ok", "executed"),
                command("brief", "ui.deliver_brief"),
                outcome("brief", "executed"),
                command("not-yet", "ui.notify"),
                command("failed", "ui.notify"),
                outcome("failed", "failed"),
                command("other", "ui.notify", target="diet"),
                outcome("other", "executed"),
                command("unsupported", "diet.annotate_meal"),
                outcome("unsupported", "executed"),
            ],
            CommitProvenance(
                actor="test",
                trigger="meal",
                decision_id=None,
                basis=(),
                at=NOW,
            ),
        )
        result = await helpers.request(app, "GET", "/_local/feed", headers=AUTH)
        assert result.status == 200
        items = result.json()
        assert {item["id"] for item in items} == {"ok", "brief"}
        assert all(item["status"] == "delivered" for item in items)
        assert all(item["decision_id"] is not None for item in items)
        assert next(item for item in items if item["id"] == "ok")["body"] == (
            "Diet estimated 630 kcal at lunch."
        )
        assert next(item for item in items if item["id"] == "brief")["kind"] == "brief"
        assert next(item for item in items if item["id"] == "brief")["body"] == "## A summary"
        assert result.header("cache-control") == "no-store"


@pytest.mark.anyio
async def test_feed_requires_local_owner_and_does_not_explain_absent_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PPMA_OWNER_TOKEN", OWNER)
    app = build("fake", auth="strict")
    async with app.router.lifespan_context(app):
        no_token = await helpers.request(app, "GET", "/_local/feed")
        assert no_token.status == 401
        remote = await helpers.request(
            app, "GET", "/_local/feed", headers=AUTH, client=("10.0.0.4", 4411)
        )
        assert remote.status == 403
        owner = await helpers.request(app, "GET", "/_local/feed", headers=AUTH)
        assert owner.status == 200
        missing = await helpers.request(
            app,
            "GET",
            "/_local/feed/unknown/why",
            headers=AUTH,
        )
        assert missing.status == 404
