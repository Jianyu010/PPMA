"""Runtime admission checks for APP capability compatibility.

This module intentionally validates existing manifests/capabilities instead of
creating a second contract registry.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AdmissionResult:
    accepted: bool
    reason: str | None = None


def validate_capabilities(
    provided: dict[str, str],
    required: list[str],
) -> AdmissionResult:
    """Fail closed when a runtime capability is unavailable."""

    for capability in required:
        if capability not in provided:
            return AdmissionResult(
                accepted=False,
                reason=f"missing capability: {capability}",
            )

    return AdmissionResult(accepted=True)
