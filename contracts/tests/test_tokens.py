"""Tests for the app credential models (docs/contract.md §8, ADR-0030)."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from ppma_contracts.http import ROUTES_BY_ID
from ppma_contracts.tokens import AppToken, AppTokenRequest, AppTokenRevocation

_AT = datetime(2026, 10, 17, tzinfo=UTC)


def test_token_request_defaults_to_a_planned_rotation() -> None:
    assert AppTokenRequest().revoke_previous is False
    assert AppTokenRequest.model_validate({"revoke_previous": True}).revoke_previous is True


def test_app_token_round_trips() -> None:
    token = AppToken(app="notes", token="secret", issued_at=_AT, previous_valid_until=None)
    assert AppToken.model_validate_json(token.model_dump_json()) == token


def test_app_token_requires_a_valid_app_id_and_a_token() -> None:
    with pytest.raises(ValidationError):
        AppToken(app="Notes", token="secret", issued_at=_AT)
    with pytest.raises(ValidationError):
        AppToken(app="notes", token="", issued_at=_AT)


def test_revocation_counts_are_not_negative() -> None:
    with pytest.raises(ValidationError):
        AppTokenRevocation(app="notes", revoked=-1, revoked_at=_AT)


def test_token_routes_are_owner_routes_with_forbidden() -> None:
    issue = ROUTES_BY_ID["issue_app_token"]
    revoke = ROUTES_BY_ID["revoke_app_token"]
    assert (issue.method, issue.response_model) == ("POST", AppToken)
    assert issue.request_model is AppTokenRequest
    assert (revoke.method, revoke.response_model) == ("DELETE", AppTokenRevocation)
    assert {403, 404} <= set(issue.errors)
    assert 403 in revoke.errors
