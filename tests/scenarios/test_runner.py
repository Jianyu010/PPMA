"""Zero-network refusal tests for the Weekly scenario execution boundary (#1284)."""

from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.scenarios import runner


def _case(*, implementation: str = "documented", calls: int = 2) -> Any:
    return SimpleNamespace(
        id="synthetic",
        tier="weekly",
        status="active",
        platforms=["linux"],
        backends=["openai-compat"],
        implementation=implementation,
        entrypoint="tests/scenarios/fake.py::run" if implementation != "documented" else None,
        budget=SimpleNamespace(calls=calls, minutes=1),
    )


def _invoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cases: list[Any], max_calls: int = 10
) -> dict[str, Any]:
    scenario = SimpleNamespace(id="synthetic-family", status="active")
    monkeypatch.setattr(
        runner, "load_reservoir", lambda root: [(scenario, [(case, "a" * 64) for case in cases])]
    )
    out = tmp_path / "receipt"
    result = runner.run(
        root=tmp_path,
        tier="weekly",
        agent="openai",
        model="synthetic-model",
        backend="openai-compat",
        platform="linux",
        max_calls=max_calls,
        out=out,
        sha="b" * 40,
    )
    assert result == 2
    report = json.loads((out / "scenario-execution.json").read_text())
    assert report["state"] == "BLOCKED"
    assert report["weekly_checkpoint"] == "NOT_AUTHORIZED"
    assert report["stable_release"] == "NOT_AUTHORIZED"
    assert report["candidate_sha"] == "b" * 40
    assert "synthetic-model" not in json.dumps(report)
    return cast(dict[str, Any], report)


def test_documented_cases_block_before_process_or_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("documented-only suite must not execute or call a model")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    report = _invoke(tmp_path, monkeypatch, [_case()])
    assert report["cases"][0]["state"] == "BLOCKED"
    assert report["reserved_call_ceiling"] == 2


def test_over_budget_blocks_before_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("over-budget entrypoint executed"),
    )
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite", calls=11)])
    assert report["reason"] == "no applicable cases or cumulative budget exceeds cap"


def test_even_all_local_assertions_cannot_promote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def observed(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"state": "OBSERVED_PASS", "reason": "local-only"}

    monkeypatch.setattr(runner, "_case_result", observed)
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")])
    assert report["cases"][0]["state"] == "OBSERVED_PASS"
    assert report["state"] == "BLOCKED"


def test_invalid_sha_is_never_reported_as_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runner, "load_reservoir", lambda root: pytest.fail("invalid SHA attempted a run")
    )
    out = tmp_path / "receipt"
    assert (
        runner.run(
            root=tmp_path,
            tier="weekly",
            agent="openai",
            model="fake",
            backend="openai-compat",
            platform="linux",
            max_calls=10,
            out=out,
            sha="not-a-sha",
        )
        == 2
    )
    report = json.loads((out / "scenario-execution.json").read_text())
    assert report["candidate_sha"] is None
    assert report["state"] == "BLOCKED"

def test_timed_out_case_kills_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _case(implementation="in-suite")
    case.model_dump = lambda mode: {"id": "synthetic"}
    killed: list[int] = []

    class Hung:
        pid = 12345
        calls = 0

        def wait(self, timeout: int | None = None) -> int:
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired("worker", timeout)
            return -9

        def poll(self) -> None:
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: Hung())
    monkeypatch.setattr(runner.os, "killpg", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(runner.os, "name", "posix")
    result = runner._case_result(
        tmp_path, SimpleNamespace(id="family"), case, "a" * 64,
        agent="openai", model="fake", backend="openai-compat", platform="linux",
    )
    assert result["state"] == "FAIL"
    assert result["reason"] == "entrypoint timeout"
    assert killed == [12345]
