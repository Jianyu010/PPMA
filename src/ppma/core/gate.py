"""Decision & output gate: what Deliberation may accept (ARCHITECTURE.md §2, 02).

Outgoing commands are checked against the target app's manifest (stored globally in the reserved
space) and against the contract's standard command types. Dispatch results are proposals
(AGENTS.md invariant 4): only a completed dispatch whose artifact paths stay inside the workspace is
accepted. A command whose deadline has already passed when an app could first see it is never
issued (ADR-0011: an expired command can only ever be answered ``expired``).
"""

from collections.abc import Sequence
from datetime import datetime

from pydantic import ValidationError

from ppma.core import records
from ppma.core.decisions import CommandDraft
from ppma.hyper_agent.ports.harness import DispatchOutcome, DispatchResult
from ppma.storage.ports.read import StateReader
from ppma_contracts.base import RESERVED_NAMESPACES
from ppma_contracts.envelope import Kind
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import STANDARD_TYPES


class Gate:
    """Validates commands and dispatch proposals against the contract and stored manifests."""

    def __init__(self, state: StateReader) -> None:
        self._state = state

    async def check_commands(self, space: str, commands: Sequence[CommandDraft]) -> list[str]:
        reasons: list[str] = []
        for command in commands:
            reasons.extend(await self._check_command(command))
        return reasons

    async def _check_command(self, command: CommandDraft) -> list[str]:
        manifest = await self._state.get(records.SYSTEM_SPACE, records.manifest_key(command.target))
        if manifest is None:
            return [f"no manifest for app '{command.target}'"]
        entry = STANDARD_TYPES.get(command.type)
        if entry is not None and entry.kind is Kind.COMMAND:
            try:
                entry.payload_model.model_validate(dict(command.args))
            except ValidationError as exc:
                return [f"invalid args for {command.type}: {exc}"]
            return []
        if command.type.partition(".")[0] in RESERVED_NAMESPACES:
            return [f"reserved type '{command.type}' is not a standard command"]
        app = AppManifest.model_validate(dict(manifest.value))
        # v0 does not JSON-Schema-validate tool args: declaring the tool is enough, and arg shape
        # is the app's concern (docs/plans/2026-10-09-phase2-fake-backend.md decision 5).
        if app.tool(command.type) is None:
            return [f"app '{command.target}' does not declare tool '{command.type}'"]
        return []

    @staticmethod
    def expired(commands: Sequence[CommandDraft], at: datetime) -> list[str | None]:
        """Per command, why it is already past its deadline at ``at`` (``None`` if it is not)."""
        return [
            f"{command.type} for {command.target} expired at {command.expires_at.isoformat()}"
            f" (now {at.isoformat()})"
            if command.expires_at is not None and command.expires_at <= at
            else None
            for command in commands
        ]

    def review_dispatch(self, result: DispatchResult) -> list[str]:
        reasons: list[str] = []
        if result.outcome is not DispatchOutcome.COMPLETED:
            reasons.append(f"dispatch outcome is {result.outcome.value}, expected completed")
        for artifact in result.artifacts:
            if artifact.path.is_absolute():
                reasons.append(f"artifact path is absolute: {artifact.path}")
            elif ".." in artifact.path.parts:
                reasons.append(f"artifact path escapes the workspace: {artifact.path}")
        return reasons
