"""Zero-network refusal tests for the Weekly scenario execution boundary (#1284)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
from collections.abc import Callable
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.scenarios import invariants, runner
from tests.scenarios.schema import Capability, CoverageManifest, RequiredRow, Scenario

# The runner terminates a timed-out child through its process group, a POSIX notion. Windows
# kills the worker process directly, so the group-cleanup assertions have no Windows analogue.
POSIX_PROCESS_GROUP = pytest.mark.skipif(
    os.name != "posix",
    reason="process-group cleanup is POSIX-only; Windows kills the worker directly",
)


def _case(
    *,
    implementation: str = "documented",
    calls: int = 2,
    status: str = "active",
    setup: dict[str, Any] | None = None,
    tier: str = "weekly",
) -> Any:
    return SimpleNamespace(
        id="synthetic",
        tier=tier,
        status=status,
        platforms=["linux"],
        backends=["openai-compat"],
        implementation=implementation,
        entrypoint="tests/scenarios/fake.py::run" if implementation != "documented" else None,
        budget=SimpleNamespace(calls=calls, minutes=1),
        setup=setup if setup is not None else {"profile": "fake"},
    )


def _invoke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cases: list[Any],
    max_calls: int = 30,
    expected_exit: int = 2,
    gui: bool = False,
    tier: str = "weekly",
    verify_runner: bool = False,
    cancelled: Callable[[], bool] | None = None,
    lane: str | None = None,
) -> dict[str, Any]:
    scenario = SimpleNamespace(id="synthetic-family", status="active")
    monkeypatch.setattr(
        runner, "load_reservoir", lambda root: [(scenario, [(case, "a" * 64) for case in cases])]
    )
    out = tmp_path / "receipt"
    result = runner.run(
        root=tmp_path,
        tier=tier,
        agent="openai",
        model="synthetic-model",
        backend="openai-compat",
        platform="linux",
        max_calls=max_calls,
        out=out,
        sha="b" * 40,
        gui=gui,
        verify_runner=verify_runner,
        cancelled=cancelled,
        lane=lane,
    )
    assert result == expected_exit
    report = json.loads((out / "scenario-execution.json").read_text())
    assert report["state"] == "BLOCKED"
    assert report["weekly_checkpoint"] == "NOT_AUTHORIZED"
    assert report["stable_release"] == "NOT_AUTHORIZED"
    assert report["candidate_sha"] == "b" * 40
    assert "synthetic-model" not in json.dumps(report)
    assert report["agent_sha256"] == hashlib.sha256(b"openai").hexdigest()
    return cast(dict[str, Any], report)


def test_documented_cases_block_before_process_or_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("documented-only suite must not execute or call a model")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    report = _invoke(tmp_path, monkeypatch, [_case()])
    assert report["cases"][0]["state"] == "BLOCKED"
    assert report["reserved_call_ceiling"] == 6
    assert report["repeats_per_case"] == 3
    assert report["planned_attempts"] == 3
    assert report["attempts_skipped"] == 3
    assert report["cases"][0]["repeat"] is None
    assert report["cases"][0]["attempted"] is False
    assert report["case_invariants"] == "NOT_VERIFIED"


def test_a_receipt_names_its_lane_beside_its_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2215: the tier says what the run selected; the lane says who selected it."""
    report = _invoke(tmp_path, monkeypatch, [_case()], lane="nightly.yml/scenarios-live")
    assert report["lane"] == "nightly.yml/scenarios-live"
    assert report["tier"] == "weekly"


def test_a_receipt_with_no_lane_says_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _invoke(tmp_path, monkeypatch, [_case()])["lane"] == "local"


def test_an_unusable_lane_is_refused_before_any_case_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = _invoke(tmp_path, monkeypatch, [_case()], lane="Nightly.yml/scenarios live")
    assert report["reason"] == "invalid pinned run identity or execution budget"
    assert report["cases"] == []


def test_probation_cases_run_but_are_never_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1283 D4: a probation case executes but cannot satisfy the counted-case bar."""
    monkeypatch.setattr(
        runner,
        "_case_result",
        lambda *args, **kwargs: {"state": "OBSERVED_PASS", "calls_used": 1},
    )
    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite", status="probation")],
        expected_exit=0,
    )
    assert [row["counts"] for row in report["cases"]] == [False, False, False]
    assert all(row["state"] == "OBSERVED_PASS" for row in report["cases"])
    # §15: the lane reports its rows and rate; its checkpoint observer is what refuses it.
    assert report["counted_cases"] == 0
    assert report["counted_passes"] == 0
    assert report["pass_rate"] is None
    assert report["pass_rate_warning"] is False

    documented = _invoke(tmp_path, monkeypatch, [_case()])
    assert documented["cases"][0]["counts"] is True


def test_over_budget_blocks_before_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("over-budget entrypoint executed"),
    )
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite", calls=11)])
    assert report["reason"] == "no applicable cases or cumulative budget exceeds cap"
    assert report["planned_attempts"] == 3
    assert report["attempts_skipped"] == 3
    assert report["cases"] == []
    assert report["case_invariants"] == "NOT_VERIFIED"


def test_ui_web_cases_are_selected_only_by_a_gui_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A general fake job has no Chromium, so it never selects a `ui: web` case (#1293 F7)."""
    case = _case(setup={"profile": "fake", "ui": "web"})
    plain = _invoke(tmp_path / "plain", monkeypatch, [case])
    assert plain["selected_cases"] == 0
    assert plain["reason"] == "no applicable cases or cumulative budget exceeds cap"
    gui = _invoke(tmp_path / "gui", monkeypatch, [case], gui=True)
    assert gui["selected_cases"] == 1
    assert gui["reason"] == "required scenario execution is not implemented"


def test_missing_entrypoint_blocks_before_any_other_case_executes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = _case(implementation="in-suite")
    missing = _case(implementation="in-suite")
    missing.id = "missing-entrypoint"
    missing.entrypoint = None

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("incomplete suite must not start a child")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    report = _invoke(tmp_path, monkeypatch, [executable, missing])
    assert report["reason"] == "required scenario execution is not implemented"
    assert report["observed_calls_used"] == 0
    assert len(report["cases"]) == 2
    assert report["planned_attempts"] == 6
    assert report["attempts_skipped"] == 6
    assert all(case["repeat"] is None and case["attempted"] is False for case in report["cases"])
    assert all(case["state"] == "BLOCKED" for case in report["cases"])


def test_failed_local_assertion_cannot_unblock_soak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failed(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"state": "FAIL", "reason": "hard assertion failed", "calls_used": 1}

    monkeypatch.setattr(runner, "_case_result", failed)
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")])
    assert [row["state"] for row in report["cases"]] == ["FAIL", "FAIL", "FAIL"]
    assert report["observed_calls_used"] == 3
    assert report["counted_passes"] == 0
    assert report["reason"] == "no counted case passed; the Weekly bar is not met"
    assert report["state"] == "BLOCKED"


def test_all_local_assertions_allow_soak_but_never_promotion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runner,
        "_case_result",
        lambda *args, **kwargs: {"state": "OBSERVED_PASS", "calls_used": 1},
    )
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")], expected_exit=0)
    assert report["observed_calls_used"] == 3
    assert [item["repeat"] for item in report["cases"]] == [1, 2, 3]
    assert report["weekly_checkpoint"] == "NOT_AUTHORIZED"
    assert report["stable_release"] == "NOT_AUTHORIZED"
    # The helper above supplies no D9 evidence, so the run may not claim verification.
    assert report["d9_invariants"] == "NOT_VERIFIED"


def test_three_repeats_write_to_separate_attempt_artifact_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later vote cannot consume an earlier repeat's local evidence (#1286)."""
    observed: list[Path] = []

    def record(*args: Any, evidence_dir: Path, **kwargs: Any) -> dict[str, Any]:
        target = evidence_dir / "synthetic-family" / "synthetic"
        assert evidence_dir.is_dir()
        target.mkdir(parents=True)
        (target / "marker.txt").write_text(str(len(observed) + 1), encoding="utf-8")
        observed.append(target)
        return {"state": "OBSERVED_PASS", "calls_used": 0}

    monkeypatch.setattr(runner, "_case_result", record)
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("unexpected network"))
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")], expected_exit=0)
    assert report["repeats_per_case"] == 3
    assert len(observed) == len(set(observed)) == 3
    assert [path.parents[1].name for path in observed] == [
        "attempt-0001",
        "attempt-0002",
        "attempt-0003",
    ]
    assert report["evidence_layout"] == "v2"
    run_root = tmp_path / "receipt" / report["evidence_root"]
    assert run_root.parent.name == "v2"
    assert run_root.is_dir()
    assert {path.parents[2] for path in observed} == {run_root}
    assert [(path / "marker.txt").read_text(encoding="utf-8") for path in observed] == [
        "1",
        "2",
        "3",
    ]
    assert [item["evidence_path"] for item in report["cases"]] == [
        (run_root / f"attempt-{repeat:04d}").relative_to(tmp_path / "receipt").as_posix()
        for repeat in (1, 2, 3)
    ]


def test_preexisting_attempt_artifacts_block_without_executing_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repeated invocation of the same run root cannot adopt a stale attempt."""
    monkeypatch.setattr(runner, "_new_run_id", lambda: "fixed-run")
    stale = (
        tmp_path
        / "receipt"
        / "cases"
        / "v2"
        / "fixed-run"
        / "attempt-0001"
        / "synthetic-family"
        / "synthetic"
    )
    stale.mkdir(parents=True)
    (stale / "marker.txt").write_text("old-pass", encoding="utf-8")
    monkeypatch.setattr(
        runner, "_case_result", lambda *args, **kwargs: pytest.fail("stale attempt ran")
    )
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("unexpected network"))
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")])
    assert report["cases"] == []
    assert report["reason"] == "run evidence root exists; stale evidence refused"
    assert report["observed_calls_complete"] is True
    assert report["attempts_skipped"] == 3
    assert (stale / "marker.txt").read_text(encoding="utf-8") == "old-pass"


def test_failed_prior_run_does_not_block_a_later_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A killed attempt leaves evidence, but a new run gets its own root (#1286 F2)."""
    out = tmp_path / "receipt"
    stale = out / "cases" / "v2" / "earlier-run" / "attempt-0001" / "synthetic-family" / "synthetic"
    stale.mkdir(parents=True)
    (stale / "marker.txt").write_text("old-failure", encoding="utf-8")
    monkeypatch.setattr(
        runner,
        "_case_result",
        lambda *args, **kwargs: {"state": "OBSERVED_PASS", "calls_used": 1},
    )
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")], expected_exit=0)
    assert len(report["cases"]) == 3
    assert report["evidence_root"] != "cases/v2/earlier-run"
    assert (stale / "marker.txt").read_text(encoding="utf-8") == "old-failure"
    assert all(item["state"] == "OBSERVED_PASS" for item in report["cases"])


def test_legacy_unversioned_artifacts_are_refused_before_any_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pre-isolation layout cannot ship stale PASS evidence beside this run (#1286 F3)."""
    stale = tmp_path / "receipt" / "cases" / "synthetic-family" / "synthetic"
    stale.mkdir(parents=True)
    (stale / "marker.txt").write_text("old-pass", encoding="utf-8")
    monkeypatch.setattr(
        runner, "_case_result", lambda *args, **kwargs: pytest.fail("legacy attempt ran")
    )
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("unexpected network"))
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")])
    assert report["cases"] == []
    assert report["reason"] == "legacy scenario artifacts present; use a fresh out"
    assert report["legacy_evidence"] == ["synthetic-family"]
    assert (stale / "marker.txt").read_text(encoding="utf-8") == "old-pass"
    assert not (tmp_path / "receipt" / "cases" / "v2").exists()


def test_three_repeats_reserve_budget_before_any_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runner, "_case_result", lambda *args, **kwargs: pytest.fail("budget bypassed")
    )
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("network"))
    report = _invoke(
        tmp_path, monkeypatch, [_case(implementation="in-suite", calls=4)], max_calls=11
    )
    assert report["reserved_call_ceiling"] == 12
    assert report["reason"] == "no applicable cases or cumulative budget exceeds cap"
    assert report["observed_calls_used"] == 0


def test_a_failing_repeat_costs_its_slot_and_the_rate_still_counts_the_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D4's bar is two of three, so the third sample is bought and one bad one still passes."""
    calls: list[int] = []

    def observed(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(len(calls) + 1)
        if len(calls) == 2:
            return {"state": "FAIL", "reason": "hard invariant", "calls_used": 1}
        return {"state": "OBSERVED_PASS", "calls_used": 1}

    monkeypatch.setattr(runner, "_case_result", observed)
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")], expected_exit=0)
    assert calls == [1, 2, 3]
    assert [item["repeat"] for item in report["cases"]] == [1, 2, 3]
    assert report["planned_attempts"] == 3
    assert report["observed_calls_used"] == 3
    assert report["attempts_skipped"] == 0
    assert report["counted_passes"] == 1
    assert report["case_verdicts"] == [
        {
            "scenario_id": "synthetic-family",
            "case_id": "synthetic",
            "counts": True,
            "decided": 3,
            "passes": 2,
            "hard_failures": 0,
            "hard_invariant_failed": False,
            "state": "PASS",
        }
    ]
    assert report["stable_release"] == "NOT_AUTHORIZED"


def test_a_case_that_fails_two_of_three_repeats_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two red samples are a failed case, whatever the third one found."""
    samples = iter(["OBSERVED_PASS", "FAIL"])

    monkeypatch.setattr(
        runner,
        "_case_result",
        lambda *args, **kwargs: {"state": next(samples, "FAIL"), "calls_used": 1},
    )
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")])
    assert [item["state"] for item in report["cases"]] == ["OBSERVED_PASS", "FAIL", "FAIL"]
    assert report["counted_passes"] == 0
    assert report["case_verdicts"][0]["state"] == "FAIL"
    assert report["pass_rate"] == 0.0
    assert report["pass_rate_warning"] is True


def test_a_counted_pass_that_came_with_a_hard_failure_is_not_a_counted_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§13 refuses a counted pass carrying a hard-invariant failure, whatever the rate says."""
    samples = iter(
        [
            {"state": "OBSERVED_PASS", "calls_used": 1},
            {
                "state": "FAIL",
                "reason": "declared hard invariant failed",
                "hard_invariant_failed": True,
                "calls_used": 1,
            },
            {"state": "OBSERVED_PASS", "calls_used": 1},
        ]
    )
    monkeypatch.setattr(runner, "_case_result", lambda *args, **kwargs: dict(next(samples)))
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")])
    assert report["case_verdicts"][0]["state"] == "PASS"
    assert report["case_verdicts"][0]["decided"] == 3
    assert report["case_verdicts"][0]["hard_failures"] == 1
    assert report["case_verdicts"][0]["hard_invariant_failed"] is True
    assert report["counted_passes"] == 0
    assert report["pass_rate"] == 0.0


def test_a_budget_exhausted_repeat_fails_its_slot_without_a_hard_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1284: a mis-sized budget costs its sample, and the lane's checkpoint no longer."""
    samples = iter(
        [
            {"state": "OBSERVED_PASS", "calls_used": 2},
            {
                "state": "FAIL",
                "reason": "declared call budget exhausted",
                "failure_code": "model_call_refused",
                "calls_used": 2,
            },
            {"state": "OBSERVED_PASS", "calls_used": 1},
        ]
    )
    monkeypatch.setattr(runner, "_case_result", lambda *args, **kwargs: dict(next(samples)))
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")], expected_exit=0)
    assert [item["state"] for item in report["cases"]] == [
        "OBSERVED_PASS",
        "FAIL",
        "OBSERVED_PASS",
    ]
    assert report["case_verdicts"][0]["hard_failures"] == 0
    assert report["case_verdicts"][0]["hard_invariant_failed"] is False
    assert report["case_verdicts"][0]["state"] == "PASS", "two of three repeats carry the bar"
    assert report["counted_passes"] == 1


@pytest.mark.parametrize(
    "reason",
    ["declared call budget exhausted", "declared step failed", "declared hard invariant failed"],
)
def test_a_budget_exhausted_nightly_sample_is_not_retried(reason: str) -> None:
    """The retry redeclares the same budget, so it would only buy the same refusal."""
    assert runner._nightly_retry_is_allowed("nightly", {"state": "FAIL", "reason": reason}) is False


def test_nightly_predicate_failure_is_retried_once_and_the_second_decides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec §7.2: the one nightly retry decides, and the failure it answered stays visible."""
    observations = iter(
        [
            {"state": "FAIL", "reason": "declared predicate failed", "calls_used": 1},
            {"state": "OBSERVED_PASS", "calls_used": 1},
        ]
    )
    monkeypatch.setattr(runner, "_case_result", lambda *args, **kwargs: next(observations))
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("network"))
    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite", calls=1, tier="nightly")],
        expected_exit=0,
        tier="nightly",
    )
    assert [item["state"] for item in report["cases"]] == ["FAIL", "OBSERVED_PASS"]
    assert [item["retry"] for item in report["cases"]] == [0, 1]
    assert report["retried_attempts"] == 1
    assert report["observed_calls_used"] == 2
    assert report["planned_attempts"] == 1
    assert report["attempts_skipped"] == 0


def test_a_retry_cannot_make_an_unrun_case_look_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retry row covers its own slot only; a later planned case must stay visibly unrun."""
    failed = {
        "state": "FAIL",
        "reason": "declared predicate failed",
        "calls_used": 1,
        "d9_invariants": {"state": "VERIFIED"},
    }
    monkeypatch.setattr(runner, "_case_result", lambda *args, **kwargs: dict(failed))
    first = _case(implementation="in-suite", calls=1, tier="nightly")
    second = _case(implementation="in-suite", calls=1, tier="nightly")
    second.id = "synthetic-second"
    report = _invoke(tmp_path, monkeypatch, [first, second], tier="nightly")
    assert [item["retry"] for item in report["cases"]] == [0, 1]
    assert report["planned_attempts"] == 2
    assert report["retried_attempts"] == 1
    assert report["attempts_skipped"] == 1
    assert report["d9_invariants"] == "NOT_VERIFIED"


def test_a_hard_invariant_failure_is_never_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retry cannot launder a broken privacy/auth/causality assertion (§7.2, D9)."""
    attempted: list[int] = []

    def failed(*args: Any, **kwargs: Any) -> dict[str, Any]:
        attempted.append(1)
        return {"state": "FAIL", "reason": "hard invariant failed: no_secrets", "calls_used": 1}

    monkeypatch.setattr(runner, "_case_result", failed)
    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite", calls=1, tier="nightly")],
        tier="nightly",
    )
    assert attempted == [1]
    assert report["retried_attempts"] == 0
    assert [item["retry"] for item in report["cases"]] == [0]


def test_a_declared_step_failure_is_never_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only predicate failures are retryable; a step failure is not a stochastic miss."""
    attempted: list[int] = []

    def failed(*args: Any, **kwargs: Any) -> dict[str, Any]:
        attempted.append(1)
        return {"state": "FAIL", "reason": "declared step failed", "calls_used": 1}

    monkeypatch.setattr(runner, "_case_result", failed)
    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite", calls=1, tier="nightly")],
        tier="nightly",
    )
    assert attempted == [1]
    assert report["retried_attempts"] == 0


def test_weekly_predicate_failure_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeats are independent weekly samples, not a retry of a failed predicate."""
    attempted: list[int] = []

    def failed(*args: Any, **kwargs: Any) -> dict[str, Any]:
        attempted.append(1)
        return {"state": "FAIL", "reason": "declared predicate failed", "calls_used": 1}

    monkeypatch.setattr(runner, "_case_result", failed)
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite", calls=1)])
    # Three independent samples, and not one of them a retry of another (§7.2, D4).
    assert attempted == [1, 1, 1]
    assert report["retried_attempts"] == 0


def test_nightly_reserves_its_retry_before_any_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec §7.2's second sample is budgeted up front, never borrowed from the cap."""
    monkeypatch.setattr(
        runner, "_case_result", lambda *args, **kwargs: pytest.fail("budget bypassed")
    )
    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite", calls=2, tier="nightly")],
        max_calls=3,
        tier="nightly",
    )
    assert report["reserved_call_ceiling"] == 4
    assert report["reason"] == "no applicable cases or cumulative budget exceeds cap"
    assert report["cases"] == []


def test_second_attempt_os_error_preserves_prior_evidence_and_unknown_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interrupted worker may have spent calls; never claim zero or full proof."""
    attempted = 0

    def interrupted(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal attempted
        attempted += 1
        if attempted == 2:
            raise OSError("synthetic worker reaping failure")
        return {"state": "OBSERVED_PASS", "calls_used": 1}

    monkeypatch.setattr(runner, "_case_result", interrupted)
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("network"))
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")], expected_exit=0)
    assert attempted == 3
    assert [item["state"] for item in report["cases"]] == [
        "OBSERVED_PASS",
        "BLOCKED",
        "OBSERVED_PASS",
    ]
    assert [item["repeat"] for item in report["cases"]] == [1, 2, 3]
    assert report["observed_calls_used"] == 2
    assert report["observed_calls_complete"] is False
    assert report["attempts_skipped"] == 0
    assert "physical call count unknown" in report["cases"][1]["reason"]
    assert report["weekly_checkpoint"] == "NOT_AUTHORIZED"


def test_interrupted_attempt_has_atomic_inflight_receipt_before_finally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hard-killed worker cannot erase completed receipts or hide unknown usage."""
    out = tmp_path / "receipt"
    scenario = SimpleNamespace(id="synthetic-family", status="active")
    case = _case(implementation="in-suite")
    monkeypatch.setattr(runner, "load_reservoir", lambda root: [(scenario, [(case, "a" * 64)])])
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("network"))
    attempts = 0

    def interrupted(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            # Inspect the persisted file *during* the second attempt, before
            # any Python finally/SIGTERM handler can write a new receipt.
            snapshot = json.loads((out / "scenario-execution.json").read_text())
            assert snapshot["state"] == "BLOCKED"
            assert snapshot["observed_calls_used"] == 1
            assert len(snapshot["cases"]) == 1
            assert snapshot["cases"][0]["repeat"] == 1
            assert snapshot["inflight_attempt"]["repeat"] == 2
            assert snapshot["observed_calls_complete"] is False
            assert snapshot["attempts_skipped"] == 1
            assert snapshot["stable_release"] == "NOT_AUTHORIZED"
            assert snapshot["case_invariants"] == "NOT_VERIFIED"
            raise SystemExit(9)
        return {"state": "OBSERVED_PASS", "calls_used": 1}

    monkeypatch.setattr(runner, "_case_result", interrupted)
    with pytest.raises(SystemExit, match="9"):
        runner.run(
            root=tmp_path,
            tier="weekly",
            agent="openai",
            model="synthetic-model",
            backend="openai-compat",
            platform="linux",
            max_calls=30,
            out=out,
            sha="b" * 40,
        )
    assert attempts == 2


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
    assert report["case_invariants"] == "NOT_VERIFIED"


def _executable_case() -> Any:
    case = _case(implementation="in-suite")
    case.model_dump = lambda mode: {"id": "synthetic"}
    case.steps = ["perform action"]
    case.predicates = ["verify result"]
    return case


def test_successful_child_never_kills_reaped_process_and_strips_ci_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _executable_case()
    monkeypatch.setenv("GITHUB_TOKEN", "secret-gh")
    monkeypatch.setenv("GH_TOKEN", "secret-cli")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret-aws")
    monkeypatch.setenv("PYTHONPATH", "/untrusted/runner/site")
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "http://127.0.0.1:18081/v1")
    monkeypatch.setenv("PPMA_LLM_MODEL", "pinned-model")
    monkeypatch.setenv("PPMA_AGENT_MODEL", "pinned-agent-model")
    child_env: dict[str, str] = {}

    class Completed:
        pid = 12345

        def wait(self, timeout: int | None = None) -> int:
            return 0

        def poll(self) -> int:
            return 0

    def launch(*args: Any, **kwargs: Any) -> Completed:
        child_env.update(kwargs["env"])
        Path(args[0][-1]).write_text(
            json.dumps(
                {
                    "steps": [True],
                    "predicates": [True],
                    "hard_invariants": True,
                    "calls_used": 1,
                }
            ),
            encoding="utf-8",
        )
        return Completed()

    monkeypatch.setattr(subprocess, "Popen", launch)
    if os.name == "posix":
        monkeypatch.setattr(
            os, "killpg", lambda *args: pytest.fail("reaped child must not be signaled")
        )
    result = runner._case_result(
        tmp_path,
        cast(Scenario, SimpleNamespace(id="family")),
        case,
        "a" * 64,
        agent="openai",
        model="fake",
        backend="openai-compat",
        platform="linux",
    )
    assert result["state"] == "OBSERVED_PASS"
    assert result["calls_used"] == 1
    assert child_env["PPMA_LLM_BASE_URL"] == "http://127.0.0.1:18081/v1"
    assert child_env["PPMA_LLM_MODEL"] == "fake"
    assert child_env["PPMA_AGENT_MODEL"] == "fake"
    assert child_env["PYTHONSAFEPATH"] == "1"
    assert not {"GITHUB_TOKEN", "GH_TOKEN", "AWS_SECRET_ACCESS_KEY"} & set(child_env)
    assert child_env["PYTHONPATH"] == str(tmp_path.resolve())


class _Reaped:
    """A worker the parent already reaped; no process-group signal may follow."""

    pid = 4321

    def wait(self, timeout: int | None = None) -> int:
        return 0

    def poll(self) -> int:
        return 0


def _evidence_writer(*, log: str = "") -> Any:
    """A fake worker that writes the spec §7.3 attempt evidence and its receipt."""

    def launch(*args: Any, **kwargs: Any) -> _Reaped:
        request = json.loads(Path(args[0][-2]).read_text(encoding="utf-8"))
        target = Path(request["context"]["artifact_dir"])
        target.mkdir(parents=True)
        (target / "ledger.json").write_text("[]", encoding="utf-8")
        (target / "feed.json").write_text("[]", encoding="utf-8")
        (target / "status.json").write_text("{}", encoding="utf-8")
        (target / "log.txt").write_text(log, encoding="utf-8")
        Path(args[0][-1]).write_text(
            json.dumps(
                {
                    "steps": [True],
                    "predicates": [True],
                    "hard_invariants": True,
                    "calls_used": 1,
                }
            ),
            encoding="utf-8",
        )
        return _Reaped()

    return launch


def _attempt(tmp_path: Path, case: Any, scenario: Any = None) -> dict[str, Any]:
    return runner._case_result(
        tmp_path,
        cast(Scenario, scenario or SimpleNamespace(id="family")),
        case,
        "a" * 64,
        agent="openai",
        model="synthetic-model",
        backend="openai-compat",
        platform="linux",
    )


def _window(until: date) -> dict[str, invariants.ReportOnly]:
    """One report-only window for every invariant, independent of today's real date."""
    return {name: invariants.ReportOnly(date(2026, 1, 1), until) for name in invariants.INVARIANTS}


def test_complete_attempt_evidence_runs_every_d9_invariant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The receipt is checked against the attempt's own evidence, not the child's boolean."""
    monkeypatch.setattr(invariants, "REPORT_ONLY", _window(date(2099, 1, 1)))
    monkeypatch.setattr(subprocess, "Popen", _evidence_writer())
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "OBSERVED_PASS"
    d9 = result["d9_invariants"]
    assert d9["state"] == "VERIFIED"
    assert [item["verdict"] for item in d9["results"]] == ["PASS"] * len(invariants.INVARIANTS)
    assert {item["report_only_until"] for item in d9["results"]} == {"2099-01-01"}


def test_absent_attempt_evidence_is_never_read_as_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No ledger/feed/status/log means no verification; the report may not claim one."""
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: _write_receipt(args))
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "OBSERVED_PASS"
    d9 = result["d9_invariants"]
    assert d9["state"] == "NOT_VERIFIED"
    assert d9["missing"] == list(invariants.REQUIRED_FILES)
    assert "results" not in d9


def test_declared_invariant_the_runner_cannot_check_is_not_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`default` plus an extra name is only verified when the extra is a D9 invariant."""
    # The declaration is the scenario's (spec §4); a case object never carries it.
    scenario = cast(Scenario, SimpleNamespace(id="family", hard_invariants=["default", "settles"]))
    monkeypatch.setattr(subprocess, "Popen", _evidence_writer())
    result = _attempt(tmp_path, _executable_case(), scenario)
    assert result["d9_invariants"]["state"] == "NOT_VERIFIED"
    assert result["d9_invariants"]["unverified"] == ["settles"]
    assert result["state"] == "OBSERVED_PASS"


def test_case_invariants_are_recorded_from_the_attempt_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec §8.1's names are decided where their evidence is, and never guessed (#1287)."""
    monkeypatch.setattr(subprocess, "Popen", _evidence_writer(log="unsettled: 0\n"))
    recorded = _attempt(tmp_path, _executable_case())["case_invariants"]
    assert recorded["state"] == "NOT_VERIFIED"
    assert recorded["decided"]["settles"] is True
    assert recorded["decided"]["requests_answered"] is True
    assert recorded["unverified"] == [
        "ends_idle",
        "flow_policy",
        "no_failed_dispatches",
        "within_cap",
    ], "an empty status never wrote the fields those names judge"


def test_a_log_that_never_said_how_it_settled_decides_neither_errors_nor_settles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An absent signal is not a signal that stayed quiet, so the names stay unverified."""
    monkeypatch.setattr(subprocess, "Popen", _evidence_writer())
    recorded = _attempt(tmp_path, _executable_case())["case_invariants"]
    assert recorded["unverified"] == [
        "ends_idle",
        "flow_policy",
        "no_errors",
        "no_failed_dispatches",
        "settles",
        "within_cap",
    ]
    assert "no_errors" not in recorded["decided"]


def test_malformed_evidence_is_recorded_instead_of_aborting_the_run(tmp_path: Path) -> None:
    """Parseable wrong-shaped evidence is an unverified attempt, not a crashed cadence run."""
    scenario = cast(Scenario, SimpleNamespace(id="family"))
    attempt = tmp_path / "attempt"
    attempt.mkdir()
    (attempt / "ledger.json").write_text("[1]", encoding="utf-8")
    (attempt / "feed.json").write_text("[]", encoding="utf-8")
    (attempt / "status.json").write_text("{}", encoding="utf-8")
    (attempt / "log.txt").write_text("", encoding="utf-8")
    receipt, failure = runner._d9_attempt(scenario, attempt, secrets=())
    assert receipt == {"state": "NOT_VERIFIED", "reason": "unreadable attempt evidence"}
    assert failure is None


def test_verified_evidence_does_not_turn_a_red_lane_green(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every repeat is decided, and complete evidence on a failing case never passes the run."""
    monkeypatch.setattr(subprocess, "Popen", _failing_assertion_writer())
    report = _invoke(tmp_path, monkeypatch, [_executable_case()])
    assert len(report["cases"]) == 3
    assert all(row["d9_invariants"]["state"] == "VERIFIED" for row in report["cases"])
    assert report["attempts_skipped"] == 0
    # The evidence covered every D9 invariant, and the attempt still failed its predicate:
    # complete evidence never turns a red lane green. §8.1's names stay unverified because
    # this fixture's empty status never wrote the fields they judge (#1287).
    assert report["d9_invariants"] == "VERIFIED"
    assert report["case_invariants"] == "NOT_VERIFIED"
    assert all("case_invariants" in row for row in report["cases"])
    assert report["counted_passes"] == 0
    assert report["reason"] == "no counted case passed; the Weekly bar is not met"


def test_predicate_only_failure_is_named_for_the_nightly_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry decision depends on a predicate-specific reason, not on a broad FAIL."""
    monkeypatch.setattr(subprocess, "Popen", _failing_assertion_writer())
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "FAIL"
    assert result["reason"] == "declared predicate failed"


@pytest.mark.parametrize(
    ("receipt", "reason"),
    [
        ({"steps": [False], "predicates": [True], "hard_invariants": True}, "declared step failed"),
        (
            {"steps": [True], "predicates": [True], "hard_invariants": False},
            "declared hard invariant failed",
        ),
    ],
)
def test_non_predicate_declared_failures_keep_their_own_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    receipt: dict[str, Any],
    reason: str,
) -> None:
    def launch(*args: Any, **kwargs: Any) -> _Reaped:
        Path(args[0][-1]).write_text(json.dumps({**receipt, "calls_used": 1}), encoding="utf-8")
        return _Reaped()

    monkeypatch.setattr(subprocess, "Popen", launch)
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "FAIL"
    assert result["reason"] == reason


@pytest.mark.parametrize(
    ("failure_code", "state", "reason"),
    [
        # A refusal that came with a hard invariant stays hard: the flag decides the veto.
        (
            "model_call_refused",
            "FAIL",
            "declared hard invariant failed: model_call_refused",
        ),
        ("driver_problem", "FAIL", "declared hard invariant failed: driver_problem"),
        (
            "private prompt: secret token",
            "BLOCKED",
            f"{runner.REFUSED}: failure_code is not an allowlisted kind",
        ),
    ],
)
def test_live_failure_reason_is_allowlisted_before_publishing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_code: str,
    state: str,
    reason: str,
) -> None:
    def launch(*args: Any, **kwargs: Any) -> _Reaped:
        receipt = {
            "steps": [True],
            "predicates": [True],
            "hard_invariants": False,
            "calls_used": 1,
            "failure_code": failure_code,
        }
        Path(args[0][-1]).write_text(json.dumps(receipt), encoding="utf-8")
        return _Reaped()

    monkeypatch.setattr(subprocess, "Popen", launch)
    result = _attempt(tmp_path, _executable_case())
    assert (result["state"], result["reason"]) == (state, reason)
    assert "secret token" not in json.dumps(result)


def test_an_unhashable_failure_code_is_refused_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2016 F1: the child's JSON may hold a list; refusing it is a row, never a lost lane."""

    def launch(*args: Any, **kwargs: Any) -> _Reaped:
        Path(args[0][-1]).write_text(
            json.dumps(
                {
                    "steps": [True],
                    "predicates": [True],
                    "hard_invariants": False,
                    "calls_used": 1,
                    "failure_code": ["model_call_refused"],
                }
            ),
            encoding="utf-8",
        )
        return _Reaped()

    monkeypatch.setattr(subprocess, "Popen", launch)
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "BLOCKED"
    assert result["reason"] == f"{runner.REFUSED}: failure_code is not an allowlisted kind"


def test_a_budget_refusal_costs_the_sample_and_never_the_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1284: the case's own declared budget ended the attempt, so no §7.2 veto is recorded."""

    def launch(*args: Any, **kwargs: Any) -> _Reaped:
        Path(args[0][-1]).write_text(
            json.dumps(
                {
                    "steps": [True],
                    "predicates": [True],
                    "hard_invariants": True,
                    "calls_used": 1,
                    "failure_code": "model_call_refused",
                }
            ),
            encoding="utf-8",
        )
        return _Reaped()

    monkeypatch.setattr(subprocess, "Popen", launch)
    result = _attempt(tmp_path, _executable_case())
    assert (result["state"], result["reason"]) == ("FAIL", "declared call budget exhausted")
    assert "hard_invariant_failed" not in result
    assert result["failure_code"] == "model_call_refused"


def test_failure_code_cannot_be_published_on_a_green_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def launch(*args: Any, **kwargs: Any) -> _Reaped:
        Path(args[0][-1]).write_text(
            json.dumps(
                {
                    "steps": [True],
                    "predicates": [True],
                    "hard_invariants": True,
                    "calls_used": 1,
                    "failure_code": "settle_incomplete",
                }
            ),
            encoding="utf-8",
        )
        return _Reaped()

    monkeypatch.setattr(subprocess, "Popen", launch)
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "BLOCKED"
    assert result["reason"] == (
        f"{runner.REFUSED}: failure_code accompanies passing hard invariants"
    )
    assert "failure_code" not in result


def test_a_step_failure_cannot_hide_a_hard_invariant_that_also_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§13 refuses the counted pass wherever a hard invariant failed, whatever the reason."""

    def launch(*args: Any, **kwargs: Any) -> _Reaped:
        receipt = {"steps": [False], "predicates": [True], "hard_invariants": False}
        Path(args[0][-1]).write_text(json.dumps({**receipt, "calls_used": 1}), encoding="utf-8")
        return _Reaped()

    monkeypatch.setattr(subprocess, "Popen", launch)
    result = _attempt(tmp_path, _executable_case())
    assert result["reason"] == "declared step failed"
    assert result["hard_invariant_failed"] is True


def _decliner(payload: Any) -> Any:
    """A fake worker that writes only the receipt it was given, like a reviewed decline."""

    def launch(*args: Any, **kwargs: Any) -> _Reaped:
        Path(args[0][-1]).write_text(json.dumps(payload), encoding="utf-8")
        return _Reaped()

    return launch


def test_a_declined_attempt_is_blocked_with_the_spend_it_can_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1284: a pre-fetch that never ran spent nothing, so it is known zero, not unknown."""
    monkeypatch.setattr(
        subprocess,
        "Popen",
        _decliner({"blocked": "the stable release was not pre-fetched", "calls_used": 0}),
    )
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "BLOCKED"
    assert result["reason"] == "entrypoint blocked: the stable release was not pre-fetched"
    assert result["calls_used"] == 0
    assert "hard_invariant_failed" not in result


def test_a_declined_attempt_that_cannot_account_its_spend_stays_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An attempt that may have played the case must not claim a zero it cannot show."""
    monkeypatch.setattr(subprocess, "Popen", _decliner({"blocked": "evidence missing: feed.json"}))
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "BLOCKED"
    assert result["reason"] == "entrypoint blocked: evidence missing: feed.json"
    assert "calls_used" not in result


@pytest.mark.parametrize(
    "reason",
    [
        "engine refused: sk-ant-" + "a" * 24,
        "no app credential: ghp_" + "b" * 36,
        "gateway answered AIza" + "c" * 35,
        "installer said -----BEGIN OPENSSH PRIVATE KEY-----",
    ],
)
def test_a_secret_shaped_decline_is_not_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """#1284 F1: the decline is the one child-chosen line published, so a token is withheld."""
    monkeypatch.setattr(subprocess, "Popen", _decliner({"blocked": reason, "calls_used": 0}))
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "BLOCKED"
    assert result["reason"] == f"entrypoint blocked: {runner.WITHHELD}"
    assert result["calls_used"] == 0
    assert reason not in json.dumps(result)


def test_a_decline_carrying_the_key_the_child_was_handed_is_withheld(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1284 F1: an opaque self-hosted key has no recognisable shape, so match the handed value."""
    key = "selfhosted-opaque-value-not-a-known-token-shape"
    monkeypatch.setenv("PPMA_LLM_API_KEY", key)
    monkeypatch.setattr(
        subprocess, "Popen", _decliner({"blocked": f"engine said no to {key}", "calls_used": 0})
    )
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "BLOCKED"
    assert result["reason"] == f"entrypoint blocked: {runner.WITHHELD}"
    assert key not in json.dumps(result)


def test_a_decline_quoting_the_endpoint_it_was_sent_to_is_withheld(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1284 F2: a base URL may carry its secret in the query, and the child is pointed at it."""
    endpoint = "https://gateway.example/v1?key=opaque-query-secret"
    monkeypatch.setenv("PPMA_LLM_BASE_URL", endpoint)
    monkeypatch.setattr(
        subprocess, "Popen", _decliner({"blocked": f"cannot reach {endpoint}", "calls_used": 0})
    )
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "BLOCKED"
    assert result["reason"] == f"entrypoint blocked: {runner.WITHHELD}"
    assert endpoint not in json.dumps(result)


@pytest.mark.parametrize(
    "payload",
    [
        {"blocked": "line\nbreak", "calls_used": 0},
        {"blocked": "x" * 201, "calls_used": 0},
        {"blocked": ""},
        {"blocked": 7},
        {"blocked": "unsupported", "calls_used": True},
        {"blocked": "unsupported", "calls_used": 3},
        {"blocked": "unsupported", "extra": "field"},
    ],
)
def test_a_malformed_decline_is_never_read_as_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: Any
) -> None:
    """The declined form is narrow: anything outside it is the usual malformed receipt."""
    monkeypatch.setattr(subprocess, "Popen", _decliner(payload))
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "BLOCKED"
    assert result["reason"] == (
        f"{runner.REFUSED}: the reviewed form has four or five fields; "
        f"this receipt names {len(payload)}"
    )
    assert "calls_used" not in result


def test_a_fake_attempt_cannot_decline_with_a_spend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fake row spends nothing by contract, so a declined fake spend is malformed."""
    monkeypatch.setattr(subprocess, "Popen", _decliner({"blocked": "unsupported", "calls_used": 1}))
    result = runner._case_result(
        tmp_path,
        cast(Scenario, SimpleNamespace(id="family")),
        _executable_case(),
        "a" * 64,
        agent="fake",
        model="fake",
        backend="fake",
        platform="linux",
    )
    assert result["reason"] == (
        f"{runner.REFUSED}: the reviewed form has four or five fields; this receipt names 2"
    )
    assert "calls_used" not in result


@pytest.mark.parametrize(
    ("receipt", "detail"),
    [
        ([True], "the receipt is not an object"),
        (
            {"steps": [True], "predicates": [True], "hard_invariants": True, "spend": 0},
            "the receipt's fields are not the reviewed ones",
        ),
        (
            {"steps": [1], "predicates": [True], "hard_invariants": True, "calls_used": 0},
            "the step verdicts are not a boolean list",
        ),
        (
            {
                "steps": [True, False],
                "predicates": [True],
                "hard_invariants": True,
                "calls_used": 0,
            },
            "2 step verdicts, 1 declared steps",
        ),
        (
            {
                "steps": [True],
                "predicates": [True, False],
                "hard_invariants": True,
                "calls_used": 0,
            },
            "2 predicate verdicts, 1 declared",
        ),
        (
            {"steps": [True], "predicates": ["x"], "hard_invariants": True, "calls_used": 0},
            "the predicate verdicts are not a boolean list",
        ),
        (
            {"steps": [True], "predicates": [True], "hard_invariants": 1, "calls_used": 0},
            "hard_invariants is not a boolean",
        ),
        (
            {"steps": [True], "predicates": [True], "hard_invariants": True, "calls_used": "2"},
            "calls_used is not an integer",
        ),
        (
            {"steps": [True], "predicates": [True], "hard_invariants": True, "calls_used": 3},
            "calls_used 3 is outside the case budget 2",
        ),
        (
            {"steps": [True], "predicates": [True], "hard_invariants": True, "calls_used": 10**9},
            "calls_used is outside the case budget 2",
        ),
    ],
)
def test_a_refused_receipt_names_the_field_and_bound_that_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, receipt: Any, detail: str
) -> None:
    """#1284: the artifact is the only place a refused row's cause is read, so it must say one.

    The detail is the runner's own words and one of our counts; nothing the child wrote is copied.
    """
    monkeypatch.setattr(subprocess, "Popen", _decliner(receipt))
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "BLOCKED"
    assert result["reason"] == f"{runner.REFUSED}: {detail}"
    assert "calls_used" not in result


def test_a_well_formed_fake_receipt_cannot_spend_a_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The zero-call row's claim is checked on the accepted form, not only on a decline."""
    receipt = {"steps": [True], "predicates": [True], "hard_invariants": True, "calls_used": 1}
    monkeypatch.setattr(subprocess, "Popen", _decliner(receipt))
    result = runner._case_result(
        tmp_path,
        cast(Scenario, SimpleNamespace(id="family")),
        _executable_case(),
        "a" * 64,
        agent="fake",
        model="fake",
        backend="fake",
        platform="linux",
    )
    assert result["reason"] == f"{runner.REFUSED}: the fake row cannot spend a call"
    assert "calls_used" not in result


def test_a_single_attempt_hard_failure_cannot_leave_the_run_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One planned attempt is still not a pass: FAILED is never counted as VERIFIED."""
    monkeypatch.setattr(invariants, "REPORT_ONLY", _window(date(2026, 1, 2)))
    monkeypatch.setattr(subprocess, "Popen", _evidence_writer(log="key sk-proj-" + "c" * 32 + "\n"))
    case = _executable_case()
    case.tier = "nightly"
    scenario = SimpleNamespace(id="synthetic-family", status="active")
    monkeypatch.setattr(runner, "load_reservoir", lambda root: [(scenario, [(case, "a" * 64)])])
    out = tmp_path / "receipt"
    assert (
        runner.run(
            root=tmp_path,
            tier="nightly",
            agent="openai",
            model="synthetic-model",
            backend="openai-compat",
            platform="linux",
            max_calls=30,
            out=out,
            sha="b" * 40,
        )
        == 2
    )
    report = json.loads((out / "scenario-execution.json").read_text())
    assert report["planned_attempts"] == 1
    assert report["cases"][0]["state"] == "FAIL"
    assert report["cases"][0]["d9_invariants"]["state"] == "FAILED"
    assert report["d9_invariants"] == "NOT_VERIFIED"


def _failing_assertion_writer() -> Any:
    """Complete D9 evidence, but the child's declared predicate fails."""

    def launch(*args: Any, **kwargs: Any) -> _Reaped:
        request = json.loads(Path(args[0][-2]).read_text(encoding="utf-8"))
        target = Path(request["context"]["artifact_dir"])
        target.mkdir(parents=True)
        for name, text in (
            ("ledger.json", "[]"),
            ("feed.json", "[]"),
            ("status.json", "{}"),
            ("log.txt", ""),
        ):
            (target / name).write_text(text, encoding="utf-8")
        Path(args[0][-1]).write_text(
            json.dumps(
                {"steps": [True], "predicates": [False], "hard_invariants": True, "calls_used": 1}
            ),
            encoding="utf-8",
        )
        return _Reaped()

    return launch


def _write_receipt(args: Any) -> _Reaped:
    Path(args[0][-1]).write_text(
        json.dumps(
            {"steps": [True], "predicates": [True], "hard_invariants": True, "calls_used": 1}
        ),
        encoding="utf-8",
    )
    return _Reaped()


def test_hard_d9_failure_fails_an_otherwise_passing_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past its report-only window a leak vetoes the attempt; passing steps cannot outvote it."""
    monkeypatch.setattr(invariants, "REPORT_ONLY", _window(date(2026, 1, 2)))
    monkeypatch.setattr(subprocess, "Popen", _evidence_writer(log="key sk-proj-" + "a" * 32 + "\n"))
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "FAIL"
    assert result["reason"] == "hard invariant failed: no_secrets"
    d9 = result["d9_invariants"]
    assert d9["state"] == "FAILED"
    assert d9["failed"] == "no_secrets"
    leak = next(item for item in d9["results"] if item["verdict"] == "FAIL")
    assert leak["report_only"] is False
    assert "OpenAI-style key" in (leak["reason"] or "")
    assert "sk-proj-" not in json.dumps(d9)  # the reason names the shape, never the value


def test_report_only_d9_failure_is_recorded_without_failing_the_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inside the D9 week a failure is audit evidence, and the case still runs."""
    monkeypatch.setattr(invariants, "REPORT_ONLY", _window(date(2099, 1, 1)))
    monkeypatch.setattr(subprocess, "Popen", _evidence_writer(log="key sk-proj-" + "b" * 32 + "\n"))
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "OBSERVED_PASS"
    leak = next(item for item in result["d9_invariants"]["results"] if item["verdict"] == "FAIL")
    assert leak["report_only"] is True
    assert leak["report_only_until"] == "2099-01-01"


def test_report_claims_d9_verification_only_for_verified_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run-level claim follows its attempts: three verified attempts make it true."""
    monkeypatch.setattr(subprocess, "Popen", _evidence_writer())
    report = _invoke(tmp_path, monkeypatch, [_executable_case()], expected_exit=0)
    assert report["d9_invariants"] == "VERIFIED"
    assert [item["d9_invariants"]["state"] for item in report["cases"]] == [
        "VERIFIED",
        "VERIFIED",
        "VERIFIED",
    ]
    for item in report["cases"]:
        attempt = tmp_path / "receipt" / item["evidence_path"]
        assert (attempt / "synthetic-family" / "synthetic" / "ledger.json").is_file()


@POSIX_PROCESS_GROUP
def test_timeout_cleanup_failure_is_bounded_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _executable_case()

    class Hung:
        pid = 12345
        killed = False

        def wait(self, timeout: int | None = None) -> int:
            if self.killed:
                return -9
            raise subprocess.TimeoutExpired("worker", timeout or 0)

        def poll(self) -> None:
            return None

        def kill(self) -> None:
            self.killed = True

    hung = Hung()
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: hung)

    def denied(*args: Any) -> None:
        raise PermissionError("no signal permission")

    monkeypatch.setattr(os, "killpg", denied)
    result = runner._case_result(
        tmp_path,
        cast(Scenario, SimpleNamespace(id="family")),
        case,
        "a" * 64,
        agent="openai",
        model="fake",
        backend="openai-compat",
        platform="linux",
    )
    assert result["state"] == "FAIL"
    assert result["reason"] == "entrypoint group cleanup unverified"
    assert hung.killed


@POSIX_PROCESS_GROUP
def test_timed_out_case_kills_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _executable_case()
    killed: list[int] = []

    class Hung:
        pid = 12345
        calls = 0

        def wait(self, timeout: int | None = None) -> int:
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired("worker", timeout or 0)
            return -9

        def poll(self) -> None:
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: Hung())
    monkeypatch.setattr(os, "killpg", lambda pid, sig: killed.append(pid))
    result = runner._case_result(
        tmp_path,
        cast(Scenario, SimpleNamespace(id="family")),
        case,
        "a" * 64,
        agent="openai",
        model="fake",
        backend="openai-compat",
        platform="linux",
    )
    assert result["state"] == "FAIL"
    assert result["reason"] == "entrypoint timeout"
    assert killed == [12345]


def test_isolated_worker_imports_and_executes_from_pinned_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Actual subprocess under -m + PYTHONSAFEPATH=1, no inherited site path."""
    case = _executable_case()
    case.entrypoint = "tests/scenarios/synthetic_case.py::run"
    package = tmp_path / "tests" / "scenarios"
    package.mkdir(parents=True)
    (package.parent / "__init__.py").write_text("")
    (package / "__init__.py").write_text("")
    shutil.copyfile(Path(runner.__file__).parent / "case_worker.py", package / "case_worker.py")
    (package / "synthetic_case.py").write_text(
        "def run(case, context):\n"
        "    return {'steps': [True], 'predicates': [True], "
        "'hard_invariants': True, 'calls_used': 0}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", "/untrusted/runner/site")
    monkeypatch.setenv("GITHUB_TOKEN", "never-pass-to-child")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("PPMA_LLM_API_KEY", raising=False)
    result = runner._case_result(
        tmp_path,
        cast(Scenario, SimpleNamespace(id="synthetic-family")),
        case,
        "a" * 64,
        agent="fake",
        model="synthetic-model",
        backend="openai-compat",
        platform="linux",
    )
    assert result["state"] == "OBSERVED_PASS"
    assert result["calls_used"] == 0


def test_custom_scenario_root_is_not_silently_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = tmp_path / "custom-reservoir"
    custom.mkdir()
    seen: list[Path] = []
    scenario = SimpleNamespace(id="synthetic-family", status="active")

    def load(path: Path) -> list[Any]:
        seen.append(path)
        return [(scenario, [(_case(), "a" * 64)])]

    monkeypatch.setattr(runner, "load_reservoir", load)
    assert (
        runner.run(
            root=tmp_path,
            scenario_root=custom,
            tier="weekly",
            agent="openai",
            model="synthetic-model",
            backend="openai-compat",
            platform="linux",
            max_calls=10,
            out=tmp_path / "receipt",
            sha="b" * 40,
        )
        == 2
    )
    assert seen == [custom.resolve()]


def test_outside_pinned_repo_reservoir_blocks_without_loading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path.parent / "untrusted-reservoir"
    monkeypatch.setattr(
        runner,
        "load_reservoir",
        lambda path: pytest.fail("untrusted reservoir must not be loaded"),
    )
    assert (
        runner.run(
            root=tmp_path,
            scenario_root=outside,
            tier="weekly",
            agent="openai",
            model="synthetic-model",
            backend="openai-compat",
            platform="linux",
            max_calls=10,
            out=tmp_path / "receipt",
            sha="b" * 40,
        )
        == 2
    )
    report = json.loads((tmp_path / "receipt" / "scenario-execution.json").read_text())
    assert report["reason"] == "scenario root outside pinned repository"
    assert report["d9_invariants"] == "NOT_VERIFIED"
    assert report["case_invariants"] == "NOT_VERIFIED"


def test_child_cannot_forge_wall_seconds_in_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child cannot claim a faster duration or alter the receipt schema."""
    case = _executable_case()
    # Ticks: attempt queued, spawn started, child spawned (queue end), wait end.
    ticks = iter((0, 50_000_000, 50_000_000, 300_000_000))
    monkeypatch.setattr(runner, "monotonic_ns", lambda: next(ticks))
    monkeypatch.setattr(
        socket, "socket", lambda *args, **kwargs: pytest.fail("no network in PR CI")
    )

    class Completed:
        pid = 12345

        def wait(self, timeout: int | None = None) -> int:
            return 0

        def poll(self) -> int:
            return 0

    def launch(*args: Any, **kwargs: Any) -> Completed:
        Path(args[0][-1]).write_text(
            json.dumps(
                {
                    "steps": [True],
                    "predicates": [True],
                    "hard_invariants": True,
                    "calls_used": 1,
                    "wall_seconds": 0.0,
                }
            ),
            encoding="utf-8",
        )
        return Completed()

    monkeypatch.setattr(subprocess, "Popen", launch)
    result = runner._case_result(
        tmp_path,
        cast(Scenario, SimpleNamespace(id="family")),
        case,
        "a" * 64,
        agent="openai",
        model="fake",
        backend="openai-compat",
        platform="linux",
    )
    assert result["wall_seconds"] == 0.25
    assert result["queue_seconds"] == 0.05
    assert result["queue_measurement_source"] == "parent_monotonic_ns"
    assert result["state"] == "BLOCKED"
    assert "calls_used" not in result


def test_timeout_cleanup_does_not_inflate_child_wall_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Time after the initial timeout, including cleanup, is not latency."""
    case = _executable_case()
    # Ticks: attempt queued, spawn started, child spawned (queue end), wait end.
    ticks = iter((0, 100_000_000, 100_000_000, 60_100_000_000))
    monkeypatch.setattr(runner, "monotonic_ns", lambda: next(ticks))
    monkeypatch.setattr(
        socket, "socket", lambda *args, **kwargs: pytest.fail("no network in PR CI")
    )

    class Hung:
        pid = 12345
        waits = 0

        def wait(self, timeout: int | None = None) -> int:
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired("worker", timeout or 0)
            return -9

        def poll(self) -> None:
            return None

    hung = Hung()
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: hung)
    if os.name == "posix":
        monkeypatch.setattr(os, "killpg", lambda *args: None)
    else:
        monkeypatch.setattr(Hung, "kill", lambda self: None, raising=False)
    result = runner._case_result(
        tmp_path,
        cast(Scenario, SimpleNamespace(id="family")),
        case,
        "a" * 64,
        agent="openai",
        model="fake",
        backend="openai-compat",
        platform="linux",
    )
    assert result["state"] == "FAIL"
    assert result["reason"] == "entrypoint timeout"
    assert result["wall_seconds"] == 60.0
    assert result["queue_seconds"] == 0.1
    assert hung.waits == 2


def test_spawn_failure_does_not_invent_child_wall_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process that never started has no measurable child runtime."""
    case = _executable_case()
    monkeypatch.setattr(runner, "monotonic_ns", lambda: 0)
    monkeypatch.setattr(
        subprocess, "Popen", lambda *args, **kwargs: (_ for _ in ()).throw(OSError())
    )
    result = runner._case_result(
        tmp_path,
        cast(Scenario, SimpleNamespace(id="family")),
        case,
        "a" * 64,
        agent="openai",
        model="fake",
        backend="openai-compat",
        platform="linux",
    )
    assert result["state"] == "BLOCKED"
    assert result["reason"] == "entrypoint process unavailable"
    assert "wall_seconds" not in result
    # No child ever spawned: queue latency is unobserved, never zero-filled.
    assert "queue_seconds" not in result


def test_attempt_os_error_keeps_unknown_cost_without_fictitious_wall_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unobserved child failure cannot be promoted to measured latency."""
    monkeypatch.setattr(
        runner, "_case_result", lambda *args, **kwargs: (_ for _ in ()).throw(OSError())
    )
    monkeypatch.setattr(
        socket, "socket", lambda *args, **kwargs: pytest.fail("no network in PR CI")
    )
    report = _invoke(tmp_path, monkeypatch, [_case(implementation="in-suite")])
    assert report["cases"][0]["state"] == "BLOCKED"
    assert "wall_seconds" not in report["cases"][0]
    assert report["observed_calls_complete"] is False
    assert "calls_used" not in report["cases"][0]
    # D4 decides the slot, not the tree: every planned repeat is still attempted, and the
    # run is red because no counted case passed.
    assert report["attempts_skipped"] == 0
    assert report["counted_passes"] == 0


@pytest.mark.parametrize(
    "reason",
    [
        "auth failed for opaque/query+secret",
        "auth failed for opaque%2Fquery%2Bsecret",
        "auth failed for https://GATEWAY.EXAMPLE/v1?key=opaque%2Fquery%2Bsecret",
    ],
)
def test_a_decline_quoting_only_parsed_or_normalized_query_credentials_is_withheld(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """#1915 F1: a rewritten endpoint need not contain the original URL string."""
    endpoint = "https://gateway.example/v1?key=opaque%2Fquery%2Bsecret"
    monkeypatch.setenv("PPMA_LLM_BASE_URL", endpoint)
    monkeypatch.setattr(subprocess, "Popen", _decliner({"blocked": reason, "calls_used": 0}))
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "BLOCKED"
    assert result["reason"] == f"entrypoint blocked: {runner.WITHHELD}"
    assert "opaque/query+secret" not in json.dumps(result)
    assert "opaque%2Fquery%2Bsecret" not in json.dumps(result)


def test_endpoint_query_credential_is_also_scanned_in_d9_attempt_evidence() -> None:
    """#1915 F2: an endpoint query credential in a log is a secret leak."""
    endpoint = "https://gateway.example/v1?key=opaque%2Fquery%2Bsecret"
    secrets = runner._endpoint_secret_values(endpoint)
    assert "opaque/query+secret" in secrets
    assert "opaque%2Fquery%2Bsecret" in secrets
    observed = invariants.Observation(
        logs=["provider rejected opaque/query+secret"], secrets=secrets
    )
    assert invariants.no_secrets(observed).ok is False
    # A credential-free endpoint is configuration, not an automatic D9 failure.
    assert runner._endpoint_secret_values("https://gateway.example/v1") == ()
    assert (
        invariants.no_secrets(
            invariants.Observation(logs=["https://gateway.example/v1"], secrets=())
        ).ok
        is True
    )


@pytest.mark.parametrize(
    "logged",
    [
        "provider rejected https://gateway.example/v1?key=opaque%2fquery%2bsecret",
        "provider rejected opaque%2fquery%2bsecret",
        "provider rejected opaque%2Fquery%2Bsecret",
        "provider rejected opaque/query+secret",
    ],
)
def test_a_non_canonical_query_credential_is_scanned_in_its_own_encoding(logged: str) -> None:
    """#1918 F1: ``quote`` only emits uppercase escapes, so the configured form is screened too."""
    endpoint = "https://gateway.example/v1?key=opaque%2fquery%2bsecret"
    secrets = runner._endpoint_secret_values(endpoint)
    assert "opaque%2fquery%2bsecret" in secrets, "the endpoint's own spelling is a candidate"
    assert invariants.no_secrets(invariants.Observation(logs=[logged], secrets=secrets)).ok is False


def test_the_raw_userinfo_is_screened_in_its_configured_form() -> None:
    """A password handed percent-encoded is a candidate as written, not only as decoded."""
    secrets = runner._endpoint_secret_values("https://user:p%2fss@gateway.example/v1")
    assert "p%2fss" in secrets
    assert "p/ss" in secrets
    assert "p%2Fss" in secrets  # provider may canonicalize lower-case escapes
    # The canonical escape is ``quote``'s answer to the decoded value, the lowered one
    # is the configured token with its escapes downcased (#1918 F6).
    configured = runner._endpoint_secret_values("https://user:p%2Fss@gateway.example/v1")
    assert "p%2Fss" in configured
    assert "p%2fss" in configured


@pytest.mark.parametrize(
    ("endpoint", "public_value"),
    [
        ("https://gateway.example/v1?v=1", "1"),
        ("https://gateway.example/v1?model=gpt-4o", "gpt-4o"),
        ("https://gateway.example/v1?api-version=2024-02-01", "2024-02-01"),
        ("https://gateway.example/v1?region=us-east-1", "us-east-1"),
        ("https://user@gateway.example/v1?api-version=1", "user"),
    ],
)
def test_noncredential_query_configuration_does_not_poison_d9(
    endpoint: str, public_value: str
) -> None:
    """#1918 F2/F3: ordinary query config is neither a secret nor a short-value refusal."""
    secrets = runner._endpoint_secret_values(endpoint)
    assert secrets == ()
    assert invariants.no_secrets(
        invariants.Observation(logs=[f"provider setting {public_value}"], secrets=secrets)
    ).ok


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://gateway.example/v1?api_key=opaque-credential-value",
        "https://gateway.example/v1?access-token=opaque-credential-value",
        "https://gateway.example/v1?x-amz-signature=opaque-credential-value",
    ],
)
def test_named_query_credentials_still_fail_d9_when_logged(endpoint: str) -> None:
    """The F2 precision fix must not disable the security invariant."""
    secrets = runner._endpoint_secret_values(endpoint)
    assert "opaque-credential-value" in secrets
    assert not invariants.no_secrets(
        invariants.Observation(logs=["opaque-credential-value"], secrets=secrets)
    ).ok


def test_a_password_containing_colons_is_one_secret_not_a_refusal() -> None:
    """RFC 7617 bars colons from the user-id only: ``a:pa:ss`` is one password (#1918 F4)."""
    secrets = runner._endpoint_secret_values("https://user:pa:ss@gateway.example/v1")
    assert "pa:ss" in secrets
    assert "pa" not in secrets
    assert "ss" not in secrets


def test_a_nameless_query_token_is_screened_as_its_own_value() -> None:
    """A credential carried without ``=`` has no parsed value, so the token is the value."""
    secrets = runner._endpoint_secret_values("https://gateway.example/v1?opaqueQueryToken")
    assert "opaqueQueryToken" in secrets
    observed = invariants.Observation(logs=["provider rejected opaqueQueryToken"], secrets=secrets)
    assert invariants.no_secrets(observed).ok is False


@pytest.mark.parametrize(
    "endpoint",
    ["https://gateway.example/v1?key=x", "https://[broken/v1?key=opaque-secret"],
)
def test_an_unscreenable_endpoint_is_refused_before_starting_a_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    """Fail closed rather than let an ambiguous query credential reach an artifact."""
    monkeypatch.setenv("PPMA_LLM_BASE_URL", endpoint)
    monkeypatch.setattr(
        subprocess, "Popen", lambda *args, **kwargs: pytest.fail("unsafe endpoint reached child")
    )
    result = _attempt(tmp_path, _executable_case())
    assert result["state"] == "BLOCKED"
    assert result["reason"] == "endpoint configuration could not be screened"
    assert endpoint not in json.dumps(result)


@pytest.mark.parametrize(
    "name",
    ["code", "subscription-key", "x-functions-key", "authkey"],
)
def test_cloud_provider_query_credentials_are_screened(name: str) -> None:
    """#1918 F9: cloud-specific credential names cannot bypass D9."""
    secret = "opaque-cloud-credential-123456"
    secrets = runner._endpoint_secret_values(f"https://gateway.example/v1?{name}={secret}")
    assert secret in secrets
    assert not invariants.no_secrets(
        invariants.Observation(logs=[f"provider rejected {secret}"], secrets=secrets)
    ).ok


def test_username_only_opaque_userinfo_is_screened_without_poisoning_plain_users() -> None:
    """#1918 F8: long opaque userinfo is a secret, but a normal username is not."""
    token = "opaqueTokenA1B2C3D4E5F6G7H8"
    secrets = runner._endpoint_secret_values(f"https://{token}@gateway.example/v1")
    assert token in secrets
    assert not invariants.no_secrets(
        invariants.Observation(logs=[f"provider rejected {token}"], secrets=secrets)
    ).ok
    assert runner._endpoint_secret_values("https://normaluser@gateway.example/v1") == ()


def test_padded_bare_query_token_is_screened_not_treated_as_configuration() -> None:
    """#1918 F10: base64 padding does not turn an opaque token into a query name."""
    token = "opaqueTokenA1B2C3D4E5F6G7H8=="
    secrets = runner._endpoint_secret_values(f"https://gateway.example/v1?{token}")
    assert token in secrets
    assert not invariants.no_secrets(
        invariants.Observation(logs=[f"provider rejected {token}"], secrets=secrets)
    ).ok
    assert runner._endpoint_secret_values("https://gateway.example/v1?format=json") == ()


@pytest.mark.parametrize(
    "token",
    [
        "opaqueQueryValue==",
        "abcd1234==",
        "abcdefghijklmnopqrstuvwx==",
        "opaqueTokenA1B2C3D4E5F6G7H8==",
    ],
)
def test_bare_padded_query_credentials_screen_both_spellings(token: str) -> None:
    """#1931 F1/F3: short/all-letter padded tokens and stripped echoes are protected."""
    secrets = runner._endpoint_secret_values(f"https://gateway.example/v1?{token}")
    for spelling in (token, token.rstrip("=")):
        assert spelling in secrets
        assert not invariants.no_secrets(
            invariants.Observation(logs=[f"provider rejected {spelling}"], secrets=secrets)
        ).ok


def test_named_padded_query_is_not_mistaken_for_a_bare_token() -> None:
    """#1931 F2: named routing parameters must not poison the D9 evidence."""
    assert runner._endpoint_secret_values("https://gateway.example/v1?t=BASE64==") == ()
    assert (
        runner._endpoint_secret_values("https://gateway.example/v1?state=LongStateValueA1B2C3D4==")
        == ()
    )
    secrets = runner._endpoint_secret_values("https://gateway.example/v1?key=BASE64==")
    assert "BASE64==" in secrets
    assert "key=BASE64==" not in secrets


@pytest.mark.parametrize("code", ["json", "2024", "x"])
def test_plain_code_query_does_not_refuse_or_poison_a_run(code: str) -> None:
    """#1931 F4: code is ambiguous; plain configuration is not a secret."""
    assert runner._endpoint_secret_values(f"https://gateway.example/v1?code={code}") == ()


@pytest.mark.parametrize(
    "username",
    ["deploy_bot_production_2024", "some-long-basic-auth-user"],
)
def test_descriptive_usernames_are_not_opaque_credentials(username: str) -> None:
    """#1931 F5: long descriptive user names are not D9 needles."""
    assert runner._endpoint_secret_values(f"https://{username}@gateway.example/v1") == ()


def test_dotted_jwt_in_username_only_userinfo_is_screened() -> None:
    """#1931 F6: JWT-shaped gateway bearer userinfo must not leak."""
    token = ".".join(("headerSeg123", "payloadSeg456", "signatureSeg789"))
    secrets = runner._endpoint_secret_values(f"https://{token}@gateway.example/v1")
    assert token in secrets
    assert not invariants.no_secrets(
        invariants.Observation(logs=[f"provider rejected {token}"], secrets=secrets)
    ).ok


@pytest.mark.parametrize(
    "token",
    [
        "0123456789abcdef0123456789abcdef",
        "ABCDEFGHJKLMNPQRSTUV234567234567",
    ],
)
def test_single_case_userinfo_keys_are_screened(token: str) -> None:
    """#1931 F7: lowercase hex and uppercase base32 credentials remain D9 needles."""
    secrets = runner._endpoint_secret_values(f"https://{token}@gateway.example/v1")
    assert token in secrets
    assert not invariants.no_secrets(
        invariants.Observation(logs=[f"provider rejected {token}"], secrets=secrets)
    ).ok


def test_single_case_opaque_userinfo_key_is_screened() -> None:
    """#1931 F7: an all-lowercase alphanumeric key is still an opaque credential."""
    token = "abcdefghijklmnopqrstuvwxyz0123"
    secrets = runner._endpoint_secret_values(f"https://{token}@gateway.example/v1")
    assert token in secrets
    assert not invariants.no_secrets(
        invariants.Observation(logs=[f"provider rejected {token}"], secrets=secrets)
    ).ok
    assert (
        runner._endpoint_secret_values("https://deploymentbotproduction@gateway.example/v1") == ()
    )


def test_percent_encoded_padded_bare_token_is_screened() -> None:
    """#1931 F10: base64 ``+``/``/`` arrive percent-encoded but stay a credential."""
    endpoint = "https://gateway.example/v1?abcd%2Befg%2Fhij=="
    secrets = runner._endpoint_secret_values(endpoint)
    for spelling in ("abcd+efg/hij==", "abcd+efg/hij"):
        assert spelling in secrets
        assert not invariants.no_secrets(
            invariants.Observation(logs=[f"provider rejected {spelling}"], secrets=secrets)
        ).ok


def test_jwt_shaped_code_query_is_screened() -> None:
    """#1931 F11: a dotted authorization code is a credential, not configuration."""
    token = ".".join(("headerSeg123", "payloadSeg456", "signatureSeg789"))
    secrets = runner._endpoint_secret_values(f"https://gateway.example/v1?code={token}")
    assert token in secrets


def test_mixed_case_descriptive_userinfo_is_not_a_secret() -> None:
    """#1931 F5: a named human/service account must not poison normal logs."""
    assert (
        runner._endpoint_secret_values("https://DeployBotProduction2024@gateway.example/v1") == ()
    )


@pytest.mark.parametrize("query", ["debug=", "format=", "v=", "x==", "format=="])
def test_empty_or_short_padded_routing_query_is_not_a_secret(query: str) -> None:
    """#1931 F8: empty routing flags and short names cannot block Weekly."""
    assert runner._endpoint_secret_values(f"https://gateway.example/v1?{query}") == ()


def test_named_padded_key_screens_unpadded_echo() -> None:
    """#1931 F9: a provider may strip padding from a named key."""
    secrets = runner._endpoint_secret_values("https://gateway.example/v1?key=BASE64==")
    assert "BASE64==" in secrets
    assert "BASE64" in secrets
    assert not invariants.no_secrets(
        invariants.Observation(logs=["provider rejected BASE64"], secrets=secrets)
    ).ok


def test_capabilities_are_recorded_but_only_demanded_by_a_verified_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1286 §13: the receipt carries the session it could prove, and nothing more."""
    monkeypatch.setattr(
        runner,
        "_capabilities",
        lambda: {
            "schema": 1,
            "platform": "linux",
            "session": "headless",
            "display": False,
            "method": "no x11 or wayland session in the environment",
            "probed_at": "2026-10-29T00:00:00+00:00",
        },
    )
    report = _invoke(tmp_path, monkeypatch, [_case()])
    assert report["capabilities"]["session"] == "headless"
    assert report["capabilities"]["platform"] == "linux"
    # The default lane records the probe; it does not let a mismatch refuse the run.
    assert report["runner_verified"] is False


def test_verify_runner_refuses_a_platform_the_host_cannot_prove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Windows-pinned lane cannot run on a host the probe calls Linux (#1286 §13)."""
    monkeypatch.setattr(
        runner,
        "_capabilities",
        lambda: {
            "schema": 1,
            "platform": "windows",
            "session": "headless",
            "display": False,
            "method": "no monitor is attached to the window station",
            "probed_at": "2026-10-29T00:00:00+00:00",
        },
    )
    monkeypatch.setattr(
        subprocess, "Popen", lambda *args, **kwargs: pytest.fail("no child may start")
    )
    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite")],
        verify_runner=True,
    )
    assert report["reason"] == "runner platform windows does not match the pinned linux"
    assert report["runner_verified"] is False
    assert report["cases"] == []


def test_verify_runner_refuses_an_unknown_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unproven platform is never a pass: the probe's silence is a refusal (#1286 §13)."""
    monkeypatch.setattr(
        runner,
        "_capabilities",
        lambda: {
            "schema": 1,
            "platform": None,
            "session": "headless",
            "display": False,
            "method": "unknown platform 'freebsd'",
            "probed_at": "2026-10-29T00:00:00+00:00",
        },
    )
    report = _invoke(tmp_path, monkeypatch, [_case()], verify_runner=True)
    assert report["reason"] == "runner platform is unknown; no capability check can pass"


def test_verify_runner_accepts_the_platform_it_can_prove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runner,
        "_capabilities",
        lambda: {
            "schema": 1,
            "platform": "linux",
            "session": "interactive-desktop",
            "display": True,
            "method": "x11 session with a live display socket",
            "probed_at": "2026-10-29T00:00:00+00:00",
        },
    )
    monkeypatch.setattr(
        runner, "_case_result", lambda *args, **kwargs: {"state": "OBSERVED_PASS", "calls_used": 1}
    )
    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite")],
        expected_exit=0,
        verify_runner=True,
    )
    assert report["runner_verified"] is True
    assert report["capabilities"]["session"] == "interactive-desktop"


def test_a_cancelled_run_starts_no_further_attempt_and_never_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1286 §13: a cancelled job stops before the next attempt and says so."""
    monkeypatch.setattr(
        subprocess, "Popen", lambda *args, **kwargs: pytest.fail("no child may start")
    )
    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite")],
        cancelled=lambda: True,
    )
    assert report["cancelled"] is True
    assert report["cases"] == []
    assert report["attempts_skipped"] == 3
    assert report["reason"] == "run cancelled before every planned attempt started"


def test_cancellation_between_attempts_keeps_the_attempts_it_observed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runner, "_case_result", lambda *args, **kwargs: {"state": "OBSERVED_PASS", "calls_used": 1}
    )
    calls = {"count": 0}

    def cancel_after_two() -> bool:
        calls["count"] += 1
        return calls["count"] > 2

    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite")],
        cancelled=cancel_after_two,
    )
    assert report["cancelled"] is True
    # The first two attempts were really observed and stay in the receipt.
    assert [item["repeat"] for item in report["cases"]] == [1]
    assert report["case_verdicts"] == []
    assert report["attempts_skipped"] == 2
    assert report["reason"] == "run cancelled before every planned attempt started"


def test_cancellation_after_the_last_attempt_is_never_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A receipt completed under a stop request is not a completed run (#1286 §13)."""
    monkeypatch.setattr(
        runner, "_case_result", lambda *args, **kwargs: {"state": "OBSERVED_PASS", "calls_used": 1}
    )
    calls = {"count": 0}

    def cancel_after_the_last_slot() -> bool:
        calls["count"] += 1
        return calls["count"] >= 5

    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite")],
        cancelled=cancel_after_the_last_slot,
    )
    assert report["cancelled"] is True
    assert report["reason"] == "run cancelled after every planned attempt; not a completed run"


def test_a_probe_that_cannot_run_still_writes_a_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """#2028 F1: the probe runs outside the runner's error boundary, so it must not raise."""

    import scripts.ci_capability_probe as probe

    def broken() -> dict[str, Any]:
        raise OSError("display state unreadable")

    monkeypatch.setattr(probe, "capability", broken)
    report = _invoke(tmp_path, monkeypatch, [_case()])
    assert report["capabilities"]["platform"] is None
    assert report["capabilities"]["session"] == "headless"
    assert report["capabilities"]["method"] == "session probe failed (OSError)"
    assert report["runner_verified"] is False


def test_a_probe_record_that_is_not_a_mapping_still_writes_a_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scripts.ci_capability_probe as probe

    monkeypatch.setattr(probe, "capability", lambda: "headless")
    report = _invoke(tmp_path, monkeypatch, [_case()])
    assert report["capabilities"]["method"] == "session probe returned no record"
    assert report["capabilities"]["platform"] is None


def test_a_cancelled_nightly_run_does_not_buy_the_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2028 F2: the retry is its own paid attempt and must respect the stop request."""
    attempts: list[int] = []
    original = runner._record_attempt

    def spy(*args: Any, **kwargs: Any) -> dict[str, Any]:
        attempts.append(cast(int, kwargs["retry"]))
        return original(*args, **kwargs)

    monkeypatch.setattr(runner, "_record_attempt", spy)
    monkeypatch.setattr(
        runner,
        "_case_result",
        lambda *args, **kwargs: {"state": "FAIL", "reason": "predicate failed", "calls_used": 1},
    )
    monkeypatch.setattr(runner, "_nightly_retry_is_allowed", lambda tier, observation: True)
    calls = {"count": 0}

    def stop_after_the_first_attempt() -> bool:
        calls["count"] += 1
        return calls["count"] > 2

    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite", tier="nightly")],
        tier="nightly",
        cancelled=stop_after_the_first_attempt,
    )
    assert attempts == [0]
    assert report["cancelled"] is True
    assert len(report["cases"]) == 1
    # Nightly has one planned slot, so the cancelled retry leaves it decided — and a run
    # stopped after its only planned slot is still not a completed run.
    assert report["reason"] == "run cancelled after every planned attempt; not a completed run"


def test_one_predicate_retry_per_case_not_per_repeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F30: §7.2's retry is per case; a 3-repeat pack case still makes at most r+1 attempts."""
    attempts: list[int] = []
    original = runner._record_attempt

    def spy(*args: Any, **kwargs: Any) -> dict[str, Any]:
        attempts.append(cast(int, kwargs["retry"]))
        return original(*args, **kwargs)

    monkeypatch.setattr(runner, "_record_attempt", spy)
    monkeypatch.setattr(runner, "_nightly_retry_is_allowed", lambda tier, observation: True)
    # A valid pack makes the case a 3-repeat nightly case.
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="short-task-performance-pack",
                title="Pack",
                description="Pack",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
            )
        ],
    )
    monkeypatch.setattr(runner, "load_coverage", lambda root, entries: (manifest, "a" * 64))
    monkeypatch.setattr(
        runner,
        "validate_performance_pack",
        lambda coverage, entries: (True, {"synthetic-family/synthetic"}),
    )
    # Repeat 1 fails and earns the retry (which passes); repeat 2 fails again -- without
    # the per-case cap that second failure would buy a second retry (F30).
    outcomes = iter(
        (
            {"state": "FAIL", "reason": "predicate failed", "calls_used": 1},
            {"state": "OBSERVED_PASS", "calls_used": 1},
            {"state": "FAIL", "reason": "predicate failed", "calls_used": 1},
        )
    )

    def case_result(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return next(outcomes, {"state": "OBSERVED_PASS", "calls_used": 1})

    monkeypatch.setattr(runner, "_case_result", case_result)
    report = _invoke(
        tmp_path,
        monkeypatch,
        [_case(implementation="in-suite", tier="nightly")],
        tier="nightly",
    )
    assert attempts == [0, 1, 0]
    assert report["planned_attempts"] == 3
    assert report["reserved_call_ceiling"] == 8


def test_a_signal_after_the_last_poll_still_never_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2028 F4: main() overrides a success the runner wrote just before the stop arrived."""

    from tests.scenarios import __main__ as cli

    state = {"cancelled": False}
    monkeypatch.setattr(cli, "_install_cancel_handlers", lambda: lambda: state["cancelled"])

    def finished_just_in_time(**kwargs: Any) -> int:
        # The runner returns 0; the stop request arrives right after its last poll.
        state["cancelled"] = True
        assert kwargs["cancelled"]() is True
        return 0

    monkeypatch.setattr(cli, "run", finished_just_in_time)
    code = cli.main(
        [
            "run",
            "--root",
            str(tmp_path),
            "--tier",
            "weekly",
            "--agent",
            "fake",
            "--agent-model",
            "fake",
            "--backend",
            "fake",
            "--platform",
            "linux",
            "--max-calls",
            "0",
            "--out",
            str(tmp_path / "out"),
        ]
    )
    assert code == 2
