"""Tests for ``ppma.epistemic.gate``: command and dispatch-proposal validation."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from ppma.epistemic import records
from ppma.epistemic.decisions import CommandDraft
from ppma.epistemic.gate import Gate
from ppma.gateway import Artifact, DispatchOutcome, DispatchResult, ModelProvenance, Usage
from ppma.persistence.read import CommitProvenance, StateRecord
from ppma.persistence.write import CommitResult, StateChange
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect

_NOW = datetime(2026, 10, 9, tzinfo=UTC)


def _provenance() -> CommitProvenance:
    return CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW)


class State:
    """Minimal dict-backed store: StateReader plus a ``commit`` used to seed manifests."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], StateRecord] = {}
        self._versions: dict[str, int] = {}

    async def get(self, space: str, key: str) -> StateRecord | None:
        return self._records.get((space, key))

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        return sorted(
            (
                record
                for (record_space, _), record in self._records.items()
                if record_space == space and record.key.startswith(prefix)
            ),
            key=lambda record: record.key,
        )

    async def version(self, space: str) -> int:
        return self._versions.get(space, 0)

    async def commit(
        self,
        space: str,
        changes: Sequence[StateChange],
        provenance: CommitProvenance,
        *,
        expected_version: int | None = None,
    ) -> CommitResult:
        version = self._versions.get(space, 0) + 1
        written: list[StateRecord] = []
        for change in changes:
            if change.value is None:
                self._records.pop((space, change.key), None)
            else:
                record = StateRecord(
                    space=space,
                    key=change.key,
                    value=change.value,
                    version=version,
                    updated_at=_NOW,
                    provenance=provenance,
                )
                self._records[(space, change.key)] = record
                written.append(record)
        self._versions[space] = version
        return CommitResult(version=version, records=tuple(written))


def _manifest(*, tools: Sequence[ToolDecl] = ()) -> AppManifest:
    return AppManifest(app="notes", version="1.0.0", display_name="Notes", tools=list(tools))


def _tool(name: str) -> ToolDecl:
    return ToolDecl(
        name=name,
        description="a tool",
        input_schema={},
        effect=ToolEffect.CREATE,
        reversible=True,
    )


def _draft(
    *, target: str = "notes", type_: str = "notes.add_note", args: dict[str, object] | None = None
) -> CommandDraft:
    return CommandDraft(
        target=target,
        type=type_,
        args=args or {},
        confidence=0.9,
        calibrated=False,
        rationale="why",
    )


async def _seed(state: State, *, app: str = "notes", manifest: AppManifest | None = None) -> None:
    manifest = manifest or _manifest(tools=[_tool("notes.add_note")])
    await state.commit(
        records.SYSTEM_SPACE,
        [StateChange(key=records.manifest_key(app), value=manifest.model_dump())],
        _provenance(),
    )


def _dispatch_result(
    *,
    outcome: DispatchOutcome = DispatchOutcome.COMPLETED,
    artifacts: Sequence[Artifact] = (),
) -> DispatchResult:
    return DispatchResult(
        dispatch_id="j1",
        outcome=outcome,
        report="report",
        evidence=(),
        artifacts=tuple(artifacts),
        log="",
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(adapter="fake", model=None, at=_NOW),
    )


def test_check_commands_accepts_declared_tool() -> None:
    async def scenario() -> list[str]:
        state = State()
        await _seed(state)
        return await Gate(state).check_commands("space1", [_draft()])

    assert asyncio.run(scenario()) == []


def test_check_commands_accepts_standard_command() -> None:
    async def scenario() -> list[str]:
        state = State()
        await _seed(state)
        draft = _draft(type_="ui.notify", args={"title": "hi", "body": "there"})
        return await Gate(state).check_commands("space1", [draft])

    assert asyncio.run(scenario()) == []


def test_check_commands_rejects_unknown_target() -> None:
    async def scenario() -> list[str]:
        state = State()
        return await Gate(state).check_commands("space1", [_draft(target="ghost")])

    assert asyncio.run(scenario()) == ["no manifest for app 'ghost'"]


def test_check_commands_rejects_unknown_tool() -> None:
    async def scenario() -> list[str]:
        state = State()
        await _seed(state)
        return await Gate(state).check_commands("space1", [_draft(type_="notes.nope")])

    assert asyncio.run(scenario()) == ["app 'notes' does not declare tool 'notes.nope'"]


def test_check_commands_rejects_bad_standard_args() -> None:
    async def scenario() -> list[str]:
        state = State()
        await _seed(state)
        draft = _draft(type_="ui.notify", args={"body": "missing title"})
        return await Gate(state).check_commands("space1", [draft])

    reasons = asyncio.run(scenario())
    assert len(reasons) == 1
    assert reasons[0].startswith("invalid args for ui.notify")


def test_check_commands_rejects_reserved_namespace_type() -> None:
    async def scenario() -> list[str]:
        state = State()
        await _seed(state)
        return await Gate(state).check_commands("space1", [_draft(type_="ppma.teleport")])

    assert asyncio.run(scenario()) == ["reserved type 'ppma.teleport' is not a standard command"]


def test_review_dispatch_accepts_completed_with_relative_artifact() -> None:
    gate = Gate(State())
    result = _dispatch_result(artifacts=[Artifact(Path("report.md"), "text/markdown", "report")])
    assert gate.review_dispatch(result) == []


def test_review_dispatch_rejects_non_completed_outcome() -> None:
    gate = Gate(State())
    result = _dispatch_result(outcome=DispatchOutcome.FAILED)
    assert gate.review_dispatch(result) == ["dispatch outcome is failed, expected completed"]


def test_review_dispatch_rejects_absolute_artifact_path() -> None:
    gate = Gate(State())
    result = _dispatch_result(artifacts=[Artifact(Path("/etc/passwd"), None, "escape")])
    assert gate.review_dispatch(result) == ["artifact path is absolute: /etc/passwd"]


def test_review_dispatch_rejects_parent_artifact_path() -> None:
    gate = Gate(State())
    result = _dispatch_result(artifacts=[Artifact(Path("a/../b.md"), None, "escape")])
    assert gate.review_dispatch(result) == ["artifact path escapes the workspace: a/../b.md"]
