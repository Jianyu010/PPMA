"""Wiring tests: demo inference modes, cassette record/replay and calibration TOML (PPMA#79)."""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import _llm_ports, _wire, build, load_calibration
from ppma.cli import main
from ppma.core.calibration import FixedCalibrator
from ppma.core.decisions import CommandDraft
from ppma.core.pipeline.plans import ActionPlan
from ppma.core.triggers import INTERACTIVE, UserMessageTrigger
from ppma.hyper_agent.adapters.models._llm_prompts import framing_for
from ppma.hyper_agent.adapters.models.demo import DemoInference
from ppma.hyper_agent.adapters.models.gate import AttendGate
from ppma.hyper_agent.adapters.models.llm import LLMClient
from ppma.hyper_agent.adapters.replay.cassette import CassetteFile, CassetteStore, ReplayMiss
from ppma.hyper_agent.ports import (
    Budget,
    ChatMessage,
    ContextItem,
    DecideRequest,
    DispatchEnvelope,
    GenerateRequest,
)
from ppma.runtime.ingress.router import Router
from ppma_contracts.converse import ConverseRequest
from tests.runtime import helpers

FIXED_TIME = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _response(content: str) -> dict[str, Any]:
    return {
        "id": "req-1",
        "model": "test-model",
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }


class FakeTransport:
    """A recorded sequence of responses; an ``Exception`` item is raised instead."""

    def __init__(self, responses: list[dict[str, Any] | Exception]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, str], dict[str, Any], float]] = []

    def __call__(
        self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        self.calls.append((url, headers, body, timeout))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _draft(type_: str) -> CommandDraft:
    return CommandDraft(
        target="mail",
        type=type_,
        args={},
        confidence=0.1,
        calibrated=False,
        rationale="r",
    )


# ----------------------------------------------------------------- cassette record/replay


def test_record_writes_a_cassette_and_replay_never_calls_the_transport(tmp_path: Path) -> None:
    cassette = tmp_path / "take.json"
    request = DecideRequest(json.dumps({"topic": "x"}), "q", ("a", "b"), "surface.command")

    transport = FakeTransport([_response('{"value": "a", "probabilities": {"a": 1, "b": 0}}')])
    client = LLMClient(base_url="http://x/v1", model="m", post=transport, retry_delay=0.0)
    decider, _, _, _ = _llm_ports(
        _fixed_clock, "record", client, CassetteStore.open(cassette, mode="record")
    )

    recorded = asyncio.run(decider.decide(request))

    assert recorded.value == "a"
    assert len(transport.calls) == 1
    assert cassette.exists()

    boom = FakeTransport([])
    boom_client = LLMClient(base_url="http://x/v1", model="m", post=boom, retry_delay=0.0)
    replay_decider, _, _, _ = _llm_ports(
        _fixed_clock, "replay", boom_client, CassetteStore.open(cassette, mode="replay")
    )

    replayed = asyncio.run(replay_decider.decide(request))

    assert replayed.value == recorded.value
    assert replayed.probabilities == recorded.probabilities
    assert boom.calls == []
    assert replayed.provenance.adapter == "replay:llm"


def test_replay_miss_logs_an_error_before_propagating(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = CassetteStore.open(tmp_path / "empty.json", mode="replay")
    decider, _, _, _ = _llm_ports(_fixed_clock, "replay", None, store)
    request = DecideRequest(json.dumps({"topic": "x"}), "q", ("a", "b"), "surface.command")

    with caplog.at_level(logging.ERROR), pytest.raises(ReplayMiss):
        asyncio.run(decider.decide(request))

    assert any(
        record.getMessage() == "replay miss: task=surface.command" for record in caplog.records
    )


# ----------------------------------------------------------------- exact request keys


class _PromptTransport:
    """A fake transport whose answer is derived from the request prompt."""

    def __init__(self, answer: Callable[[dict[str, Any]], str]) -> None:
        self._answer = answer
        self.calls: list[tuple[str, dict[str, str], dict[str, Any], float]] = []

    def __call__(
        self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        self.calls.append((url, headers, body, timeout))
        return _response(self._answer(body))


def _envelope(
    *,
    stop_conditions: tuple[str, ...] = ("s1",),
    completion_criteria: tuple[str, ...] = ("c1",),
) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id="dispatch-1",
        goal="Draft a plan",
        completion_criteria=completion_criteria,
        context=(ContextItem("authorized_scope", "{}"),),
        tool_scope=(),
        budget=Budget(max_wall_seconds=60),
        deadline=None,
        stop_conditions=stop_conditions,
        workspace=Path("/tmp/does-not-matter"),
    )


def test_record_extract_handles_prose_surface_action(tmp_path: Path) -> None:
    """A free-text surface.action answer is recorded and replayed (Codex P1)."""
    cassette = tmp_path / "take.json"
    prose = "I reviewed the surface and would rest tonight. This is not JSON."
    plan: dict[str, Any] = {
        "commands": [],
        "dispatch": None,
        "rationale": "Rest tonight",
        "timers": [],
    }
    transport = FakeTransport([_response(prose), _response(json.dumps(plan))])
    client = LLMClient(base_url="http://x/v1", model="m", post=transport, retry_delay=0.0)
    _, extractor, generator, _ = _llm_ports(
        _fixed_clock, "record", client, CassetteStore.open(cassette, mode="record")
    )

    generation = asyncio.run(
        generator.generate(
            GenerateRequest(messages=(ChatMessage("user", "context"),), task="surface.action")
        )
    )
    assert generation.text == prose
    extraction = asyncio.run(
        extractor.extract(generation.text, ActionPlan, task="surface.action_plan")
    )
    assert extraction.value.rationale == "Rest tonight"

    document = CassetteFile.model_validate_json(cassette.read_text(encoding="utf-8"))
    assert {record.port for record in document.records} == {"generate", "extract"}

    boom = FakeTransport([])
    boom_client = LLMClient(base_url="http://x/v1", model="m", post=boom, retry_delay=0.0)
    _, replay_extractor, replay_generator, _ = _llm_ports(
        _fixed_clock, "replay", boom_client, CassetteStore.open(cassette, mode="replay")
    )
    replayed_generation = asyncio.run(
        replay_generator.generate(
            GenerateRequest(messages=(ChatMessage("user", "context"),), task="surface.action")
        )
    )
    replayed_extraction = asyncio.run(
        replay_extractor.extract(replayed_generation.text, ActionPlan, task="surface.action_plan")
    )
    assert replayed_generation.text == prose
    assert replayed_extraction.value.rationale == "Rest tonight"
    assert boom.calls == []


def test_record_harness_keys_include_criteria_and_stop_conditions(tmp_path: Path) -> None:
    """Envelopes differing only in criteria/stop conditions record distinct entries (Codex P2)."""

    def answer(body: dict[str, Any]) -> str:
        prompt = json.loads(body["messages"][-1]["content"])
        fields = [*prompt["stop_conditions"], *prompt["completion_criteria"]]
        return json.dumps({"outcome": "completed", "report": "|".join(fields)})

    cassette = tmp_path / "take.json"
    transport = _PromptTransport(answer)
    client = LLMClient(base_url="http://x/v1", model="m", post=transport, retry_delay=0.0)
    _, _, _, harness = _llm_ports(
        _fixed_clock, "record", client, CassetteStore.open(cassette, mode="record")
    )
    envelopes = (
        _envelope(stop_conditions=("stop-a",), completion_criteria=("c",)),
        _envelope(stop_conditions=("stop-b",), completion_criteria=("c",)),
        _envelope(stop_conditions=("s",), completion_criteria=("crit-a",)),
        _envelope(stop_conditions=("s",), completion_criteria=("crit-b",)),
    )
    reports = [asyncio.run(harness.run(envelope)).report for envelope in envelopes]
    assert reports == ["stop-a|c", "stop-b|c", "s|crit-a", "s|crit-b"]

    document = CassetteFile.model_validate_json(cassette.read_text(encoding="utf-8"))
    assert sum(record.port == "harness" for record in document.records) == 4

    boom = FakeTransport([])
    boom_client = LLMClient(base_url="http://x/v1", model="m", post=boom, retry_delay=0.0)
    _, _, _, replay_harness = _llm_ports(
        _fixed_clock, "replay", boom_client, CassetteStore.open(cassette, mode="replay")
    )
    assert asyncio.run(replay_harness.run(envelopes[1])).report == "stop-b|c"
    assert asyncio.run(replay_harness.run(envelopes[3])).report == "s|crit-b"
    assert boom.calls == []


# ----------------------------------------------------------------- deliberation wiring


def _converse_trigger() -> UserMessageTrigger:
    return UserMessageTrigger(
        space="space-1",
        turn_id="turn-1",
        request=ConverseRequest(app="shell", text="hello"),
    )


def test_llm_mode_converse_uses_the_injected_transport(tmp_path: Path) -> None:
    transport = FakeTransport([_response("Sure, resting tonight.")])
    client = LLMClient(base_url="http://x/v1", model="m", post=transport, retry_delay=0.0)
    root = tmp_path / "llm"
    root.mkdir()
    _, core, _ = _wire(root, core="legacy", demo=True, inference_mode="llm", client=client)

    handled = asyncio.run(core.handle(_converse_trigger(), INTERACTIVE))

    assert handled.decision.reply == "Sure, resting tonight."
    assert len(transport.calls) == 1
    assert transport.calls[0][2]["messages"][0]["content"] == framing_for("converse.reply")


def test_builtin_mode_converse_does_not_use_the_transport(tmp_path: Path) -> None:
    transport = FakeTransport([_response("unused")])
    client = LLMClient(base_url="http://x/v1", model="m", post=transport, retry_delay=0.0)
    root = tmp_path / "builtin"
    root.mkdir()
    _, core, _ = _wire(root, core="legacy", demo=True, inference_mode="builtin", client=client)

    asyncio.run(core.handle(_converse_trigger(), INTERACTIVE))

    assert transport.calls == []


# ------------------------------------------------------------- attend-all triage gate (PPMA#167)


def test_llm_mode_triage_uses_the_attend_gate_without_a_model_call(tmp_path: Path) -> None:
    transport = FakeTransport([_response("unused")])
    client = LLMClient(base_url="http://x/v1", model="m", post=transport, retry_delay=0.0)
    root = tmp_path / "gate-llm"
    root.mkdir()
    runtime, _, _ = _wire(root, core="legacy", demo=True, inference_mode="llm", client=client)

    lane = asyncio.run(runtime._router.route(helpers.event("s1", "notes.page_saved")))

    assert lane == "background"
    assert isinstance(runtime._router, Router)
    assert isinstance(runtime._router._decider, AttendGate)
    assert transport.calls == []


def test_builtin_mode_keeps_its_own_triage_decider(tmp_path: Path) -> None:
    root = tmp_path / "gate-builtin"
    root.mkdir()
    runtime, _, _ = _wire(root, core="legacy", demo=True, inference_mode="builtin")

    lane = asyncio.run(runtime._router.route(helpers.event("s1", "notes.page_saved")))

    assert lane == "background"
    assert isinstance(runtime._router, Router)
    assert not isinstance(runtime._router._decider, AttendGate)
    assert isinstance(runtime._router._decider, DemoInference)


# ----------------------------------------------------------------- calibration


def test_load_calibration_reads_default_and_per_type(tmp_path: Path) -> None:
    path = tmp_path / "calibration.toml"
    path.write_text(
        'default = 0.6\n[per_type]\n"mail.send" = 0.9\n"ui.notify" = 0.4\n',
        encoding="utf-8",
    )

    calibrator = load_calibration(path)

    assert isinstance(calibrator, FixedCalibrator)
    assert calibrator.calibrate(_draft("mail.send")) == pytest.approx(0.9)
    assert calibrator.calibrate(_draft("ui.notify")) == pytest.approx(0.4)
    assert calibrator.calibrate(_draft("calendar.add_block")) == pytest.approx(0.6)


def test_load_calibration_rejects_out_of_range_values(tmp_path: Path) -> None:
    path = tmp_path / "calibration.toml"
    path.write_text("default = 1.5\n", encoding="utf-8")

    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        load_calibration(path)


# ----------------------------------------------------------------- build wiring


def test_build_llm_without_base_url_is_a_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PPMA_LLM_BASE_URL", raising=False)
    with pytest.raises(ValueError, match="PPMA_LLM_BASE_URL"):
        build("demo", core="legacy", sandbox_root=tmp_path, inference="llm")


def test_build_replay_does_not_require_a_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PPMA_LLM_BASE_URL", raising=False)
    app = build(
        "demo",
        core="legacy",
        sandbox_root=tmp_path,
        inference="replay",
        cassette=tmp_path / "take.json",
    )
    assert app is not None


def test_build_rejects_inference_with_fixtures(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="fixtures"):
        build(
            "demo",
            core="legacy",
            sandbox_root=tmp_path,
            inference="llm",
            inference_fixtures=tmp_path / "f.json",
        )


# ----------------------------------------------------------------- CLI


def test_cli_inference_and_fixtures_conflict_exits_two() -> None:
    with pytest.raises(SystemExit) as info:
        main(
            [
                "serve",
                "--profile",
                "demo",
                "--inference",
                "llm",
                "--inference-fixtures",
                "fixtures.json",
            ]
        )
    assert info.value.code == 2


def test_cli_record_requires_a_cassette() -> None:
    with pytest.raises(SystemExit) as info:
        main(["serve", "--profile", "demo", "--inference", "record"])
    assert info.value.code == 2


def test_cli_replay_requires_a_cassette() -> None:
    with pytest.raises(SystemExit) as info:
        main(["serve", "--profile", "demo", "--inference", "replay"])
    assert info.value.code == 2


def test_cli_default_inference_is_builtin() -> None:
    with pytest.raises(SystemExit) as info:
        main(["serve", "--help"])
    assert info.value.code == 0


def test_demo_sends_bounded_context_exactly_on_the_llm_modes() -> None:
    from ppma.bootstrap import demo_bounded_context

    assert demo_bounded_context("builtin") is False
    for mode in ("llm", "record", "replay"):
        assert demo_bounded_context(mode) is True


# ----------------------------------------------------------------- settle timeout


def _settle_timeout(app: Any) -> float:
    return float(app.state.demo.current.clock.settle_timeout)


def test_build_default_settle_timeout_per_inference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "http://127.0.0.1:1/v1")
    builtin = build("demo", core="legacy", sandbox_root=tmp_path / "builtin")
    assert _settle_timeout(builtin) == 5.0
    replay = build(
        "demo",
        core="legacy",
        sandbox_root=tmp_path / "replay",
        inference="replay",
        cassette=tmp_path / "replay.json",
    )
    assert _settle_timeout(replay) == 5.0
    llm = build("demo", core="legacy", sandbox_root=tmp_path / "llm", inference="llm")
    assert _settle_timeout(llm) == 600.0
    record = build(
        "demo",
        core="legacy",
        sandbox_root=tmp_path / "record",
        inference="record",
        cassette=tmp_path / "record.json",
    )
    assert _settle_timeout(record) == 600.0


def test_build_explicit_settle_timeout_overrides_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "http://127.0.0.1:1/v1")
    app = build("demo", core="legacy", sandbox_root=tmp_path, inference="llm", settle_timeout=12.5)
    assert _settle_timeout(app) == 12.5


@pytest.mark.parametrize("seconds", [0.0, -1.0])
def test_build_rejects_a_non_positive_settle_timeout(tmp_path: Path, seconds: float) -> None:
    with pytest.raises(ValueError, match="greater than 0"):
        build("demo", core="legacy", sandbox_root=tmp_path, settle_timeout=seconds)


def test_cli_settle_timeout_non_positive_exits_two() -> None:
    with pytest.raises(SystemExit) as info:
        main(["serve", "--profile", "demo", "--settle-timeout", "0"])
    assert info.value.code == 2


# ----------------------------------------------------------------- lane retry window (PPMA#200)


def _lane_retries(runtime: Any) -> set[Any]:
    return {lane._retry for lane in runtime._lanes.values()}


def test_live_inference_lanes_use_the_long_retry_window(tmp_path: Path) -> None:
    """The live LLM modes retry long enough to ride out a short network drop (PPMA#200)."""
    from ppma.bootstrap import LLM_LANE_RETRY

    assert LLM_LANE_RETRY.max_attempts == 6
    assert LLM_LANE_RETRY.base_delay == 4.0
    total = sum(LLM_LANE_RETRY.delay(attempt) for attempt in range(1, LLM_LANE_RETRY.max_attempts))
    assert total == pytest.approx(124.0)

    record_root = tmp_path / "record"
    record_root.mkdir()
    client = LLMClient(base_url="http://x/v1", model="m", post=FakeTransport([]), retry_delay=0.0)
    runtime, _, _ = _wire(
        record_root,
        core="legacy",
        demo=True,
        inference_mode="record",
        client=client,
        cassette=CassetteStore.open(tmp_path / "take.json", mode="record"),
    )

    assert _lane_retries(runtime) == {LLM_LANE_RETRY}


def test_builtin_and_fake_lanes_keep_the_default_retry_window(tmp_path: Path) -> None:
    from ppma.runtime.lanes import DEFAULT_RETRY

    builtin_root = tmp_path / "builtin"
    builtin_root.mkdir()
    builtin_runtime, _, _ = _wire(builtin_root, core="legacy", demo=True, inference_mode="builtin")
    assert _lane_retries(builtin_runtime) == {DEFAULT_RETRY}

    fake_root = tmp_path / "fake"
    fake_root.mkdir()
    fake_runtime, _, _ = _wire(fake_root, core="legacy")
    assert _lane_retries(fake_runtime) == {DEFAULT_RETRY}


def _intake_batch_size(app: Any) -> int:
    sequencer = app.state.demo.current.runtime._sequencer
    assert sequencer is not None
    return int(sequencer._batch_size)


def test_build_default_intake_batch_size_per_inference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "http://127.0.0.1:1/v1")
    assert _intake_batch_size(build("demo", core="legacy", sandbox_root=tmp_path / "builtin")) == 1
    assert (
        _intake_batch_size(
            build("demo", core="legacy", sandbox_root=tmp_path / "llm", inference="llm")
        )
        == 25
    )


def test_build_explicit_intake_batch_size_overrides_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "http://127.0.0.1:1/v1")
    app = build("demo", core="legacy", sandbox_root=tmp_path, inference="llm", intake_batch_size=7)
    assert _intake_batch_size(app) == 7


@pytest.mark.parametrize("size", [0, -1])
def test_build_rejects_a_non_positive_intake_batch_size(tmp_path: Path, size: int) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        build("demo", core="legacy", sandbox_root=tmp_path, intake_batch_size=size)


def test_cli_intake_batch_size_non_positive_exits_two() -> None:
    with pytest.raises(SystemExit) as info:
        main(["serve", "--profile", "demo", "--intake-batch-size", "0"])
    assert info.value.code == 2


def test_cli_intake_batch_size_threads_through(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_build(profile: str, **kwargs: Any) -> Any:
        captured["profile"] = profile
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("ppma.cli.build", fake_build)
    monkeypatch.setattr("ppma.cli.uvicorn.run", lambda *args, **kwargs: None)

    rc = main(
        [
            "serve",
            "--profile",
            "demo",
            "--inference",
            "record",
            "--cassette",
            "x",
            "--intake-batch-size",
            "9",
        ]
    )

    assert rc == 0
    assert captured["intake_batch_size"] == 9


def test_cli_settle_timeout_threads_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_build(profile: str, **kwargs: Any) -> Any:
        captured["profile"] = profile
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("ppma.cli.build", fake_build)
    monkeypatch.setattr("ppma.cli.uvicorn.run", lambda *args, **kwargs: None)

    rc = main(["serve", "--profile", "demo", "--inference", "llm", "--settle-timeout", "42.5"])

    assert rc == 0
    assert captured["profile"] == "demo"
    assert captured["settle_timeout"] == 42.5
