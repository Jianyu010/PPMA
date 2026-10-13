"""Wiring tests: demo inference modes, cassette record/replay and calibration TOML (PPMA#79)."""

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.adapters.cassette import CassetteStore, ReplayMiss
from ppma.adapters.models.llm import LLMClient
from ppma.bootstrap import _llm_ports, build, load_calibration
from ppma.cli import main
from ppma.epistemic.calibration import FixedCalibrator
from ppma.epistemic.decisions import CommandDraft
from ppma.gateway import DecideRequest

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
        _fixed_clock, "record", client, CassetteStore.open(cassette, mode="record"), None
    )

    recorded = asyncio.run(decider.decide(request))

    assert recorded.value == "a"
    assert len(transport.calls) == 1
    assert cassette.exists()

    boom = FakeTransport([])
    boom_client = LLMClient(base_url="http://x/v1", model="m", post=boom, retry_delay=0.0)
    replay_decider, _, _, _ = _llm_ports(
        _fixed_clock, "replay", boom_client, CassetteStore.open(cassette, mode="replay"), None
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
    decider, _, _, _ = _llm_ports(_fixed_clock, "replay", None, store, None)
    request = DecideRequest(json.dumps({"topic": "x"}), "q", ("a", "b"), "surface.command")

    with caplog.at_level(logging.ERROR), pytest.raises(ReplayMiss):
        asyncio.run(decider.decide(request))

    assert any(
        record.getMessage() == "replay miss: task=surface.command" for record in caplog.records
    )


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
        build("demo", sandbox_root=tmp_path, inference="llm")


def test_build_replay_does_not_require_a_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PPMA_LLM_BASE_URL", raising=False)
    app = build("demo", sandbox_root=tmp_path, inference="replay", cassette=tmp_path / "take.json")
    assert app is not None


def test_build_rejects_inference_with_fixtures(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="fixtures"):
        build(
            "demo", sandbox_root=tmp_path, inference="llm", inference_fixtures=tmp_path / "f.json"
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
