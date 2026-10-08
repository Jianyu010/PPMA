"""Package-level guarantees of ppma-contracts."""

import tomllib
from pathlib import Path

from pydantic import BaseModel

import ppma_contracts
from ppma_contracts.catalog import SCHEMA_MODELS
from ppma_contracts.http import ROUTES


def test_version_matches_pyproject() -> None:
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    declared = tomllib.loads(pyproject.read_text())["project"]["version"]
    assert ppma_contracts.__version__ == declared


def test_catalog_holds_only_pydantic_models() -> None:
    assert all(issubclass(model, BaseModel) for model in SCHEMA_MODELS)


def test_operation_ids_are_unique() -> None:
    ids = [route.operation_id for route in ROUTES]
    assert len(ids) == len(set(ids))
