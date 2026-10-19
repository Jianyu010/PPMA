"""The user's timezone from the PPMA app (#668): detected on load, pinned in Settings, and the
zone every model question shows times in."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.api.local import LOCAL_SPACE
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from tests.api import helpers
from tests.api import system_helpers as v0


async def _call(app: FastAPI, method: str, path: str, body: Any = None) -> helpers.Response:
    return await helpers.request(
        app,
        method,
        path,
        headers={**helpers.AUTH, **helpers.JSON_HEADERS},
        body=json.dumps(body).encode() if body is not None else b"",
        client=("127.0.0.1", 50000),
    )


def _agent() -> FakeAgent:
    return FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )


@pytest.mark.anyio
async def test_detected_then_pinned_then_automatic(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        first = (await _call(app, "GET", "/_local/timezone")).json()
        assert (first["zone"], first["source"]) == ("UTC", "default")

        found = await _call(app, "POST", "/_local/timezone/detected", {"zone": "Asia/Shanghai"})
        assert found.status == 200, found.body
        assert (found.json()["zone"], found.json()["source"]) == ("Asia/Shanghai", "detected")

        pinned = (await _call(app, "PUT", "/_local/timezone", {"zone": "Europe/Paris"})).json()
        assert (pinned["zone"], pinned["source"]) == ("Europe/Paris", "pinned")
        travelled = await _call(app, "POST", "/_local/timezone/detected", {"zone": "Asia/Tokyo"})
        assert travelled.json()["zone"] == "Europe/Paris"  # the pin wins over detection
        assert travelled.json()["detected"] == "Asia/Tokyo"

        auto = (await _call(app, "PUT", "/_local/timezone", {"zone": None})).json()
        assert (auto["zone"], auto["source"]) == ("Asia/Tokyo", "detected")


@pytest.mark.anyio
async def test_unknown_zones_are_422(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        for method, path in (("POST", "/_local/timezone/detected"), ("PUT", "/_local/timezone")):
            for name in ("Mars/Olympus", ""):
                response = await _call(app, method, path, {"zone": name})
                assert response.status == 422, response.body
        missing = await _call(app, "PUT", "/_local/timezone", {})
        assert missing.status == 422, missing.body  # only an explicit null unpins
        assert (await _call(app, "GET", "/_local/timezone")).json()["source"] == "default"


@pytest.mark.anyio
async def test_concurrent_detections_of_one_zone_commit_one_decision(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        body = {"zone": "Asia/Shanghai"}
        await asyncio.gather(
            *(_call(app, "POST", "/_local/timezone/detected", body) for _ in range(5))
        )
        decisions = await v0.records(app, "decisions/", LOCAL_SPACE)
        decided = [d for d in decisions.values() if "detected the timezone" in json.dumps(d)]
        assert len(decided) == 1, decided


@pytest.mark.anyio
async def test_the_routes_serve_loopback_only(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        response = await helpers.request(
            app, "GET", "/_local/timezone", headers=helpers.AUTH, client=("203.0.113.9", 1)
        )
        assert response.status == 403


@pytest.mark.anyio
async def test_the_model_sees_times_in_the_detected_zone(tmp_path: Path) -> None:
    """The owner's screenshots read "11:56 UTC" in Shanghai: the model must see local time."""
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await _call(app, "POST", "/_local/timezone/detected", {"zone": "Asia/Shanghai"})
        await v0.post(
            app,
            v0.event("notes.saved", payload={"title": "x"}, space=LOCAL_SPACE),
            space=LOCAL_SPACE,
        )
        request = await v0.wait_for(
            lambda: next((r for r in agent.requests if r.task == "ingest.extract"), None)
        )
    now = next(block for block in request.context if block.label == "NOW")
    assert json.loads(now.content)["time"].endswith("+08:00")
    assert "Asia/Shanghai" in request.instructions
