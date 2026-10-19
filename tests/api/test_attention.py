"""The attention report uses the same loopback/owner guard as other local reads."""

from pathlib import Path

import pytest

from tests.api import helpers
from tests.api.test_local import AUTH, OWNER, running

PATH = "/_local/metrics/attention"


@pytest.mark.anyio
@pytest.mark.parametrize("profile", ["default", "fake"])
async def test_attention_report_and_validation(tmp_path: Path, profile: str) -> None:
    async with running(tmp_path, profile) as app:
        response = await helpers.request(app, "GET", PATH + "?days=2", headers=AUTH)
        assert response.status == 200
        report = response.json()
        assert len(report["daily"]) == 2
        assert report["totals"]["autonomous_share"] is None
        assert report["totals"]["outcome_proxy_brier"] is None
        for days in (0, 367, "bad"):
            response = await helpers.request(app, "GET", PATH + f"?days={days}", headers=AUTH)
            assert response.status == 422
        response = await helpers.request(app, "GET", PATH, headers=AUTH, client=("10.0.0.7", 40000))
        assert response.status == 403


@pytest.mark.anyio
async def test_attention_report_needs_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_OWNER_TOKEN", OWNER)
    async with running(tmp_path, "fake", auth="strict") as app:
        assert (await helpers.request(app, "GET", PATH)).status == 401
        response = await helpers.request(
            app,
            "PUT",
            "/v0/apps/notes/manifest",
            headers={"authorization": f"Bearer {OWNER}", **helpers.JSON_HEADERS},
            body=helpers.json_body(helpers.manifest("notes")),
        )
        assert response.status == 200
        response = await helpers.request(
            app,
            "POST",
            "/v0/apps/notes/token",
            headers={"authorization": f"Bearer {OWNER}", **helpers.JSON_HEADERS},
            body=helpers.json_body({}),
        )
        assert response.status == 200
        token = response.json()["token"]
        response = await helpers.request(
            app, "GET", PATH, headers={"authorization": f"Bearer {token}"}
        )
        assert response.status == 403
        response = await helpers.request(
            app, "GET", PATH, headers={"authorization": f"Bearer {OWNER}"}
        )
        assert response.status == 200
