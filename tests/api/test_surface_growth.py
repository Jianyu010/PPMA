"""The surface growth report (#953) uses the same loopback/owner guard as other local reads."""

from pathlib import Path

import pytest

from ppma.core.surface.size import DEFAULT_TRIM_THRESHOLD
from tests.api import helpers
from tests.api.test_local import AUTH, OWNER, running

PATH = "/_local/surface"


@pytest.mark.anyio
@pytest.mark.parametrize("profile", ["default", "fake"])
async def test_surface_report_and_validation(tmp_path: Path, profile: str) -> None:
    async with running(tmp_path, profile) as app:
        response = await helpers.request(app, "GET", PATH + "?days=2", headers=AUTH)
        assert response.status == 200
        report = response.json()
        assert len(report["daily"]) == 2
        assert report["current"]["base"] == DEFAULT_TRIM_THRESHOLD
        assert report["current"]["trigger"] == DEFAULT_TRIM_THRESHOLD
        assert report["totals"]["add_share"] is None
        for days in (0, 367, "bad"):
            response = await helpers.request(app, "GET", PATH + f"?days={days}", headers=AUTH)
            assert response.status == 422
        response = await helpers.request(app, "GET", PATH, headers=AUTH, client=("10.0.0.7", 40000))
        assert response.status == 403


@pytest.mark.anyio
async def test_surface_report_needs_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PPMA_OWNER_TOKEN", OWNER)
    async with running(tmp_path, "fake", auth="strict") as app:
        assert (await helpers.request(app, "GET", PATH)).status == 401
        response = await helpers.request(
            app, "GET", PATH, headers={"authorization": f"Bearer {OWNER}"}
        )
        assert response.status == 200
