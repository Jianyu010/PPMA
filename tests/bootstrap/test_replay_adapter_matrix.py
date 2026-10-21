"""Offline replay acceptance: every configured HA engine uses one cassette wrapper (#158).

Replay must not construct an engine, probe a CLI sandbox or contact a provider.
A real cassette record is written first; this is not a stubbed ReplayAgent lookup.
"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.bootstrap import wiring
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent, ask_request_key, s1_request_key
from ppma.hyper_agent.adapters.replay.cassette import (
    AskPayload,
    AskRecord,
    CassetteStore,
    ProvenancePayload,
    ReplayMiss,
    UsagePayload,
)
from ppma.hyper_agent.ports import AskRequest, TextShape

RECORDED_AT = datetime(2026, 10, 20, 8, 0, tzinfo=UTC)


def _request() -> AskRequest:
    return AskRequest(
        task="ingest.gate",
        instructions="Assess a fixture",
        question="What is the outcome?",
        shape=TextShape(),
        sensitivity=frozenset({"health"}),
    )


def _record_fixture(path: Path, request: AskRequest, *, key: str | None = None) -> None:
    store = CassetteStore.open(path, mode="record")
    record = AskRecord(
        key=key if key is not None else ask_request_key(request),
        task=request.task,
        response=AskPayload(
            text="recorded fixture",
            calibrated=False,
            usage=UsagePayload(input_tokens=3, output_tokens=2),
            provenance=ProvenancePayload(
                adapter="recorded-engine", model="engine-v1", at=RECORDED_AT
            ),
            calls=1,
        ),
    )
    asyncio.run(store.put(record))


def _forbid_engine(*args: object, **kwargs: object) -> object:
    raise AssertionError("replay attempted to construct or probe a live engine")


@pytest.mark.parametrize("kind", wiring.AGENTS)
def test_all_agent_kinds_replay_without_engine_egress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Even an unconfigured OpenAI client or unavailable CLI must not run in replay mode."""
    path = tmp_path / "recorded.json"
    request = _request()
    _record_fixture(path, request)

    # Patching at the composition root detects accidentally entering any live branch.
    for name in (
        "FakeAgent",
        "ClaudeCodeAgent",
        "CliAgent",
        "OpenAIAgent",
        "ClearedAgent",
        "check_agent_sandbox",
        "engine_trust",
    ):
        monkeypatch.setattr(wiring, name, _forbid_engine)

    agent = wiring.build_agent(
        kind,
        clock=lambda: RECORDED_AT,
        cassette=CassetteStore.open(path, mode="replay"),
        inference_mode="replay",
        client=None,
    )
    assert isinstance(agent, ReplayAgent)
    assert agent._inner is None, "replay must never retain a live provider or CLI adapter"

    answer = asyncio.run(agent.ask(request))
    assert answer.text == "recorded fixture"
    assert answer.provenance.adapter == "replay:recorded-engine"
    assert answer.provenance.model == "engine-v1"
    assert answer.provenance.at == RECORDED_AT
    assert (answer.usage.input_tokens, answer.usage.output_tokens, answer.calls) == (3, 2, 1)

    # A different question or policy clearance is a hard miss, never a live fallback.
    with pytest.raises(ReplayMiss):
        asyncio.run(agent.ask(replace(request, question="changed")))
    with pytest.raises(ReplayMiss):
        asyncio.run(agent.ask(replace(request, sensitivity=frozenset({"work"}))))


@pytest.mark.parametrize("kind", wiring.AGENTS)
@pytest.mark.parametrize("policy", ["s1", "s2"])
def test_runtime_replay_policy_never_constructs_live_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, policy: str
) -> None:
    request = _request()
    path = tmp_path / "policy.json"
    version = "pinned-engine-revision-1"
    key = s1_request_key(request, engine=kind, version=version) if policy == "s1" else None
    _record_fixture(path, request, key=key)
    for name in (
        "FakeAgent",
        "ClaudeCodeAgent",
        "CliAgent",
        "OpenAIAgent",
        "ClearedAgent",
        "check_agent_sandbox",
        "engine_trust",
    ):
        monkeypatch.setattr(wiring, name, _forbid_engine)
    agent = wiring.build_agent(
        kind,
        clock=lambda: RECORDED_AT,
        cassette=CassetteStore.open(path, mode="replay"),
        inference_mode="replay",
        replay_policy=policy,
        replay_engine_version=version if policy == "s1" else None,
    )
    assert isinstance(agent, ReplayAgent)
    assert agent._inner is None
    answer = asyncio.run(agent.ask(request))
    assert answer.text == "recorded fixture"
    assert answer.provenance.adapter == "replay:recorded-engine"
    assert answer.provenance.at == RECORDED_AT
    with pytest.raises(ReplayMiss):
        asyncio.run(agent.ask(replace(request, question="changed")))
    if policy == "s1":
        with pytest.raises(ReplayMiss):
            asyncio.run(
                wiring.build_agent(
                    kind,
                    clock=lambda: RECORDED_AT,
                    cassette=CassetteStore.open(path, mode="replay"),
                    inference_mode="replay",
                    replay_policy="s1",
                    replay_engine_version="pinned-engine-revision-2",
                ).ask(request)
            )
        with pytest.raises(ReplayMiss):
            asyncio.run(
                wiring.build_agent(
                    kind,
                    clock=lambda: RECORDED_AT,
                    cassette=CassetteStore.open(path, mode="replay"),
                    inference_mode="replay",
                    replay_policy="s2",
                ).ask(request)
            )


def test_s1_requires_pinned_version_before_engine_setup(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="pinned replay_engine_version"):
        wiring.build_agent(
            "openai",
            clock=lambda: RECORDED_AT,
            cassette=CassetteStore.open(tmp_path / "unused.json", mode="replay"),
            inference_mode="replay",
            replay_policy="s1",
        )
    with pytest.raises(ValueError, match="replay_policy must"):
        wiring.build_agent("fake", clock=lambda: RECORDED_AT, replay_policy="unknown")


@pytest.mark.parametrize("policy", ["s1", "s2"])
def test_empty_cassette_records_under_selected_policy_and_replays(
    tmp_path: Path, policy: str
) -> None:
    """F1: empty CassetteStore is falsy, but S1 recording must remain S1."""
    path = tmp_path / "roundtrip.json"
    request = _request()
    store = CassetteStore.open(path, mode="record")
    assert len(store) == 0
    version = "pinned-revision-1" if policy == "s1" else None
    recorder = wiring.build_agent(
        "fake",
        clock=lambda: RECORDED_AT,
        cassette=store,
        inference_mode="record",
        replay_policy=policy,
        replay_engine_version=version,
    )
    recorded = asyncio.run(recorder.ask(request))
    assert recorded.provenance.adapter == "record:fake"
    if policy == "s1":
        assert version is not None
        assert store.get("ask", s1_request_key(request, engine="fake", version=version))
        assert store.get("ask", ask_request_key(request)) is None
    replayer = wiring.build_agent(
        "fake",
        clock=lambda: RECORDED_AT,
        cassette=CassetteStore.open(path, mode="replay"),
        inference_mode="replay",
        replay_policy=policy,
        replay_engine_version=version,
    )
    assert isinstance(replayer, ReplayAgent)
    assert replayer._inner is None
    replayed = asyncio.run(replayer.ask(request))
    assert replayed.text == recorded.text
    assert replayed.provenance.adapter == "replay:fake"
    assert replayed.provenance.at == recorded.provenance.at


@pytest.mark.parametrize("agent_kind", ["configured", "handed-in"])
def test_build_rejects_unstable_s1_agent_identity(tmp_path: Path, agent_kind: str) -> None:
    """F2: configured or injected engines must not silently take an S2 key."""
    from ppma.bootstrap import build
    from ppma.hyper_agent.adapters.agents.fake import FakeAgent

    with pytest.raises(ValueError, match="statically selected agent"):
        build(
            "default",
            agent="configured" if agent_kind == "configured" else "fake",
            agent_instance=FakeAgent() if agent_kind == "handed-in" else None,
            inference="replay",
            cassette=tmp_path / "unused.json",
            replay_policy="s1",
            replay_engine_version="pinned-revision-1",
        )


def test_build_rejects_invalid_or_inert_s1_policy(tmp_path: Path) -> None:
    from ppma.bootstrap import build

    with pytest.raises(ValueError, match="replay_policy must"):
        build("fake", replay_policy="invalid")
    with pytest.raises(ValueError, match="record or replay"):
        build("fake", replay_policy="s1", replay_engine_version="pinned")
    with pytest.raises(ValueError, match="pinned replay_engine_version"):
        build(
            "fake",
            inference="replay",
            cassette=tmp_path / "unused.json",
            replay_policy="s1",
        )
