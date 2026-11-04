"""Offline negatives for the scenario-to-Chromium fake bridge (#1293)."""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.scenarios import gui_browser, gui_entrypoint, gui_gateway, gui_seed, runner
from tests.scenarios.schema import BACKENDS, Case, Scenario, _read_yaml, backend_applies


def _case() -> dict[str, Any]:
    path = Path(__file__).parent / "gui-controls/cases/web-request-box/case.yaml"
    return Case.model_validate(_read_yaml(path)).model_dump(mode="json", exclude_none=True)


def _result(case: dict[str, Any], language: str) -> dict[str, Any]:
    return {
        "status": "PASS",
        "language": language,
        "ledger_after": 0,
        "case_sha256": hashlib.sha256(
            json.dumps(case, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest(),
        "case_ledger": [item["ledger"] for item in case["predicates"] if "ledger" in item],
        "case_local": [item["local"] for item in case["predicates"] if "local" in item],
        "case_feed": [item["feed"] for item in case["predicates"] if "feed" in item],
    }


def _fake(monkeypatch: pytest.MonkeyPatch, results: list[dict[str, Any]]) -> list[str]:
    visited: list[str] = []

    @contextmanager
    def server(*, fake_script: Any = None) -> Iterator[str]:
        # Each locale's backend boots with the seed, so a feed question is there to answer.
        assert fake_script == gui_seed.SEED_SCRIPT
        yield "http://127.0.0.1:12345"

    def browser(
        origin: str,
        case: dict[str, Any],
        output: Path,
        *,
        language: str,
        gateway: Any = None,
        strict_console: bool = False,
    ) -> dict[str, Any]:
        assert origin == "http://127.0.0.1:12345"
        assert output.name == language
        visited.append(language)
        return results[len(visited) - 1]

    monkeypatch.setattr(gui_browser, "isolated_fake_server", server)
    monkeypatch.setattr(gui_browser, "run", browser)
    return visited


def _context(tmp_path: Path) -> dict[str, str]:
    return {
        "backend": "fake",
        "agent": "fake",
        "model": "fake",
        "platform": "linux",
        "artifact_dir": str(tmp_path / "evidence"),
    }


def test_two_real_case_reports_required_for_observed_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = _case()
    visited = _fake(monkeypatch, [_result(case, "en"), _result(case, "zh")])
    receipt = gui_entrypoint.run_case(case, _context(tmp_path))
    assert visited == ["en", "zh"]
    assert receipt["calls_used"] == 0
    assert receipt["hard_invariants"] is True
    assert len(receipt["steps"]) == len(case["steps"])
    assert len(receipt["predicates"]) == len(case["predicates"])
    assert all(receipt["steps"] + receipt["predicates"])


@pytest.mark.parametrize("mutation", ["language", "digest", "ledger", "local", "cursor", "failed"])
def test_corrupt_or_failed_second_locale_never_passes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mutation: str
) -> None:
    case = _case()
    bad = _result(case, "zh")
    if mutation == "language":
        bad["language"] = "en"
    elif mutation == "digest":
        bad["case_sha256"] = "0" * 64
    elif mutation == "ledger":
        bad["case_ledger"] = []
    elif mutation == "local":
        bad["case_local"] = [{"route": "timezone", "path": "source", "value": "pinned"}]
    elif mutation == "cursor":
        bad["ledger_after"] = True
    else:
        bad["status"] = "FAIL"
    visited = _fake(monkeypatch, [_result(case, "en"), bad])
    receipt = gui_entrypoint.run_case(case, _context(tmp_path))
    assert visited == ["en", "zh"]
    assert receipt["hard_invariants"] is False
    assert not any(receipt["steps"] + receipt["predicates"])


def test_the_saved_settings_case_must_report_the_routes_it_read_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#1293: the settings walk's `local` reads are part of the receipt, not decoration."""
    path = Path(__file__).parent / "gui-controls/cases/settings-controls/case.yaml"
    case = Case.model_validate(_read_yaml(path)).model_dump(mode="json", exclude_none=True)
    assert _result(case, "en")["case_local"]
    _fake(monkeypatch, [_result(case, "en"), _result(case, "zh")])
    receipt = gui_entrypoint.run_case(case, _context(tmp_path))
    assert receipt["hard_invariants"] is True

    # A driver that ran the case but never read the routes back cannot report PASS.
    dropped = _result(case, "zh")
    dropped["case_local"] = []
    _fake(monkeypatch, [_result(case, "en"), dropped])
    receipt = gui_entrypoint.run_case(case, _context(tmp_path))
    assert receipt["hard_invariants"] is False
    assert not any(receipt["steps"] + receipt["predicates"])


def test_live_row_is_rejected_before_browser_launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        gui_browser,
        "isolated_fake_server",
        lambda **kwargs: pytest.fail("must not launch browser on a live row"),
    )
    context = _context(tmp_path)
    for key, value in (("backend", "openai-compat"), ("agent", "openai"), ("model", "gpt")):
        bad = {**context, key: value}
        with pytest.raises(ValueError, match="isolated Linux fake row"):
            gui_entrypoint.run_case(_case(), bad)


def test_fake_backend_is_not_matched_by_any_and_requires_its_own_row() -> None:
    assert not backend_applies(["any"], "fake")
    assert backend_applies(["fake"], "fake")
    assert "fake" in BACKENDS


def test_fake_runner_selects_only_explicit_fake_cases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = SimpleNamespace(
        id="fake-case",
        tier="weekly",
        status="probation",
        backends=["fake"],
        platforms=["linux"],
        implementation="automated",
        entrypoint="tests/scenarios/gui_entrypoint.py::run_case",
        budget=SimpleNamespace(calls=2, minutes=4),
        setup={"profile": "fake", "ui": "web"},
    )
    live = SimpleNamespace(**{**vars(case), "id": "live-case", "backends": ["any"]})
    scenario = SimpleNamespace(id="gui-controls", status="active")
    monkeypatch.setattr(
        runner,
        "load_reservoir",
        lambda root: [(scenario, [(case, "a" * 64), (live, "b" * 64)])],
    )
    observed: list[str] = []

    def case_result(
        root: Path, scenario: Any, case: Any, digest: str, **kwargs: Any
    ) -> dict[str, Any]:
        observed.append(case.id)
        assert kwargs["backend"] == "fake"
        evidence_dir = kwargs["evidence_dir"]
        run_root = tmp_path / "receipt" / "cases" / "v2"
        assert evidence_dir.name == "attempt-0001"
        assert evidence_dir.parent.parent == run_root
        return {"state": "OBSERVED_PASS", "calls_used": 0}

    monkeypatch.setattr(runner, "_case_result", case_result)
    assert (
        runner.run(
            root=tmp_path,
            tier="weekly",
            agent="fake",
            model="fake",
            backend="fake",
            platform="linux",
            max_calls=0,
            out=tmp_path / "receipt",
            sha="c" * 40,
            gui=True,
        )
        == 0
    )
    assert observed == ["fake-case"]
    report = json.loads((tmp_path / "receipt" / "scenario-execution.json").read_text())
    assert report["selected_cases"] == 1
    assert report["observed_calls_used"] == 0
    assert report["reserved_call_ceiling"] == 0
    assert report["weekly_checkpoint"] == "NOT_AUTHORIZED"


def test_fake_worker_strips_provider_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_case = SimpleNamespace(
        id="fake-case",
        implementation="automated",
        entrypoint="tests/scenarios/gui_entrypoint.py::run_case",
        budget=SimpleNamespace(calls=2, minutes=1),
        steps=[{"gui": {"action": "click"}}],
        predicates=[{"ledger": {"kind": "event"}}],
        model_dump=lambda mode: {"id": "fake-case"},
    )
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "https://provider.example/v1")
    monkeypatch.setenv("PPMA_LLM_API_KEY", "never-expose")
    monkeypatch.setenv("OPENAI_API_KEY", "never-expose")
    browser_cache = str(tmp_path / "locked-chromium")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", browser_cache)
    child_env: dict[str, str] = {}

    class Completed:
        pid = 12345

        def wait(self, timeout: int | None = None) -> int:
            return 0

        def poll(self) -> int:
            return 0

    def launch(*args: Any, **kwargs: Any) -> Completed:
        child_env.update(kwargs["env"])
        request = json.loads(Path(args[0][-2]).read_text(encoding="utf-8"))
        assert request["context"]["model"] == "fake"
        # `as_posix()` compares the layout whatever separator the host wrote it with.
        assert (
            Path(request["context"]["artifact_dir"]).as_posix().endswith("gui-controls/fake-case")
        )
        Path(args[0][-1]).write_text(
            json.dumps(
                {
                    "steps": [True],
                    "predicates": [True],
                    "hard_invariants": True,
                    "calls_used": 0,
                }
            ),
            encoding="utf-8",
        )
        return Completed()

    monkeypatch.setattr(subprocess, "Popen", launch)
    result = runner._case_result(
        tmp_path,
        cast(Scenario, SimpleNamespace(id="gui-controls")),
        cast(Case, fake_case),
        "a" * 64,
        agent="fake",
        model="fake",
        backend="fake",
        platform="linux",
        evidence_dir=tmp_path / "artifacts",
    )
    assert result["state"] == "OBSERVED_PASS"
    assert not {"PPMA_LLM_BASE_URL", "PPMA_LLM_API_KEY", "OPENAI_API_KEY"} & set(child_env)
    assert child_env["PPMA_LLM_MODEL"] == "fake"
    assert child_env["PPMA_AGENT_MODEL"] == "fake"
    # Worker HOME is intentionally private, but Chromium remains in the trusted cache.
    assert child_env["PLAYWRIGHT_BROWSERS_PATH"] == browser_cache
    assert child_env["HOME"] != str(tmp_path)


def _journey_case() -> dict[str, Any]:
    path = Path(__file__).parent / "gui-controls/cases/save-test-reload-request-answer/case.yaml"
    return Case.model_validate(_read_yaml(path)).model_dump(mode="json", exclude_none=True)


def test_journey_case_runs_both_locales_through_the_gateway_double(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = _journey_case()
    visited: list[str] = []
    seen: dict[str, Any] = {}
    spawns = [0]

    @contextmanager
    def proxy_server(*, fake_script: Any = None) -> Iterator[str]:
        assert fake_script == gui_seed.JOURNEY_SCRIPT
        seen["proxy"] = True
        spawns[0] += 1
        yield "http://127.0.0.1:12345"

    @contextmanager
    def plain_server(*, fake_script: Any = None) -> Iterator[str]:
        pytest.fail("the journey case must boot the gateway double, not the plain fake")

    @contextmanager
    def stub_gateway() -> Iterator[str]:
        seen["stub"] = True
        yield "http://127.0.0.1:9/v1"

    def browser(
        origin: str,
        checked: dict[str, Any],
        output: Path,
        *,
        language: str,
        gateway: Any = None,
        strict_console: bool = False,
    ) -> dict[str, Any]:
        assert origin == "http://127.0.0.1:12345"
        assert gateway == "http://127.0.0.1:9/v1"
        assert strict_console is True
        assert checked == case
        visited.append(language)
        return _result(case, language)

    monkeypatch.setattr(gui_browser, "isolated_proxy_server", proxy_server)
    monkeypatch.setattr(gui_browser, "isolated_fake_server", plain_server)
    monkeypatch.setattr(gui_gateway, "stub_gateway", stub_gateway)
    monkeypatch.setattr(gui_browser, "run", browser)
    receipt = gui_entrypoint.run_case(case, _context(tmp_path))
    assert seen == {"proxy": True, "stub": True}
    assert spawns[0] == 2  # F1: each locale gets its own untouched backend
    assert visited == ["en", "zh"]
    assert receipt["hard_invariants"] is True
    assert all(receipt["steps"] + receipt["predicates"])


def test_journey_receipt_requires_the_feed_predicates_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = _journey_case()
    visited: list[str] = []

    @contextmanager
    def proxy_server(*, fake_script: Any = None) -> Iterator[str]:
        yield "http://127.0.0.1:12345"

    def browser(
        origin: str,
        checked: dict[str, Any],
        output: Path,
        *,
        language: str,
        gateway: Any = None,
        strict_console: bool = False,
    ) -> dict[str, Any]:
        visited.append(language)
        result = _result(case, language)
        if language == "zh":
            # A driver that ran the journey but never reported its feed reads cannot PASS.
            result["case_feed"] = []
        return result

    monkeypatch.setattr(gui_browser, "isolated_proxy_server", proxy_server)
    monkeypatch.setattr(gui_browser, "run", browser)
    receipt = gui_entrypoint.run_case(case, _context(tmp_path))
    assert visited == ["en", "zh"]
    assert receipt["hard_invariants"] is False
    assert not any(receipt["steps"] + receipt["predicates"])


@pytest.mark.parametrize("flag", [{"seed": "bogus"}, {"gateway": "yes"}, {"strict_console": 1}])
def test_journey_setup_flags_are_validated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flag: dict[str, Any]
) -> None:
    case = _journey_case()
    case["setup"] = {**case["setup"], **flag}
    with pytest.raises(ValueError, match="GUI case"):
        gui_entrypoint.run_case(case, _context(tmp_path))


def test_unknown_setup_keys_are_refused_instead_of_silently_weakening_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """F14: a misspelled flag must fail the run, not drop the intent it tried to declare."""
    case = _journey_case()
    case["setup"] = {**case["setup"], "strict_consol": True}
    with pytest.raises(ValueError, match="unsupported GUI case contract"):
        gui_entrypoint.run_case(case, _context(tmp_path))
