"""ADR-0024 enum fallbacks share one well-formed rule and warn once per value (#1497)."""

import logging

import pytest
from pydantic import ValidationError

from ppma_contracts.manifest import ToolEffect
from ppma_contracts.memory import StatementOrigin


@pytest.mark.parametrize(
    ("enum", "fallback"),
    [(ToolEffect, ToolEffect.SEND), (StatementOrigin, StatementOrigin.INFERRED)],
)
@pytest.mark.parametrize("value", ["app_v2", "v2", "a1_b2"])
def test_a_well_formed_value_with_digits_falls_back(
    enum: type[ToolEffect] | type[StatementOrigin], fallback: object, value: str
) -> None:
    assert enum(value) is fallback


@pytest.mark.parametrize("enum", [ToolEffect, StatementOrigin])
@pytest.mark.parametrize("value", ["2way", "_x", "App_v2", "a-b", ""])
def test_a_malformed_value_still_fails(
    enum: type[ToolEffect] | type[StatementOrigin], value: str
) -> None:
    with pytest.raises(ValueError, match="is not a valid"):
        enum(value)


@pytest.mark.parametrize(
    ("enum", "logger"),
    [(ToolEffect, "ppma_contracts.manifest"), (StatementOrigin, "ppma_contracts.memory")],
)
def test_each_unknown_value_is_warned_once(
    enum: type[ToolEffect] | type[StatementOrigin], logger: str, caplog: pytest.LogCaptureFixture
) -> None:
    value = f"once_{enum.__name__.lower()}"
    with caplog.at_level(logging.WARNING, logger=logger):
        for _ in range(5):
            enum(value)
        enum(f"{value}_other")
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 2
    assert value in warned[0].getMessage()


def test_pydantic_validation_still_rejects_malformed() -> None:
    from ppma_contracts.memory import Statement

    with pytest.raises(ValidationError):
        Statement.model_validate(
            {
                "id": "s",
                "text": "t",
                "confidence": 0.5,
                "origin": "9lives",
                "editable": False,
                "updated_at": "2026-10-27T00:00:00Z",
            }
        )
