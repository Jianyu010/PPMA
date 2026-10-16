"""Tests for the contract's error shape and codes (docs/contract.md §8)."""

import pytest
from pydantic import ValidationError

from ppma_contracts.errors import (
    APP_MISMATCH,
    COMMANDS_NOT_ACCEPTED,
    FORBIDDEN,
    NOT_FOUND,
    SPACE_MISMATCH,
    UNAUTHORIZED,
    VALIDATION,
    ErrorResponse,
)


def test_error_response_round_trips_through_json() -> None:
    response = ErrorResponse(error=UNAUTHORIZED, detail="missing token")
    assert ErrorResponse.model_validate_json(response.model_dump_json()) == response


def test_error_response_defaults_ids_to_empty() -> None:
    response = ErrorResponse(error=NOT_FOUND, detail="no such view")
    assert response.ids == []


def test_error_response_requires_non_empty_code() -> None:
    with pytest.raises(ValidationError):
        ErrorResponse(error="", detail="boom")


def test_error_codes_match_contract() -> None:
    assert COMMANDS_NOT_ACCEPTED == "commands_not_accepted"
    assert SPACE_MISMATCH == "space_mismatch"
    assert APP_MISMATCH == "app_mismatch"
    assert NOT_FOUND == "not_found"
    assert UNAUTHORIZED == "unauthorized"
    assert VALIDATION == "validation_error"
    assert FORBIDDEN == "forbidden"
