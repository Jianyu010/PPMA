"""Tests for the record/replay harness adapter in ``ppma.hyper_agent.adapters.harnesses.replay``."""

import asyncio
import base64
import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.harnesses.fake import FakeHarness
from ppma.hyper_agent.adapters.harnesses.replay import ReplayHarness
from ppma.hyper_agent.adapters.replay.cassette import (
    ArtifactPayload,
    CassetteError,
    CassetteStore,
    HarnessPayload,
    HarnessRecord,
    ProvenancePayload,
    ReplayMiss,
    UsagePayload,
)
from ppma.hyper_agent.ports import (
    Artifact,
    Budget,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    ModelProvenance,
    Usage,
)

FIXED_TIME = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _envelope(
    workspace: Path,
    *,
    dispatch_id: str = "dispatch-1",
    max_wall_seconds: int = 60,
    deadline: datetime | None = None,
) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id=dispatch_id,
        goal="Write a summary",
        completion_criteria=("crit-a",),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=max_wall_seconds),
        deadline=deadline,
        stop_conditions=(),
        workspace=workspace,
    )


def _artifact_payload(path: str, content: bytes) -> ArtifactPayload:
    return ArtifactPayload(
        path=path,
        mime_type="text/markdown",
        description="d",
        sha256=hashlib.sha256(content).hexdigest(),
        content_b64=base64.b64encode(content).decode("ascii"),
    )


def _harness_record(
    key: str,
    *,
    dispatch_id: str = "orig",
    outcome: str = "completed",
    artifacts: tuple[ArtifactPayload, ...] = (),
) -> HarnessRecord:
    return HarnessRecord(
        key=key,
        task="Write a summary",
        response=HarnessPayload(
            dispatch_id=dispatch_id,
            outcome=outcome,
            report="recorded report",
            evidence=("stmt-1",),
            artifacts=list(artifacts),
            log="log",
            proposed_delta={"key": "value"},
            usage=UsagePayload(input_tokens=3, output_tokens=4, cost_usd=0.02),
            provenance=ProvenancePayload(
                adapter="claude_code", model="opus", at=FIXED_TIME, request_id="req-1"
            ),
        ),
    )


class _SentinelHarness:
    @property
    def name(self) -> str:
        return "sentinel"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        raise AssertionError("replay must not call the inner harness")


class _MissingArtifactHarness:
    @property
    def name(self) -> str:
        return "missing"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="x",
            evidence=(),
            artifacts=(Artifact(path=Path("nope.md"), mime_type=None, description=""),),
            log="",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(adapter="missing", model=None, at=FIXED_TIME),
        )


class _AbsoluteArtifactHarness:
    @property
    def name(self) -> str:
        return "absolute"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="x",
            evidence=(),
            artifacts=(Artifact(path=Path("/tmp/escape.md"), mime_type=None, description=""),),
            log="",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(adapter="absolute", model=None, at=FIXED_TIME),
        )


def test_harness_name_is_replay() -> None:
    assert ReplayHarness(
        CassetteStore.open(Path("/tmp/does-not-matter.json"), mode="replay")
    ).name == ("replay")


def test_harness_record_delegates_and_persists(tmp_path: Path) -> None:
    path = tmp_path / "harness.json"
    cassette = CassetteStore.open(path, mode="record")
    workspace = tmp_path / "ws"
    wrapper = ReplayHarness(cassette, inner=FakeHarness(clock=_fixed_clock))
    result = asyncio.run(wrapper.run(_envelope(workspace)))
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.report.startswith("# Write a summary")
    assert path.exists()


def test_harness_replay_materializes_artifacts_into_fresh_workspace(tmp_path: Path) -> None:
    path = tmp_path / "harness.json"
    record_ws = tmp_path / "record-ws"
    asyncio.run(
        ReplayHarness(
            CassetteStore.open(path, mode="record"), inner=FakeHarness(clock=_fixed_clock)
        ).run(_envelope(record_ws, dispatch_id="old-id"))
    )

    replay_ws = tmp_path / "replay-ws"
    result = asyncio.run(
        ReplayHarness(CassetteStore.open(path, mode="replay")).run(
            _envelope(replay_ws, dispatch_id="new-id")
        )
    )
    assert result.dispatch_id == "new-id"
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.report.startswith("# Write a summary")
    artifact = result.artifacts[0]
    assert artifact.path == Path("report.md")
    written = replay_ws / "report.md"
    assert written.read_text(encoding="utf-8") == result.report
    assert result.provenance.adapter == "replay:fake"
    assert result.usage.input_tokens == 0


def test_harness_replay_miss_raises(tmp_path: Path) -> None:
    wrapper = ReplayHarness(CassetteStore.open(tmp_path / "c.json", mode="replay"))
    with pytest.raises(ReplayMiss):
        asyncio.run(wrapper.run(_envelope(tmp_path / "ws")))


def test_harness_replay_never_calls_inner(tmp_path: Path) -> None:
    path = tmp_path / "harness.json"
    seed = CassetteStore.open(path, mode="record")
    asyncio.run(seed.put(_harness_record("fixed", artifacts=(_artifact_payload("a.md", b"hi"),))))
    wrapper = ReplayHarness(
        CassetteStore.open(path, mode="replay"),
        inner=_SentinelHarness(),
        key=lambda envelope: "fixed",
    )
    result = asyncio.run(wrapper.run(_envelope(tmp_path / "ws")))
    assert result.dispatch_id == "dispatch-1"
    assert result.evidence == ("stmt-1",)
    assert result.proposed_delta == {"key": "value"}
    assert result.usage.cost_usd == 0.02


def test_harness_record_missing_artifact_raises(tmp_path: Path) -> None:
    wrapper = ReplayHarness(
        CassetteStore.open(tmp_path / "c.json", mode="record"), inner=_MissingArtifactHarness()
    )
    with pytest.raises(CassetteError, match="artifact"):
        asyncio.run(wrapper.run(_envelope(tmp_path / "ws")))


def test_harness_record_absolute_artifact_raises(tmp_path: Path) -> None:
    wrapper = ReplayHarness(
        CassetteStore.open(tmp_path / "c.json", mode="record"), inner=_AbsoluteArtifactHarness()
    )
    with pytest.raises(CassetteError):
        asyncio.run(wrapper.run(_envelope(tmp_path / "ws")))


def test_harness_replay_absolute_path_rejected(tmp_path: Path) -> None:
    path = tmp_path / "harness.json"
    seed = CassetteStore.open(path, mode="record")
    asyncio.run(
        seed.put(
            _harness_record("fixed", artifacts=(_artifact_payload("/tmp/escape.md", b"evil"),))
        )
    )
    wrapper = ReplayHarness(CassetteStore.open(path, mode="replay"), key=lambda envelope: "fixed")
    with pytest.raises(CassetteError):
        asyncio.run(wrapper.run(_envelope(tmp_path / "ws")))
    assert not Path("/tmp/escape.md").exists()


def test_harness_replay_dotdot_path_rejected(tmp_path: Path) -> None:
    path = tmp_path / "harness.json"
    seed = CassetteStore.open(path, mode="record")
    asyncio.run(
        seed.put(_harness_record("fixed", artifacts=(_artifact_payload("../escape.md", b"evil"),)))
    )
    wrapper = ReplayHarness(CassetteStore.open(path, mode="replay"), key=lambda envelope: "fixed")
    with pytest.raises(CassetteError):
        asyncio.run(wrapper.run(_envelope(tmp_path / "ws")))


def test_harness_replay_hash_mismatch_rejected(tmp_path: Path) -> None:
    path = tmp_path / "harness.json"
    seed = CassetteStore.open(path, mode="record")
    good = _artifact_payload("a.md", b"real")
    bad = good.model_copy(update={"content_b64": base64.b64encode(b"tampered").decode("ascii")})
    asyncio.run(seed.put(_harness_record("fixed", artifacts=(bad,))))
    wrapper = ReplayHarness(CassetteStore.open(path, mode="replay"), key=lambda envelope: "fixed")
    with pytest.raises(CassetteError, match="sha256"):
        asyncio.run(wrapper.run(_envelope(tmp_path / "ws")))


def test_harness_replay_rejects_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "link").symlink_to(outside, target_is_directory=True)

    path = tmp_path / "harness.json"
    seed = CassetteStore.open(path, mode="record")
    asyncio.run(
        seed.put(_harness_record("fixed", artifacts=(_artifact_payload("link/evil.md", b"evil"),)))
    )
    wrapper = ReplayHarness(CassetteStore.open(path, mode="replay"), key=lambda envelope: "fixed")
    with pytest.raises(CassetteError):
        asyncio.run(wrapper.run(_envelope(workspace)))
    assert not (outside / "evil.md").exists()


def test_harness_non_positive_budget_times_out_without_cassette(tmp_path: Path) -> None:
    wrapper = ReplayHarness(CassetteStore.open(tmp_path / "c.json", mode="replay"))
    result = asyncio.run(wrapper.run(_envelope(tmp_path / "ws", max_wall_seconds=0)))
    assert result.outcome is DispatchOutcome.TIMED_OUT


def test_harness_past_deadline_times_out_without_cassette(tmp_path: Path) -> None:
    wrapper = ReplayHarness(
        CassetteStore.open(tmp_path / "c.json", mode="replay"), clock=_fixed_clock
    )
    result = asyncio.run(wrapper.run(_envelope(tmp_path / "ws", deadline=FIXED_TIME)))
    assert result.outcome is DispatchOutcome.TIMED_OUT


def test_harness_replay_result_is_a_proposal(tmp_path: Path) -> None:
    path = tmp_path / "harness.json"
    seed = CassetteStore.open(path, mode="record")
    asyncio.run(seed.put(_harness_record("fixed", artifacts=(_artifact_payload("a.md", b"hi"),))))
    wrapper = ReplayHarness(CassetteStore.open(path, mode="replay"), key=lambda envelope: "fixed")
    result = asyncio.run(wrapper.run(_envelope(tmp_path / "ws")))
    assert isinstance(result, DispatchResult)
    assert all(not artifact.path.is_absolute() for artifact in result.artifacts)
