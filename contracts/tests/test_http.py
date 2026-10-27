"""Tests for the HTTP route table and the exported OpenAPI (docs/contract.md §8)."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from ppma_contracts.catalog import SCHEMA_MODELS
from ppma_contracts.converse import ConverseDelta, ConverseDone, ConverseError
from ppma_contracts.http import ROUTES, ROUTES_BY_ID, Route
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch

EXPECTED_ROUTES = {
    ("PUT", "/v0/apps/{app}/manifest"),
    ("POST", "/v0/apps/{app}/token"),
    ("DELETE", "/v0/apps/{app}/token"),
    ("POST", "/v0/spaces/{space}/messages"),
    ("GET", "/v0/spaces/{space}/stream"),
    ("POST", "/v0/spaces/{space}/converse"),
    ("GET", "/v0/spaces/{space}/memory/views"),
    ("GET", "/v0/spaces/{space}/memory/views/{view}"),
    ("GET", "/v0/spaces/{space}/dispatches"),
    ("GET", "/v0/spaces/{space}/dispatches/{dispatch_id}"),
    ("GET", "/v0/spaces/{space}/plans"),
    ("GET", "/v0/spaces/{space}/held-missions"),
    ("GET", "/v0/spaces/{space}/decisions/{decision_id}/explain"),
    ("GET", "/v0/spaces/{space}/flow"),
    ("PUT", "/v0/spaces/{space}/flow/clearances/{label}/{target}"),
    ("PUT", "/v0/spaces/{space}/flow/labels/{type}"),
    ("GET", "/v0/spaces/{space}/holding"),
    ("PUT", "/v0/spaces/{space}/holding/{app}"),
    ("GET", "/v0/spaces/{space}/write-scope"),
    ("PUT", "/v0/spaces/{space}/write-scope/{app}/targets"),
    ("PUT", "/v0/spaces/{space}/write-scope/{app}/targets/{target}"),
}

_OPENAPI = Path(__file__).resolve().parents[1] / "generated" / "openapi.json"
_PATH_PARAM = re.compile(r"{(\w+)}")
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _message() -> Any:
    return {
        "id": new_ulid(),
        "kind": "event",
        "type": "notes.page_saved",
        "space": "user-1",
        "source": {"app": "notes", "app_version": "1.0.0"},
        "occurred_at": "2026-10-09T00:00:00Z",
    }


def _referenced_models(route: Route) -> tuple[type[BaseModel], ...]:
    models: list[type[BaseModel]] = []
    if route.request_model is not None:
        models.append(route.request_model)
    if route.response_model is not None:
        models.append(route.response_model)
    if route.stream is not None:
        if isinstance(route.stream, TypeAdapter):
            models.extend((ConverseDelta, ConverseDone, ConverseError))
        else:
            models.append(route.stream)
    return tuple(models)


def test_route_table_matches_contract() -> None:
    assert {(route.method, route.path) for route in ROUTES} == EXPECTED_ROUTES


def test_operation_ids_are_unique() -> None:
    ids = [route.operation_id for route in ROUTES]
    assert len(ids) == len(set(ids))


def test_routes_by_id_indexes_every_route() -> None:
    assert set(ROUTES_BY_ID) == {route.operation_id for route in ROUTES}
    for route in ROUTES:
        assert ROUTES_BY_ID[route.operation_id] is route


def test_wire_models_are_in_schema_models() -> None:
    for route in ROUTES:
        for model in _referenced_models(route):
            assert model in SCHEMA_MODELS, f"{model.__name__} missing from SCHEMA_MODELS"


def test_path_params_are_valid_identifiers() -> None:
    for route in ROUTES:
        for name in _PATH_PARAM.findall(route.path):
            assert _IDENTIFIER.fullmatch(name), f"{route.path} has bad param {name!r}"


def test_openapi_has_sse_streams_and_bearer_auth() -> None:
    spec = json.loads(_OPENAPI.read_text())
    stream_content = spec["paths"]["/v0/spaces/{space}/stream"]["get"]["responses"]["200"][
        "content"
    ]
    converse_content = spec["paths"]["/v0/spaces/{space}/converse"]["post"]["responses"]["200"][
        "content"
    ]
    assert "text/event-stream" in stream_content
    assert "text/event-stream" in converse_content
    assert "application/json" not in stream_content
    assert "application/json" not in converse_content
    assert spec["components"]["securitySchemes"] == {
        "bearerAuth": {"type": "http", "scheme": "bearer"}
    }


def test_every_route_requires_bearer_auth() -> None:
    spec = json.loads(_OPENAPI.read_text())
    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            assert operation["security"] == [{"bearerAuth": []}], f"{method} {path}"


def test_message_batch_rejects_zero_messages() -> None:
    with pytest.raises(ValidationError):
        MessageBatch(messages=[])


def test_message_batch_rejects_one_hundred_and_one_messages() -> None:
    with pytest.raises(ValidationError):
        MessageBatch(messages=[_message() for _ in range(101)])
