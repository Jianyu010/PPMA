"""Capability handshake for runtime APP admission."""

from dataclasses import dataclass

from .contract_admission import AdmissionResult, admit_capabilities


@dataclass(frozen=True)
class HandshakeRequest:
    app: str
    provided_capabilities: set[str]
    required_capabilities: set[str]


@dataclass(frozen=True)
class HandshakeResponse:
    accepted: bool
    reason: str | None = None


def negotiate(request: HandshakeRequest) -> HandshakeResponse:
    result: AdmissionResult = admit_capabilities(
        request.provided_capabilities,
        request.required_capabilities,
    )
    return HandshakeResponse(
        accepted=result.accepted,
        reason=result.reason,
    )
