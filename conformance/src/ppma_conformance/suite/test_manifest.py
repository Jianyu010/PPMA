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


def _tool(name: str, **overrides: object) -> dict[str, object]:
    tool: dict[str, object] = {
        "name": name,
        "description": "a tool",
        "input_schema": {"type": "object"},
        "effect": "update",
        "reversible": True,
    }
    tool.update(overrides)
    return tool


def _manifest(app: str = "conformance", **fields: object) -> dict[str, object]:
    manifest: dict[str, object] = {"app": app, "version": "1.0.0", "display_name": "Conformance"}
    manifest.update(fields)
    return manifest


def _assert_validation(
    name: str, client: ConformanceClient, app: str, body: dict[str, object]
) -> None:
    response = client.put_manifest(app, body)
    assert response.status_code == 422, f"{name}: expected 422, got {response.status_code}"
    assert ErrorResponse.model_validate_json(response.text).error == VALIDATION, name


def test_manifest_rejects_a_reserved_app_id(client: ConformanceClient) -> None:
    for reserved in ("import", "user", "ui"):
        _assert_validation(reserved, client, reserved, _manifest(reserved))


def test_manifest_rejects_duplicates(client: ConformanceClient) -> None:
    event = {"type": "conformance.noted", "description": "noted", "payload_schema": {}}
    resource = {"uri_template": "conformance://{id}", "name": "item", "description": "an item"}
    cases = {
        "events": _manifest(emits=[event, event]),
        "tools": _manifest(tools=[_tool("conformance.touch"), _tool("conformance.touch")]),
        "resource templates": _manifest(resources=[resource, resource]),
        "ui_commands": _manifest(ui_commands=["ui.notify", "ui.notify"]),
    }
    for name, body in cases.items():
        _assert_validation(name, client, "conformance", body)


def test_manifest_rejects_a_ui_command_outside_ui(client: ConformanceClient) -> None:
    _assert_validation(
        "ui_commands", client, "conformance", _manifest(ui_commands=["conformance.notify"])
    )


def test_manifest_rejects_a_holding_tool_without_an_effect(client: ConformanceClient) -> None:
    claim = _tool("conformance.claim", effect="none", holding="claim")
    _assert_validation("holding none", client, "conformance", _manifest(tools=[claim]))


def test_an_unknown_effect_falls_back_and_a_malformed_one_fails(
    client: ConformanceClient,
) -> None:
    unknown = _manifest(tools=[_tool("conformance.broadcast", effect="broadcast_to_all")])
    response = client.put_manifest("conformance", unknown)
    assert response.status_code == 200, response.text
    assert ManifestReceipt.model_validate_json(response.text).app == "conformance"

    malformed = _manifest(tools=[_tool("conformance.broadcast", effect="Broadcast")])
    _assert_validation("malformed effect", client, "conformance", malformed)
    # Leave the shared app on its plain manifest for the tests that follow.
    assert client.put_manifest("conformance", conformance_manifest()).status_code == 200
