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

from fastapi import FastAPI

from ppma_contracts import __version__
from ppma_contracts.catalog import SCHEMA_MODELS
from ppma_contracts.http import ROUTES, Route

GENERATED = Path(__file__).resolve().parents[1] / "generated"
_PATH_PARAM = re.compile(r"{(\w+)}")


def _dump(data: object) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _endpoint(route: Route) -> Callable[..., None]:
    """Build a no-op handler whose signature tells FastAPI the route's inputs."""

    def endpoint(**_: Any) -> None:
        return None

    params = [
        inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, annotation=str)
        for name in _PATH_PARAM.findall(route.path)
    ]
    if route.request_model is not None:
        body = inspect.Parameter(
            "body", inspect.Parameter.KEYWORD_ONLY, annotation=route.request_model
        )
        params.append(body)
    endpoint.__signature__ = inspect.Signature(params)  # type: ignore[attr-defined]
    return endpoint


def build() -> dict[str, str]:
    """Render every generated file as {relative path: content}."""
    app = FastAPI(title="PPMA north contract", version=__version__)
    for route in ROUTES:
        app.add_api_route(
            route.path,
            _endpoint(route),
            methods=[route.method],
            operation_id=route.operation_id,
            summary=route.summary,
            response_model=route.response_model,
            status_code=route.status_code,
        )
    files = {"openapi.json": _dump(app.openapi())}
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
