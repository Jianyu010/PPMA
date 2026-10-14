"""Runtime admission handshake must fail closed for versions and capabilities."""

import pytest

from ppma.runtime.contract_handshake import (
    HandshakeRequest,
    HandshakeStatus,
    negotiate,
)
from ppma.runtime.migration_registry import MigrationApproval, MigrationRegistry


def _request(
    required: str | None = None,
    provided: str | None = None,
    *,
    capabilities: set[str] | None = None,
) -> HandshakeRequest:
    return HandshakeRequest(
        app="health",
        provided_capabilities={"health.read"} if capabilities is None else capabilities,
        required_capabilities={"health.read"},
        required_contract_version=required,
        provided_contract_version=provided,
    )


def test_capability_only_legacy_handshake_remains_compatible() -> None:
    response = negotiate(_request())
    assert response.accepted
    assert response.status is HandshakeStatus.ACCEPTED


def test_missing_capability_is_rejected() -> None:
    response = negotiate(_request(capabilities=set()))
    assert not response.accepted
    assert "missing capability" in (response.reason or "")


@pytest.mark.parametrize(
    ("required", "provided"),
    [("1.0.0", "1.0.1"), ("1.0.0", "1.2.0"), ("0.2.0", "0.2.1")],
)
def test_compatible_versions_are_accepted(required: str, provided: str) -> None:
    assert negotiate(_request(required, provided)).accepted


@pytest.mark.parametrize(
    ("required", "provided"),
    [("1.0.0", "2.0.0"), ("0.2.0", "0.3.0"), ("1.1.0", "1.0.0")],
)
def test_breaking_versions_are_rejected(required: str, provided: str) -> None:
    response = negotiate(_request(required, provided))
    assert response.status is HandshakeStatus.REJECTED
    assert not response.accepted


def test_one_sided_version_input_fails_closed() -> None:
    response = negotiate(_request("1.0.0"))
    assert not response.accepted
    assert "both contract versions" in (response.reason or "")


def test_invalid_version_fails_closed() -> None:
    response = negotiate(_request("1.0.0", "1.0"))
    assert not response.accepted


def test_verified_exact_pair_migration_allows_handshake() -> None:
    approved = MigrationRegistry(
        [MigrationApproval("1.0.0", "2.0.0", "deployed-bridge-adapter-v2", verified=True)]
    )
    assert negotiate(_request("1.0.0", "2.0.0"), migrations=approved).accepted
    assert not negotiate(_request("1.0.1", "2.0.0"), migrations=approved).accepted


def test_unverified_migration_still_rejects() -> None:
    unverified = MigrationRegistry([MigrationApproval("1.0.0", "2.0.0", "adapter")])
    assert not negotiate(_request("1.0.0", "2.0.0"), migrations=unverified).accepted
