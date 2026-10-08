"""Manifest registration (docs/contract.md §5, §8)."""

from ppma_conformance.builders import conformance_manifest, manifest_for
from ppma_conformance.client import ConformanceClient
from ppma_contracts.errors import APP_MISMATCH, VALIDATION, ErrorResponse
from ppma_contracts.manifest import ManifestReceipt


def test_put_manifest_returns_receipt(client: ConformanceClient) -> None:
    manifest = conformance_manifest()
    response = client.put_manifest(manifest.app, manifest)
    assert response.status_code == 200
    receipt = ManifestReceipt.model_validate_json(response.text)
    assert receipt.app == manifest.app
    assert receipt.version == manifest.version


def test_put_manifest_is_idempotent(client: ConformanceClient) -> None:
    manifest = conformance_manifest()
    first = client.put_manifest(manifest.app, manifest)
    second = client.put_manifest(manifest.app, manifest)
    assert first.status_code == 200
    assert second.status_code == 200
    assert ManifestReceipt.model_validate_json(second.text).app == manifest.app


def test_manifest_app_mismatch(client: ConformanceClient) -> None:
    notes = manifest_for("notes")
    response = client.put_manifest("conformance", notes)
    assert response.status_code == 422
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == APP_MISMATCH


def test_manifest_rejects_tool_outside_namespace(client: ConformanceClient) -> None:
    bad = {
        "app": "conformance",
        "version": "1.0.0",
        "display_name": "Conformance",
        "tools": [
            {
                "name": "notes.touch",
                "description": "outside the app namespace",
                "input_schema": {"type": "object"},
                "effect": "update",
                "reversible": True,
            }
        ],
    }
    response = client.put_manifest("conformance", bad)
    assert response.status_code == 422
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == VALIDATION
