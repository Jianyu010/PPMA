"""Regression tests for explicit runtime contract-version policies."""

import pytest

from ppma.runtime.contract_compatibility import (
    CompatibilityStatus,
    ContractVersion,
    check_contract_compatibility,
)
from ppma.runtime.migration_registry import MigrationApproval, MigrationRegistry


@pytest.mark.parametrize(
    ("required", "provided"),
    [
        ("1.0.0", "1.0.0"),
        ("1.0.0", "1.0.1"),
        ("1.0.0", "1.2.0"),
        ("0.2.0", "0.2.3"),
    ],
)
def test_nonbreaking_upgrade_is_compatible(required: str, provided: str) -> None:
    result = check_contract_compatibility(required, provided)
    assert result.status is CompatibilityStatus.COMPATIBLE


@pytest.mark.parametrize(
    ("required", "provided"),
    [
        ("1.0.0", "2.0.0"),
        ("1.0.1", "1.0.0"),
        ("1.2.0", "1.1.9"),
        ("0.2.0", "0.3.0"),
        ("0.3.0", "0.2.9"),
        ("0.2.2", "0.2.1"),
    ],
)
def test_breaking_or_older_provider_is_rejected(required: str, provided: str) -> None:
    result = check_contract_compatibility(required, provided)
    assert result.status is CompatibilityStatus.INCOMPATIBLE


@pytest.mark.parametrize(
    "invalid",
    ["", "1", "1.2", "1.2.3.4", "-1.0.0", "01.2.3", "1.2.3-rc1", " 1.2.3", "1.2.3 "],
)
def test_bad_versions_fail_closed(invalid: str) -> None:
    assert check_contract_compatibility("1.0.0", invalid).status is CompatibilityStatus.INCOMPATIBLE
    with pytest.raises(ValueError, match="invalid stable contract version"):
        ContractVersion.parse(invalid)


def test_approved_exact_pair_can_bridge_breaking_change() -> None:
    registry = MigrationRegistry(
        [MigrationApproval("1.0.0", "2.0.0", "deployed-bridge-adapter-v2", verified=True)]
    )
    assert (
        check_contract_compatibility("1.0.0", "2.0.0", migrations=registry).status
        is CompatibilityStatus.COMPATIBLE
    )
    assert (
        check_contract_compatibility("1.0.1", "2.0.0", migrations=registry).status
        is CompatibilityStatus.INCOMPATIBLE
    )


def test_unverified_migration_never_allows_upgrade() -> None:
    registry = MigrationRegistry([MigrationApproval("0.2.0", "0.3.0", "unverified")])
    assert (
        check_contract_compatibility("0.2.0", "0.3.0", migrations=registry).status
        is CompatibilityStatus.INCOMPATIBLE
    )


def test_migration_without_adapter_identity_is_invalid() -> None:
    with pytest.raises(ValueError, match="adapter_id"):
        MigrationApproval("1.0.0", "2.0.0", " ")
