"""Runtime contract compatibility primitives.

This module provides a small fail-closed compatibility layer for APP admission.
It intentionally does not mutate contracts; it only evaluates whether a runtime
provider can satisfy a consumer requirement.
"""

from dataclasses import dataclass
from enum import StrEnum


class CompatibilityStatus(StrEnum):
    """Admission decision for runtime contract negotiation."""

    COMPATIBLE = "compatible"
    INCOMPATIBLE = "incompatible"
    MIGRATION_REQUIRED = "migration_required"


@dataclass(frozen=True)
class ContractVersion:
    """Minimal semantic version representation."""

    major: int
    minor: int
    patch: int = 0

    @classmethod
    def parse(cls, value: str) -> "ContractVersion":
        parts = value.split(".")
        if len(parts) != 3:
            raise ValueError(f"invalid contract version: {value}")
        return cls(*(int(part) for part in parts))


@dataclass(frozen=True)
class CompatibilityResult:
    status: CompatibilityStatus
    reason: str = ""


def check_contract_compatibility(
    required: str,
    provided: str,
) -> CompatibilityResult:
    """Check whether a provided contract satisfies a runtime requirement.

    Current policy:
    - patch and minor upgrades remain compatible;
    - major changes fail closed.
    """

    required_version = ContractVersion.parse(required)
    provided_version = ContractVersion.parse(provided)

    if required_version.major != provided_version.major:
        return CompatibilityResult(
            CompatibilityStatus.INCOMPATIBLE,
            "major contract version mismatch",
        )

    if (provided_version.minor, provided_version.patch) < (
        required_version.minor,
        required_version.patch,
    ):
        return CompatibilityResult(
            CompatibilityStatus.INCOMPATIBLE,
            "provided contract is older than required",
        )

    return CompatibilityResult(CompatibilityStatus.COMPATIBLE)
