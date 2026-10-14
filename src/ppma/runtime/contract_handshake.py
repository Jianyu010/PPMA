"""Fail-closed capability and optional explicit contract-version handshake.

Version checks use separate, trusted contract version inputs. An APP's
manifest release version is not a substitute for its wire contract version.
"""

from dataclasses import dataclass
from enum import StrEnum

from .contract_admission import admit_capabilities
from .contract_compatibility import CompatibilityStatus, check_contract_compatibility
from .migration_registry import MigrationRegistry


class HandshakeStatus(StrEnum):
    """Admission outcome."""

    ACCEPTED = "accepted"
    REJECTED = "rejected"


@dataclass(frozen=True)
class HandshakeRequest:
    """Required capabilities and, optionally, both explicit contract versions."""

    app: str
    provided_capabilities: set[str]
    required_capabilities: set[str]
    required_contract_version: str | None = None
    provided_contract_version: str | None = None


@dataclass(frozen=True)
class HandshakeResponse:
    """Stable response retaining the older accepted boolean accessor."""

    status: HandshakeStatus
    reason: str | None = None

    @property
    def accepted(self) -> bool:
        """Preserve the pre-versioned caller API."""
        return self.status == HandshakeStatus.ACCEPTED


def negotiate(
    request: HandshakeRequest,
    *,
    migrations: MigrationRegistry | None = None,
) -> HandshakeResponse:
    """Validate capability presence, then an explicitly supplied version pair.

    Absence of *both* version fields retains the legacy capability-only
    handshake. Supplying just one is rejected; no version is ever guessed.
    A breaking transition needs a trusted registry approval for the exact
    pair, representing a validated, deployed adapter.
    """
    if not request.app.strip():
        return HandshakeResponse(HandshakeStatus.REJECTED, "missing APP identity")

    admission = admit_capabilities(
        request.provided_capabilities, request.required_capabilities
    )
    if not admission.accepted:
        return HandshakeResponse(HandshakeStatus.REJECTED, admission.reason)

    required = request.required_contract_version
    provided = request.provided_contract_version
    if (required is None) != (provided is None):
        return HandshakeResponse(
            HandshakeStatus.REJECTED, "both contract versions must be supplied"
        )

    if required is not None and provided is not None:
        result = check_contract_compatibility(
            required, provided, migrations=migrations
        )
        if result.status != CompatibilityStatus.COMPATIBLE:
            return HandshakeResponse(HandshakeStatus.REJECTED, result.reason)

    return HandshakeResponse(HandshakeStatus.ACCEPTED)
