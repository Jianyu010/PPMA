"""Who may take open work: the owner's ``take_open`` per app (docs/contract.md §8, ADR-0039).

``take_open`` is ``true`` (teammate, the default) when PPMA may claim work nobody holds in the
app, and ``false`` (delegate) when PPMA works on the app's work only once the user handed it
over. The owner pins it per app in a space; learning never changes a pinned value. Every route
here is the owner's (ADR-0030).
"""

from pydantic import Field

from ppma_contracts.base import AppId, ContractModel, UtcDatetime
from ppma_contracts.manifest import ActsAs


class TakeOpenRequest(ContractModel):
    """Body of ``PUT /v0/spaces/{space}/holding/{app}``."""

    take_open: bool = Field(
        description="``true``: PPMA may claim work nobody holds (teammate); ``false``: only "
        "work the user handed over (delegate)."
    )


class TakeOpenSetting(ContractModel):
    """One app's policy in a space: pinned by the owner, or the default."""

    app: AppId
    take_open: bool
    pinned: bool = Field(description="The owner set it; otherwise it is the default.")
    set_at: UtcDatetime | None = None
    acts_as: ActsAs | None = Field(
        default=None,
        description="How PPMA's writes appear in the app (its manifest), shown to the owner.",
    )


class HoldingPolicy(ContractModel):
    """``GET /v0/spaces/{space}/holding``: every registered app's policy, and the default."""

    space: str
    default_take_open: bool = True
    apps: list[TakeOpenSetting] = Field(default_factory=list)
