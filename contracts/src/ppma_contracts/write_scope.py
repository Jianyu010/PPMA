"""What PPMA may change inside an app, per target: the owner's write scope (ADR-0037 Amendment).

An app reports the *targets* its writes could reach outside PPMA's own space (for a calendar
connector: each calendar, grouped by account). The owner switches each target on or off; every
target is off until the owner pins it, and learning never changes a pinned value. The app reads
the result with its own token and refuses writes to a target that is not on. Only the owner may
set a target; an app may only report and read its own targets.
"""

from pydantic import Field

from ppma_contracts.base import AppId, ContractModel, NonEmptyStr, UtcDatetime


class WriteTargetInfo(ContractModel):
    """One target an app reports: where a write could land."""

    id: str = Field(
        pattern=r"^[A-Za-z0-9._:@+-]{1,128}$",
        description="The app's stable identifier for it; path-safe, since the owner's route "
        "carries it as one segment.",
    )
    title: NonEmptyStr = Field(max_length=200, description="The name the owner reads.")
    group: str | None = Field(
        default=None,
        max_length=200,
        description="What it belongs to, such as the account a calendar is synced from.",
    )


class WriteTargetsReport(ContractModel):
    """Body of ``PUT /v0/spaces/{space}/write-scope/{app}/targets``: the app's full list."""

    targets: list[WriteTargetInfo] = Field(default_factory=list, max_length=500)


class WriteTarget(WriteTargetInfo):
    """A reported target and whether the owner allows PPMA to change items in it."""

    allowed: bool = Field(default=False, description="Off unless the owner switched it on.")
    pinned: bool = Field(default=False, description="True once the owner has set it.")
    set_at: UtcDatetime | None = None


class AppWriteScope(ContractModel):
    """One app's targets in a space."""

    app: AppId
    targets: list[WriteTarget] = Field(default_factory=list)


class WriteScope(ContractModel):
    """``GET /v0/spaces/{space}/write-scope``: the owner sees every app, an app only its own."""

    space: str
    apps: list[AppWriteScope] = Field(default_factory=list)


class WriteTargetRequest(ContractModel):
    """Body of ``PUT /v0/spaces/{space}/write-scope/{app}/targets/{target}`` (owner only)."""

    allowed: bool = Field(description="``true``: PPMA may change items in the target.")
