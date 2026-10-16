"""End-to-end tests for the ``demo`` profile: pipeline, clock, reset and ledger (PPMA#54).

Runs the real ``ppma.bootstrap.build("demo")`` app (real API → Runtime → Core → commit) over the
fake inference adapters, with the controllable virtual clock, and drives it over the ASGI test
client. No real sleep, no real model call.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import pytest

from ppma.bootstrap import build
from ppma_contracts.ingest import MessageBatch
from tests.api import helpers

AUTH = helpers.AUTH
JSON = helpers.JSON_HEADERS
DEMO = "demo"


@asynccontextmanager
async def running_demo(
    tmp_path: Path, *, fixtures: Path | None = None, settle_timeout: float | None = None
) -> AsyncIterator[Any]:
    """Build the demo app and run its lifespan (starts/stops the controller)."""
    app = build(
        "demo",
        core="legacy",
        sandbox_root=tmp_path,
        inference_fixtures=fixtures,
        settle_timeout=settle_timeout,
    )
    async with app.router.lifespan_context(app):
        yield app


async def _register(app: Any, name: str = "notes") -> None:
    response = await helpers.request(
        app,
        "PUT",
        f"/v0/apps/{name}/manifest",
        headers={**AUTH, **JSON},
        body=helpers.json_body(helpers.manifest(name)),
    )
    assert response.status == 200, response.body


async def _ingest(app: Any, space: str, message: Any) -> Any:
    return await helpers.request(
        app,
        "POST",
        f"/v0/spaces/{space}/messages",
        headers={**AUTH, **JSON},
        body=helpers.json_body(MessageBatch(messages=[message])),
    )


async def _ledger(app: Any, *, space: str = DEMO, after: int = 0, limit: int = 200) -> Any:
    response = await helpers.request(
        app, "GET", f"/_demo/ledger?space={space}&after={after}&limit={limit}"
    )
    assert response.status == 200, response.body
    return response.json()


async def _clock_now(app: Any) -> str:
    response = await helpers.request(app, "GET", "/_demo/clock")
    assert response.status == 200, response.body
    return str(response.json()["now"])


async def _post_clock(app: Any, body: dict[str, Any]) -> Any:
    return await helpers.request(
        app, "POST", "/_demo/clock", headers=JSON, body=helpers.json_body(body)
    )


async def _reset(app: Any) -> Any:
    return await helpers.request(app, "POST", "/_demo/reset", headers=JSON, body=b"")


async def _wait_for(
    app: Any, predicate: Callable[[list[dict[str, Any]]], bool], *, timeout: float = 5.0
) -> list[dict[str, Any]]:
    """Poll the ledger until ``predicate`` holds over its entries (bounded)."""
    with anyio.fail_after(timeout):
        while True:
            entries: list[dict[str, Any]] = (await _ledger(app, limit=10000))["entries"]
            if predicate(entries):
                return entries
            await anyio.sleep(0.02)


async def _settled(app: Any) -> None:
    """Wait until the take holds no inbound and has no outstanding work (bounded)."""
    generation = app.state.demo.current
    with anyio.fail_after(5):
        while generation.runtime.busy(generation.clock.parked):
            await anyio.sleep(0.01)


# ------------------------------------------------------------------ routing


@pytest.mark.anyio
async def test_fake_profile_serves_no_demo_routes(tmp_path: Path) -> None:
    app = build("fake", core="legacy", sandbox_root=tmp_path)
    response = await helpers.request(app, "GET", "/_demo/clock")
    assert response.status == 404


# ------------------------------------------------------------------ clock


@pytest.mark.anyio
async def test_demo_clock_defaults_to_the_deterministic_instant(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        assert (await _clock_now(app)).startswith("2026-10-13T06:00:00")


@pytest.mark.anyio
async def test_demo_clock_advances_and_validates_input(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        before = await _clock_now(app)
        assert (await _post_clock(app, {"advance_seconds": 3600})).status == 200
        assert await _clock_now(app) != before
        assert (await _post_clock(app, {"now": "2026-10-14T06:00:00"})).status == 422
        assert (
            await _post_clock(app, {"now": "2026-10-14T06:00:00+00:00", "advance_seconds": 1})
        ).status == 422
        assert (await _post_clock(app, {"advance_seconds": -1})).status == 422
        assert (await _post_clock(app, {})).status == 422
        # Backwards after activity needs a reset.
        assert (await _post_clock(app, {"now": "2026-10-12T06:00:00+00:00"})).status == 409


@pytest.mark.anyio
async def test_demo_clock_allows_one_initial_rewind(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        assert (await _post_clock(app, {"now": "2026-09-01T00:00:00+00:00"})).status == 200
        assert (await _post_clock(app, {"now": "2026-08-01T00:00:00+00:00"})).status == 409


# ------------------------------------------------------------------ pipeline


@pytest.mark.anyio
async def test_demo_pipeline_observes_event_decision_memory_and_command(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await _register(app, "megaentrance")
        await _ingest(
            app, DEMO, helpers.event(DEMO, "user.correction", payload={"text": "prefers mornings"})
        )
        await _ingest(app, DEMO, helpers.event(DEMO, "user.request", payload={"text": "remind me"}))

        entries = await _wait_for(
            app,
            lambda page: (
                any(e["kind"] == "command" for e in page)
                and any(e["kind"] == "memory" for e in page)
            ),
        )
        kinds = {entry["kind"] for entry in entries}
        assert {"event", "decision", "memory", "command"} <= kinds

        memory = next(entry for entry in entries if entry["kind"] == "memory")
        assert memory["op"] == "added"
        assert memory["origin"] == "user"
        assert memory["text"] == "prefers mornings"
        assert memory["confidence"] == 1.0

        command = next(entry for entry in entries if entry["kind"] == "command")
        assert command["type"] == "ui.notify"
        assert command["target"] == "megaentrance"
        assert command["confidence"] == 0.97  # declared calibrated fixture for command correctness
        assert command["decision_id"] is not None

        decision = next(
            entry
            for entry in entries
            if entry["kind"] == "decision" and entry["decision_id"] == command["decision_id"]
        )
        explanation = await helpers.request(
            app,
            "GET",
            f"/v0/spaces/{DEMO}/decisions/{decision['decision_id']}/explain",
            headers=AUTH,
        )
        assert explanation.status == 200
        assert explanation.json()["rationale"] == decision["rationale"]


@pytest.mark.anyio
async def test_demo_ledger_pages_without_duplicating_cursors(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        for index in range(3):
            await _ingest(app, DEMO, helpers.event(DEMO, "notes.ping", payload={"i": index}))
        await _wait_for(app, lambda page: len([e for e in page if e["kind"] == "event"]) >= 3)

        first_page = await _ledger(app, limit=1)
        assert len(first_page["entries"]) == 1
        cursor = first_page["entries"][0]["cursor"]
        second_page = await _ledger(app, after=cursor, limit=10000)
        assert all(entry["cursor"] > cursor for entry in second_page["entries"])
        again = await _ledger(app, after=0, limit=10000)
        all_cursors = [entry["cursor"] for entry in again["entries"]]
        assert all_cursors == sorted(set(all_cursors))


@pytest.mark.anyio
async def test_demo_ledger_spaces_are_isolated(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await _ingest(app, DEMO, helpers.event(DEMO, "notes.a", app="notes"))
        await _ingest(app, "elsewhere", helpers.event("elsewhere", "mail.b", app="mail"))
        await _settled(app)
        demo_entries = (await _ledger(app, space=DEMO))["entries"]
        other_entries = (await _ledger(app, space="elsewhere"))["entries"]
        assert {entry.get("source_app") for entry in demo_entries} - {None} == {"notes"}
        assert {entry.get("source_app") for entry in other_entries} - {None} == {"mail"}


# ------------------------------------------------------------------ expiry


@pytest.mark.anyio
async def test_advancing_the_clock_wakes_command_expiry_without_real_sleep(
    tmp_path: Path,
) -> None:
    async with running_demo(tmp_path) as app:
        await _register(app, "megaentrance")
        await _ingest(app, DEMO, helpers.event(DEMO, "user.request", payload={"text": "remind me"}))
        await _wait_for(app, lambda page: any(e["kind"] == "command" for e in page))
        await anyio.sleep(0.05)  # let the Runtime schedule the expiry timer

        assert (await _post_clock(app, {"advance_seconds": 3700})).status == 200
        entries = await _wait_for(
            app,
            lambda page: any(
                e["kind"] == "decision" and e["trigger"]["kind"] == "timer" for e in page
            ),
        )
        expiry = next(
            entry
            for entry in entries
            if entry["kind"] == "decision" and entry["trigger"]["kind"] == "timer"
        )
        assert expiry["rationale"].startswith("App silence")


# ------------------------------------------------------------------ reset


@pytest.mark.anyio
async def test_reset_changes_epoch_and_clears_manifests(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await _register(app, "notes")
        await _ingest(app, DEMO, helpers.event(DEMO, "user.correction", payload={"text": "x"}))
        before = await _ledger(app)

        assert (await _reset(app)).status == 200
        after = await _ledger(app)
        assert after["epoch"] != before["epoch"]
        assert after["head"] == 0
        assert after["entries"] == []

        # The manifest is gone: the same request no longer yields a command (gate drops it).
        await _ingest(app, DEMO, helpers.event(DEMO, "user.request", payload={"text": "remind me"}))
        entries = await _wait_for(app, lambda page: any(e["kind"] == "decision" for e in page))
        assert not any(entry["kind"] == "command" for entry in entries)


@pytest.mark.anyio
async def test_reset_cancels_the_old_takes_expiry_timer(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await _register(app, "megaentrance")
        await _ingest(app, DEMO, helpers.event(DEMO, "user.request", payload={"text": "remind me"}))
        await _wait_for(app, lambda page: any(e["kind"] == "command" for e in page))
        await anyio.sleep(0.05)

        assert (await _reset(app)).status == 200
        assert (await _post_clock(app, {"advance_seconds": 100000})).status == 200
        await anyio.sleep(0.05)
        assert (await _ledger(app, limit=10000))["entries"] == []


@pytest.mark.anyio
async def test_repeated_reset_under_concurrent_ingress_never_crosses_takes(
    tmp_path: Path,
) -> None:
    async with running_demo(tmp_path) as app:
        await _register(app, "notes")

        async def send(index: int) -> None:
            await _ingest(app, DEMO, helpers.event(DEMO, "notes.ping", payload={"i": index}))

        await asyncio.gather(
            *(send(index) for index in range(6)),
            *(_reset(app) for _ in range(3)),
        )

        final = await _ledger(app, limit=10000)
        cursors = [entry["cursor"] for entry in final["entries"]]
        assert cursors == sorted(cursors)
        assert len(cursors) == len(set(cursors))


@pytest.mark.anyio
async def test_reset_epoch_is_string_and_empty_head_is_zero(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await _ingest(app, DEMO, helpers.event(DEMO, "notes.ping"))
        await _settled(app)
        old = await _ledger(app)
        assert isinstance(old["epoch"], str)
        assert (await _reset(app)).status == 200
        fresh = await _ledger(app)
        assert isinstance(fresh["epoch"], str)
        assert fresh["epoch"] != old["epoch"]
        assert fresh["head"] == 0
        assert fresh["entries"] == []
        for _ in range(old["head"] + 1):
            await _ingest(app, DEMO, helpers.event(DEMO, "notes.ping"))
        await _settled(app)
        grown = await _ledger(app)
        assert grown["head"] > old["head"]
        assert grown["epoch"] != old["epoch"]


@pytest.mark.anyio
async def test_clock_cannot_rewind_after_recorded_activity(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await _ingest(app, DEMO, helpers.event(DEMO, "notes.ping"))
        assert (await _post_clock(app, {"now": "2026-09-01T00:00:00Z"})).status == 409


@pytest.mark.anyio
async def test_reset_waits_for_inflight_ingress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_demo(tmp_path) as app:
        entered, release = asyncio.Event(), asyncio.Event()
        old = app.state.demo.current
        original = old.runtime.doorbell.ingest

        async def paused(space: str, batch: MessageBatch) -> Any:
            entered.set()
            await release.wait()
            return await original(space, batch)

        monkeypatch.setattr(old.runtime.doorbell, "ingest", paused)
        sending = asyncio.create_task(_ingest(app, DEMO, helpers.event(DEMO, "notes.ping")))
        await entered.wait()
        resetting = asyncio.create_task(_reset(app))
        await asyncio.sleep(0)
        assert not resetting.done()
        assert app.state.demo.current is old
        release.set()
        assert (await sending).status == 202
        assert (await resetting).status == 200
        assert (await _ledger(app))["head"] == 0


@pytest.mark.anyio
async def test_a_slow_clock_move_does_not_block_other_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_demo(tmp_path, settle_timeout=0.5) as app:
        generation = app.state.demo.current
        entered, release = asyncio.Event(), asyncio.Event()
        original = generation.clock.advance_seconds

        async def slow(seconds: float) -> None:
            entered.set()
            await release.wait()
            await original(seconds)

        monkeypatch.setattr(generation.clock, "advance_seconds", slow)

        moving = asyncio.create_task(_post_clock(app, {"advance_seconds": 3600}))
        await entered.wait()

        # Finite requests share the lease: status, ledger and ingress all run while the move is
        # still blocked inside the clock step.
        assert (await helpers.request(app, "GET", "/_demo/status")).status == 200
        assert (await helpers.request(app, "GET", "/_demo/ledger")).status == 200
        assert (await _ingest(app, DEMO, helpers.event(DEMO, "notes.ping"))).status == 202

        release.set()
        assert (await moving).status == 200
        await _settled(app)


@pytest.mark.anyio
async def test_reset_still_waits_for_a_slow_shared_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_demo(tmp_path, settle_timeout=0.5) as app:
        generation = app.state.demo.current
        entered, release = asyncio.Event(), asyncio.Event()
        original = generation.clock.advance_seconds

        async def slow(seconds: float) -> None:
            entered.set()
            await release.wait()
            await original(seconds)

        monkeypatch.setattr(generation.clock, "advance_seconds", slow)

        moving = asyncio.create_task(_post_clock(app, {"advance_seconds": 3600}))
        await entered.wait()

        resetting = asyncio.create_task(_reset(app))
        await asyncio.sleep(0)
        assert not resetting.done()  # the exclusive reset waits for the shared lease

        release.set()
        assert (await moving).status == 200
        assert (await resetting).status == 200
        assert (await _ledger(app))["head"] == 0


@pytest.mark.anyio
async def test_reset_ends_old_sse_and_clears_resume_cursor(tmp_path: Path) -> None:
    from ppma.api.app import _delivery_bytes

    async with running_demo(tmp_path) as app:
        old = app.state.demo.current
        iterator = _delivery_bytes(old.runtime, DEMO, "notes", 123, clear_cursor=True)
        pending = asyncio.ensure_future(anext(iterator))
        await asyncio.sleep(0)
        assert (await _reset(app)).status == 200
        assert await asyncio.wait_for(pending, timeout=1) == b"id:\n\n"
        with pytest.raises(StopAsyncIteration):
            await anext(iterator)


@pytest.mark.anyio
async def test_manifest_startup_does_not_consume_directors_initial_history_rewind(
    tmp_path: Path,
) -> None:
    async with running_demo(tmp_path) as app:
        await _register(app, "megaentrance")
        response = await _post_clock(app, {"now": "2026-09-01T06:00:00Z"})
        assert response.status == 200


@pytest.mark.anyio
async def test_reset_takes_in_one_process_never_reuse_command_or_decision_ids(
    tmp_path: Path,
) -> None:
    """A suite app that outlives a PPMA-only reset must not see a new command as a duplicate."""

    async def one_take() -> set[str]:
        await _register(app, "megaentrance")
        await _ingest(app, DEMO, helpers.event(DEMO, "user.request", payload={"text": "remind me"}))
        entries = await _wait_for(app, lambda page: any(e["kind"] == "command" for e in page))
        await _settled(app)
        entries = (await _ledger(app, limit=10000))["entries"]
        return {
            value
            for entry in entries
            if entry["kind"] in {"command", "decision"}
            for value in (entry.get("command_id"), entry.get("decision_id"))
            if value
        }

    async with running_demo(tmp_path) as app:
        first = await one_take()
        assert (await _reset(app)).status == 200
        second = await one_take()
    assert first
    assert second
    assert not first & second


@pytest.mark.anyio
async def test_an_accepted_message_is_durably_staged_before_202_and_recorded_later(
    tmp_path: Path,
) -> None:
    """``accepted`` implies kept: the message is in the take's store before it is in the ledger."""
    async with running_demo(tmp_path) as app:
        await _register(app, "notes")
        message = helpers.event(DEMO, "notes.ping", payload={"i": 1})
        response = await _ingest(app, DEMO, message)
        assert response.status == 202
        assert response.json()["accepted"] == [message.id]
        core = app.state.demo.current.core
        assert [held.id for _, held in await core.held_inbound()] == [message.id]
        await _settled(app)
        assert await core.held_inbound() == []
        entries = (await _ledger(app, limit=10000))["entries"]
        assert [entry["message_id"] for entry in entries if entry["kind"] == "event"] == [
            message.id
        ]


# ------------------------------------------------------------------ drain


@pytest.mark.anyio
async def test_drain_records_admitted_messages_and_reports_the_head(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await _register(app, "notes")
        message = helpers.event(DEMO, "notes.note_added", payload={"title": "x"})
        assert (await _ingest(app, DEMO, message)).status == 202
        response = await helpers.request(app, "POST", "/_demo/drain", headers=JSON, body=b"")
        assert response.status == 200, response.body
        body = response.json()
        assert body["unsettled"] == 0
        ledger = await _ledger(app)
        assert body["head"] == ledger["head"]
        commands = [e["target"] for e in ledger["entries"] if e["kind"] == "command"]
        assert body["issued"] == {app: commands.count(app) for app in set(commands)}
        assert any(entry.get("message_id") == message.id for entry in ledger["entries"])
