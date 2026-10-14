"""Capability handshake for runtime APP admission.

The runtime boundary is intentionally fail-closed: an APP must prove that
its advertised capabilities satisfy the consumer requirements before it is
accepted into the active runtime.
"""

from dataclasses import dataclass
from enum import StrEnum

from .contract_admission import AdmissionResult, admit_capabilities


class HandshakeStatus(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"


@dataclass(frozen=True)
class HandshakeRequest:
    app: str
    provided_capabilities: set[str]
    required_capabilities: set[str]


@dataclass(frozen=True)
class HandshakeResponse:
    status: HandshakeStatus
    reason: str | None = None

    @property
    def accepted(self) -> bool:
        return self.status == HandshakeStatus.ACCEPTED


def negotiate(request: HandshakeRequest) -> HandshakeResponse:
    """Negotiate runtime capability compatibility."""
    result: AdmissionResult = admit_capabilities(
        request.provided_capabilities,
        request.required_capabilities,
    )
    return HandshakeResponse(
        status=(
            HandshakeStatus.ACCEPTED
            if result.accepted
            else HandshakeStatus.REJECTED
        ),
        reason=result.reason,
    )
