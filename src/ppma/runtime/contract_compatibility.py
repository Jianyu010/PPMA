"""Fail-closed compatibility checks for explicit runtime contract versions.

An APP manifest version identifies an APP release; it is NOT automatically
interpreted as the PPMA wire contract version.
"""

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

_STABLE_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


class CompatibilityStatus(StrEnum):
    """Outcome of a consumer/provider contract compatibility check."""

    COMPATIBLE = "compatible"
    INCOMPATIBLE = "incompatible"
    MIGRATION_REQUIRED = "migration_required"


@dataclass(frozen=True, order=True)
class ContractVersion:
    """A stable, nonnegative MAJOR.MINOR.PATCH version."""

    major: int
    minor: int
    patch: int = 0

    @classmethod
    def parse(cls, value: str) -> "ContractVersion":
        """Reject malformed, prerelease, negative and abbreviated versions."""
        match = _STABLE_VERSION.fullmatch(value)
        if match is None:
            raise ValueError(f"invalid stable contract version: {value!r}")
        return cls(*(int(part) for part in match.groups()))


@dataclass(frozen=True)
class CompatibilityResult:
    """Decision with a diagnostic safe to expose in a registration error."""

    status: CompatibilityStatus
    reason: str = ""


class ApprovedMigrations(Protocol):
    """Trusted server-side proof of an adapter for an exact version pair."""

    def allows(self, required: str, provided: str) -> bool:
        """Return whether a validated adapter covers the exact pair."""
        ...


def check_contract_compatibility(
    required: str,
    provided: str,
    *,
    migrations: ApprovedMigrations | None = None,
) -> CompatibilityResult:
    """Require a compatible version or a validated migration adapter.

    Major changes are breaking. On 0.x, MINOR changes also break. A
    nonbreaking provider must be at least as new as the consumer requirement.
    """
    try:
        need = ContractVersion.parse(required)
        have = ContractVersion.parse(provided)
    except (ValueError, TypeError) as exc:
        return CompatibilityResult(CompatibilityStatus.INCOMPATIBLE, str(exc))

    breaking = (
        need.major != have.major
        or (need.major == 0 and need.minor != have.minor)
    )
    if breaking:
        if migrations is not None and migrations.allows(required, provided):
            return CompatibilityResult(
                CompatibilityStatus.COMPATIBLE,
                "validated migration adapter covers the version pair",
            )
        return CompatibilityResult(
            CompatibilityStatus.INCOMPATIBLE,
            "breaking contract version change requires a validated migration adapter",
        )

    if have < need:
        return CompatibilityResult(
            CompatibilityStatus.INCOMPATIBLE,
            "provided contract is older than required",
        )

    return CompatibilityResult(CompatibilityStatus.COMPATIBLE)
