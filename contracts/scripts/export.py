"""Export the north contract to ``contracts/generated/`` (OpenAPI + JSON Schema).

Usage:
    uv run python contracts/scripts/export.py           # write files (make contracts)
    uv run python contracts/scripts/export.py --check   # fail if files differ (make check)

FastAPI is used only here, to render OpenAPI from ``ppma_contracts.http.ROUTES``; it is a
dev dependency, never a runtime dependency of ``ppma-contracts``.
"""

from __future__ import annotations

import argparse
import inspect
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, Query, params
from fastapi.security import HTTPBearer
from pydantic import BaseModel, TypeAdapter

from ppma_contracts import __version__
from ppma_contracts.catalog import SCHEMA_MODELS
from ppma_contracts.errors import ErrorResponse
from ppma_contracts.http import ROUTES, Route

GENERATED = Path(__file__).resolve().parents[1] / "generated"
_PATH_PARAM = re.compile(r"{(\w+)}")

_BEARER = HTTPBearer(scheme_name="bearerAuth")
"""v0 auth: a static per-app bearer token (docs/contract.md §8)."""

_STREAM_FRAMING: dict[str, str] = {
    "stream": (
        "Server-sent events of ``Message`` frames: ``id: <ledger seq>``, "
        "``event: <message kind>``, ``data: <Message JSON>``. Only PPMA-originated messages; "
        "resume with ``Last-Event-ID``."
    ),
    "converse": (
        "Server-sent events of converse frames: ``event: <frame type>`` (``converse.delta`` / "
        "``converse.done`` / ``converse.error``), ``data: <frame JSON>``. No ids: not resumable "
        "in v0."
    ),
}
_GENERIC_FRAMING = "Server-sent events; each ``data:`` line is one JSON-encoded frame."


def _dump(data: object) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _endpoint(route: Route) -> Callable[..., None]:
    """Build a no-op handler whose signature tells FastAPI the route's inputs."""

    def endpoint(**_: Any) -> None:
        return None

    params: list[inspect.Parameter] = [
        inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, annotation=str)
        for name in _PATH_PARAM.findall(route.path)
    ]
    for param in route.params:
        if param.location == "query":
            field = Query(...) if param.required else Query(None)
        else:
            field = (
                Header(..., alias=param.name, convert_underscores=False)
                if param.required
                else Header(None, alias=param.name, convert_underscores=False)
            )
        field.description = param.description
        py_name = param.name.replace("-", "_")
        params.append(
            inspect.Parameter(
                py_name, inspect.Parameter.KEYWORD_ONLY, annotation=str, default=field
            )
        )
    if route.request_model is not None:
        body = inspect.Parameter(
            "body", inspect.Parameter.KEYWORD_ONLY, annotation=route.request_model
        )
        params.append(body)
    endpoint.__signature__ = inspect.Signature(params)  # type: ignore[attr-defined]
    return endpoint


def _stream_schema(
    stream: type[BaseModel] | TypeAdapter[Any],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Return the JSON schema for a stream frame type, plus any extra component schemas."""
    if isinstance(stream, TypeAdapter):
        schema: dict[str, Any] = stream.json_schema(ref_template="#/components/schemas/{model}")
        definitions: dict[str, dict[str, Any]] = schema.pop("$defs", {})
        return schema, definitions
    return {"$ref": f"#/components/schemas/{stream.__name__}"}, {}


def _register_components(spec: dict[str, Any], extra: dict[str, dict[str, Any]]) -> None:
    schemas = spec.setdefault("components", {}).setdefault("schemas", {})
    for name, schema in extra.items():
        schemas.setdefault(name, schema)


_HV_ERROR_REF = "#/components/schemas/HTTPValidationError"


def _strip_fastapi_validation_errors(spec: dict[str, Any]) -> None:
    """Remove FastAPI's default 422 ``HTTPValidationError`` responses and their schemas.

    The contract publishes a single error shape (``ErrorResponse``); the server translates
    validation errors to it, so framework validation errors must not appear in the spec.
    """
    for path_item in spec.get("paths", {}).values():
        if not isinstance(path_item, dict):
            continue
        for operation in path_item.values():
            if not isinstance(operation, dict):
                continue
            responses = operation.get("responses")
            if not isinstance(responses, dict):
                continue
            default_422 = responses.get("422")
            if isinstance(default_422, dict):
                content = default_422.get("content")
                schema = (
                    content.get("application/json", {}).get("schema")
                    if isinstance(content, dict)
                    else None
                )
                if isinstance(schema, dict) and schema.get("$ref") == _HV_ERROR_REF:
                    del responses["422"]
    schemas = spec.get("components", {}).get("schemas")
    if isinstance(schemas, dict):
        schemas.pop("HTTPValidationError", None)
        schemas.pop("ValidationError", None)


def _operation_path(spec: dict[str, Any], route: Route) -> dict[str, Any]:
    operation = spec["paths"][route.path][route.method.lower()]
    assert isinstance(operation, dict)
    return operation


def build() -> dict[str, str]:
    """Render every generated file as {relative path: content}."""
    app = FastAPI(
        title="PPMA north contract",
        description="The north contract v0 — the API between apps and a PPMA backend "
        "(docs/contract.md).",
        version=__version__,
    )
    extra_components: dict[str, dict[str, Any]] = {}
    stream_schemas: dict[str, dict[str, Any]] = {}
    for route in ROUTES:
        responses: dict[int | str, dict[str, Any]] = {
            code: {"model": ErrorResponse} for code in route.errors
        }
        dependencies: list[params.Depends] | None = [Depends(_BEARER)] if route.auth else None
        if route.stream is not None:
            schema, extra = _stream_schema(route.stream)
            stream_schemas[route.operation_id] = schema
            extra_components.update(extra)
        app.add_api_route(
            route.path,
            _endpoint(route),
            methods=[route.method],
            operation_id=route.operation_id,
            summary=route.summary,
            response_model=route.response_model,
            status_code=route.status_code,
            responses=responses,
            dependencies=dependencies,
        )
    spec = app.openapi()
    for route in ROUTES:
        if route.stream is not None:
            operation = _operation_path(spec, route)
            operation["responses"]["200"] = {
                "description": _STREAM_FRAMING.get(route.operation_id, _GENERIC_FRAMING),
                "content": {
                    "text/event-stream": {
                        "schema": stream_schemas[route.operation_id],
                    }
                },
            }
    _register_components(spec, extra_components)
    _strip_fastapi_validation_errors(spec)

    files = {"openapi.json": _dump(spec)}
    for model in SCHEMA_MODELS:
        files[f"schemas/{model.__name__}.json"] = _dump(model.model_json_schema())
    return files


def _on_disk() -> dict[str, str]:
    return {
        path.relative_to(GENERATED).as_posix(): path.read_text()
        for path in sorted(GENERATED.rglob("*.json"))
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if generated files differ")
    args = parser.parse_args(argv)
    expected, actual = build(), _on_disk()

    if args.check:
        paths = expected.keys() | actual.keys()
        stale = sorted(p for p in paths if expected.get(p) != actual.get(p))
        if stale:
            print("contracts/generated/ is out of date: " + ", ".join(stale), file=sys.stderr)
            print("Run `make contracts` and commit the result.", file=sys.stderr)
            return 1
        print(f"contracts/generated/ is up to date ({len(expected)} files).")
        return 0

    for path in actual.keys() - expected.keys():
        (GENERATED / path).unlink()
    for path, content in expected.items():
        target = GENERATED / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    print(f"Wrote {len(expected)} files to contracts/generated/.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
