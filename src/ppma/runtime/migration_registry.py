"""Trusted runtime registry for explicitly reviewed version adapters.

This registry is server-side configuration, not a public contract or an
APP-supplied claim. A migration is eligible only when the operator has
deployed and verified an adapter for the exact consumer/provider version pair.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from ppma.runtime.contract_compatibility import ContractVersion


@dataclass(frozen=True)
class MigrationApproval:
    """Evidence for one exact version pair and an already-deployed adapter."""

    required: str
    provided: str
    adapter_id: str
    verified: bool = False

    def __post_init__(self) -> None:
        ContractVersion.parse(self.required)
        ContractVersion.parse(self.provided)
        if not self.adapter_id.strip():
            raise ValueError("migration adapter_id must be nonempty")


class MigrationRegistry:
    """Explicit, deny-by-default approvals for deployed translation adapters."""

    def __init__(self, approvals: Iterable[MigrationApproval] = ()) -> None:
        self._approvals = frozenset(approvals)

    def allows(self, required: str, provided: str) -> bool:
        """Permit only a verified exact-pair approval; never infer a range."""
        return any(
            approval.required == required
            and approval.provided == provided
            and approval.verified
            for approval in self._approvals
        )
