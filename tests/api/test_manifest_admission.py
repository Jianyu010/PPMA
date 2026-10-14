"""HTTP manifest registration must enforce configured APP capability requirements."""

from pathlib import Path

import pytest

from ppma.runtime.contract_admission import ManifestAdmissionPolicy
from ppma_contracts.errors import VALIDATION, ErrorResponse
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from tests.api import helpers


@pytest.mark.anyio
async def test_configured_manifest_requirement_rejects_missing_event(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        built.app.state.manifest_policies["notes"] = ManifestAdmissionPolicy(
            required_events=frozenset({"notes.saved"})
        )
        result = await helpers.request(
            built.app,
            "PUT",
            "/v0/apps/notes/manifest",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(helpers.manifest()),
        )
        assert result.status == 422
        error = ErrorResponse.model_validate_json(result.body)
        assert error.error == VALIDATION
        assert "event:notes.saved" in error.detail
        assert await built.views.manifest("notes") is None


@pytest.mark.anyio
async def test_configured_manifest_requirement_accepts_matching_event(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        built.app.state.manifest_policies["notes"] = ManifestAdmissionPolicy(
            required_events=frozenset({"notes.saved"})
        )
        manifest = AppManifest(
            app="notes",
            version="1.0.0",
            display_name="Notes",
            emits=(
                EventTypeDecl(
                    type="notes.saved",
                    description="A saved note",
                    payload_schema={},
                ),
            ),
        )
        result = await helpers.request(
            built.app,
            "PUT",
            "/v0/apps/notes/manifest",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(manifest),
        )
        assert result.status == 200


@pytest.mark.anyio
async def test_unconfigured_app_preserves_existing_registration(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        result = await helpers.request(
            built.app,
            "PUT",
            "/v0/apps/notes/manifest",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(helpers.manifest()),
        )
        assert result.status == 200
