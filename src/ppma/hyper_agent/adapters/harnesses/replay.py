"""Record/replay wrapper for the agent-harness port (Route A fallback ladder rung 2).

``ReplayHarness`` implements the HyperAgent ``Harness`` port. In ``record`` mode it delegates to a
supplied inner harness and stores the staged result (report, evidence, artifacts with a
deterministic content ref, usage and provenance). In ``replay`` mode it answers from the cassette
and **never** runs the inner harness or any external effect: it only writes recorded artifact bytes
into the current envelope workspace, rebinds the recorded ``dispatch_id`` to the current one, and
returns the real ``DispatchResult`` — still a PROPOSAL the Epistemic Core reviews (AGENTS.md
invariant 4).

The envelope's budget and deadline are enforced before the cassette is read, and artifacts are
written only through safe relative paths inside the workspace (no absolute paths, no ``..``, no
symlink traversal). Content is verified against its recorded sha256.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ppma.hyper_agent.adapters.replay.cassette import (
    ArtifactPayload,
    CassetteError,
    CassetteStore,
    HarnessPayload,
    HarnessRecord,
    ReplayMiss,
    provenance_from_payload,
    provenance_payload,
    request_key,
    usage_from_payload,
    usage_payload,
)
from ppma.hyper_agent.ports import (
    Artifact,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    ModelProvenance,
    Usage,
)

if TYPE_CHECKING:
    from ppma.hyper_agent.ports import Harness


def _utcnow() -> datetime:
    return datetime.now(UTC)


_logger = logging.getLogger(__name__)


def _miss(message: str) -> ReplayMiss:
    """Log a replay miss loudly (never a secret) and return the error to raise."""
    _logger.error("replay miss: task=dispatch.run")
    return ReplayMiss(message)


def harness_request_key(envelope: DispatchEnvelope) -> str:
    """Semantic key for ``Harness.run``: goal, criteria, context, tool scope, stop conditions.

    Runtime bindings a take regenerates — ``dispatch_id``, ``workspace``, ``budget`` and
    ``deadline`` — are deliberately excluded: the recorded dispatch id is rebound to the current
    envelope and the budget/deadline are enforced before the cassette is consulted. A caller whose
    pipeline varies other fields must pass an explicit ``key`` function.
    """
    return request_key(
        {
            "port": "harness",
            "goal": envelope.goal,
            "completion_criteria": list(envelope.completion_criteria),
            "context": [{"ref": item.ref, "content": item.content} for item in envelope.context],
            "tool_scope": list(envelope.tool_scope),
            "stop_conditions": list(envelope.stop_conditions),
        }
    )


def _safe_relative(path: Path) -> Path:
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise CassetteError(f"artifact path must be a safe relative path: {path}")
    return path


def _guard_components(workspace: Path, relative: Path, *, parents_only: bool) -> None:
    root = workspace.resolve()
    current = workspace
    parts = relative.parts[:-1] if parents_only else relative.parts
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise CassetteError(f"artifact path traverses a symlink: {relative}")
        if current.exists() and not current.resolve().is_relative_to(root):
            raise CassetteError(f"artifact path escapes the workspace: {relative}")


def _read_artifact(workspace: Path, path: Path) -> bytes:
    relative = _safe_relative(path)
    _guard_components(workspace, relative, parents_only=False)
    source = workspace / relative
    if not source.is_file():
        raise CassetteError(f"artifact file is missing: {relative}")
    return source.read_bytes()


def _write_artifact(workspace: Path, relative: Path, data: bytes) -> None:
    _guard_components(workspace, relative, parents_only=True)
    destination = workspace / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    root = workspace.resolve()
    if destination.is_symlink() or not destination.resolve().is_relative_to(root):
        raise CassetteError(f"artifact path escapes the workspace: {relative}")
    destination.write_bytes(data)


def _capture(envelope: DispatchEnvelope, result: DispatchResult) -> HarnessPayload:
    artifacts: list[ArtifactPayload] = []
    for artifact in result.artifacts:
        data = _read_artifact(envelope.workspace, artifact.path)
        artifacts.append(
            ArtifactPayload(
                path=str(artifact.path),
                mime_type=artifact.mime_type,
                description=artifact.description,
                sha256=hashlib.sha256(data).hexdigest(),
                content_b64=base64.b64encode(data).decode("ascii"),
            )
        )
    return HarnessPayload(
        dispatch_id=result.dispatch_id,
        outcome=result.outcome.value,
        report=result.report,
        evidence=list(result.evidence),
        artifacts=artifacts,
        log=result.log,
        proposed_delta=dict(result.proposed_delta) if result.proposed_delta is not None else None,
        usage=usage_payload(result.usage),
        provenance=provenance_payload(result.provenance),
    )


def _materialize(envelope: DispatchEnvelope, payload: HarnessPayload) -> DispatchResult:
    artifacts: list[Artifact] = []
    for artifact in payload.artifacts:
        data = base64.b64decode(artifact.content_b64, validate=True)
        if hashlib.sha256(data).hexdigest() != artifact.sha256:
            raise CassetteError(
                f"artifact {artifact.path!r} content does not match its recorded sha256"
            )
        relative = _safe_relative(Path(artifact.path))
        _write_artifact(envelope.workspace, relative, data)
        artifacts.append(
            Artifact(path=relative, mime_type=artifact.mime_type, description=artifact.description)
        )
    return DispatchResult(
        dispatch_id=envelope.dispatch_id,
        outcome=DispatchOutcome(payload.outcome),
        report=payload.report,
        evidence=tuple(payload.evidence),
        artifacts=tuple(artifacts),
        log=payload.log,
        proposed_delta=payload.proposed_delta,
        usage=usage_from_payload(payload.usage),
        provenance=provenance_from_payload(payload.provenance),
    )


def _timed_out(envelope: DispatchEnvelope, adapter: str, at: datetime) -> DispatchResult:
    return DispatchResult(
        dispatch_id=envelope.dispatch_id,
        outcome=DispatchOutcome.TIMED_OUT,
        report="",
        evidence=(),
        artifacts=(),
        log="",
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(adapter=adapter, model=None, at=at),
    )


class ReplayHarness:
    """Record/replay wrapper for the ``Harness`` port."""

    def __init__(
        self,
        cassette: CassetteStore,
        *,
        inner: Harness | None = None,
        key: Callable[[DispatchEnvelope], str] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if cassette.mode == "record" and inner is None:
            raise CassetteError("ReplayHarness in record mode requires an inner harness")
        self._cassette = cassette
        self._inner = inner
        self._key = key if key is not None else harness_request_key
        self._clock = clock if clock is not None else _utcnow

    @property
    def name(self) -> str:
        """The adapter id used for failure provenance (the inner harness is never called)."""
        return "replay"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        now = self._clock()
        if envelope.budget.max_wall_seconds <= 0:
            return _timed_out(envelope, self.name, now)
        if envelope.deadline is not None and (envelope.deadline - now).total_seconds() <= 0:
            return _timed_out(envelope, self.name, now)

        key = self._key(envelope)
        if self._cassette.mode == "record":
            assert self._inner is not None
            result = await self._inner.run(envelope)
            payload = await asyncio.to_thread(_capture, envelope, result)
            await self._cassette.put(HarnessRecord(key=key, task=envelope.goal, response=payload))
            return result

        record = self._cassette.get("harness", key)
        if not isinstance(record, HarnessRecord):
            raise _miss(f"no recorded harness run for goal {envelope.goal!r} (key {key})")
        result = await asyncio.to_thread(_materialize, envelope, record.response)
        from ppma.hyper_agent.ports.calls import ModelCall, report_call

        report_call(ModelCall("dispatch.run", result.usage, replay=True))
        return result


if TYPE_CHECKING:
    _check_harness: Harness = ReplayHarness(CassetteStore(Path("x"), mode="replay"))
