"""Runtime contract compatibility primitives."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class CompatibilityStatus(StrEnum):
    COMPATIBLE = "compatible"
    INCOMPATIBLE = "incompatible"


@dataclass(frozen=True)
class CapabilityRequirement:
    name: str
    minimum_version: str


@dataclass(frozen=True)
class CompatibilityResult:
    status: CompatibilityStatus
    reason: str | None = None
