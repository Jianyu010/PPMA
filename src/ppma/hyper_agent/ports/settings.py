"""Internal runtime-engine settings port; not part of the published north contract."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

Slot = Literal["main", "system1"]
Kind = Literal["openai", "claude-code", "codex", "opencode"]


class EngineUpdate(BaseModel):
    """Settings supplied by a local setup UI; an omitted key preserves the old key."""

    model_config = ConfigDict(extra="forbid")

    kind: Kind | None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = Field(default=None, repr=False)
    clear_api_key: bool = False
    allow_insecure_http: bool = False


class EngineView(BaseModel):
    """Safe settings and connection status, with no credentials or prompts."""

    slot: Slot
    kind: Kind | None
    base_url: str | None = None
    model: str | None = None
    allow_insecure_http: bool = False
    has_api_key: bool = False
    status: Literal["not_configured", "untested", "works", "failing"]
    detail: str | None = None


class EngineSettings(Protocol):
    """Only the operations the local settings HTTP router needs."""

    def views(self) -> list[EngineView]: ...

    def update(self, slot: Slot, change: EngineUpdate) -> EngineView: ...

    async def test(self, slot: Slot) -> EngineView: ...

    async def refresh_health(self) -> list[EngineView]: ...
