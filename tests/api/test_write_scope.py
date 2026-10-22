"""The owner's per-target write scope (ADR-0037 Amendment 1): off by default, owner-pinned."""

from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.test_local import OWNER, running

PATH = f"/v0/spaces/{v0.SPACE}/write-scope"
CALENDARS = {
    "targets": [
        {"id": "cal-1", "title": "Xiaohuolong008", "group": "Gmail"},
        {"id": "cal-2", "title": "LZ_Meetings", "group": "Gmail"},
    ]
}


async def _put(
    app: Any, path: str, body: BaseModel | dict[str, Any], headers: dict[str, str] | None = None
) -> helpers.Response:
    return await helpers.request(
        app,
        "PUT",
        path,
        headers={**(headers or v0.AUTH), **v0.JSON},
        body=helpers.json_body(body),
    )


@pytest.mark.anyio
async def test_targets_are_off_until_the_owner_pins_them(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, FakeAgent(v0.SILENT_DECIDE)) as app:
        reported = await _put(app, f"{PATH}/eventkit/targets", CALENDARS)
        assert reported.status == 200, reported.body
        (scope,) = reported.json()["apps"]
        assert [(t["id"], t["allowed"], t["pinned"]) for t in scope["targets"]] == [
            ("cal-1", False, False),
            ("cal-2", False, False),
        ]
        pinned = await _put(app, f"{PATH}/eventkit/targets/cal-1", {"allowed": True})
        assert pinned.status == 200, pinned.body
        assert pinned.json()["allowed"] is True
        assert pinned.json()["pinned"] is True
        # A fresh report of the same list keeps the pin.
        await _put(app, f"{PATH}/eventkit/targets", CALENDARS)
        got = await helpers.request(app, "GET", PATH, headers=v0.AUTH)
        (scope,) = got.json()["apps"]
        assert {t["id"]: t["allowed"] for t in scope["targets"]} == {"cal-1": True, "cal-2": False}
        off = await _put(app, f"{PATH}/eventkit/targets/cal-1", {"allowed": False})
        assert off.json()["allowed"] is False


@pytest.mark.anyio
async def test_an_unreported_target_cannot_be_pinned(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, FakeAgent(v0.SILENT_DECIDE)) as app:
        response = await _put(app, f"{PATH}/eventkit/targets/nope", {"allowed": True})
        assert response.status == 404


@pytest.mark.anyio
async def test_an_app_token_reports_and_reads_but_never_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_OWNER_TOKEN", OWNER)
    owner = {"authorization": f"Bearer {OWNER}"}
    async with running(tmp_path, "fake", auth="strict") as app:
        for name in ("eventkit", "notes"):
            response = await _put(app, f"/v0/apps/{name}/manifest", helpers.manifest(name), owner)
            assert response.status == 200
        tokens = {}
        for name in ("eventkit", "notes"):
            response = await _put_post(app, name, owner)
            tokens[name] = {"authorization": f"Bearer {response.json()['token']}"}
        report = await _put(app, f"{PATH}/eventkit/targets", CALENDARS, tokens["eventkit"])
        assert report.status == 200, report.body
        stranger = await _put(app, f"{PATH}/eventkit/targets", CALENDARS, tokens["notes"])
        assert stranger.status == 403
        assert (await _put(app, f"{PATH}/eventkit/targets", CALENDARS, owner)).status == 403
        pin = f"{PATH}/eventkit/targets/cal-1"
        assert (await _put(app, pin, {"allowed": True}, tokens["eventkit"])).status == 403
        assert (await _put(app, pin, {"allowed": True}, owner)).status == 200
        mine = await helpers.request(app, "GET", PATH, headers=tokens["eventkit"])
        assert [t["allowed"] for t in mine.json()["apps"][0]["targets"]] == [True, False]
        other = await helpers.request(app, "GET", PATH, headers=tokens["notes"])
        assert other.json()["apps"] == []


async def _put_post(app: Any, name: str, owner: dict[str, str]) -> helpers.Response:
    return await helpers.request(
        app,
        "POST",
        f"/v0/apps/{name}/token",
        headers={**owner, **v0.JSON},
        body=helpers.json_body({}),
    )


@pytest.mark.anyio
async def test_the_same_targets_in_another_order_commit_nothing(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, FakeAgent(v0.SILENT_DECIDE)) as app:
        await _put(app, f"{PATH}/eventkit/targets", CALENDARS)
        before = await v0.ledger_messages(app)
        before_state = await v0.records(app, "write_scope/")
        reversed_ = {"targets": list(reversed(CALENDARS["targets"]))}
        await _put(app, f"{PATH}/eventkit/targets", reversed_)
        assert await v0.records(app, "write_scope/") == before_state
        assert len(await v0.ledger_messages(app)) == len(before)
