"""Runtime contract admission helpers.

Runtime validates APP compatibility before activation. It does not mutate
contracts; it only accepts or rejects an APP registration.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class AdmissionResult:
    accepted: bool
    reason: str | None = None


def admit_capabilities(
    provided: set[str], required: set[str]
) -> AdmissionResult:
    """Fail closed when an APP does not provide required capabilities."""
    missing = sorted(required - provided)
    if missing:
        return AdmissionResult(
            accepted=False,
            reason=f"missing capability: {','.join(missing)}",
        )
    return AdmissionResult(accepted=True)
