"""Local PPMA Feed is an owner-only read projection of the ``ui.*`` PPMA issued for the user."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.api import feed as feed_module
from ppma.api.app import stop_streams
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
async def test_feed_renders_every_notice_to_the_user_once_issued(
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
        # #738: issued is shown, whatever app it went to and whatever it answered
        assert {item["id"] for item in items} == {"ok", "brief", "not-yet", "failed", "other"}
        assert next(item for item in items if item["id"] == "other")["app"] == "diet"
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


@pytest.mark.anyio
async def test_the_feed_stream_ends_when_the_server_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shutdown ends the feed as well, rather than waiting on an open GUI tab (#495)."""
    monkeypatch.setenv("PPMA_OWNER_TOKEN", OWNER)
    app = build("fake", auth="strict")
    async with app.router.lifespan_context(app):
        status, _, body = await helpers.open_stream(app, "GET", "/_local/feed/events", headers=AUTH)
        assert status == 200
        assert (await anext(body)).startswith(b"data: ")
        stop_streams(app)
        async with asyncio.timeout(5):
            rest = [chunk async for chunk in body]
        assert rest == [], "the stream ended on the shutdown seam, without another frame"


@pytest.mark.anyio
async def test_a_second_feed_stream_reuses_the_read_this_window_already_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every open tab polls; the projection is listed once per window, not once per tab."""
    monkeypatch.setenv("PPMA_OWNER_TOKEN", OWNER)
    monkeypatch.setattr(feed_module, "FEED_REFRESH_SECONDS", 30.0)
    app = build("fake", auth="strict")
    async with app.router.lifespan_context(app):
        reads: list[int] = []
        listed = app.state.views.feed_items

        async def counting(space: str) -> list[dict[str, Any]]:
            reads.append(1)
            items: list[dict[str, Any]] = await listed(space)
            return items

        monkeypatch.setattr(app.state.views, "feed_items", counting)
        first_status, _, first = await helpers.open_stream(
            app, "GET", "/_local/feed/events", headers=AUTH
        )
        second_status, _, second = await helpers.open_stream(
            app, "GET", "/_local/feed/events", headers=AUTH
        )
        try:
            assert first_status == second_status == 200
            assert (await anext(first)).startswith(b"data: ")
            assert (await anext(second)).startswith(b"data: ")
            assert reads == [1], "the second stream reads nothing of its own inside the window"
        finally:
            await first.aclose()
            await second.aclose()


@pytest.mark.anyio
async def test_an_invalidation_during_a_read_is_not_lost() -> None:
    """Review of #720 (F1): a request posted while a read is in flight must make the next tick
    read again; the in-flight read must not mark its older list as this window's."""
    snapshot = feed_module._Snapshot()
    reading = asyncio.Event()
    release = asyncio.Event()
    lists = [[{"n": 1}], [{"n": 2}]]

    async def read() -> list[dict[str, Any]]:
        reading.set()
        await release.wait()
        return lists.pop(0)

    first = asyncio.create_task(snapshot.current(read))
    await reading.wait()
    snapshot.invalidate()  # the request route, while the read above is still waiting
    release.set()
    assert await first == '[{"n": 1}]'
    assert await snapshot.current(read) == '[{"n": 2}]'
