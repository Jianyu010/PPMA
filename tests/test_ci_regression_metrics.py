"""Strict offline negative coverage for release metric baselines (#1287)."""

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from threading import Event
from typing import Any, Self
from unittest.mock import patch

import pytest

from scripts.ci_regression_metrics import (
    MetricsError,
    _compare_from_snapshot,
    _digest,
    _escalates,
    _history_lock,
    compare,
    compare_scenario,
    extract,
    ingest,
    markdown_summary,
    reset,
    scenario_markdown,
)
from scripts.ci_regression_metrics import main as metrics_main

SHA = "a" * 40
HASH = "b" * 64


def run(
    index: int,
    value: float = 100,
    *,
    repeats: int = 3,
    verdict: str = "PASS",
) -> dict[str, Any]:
    """A synthetic, green scenario report, not a real model observation."""
    return {
        "schema_version": 1,
        "run_id": f"run-{index}",
        "sha": SHA,
        "started_at": f"2026-10-{index:02}T11:00:00Z",
        "finished_at": f"2026-10-{index:02}T12:00:00Z",
        "platform": "linux",
        "backend": "openai-compat",
        "agent": "openai",
        "model": "fixed-model",
        "judge": {"model": "fixed-judge", "rubric_version": "rubric-1"},
        "environment": {
            "id": "linux-x64-gate-image-1",
            "os_version": "Ubuntu 24.04",
            "architecture": "x86_64",
            "runner_class": "gate-x64",
        },
        "cost_model": None,
        "verdict": verdict,
        "scenarios": [
            {
                "id": "core-confidence",
                "verdict": verdict,
                "cases": [
                    {
                        "id": "respond-once",
                        "case_hash": HASH,
                        "status": "active",
                        "verdict": verdict,
                        "attempts": [
                            {
                                "repeat": k + 1,
                                "verdict": verdict,
                                "metrics": {
                                    "model_calls": 7,
                                    "input_tokens": value,
                                    "output_tokens": 20,
                                    "cache_read_tokens": 60,
                                    "cache_write_tokens": 5,
                                    "wall_seconds": value,
                                    "complete_seconds": value,
                                    "accuracy_score": 0.9,
                                    "peak_rss_bytes": 400_000,
                                    "rss_growth_bytes": 1000,
                                    "cost_usd": None,
                                },
                                # A runner may carry private data, but the artifact cannot.
                                "private_user_prompt": "TOP_SECRET_REAL_PROMPT",
                            }
                            for k in range(repeats)
                        ],
                    }
                ],
            }
        ],
    }


def scenario_run(
    index: int,
    values: dict[str, float],
    *,
    scenario: str = "core-confidence",
    repeats: int = 3,
) -> dict[str, Any]:
    """A synthetic green run whose one scenario holds one case per entry of ``values``."""
    report = run(index, repeats=repeats)
    template = report["scenarios"][0]["cases"][0]
    cases = []
    for name, value in values.items():
        case = deepcopy(template)
        case["id"] = name
        case["case_hash"] = hashlib.sha256(f"{scenario}/{name}".encode()).hexdigest()
        for attempt in case["attempts"]:
            attempt["metrics"]["input_tokens"] = value
            attempt["metrics"]["wall_seconds"] = value
        cases.append(case)
    report["scenarios"][0]["id"] = scenario
    report["scenarios"][0]["cases"] = cases
    return report


class TestRegressionMetrics(unittest.TestCase):
    """A real isolated history for every case; zero network/model use."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.history = self.path / "shared-artifacts"

    def _ingest(self, report: dict[str, Any]) -> dict[str, int]:
        file = self.path / "run.json"
        file.write_text(json.dumps(report))
        return ingest(self.history, file, SHA)

    def test_lock_release_failure_preserves_primary_error(self) -> None:
        # The cleanup failure must not replace the real import/compare failure.
        with (
            patch.object(Path, "rmdir", side_effect=PermissionError("synthetic release failure")),
            pytest.raises(MetricsError, match="original evidence failure") as caught,
            _history_lock(self.history),
        ):
            raise MetricsError("original evidence failure")
        assert any(
            "metric history lock release failed" in note
            for note in getattr(caught.value, "__notes__", [])
        )

    def test_lock_release_failure_after_success_fails_closed(self) -> None:
        # A lock that cannot be released is not proof of a safe committed state.
        with (
            patch.object(Path, "rmdir", side_effect=PermissionError("synthetic release failure")),
            pytest.raises(MetricsError, match="metric history lock release failed"),
            _history_lock(self.history),
        ):
            pass

    def test_cli_surfaces_lock_cleanup_note_and_preserves_error(self) -> None:
        failure = MetricsError("original evidence failure")
        failure.add_note("metric history lock release failed (PermissionError)")
        stderr = io.StringIO()
        with (
            patch("scripts.ci_regression_metrics.ingest", side_effect=failure),
            patch.object(sys, "stderr", stderr),
        ):
            code = metrics_main(
                [
                    "ingest",
                    "--history",
                    str(self.history),
                    "--run",
                    str(self.path / "synthetic-run.json"),
                    "--expected-sha",
                    SHA,
                ]
            )
        assert code == 2
        output = stderr.getvalue()
        assert "original evidence failure" in output
        assert "metric history lock release failed" in output
        assert "inspect the lock before retrying" in output

    def _five(self) -> None:
        for i in range(1, 6):
            assert self._ingest(run(i))["inserted"] == 1

    def _compare(self, candidate: dict[str, Any]) -> dict[str, Any]:
        return compare(self.history, extract(candidate, SHA)[0])

    def test_missing_history_read_does_not_create_a_directory(self) -> None:
        assert self._compare(run(7))["state"] == "NO_BASELINE"
        assert not self.history.exists()

    def test_symlinked_history_subdirectories_fail_closed_for_readers_and_writers(self) -> None:
        """F1 on #1656: POSIX snapshots must not follow external records or resets."""
        from scripts.ci_regression_metrics import _load_history

        self.history.mkdir()
        candidate = extract(run(7), SHA)[0]
        for subdirectory in ("records", "resets"):
            with self.subTest(subdirectory=subdirectory):
                outside = self.path / f"external-{subdirectory}"
                outside.mkdir()
                sentinel = outside / "do-not-touch"
                sentinel.write_text("external evidence must remain untouched")
                linked = self.history / subdirectory
                try:
                    linked.symlink_to(outside, target_is_directory=True)
                except (OSError, NotImplementedError) as exc:
                    self.skipTest(f"directory symlinks unavailable: {exc}")
                try:
                    with pytest.raises(MetricsError, match="unsafe metric history path"):
                        self._compare(run(7))
                    with pytest.raises(MetricsError, match="unsafe metric history path"):
                        _load_history(self.history)
                    with pytest.raises(MetricsError, match="unsafe metric history path"):
                        compare_scenario(self.history, [candidate])
                    with pytest.raises(MetricsError, match="unsafe metric history path"):
                        self._ingest(run(1))
                    with pytest.raises(MetricsError, match="unsafe metric history path"):
                        reset(
                            self.history,
                            candidate,
                            "reinitialize after a verified model change",
                            "test-maintainer",
                            old_bound=100.0,
                            new_bound=105.0,
                            changed_scope="model change",
                        )
                    assert sentinel.read_text() == "external evidence must remain untouched"
                    assert not list(outside.glob("*.json"))
                finally:
                    linked.unlink()

    def test_junction_like_records_path_is_rejected_on_every_platform(self) -> None:
        """Simulate the Windows junction flag even when CI runs on Linux."""
        from scripts import ci_regression_metrics as metrics

        self.history.mkdir()
        real_is_junction = Path.is_junction
        linked = self.history / "records"

        def junction(path: Path) -> bool:
            return path == linked or real_is_junction(path)

        candidate = extract(run(7), SHA)[0]
        with patch.object(Path, "is_junction", junction):
            for action in (
                lambda: self._compare(run(7)),
                lambda: metrics._load_history(self.history),
                lambda: compare_scenario(self.history, [candidate]),
                lambda: self._ingest(run(1)),
                lambda: reset(
                    self.history,
                    candidate,
                    "reinitialize after a verified model change",
                    "test-maintainer",
                    old_bound=100.0,
                    new_bound=105.0,
                    changed_scope="model change",
                ),
            ):
                with pytest.raises(MetricsError, match="unsafe metric history path"):
                    action()
        assert not list(self.history.glob("records/*.json"))

    @unittest.skipUnless(os.name == "nt", "requires a real Windows NTFS junction")
    def test_windows_junction_cannot_escape_metric_history(self) -> None:
        """A real mklink /J is not a symlink and must never touch its target."""
        import subprocess

        self.history.mkdir()
        outside = self.path / "junction-target"
        outside.mkdir()
        sentinel = outside / "do-not-touch"
        sentinel.write_text("external evidence")
        linked = self.history / "records"
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(linked), str(outside)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            self.skipTest("Windows runner cannot create an NTFS junction")
        try:
            assert linked.is_junction()
            with pytest.raises(MetricsError, match="unsafe metric history path"):
                self._compare(run(7))
            with pytest.raises(MetricsError, match="unsafe metric history path"):
                self._ingest(run(1))
            assert sentinel.read_text() == "external evidence"
            assert not list(outside.glob("*.json"))
        finally:
            linked.rmdir()

    @unittest.skipIf(os.name == "nt", "requires POSIX directory symlinks")
    def test_writer_rechecks_paths_after_waiting_for_portable_lock(self) -> None:
        """An external records link installed during lock acquisition is refused."""
        from scripts import ci_regression_metrics as metrics

        outside = self.path / "external-records"
        outside.mkdir()
        sentinel = outside / "do-not-touch"
        sentinel.write_text("external evidence")
        original = metrics._history_directory_lock

        @contextmanager
        def swap_during_lock(history: Path) -> Iterator[None]:
            with original(history):
                linked = history / "records"
                linked.symlink_to(outside, target_is_directory=True)
                try:
                    yield
                finally:
                    linked.unlink()

        with (
            patch.object(metrics, "_history_directory_lock", swap_during_lock),
            pytest.raises(MetricsError, match="unsafe metric history path"),
        ):
            self._ingest(run(1))
        assert sentinel.read_text() == "external evidence"
        assert not list(outside.glob("*.json"))

    def test_writer_rejects_history_root_replacement_while_waiting(self) -> None:
        """Even an ordinary replacement directory is not the locked original."""
        from scripts import ci_regression_metrics as metrics

        original = metrics._history_directory_lock
        moved = self.path / "history-before-swap"

        @contextmanager
        def replace_during_lock(history: Path) -> Iterator[None]:
            with original(history):
                history.rename(moved)
                history.mkdir()
                try:
                    yield
                finally:
                    history.rmdir()
                    moved.rename(history)

        with (
            patch.object(metrics, "_history_directory_lock", replace_during_lock),
            pytest.raises(MetricsError, match="changed during lock acquisition"),
        ):
            self._ingest(run(1))
        assert not list(self.history.glob("records/*.json"))

    def test_read_only_history_uses_shared_lock_or_blocks_safely(self) -> None:
        self.history.mkdir()
        original_mkdir = Path.mkdir

        def read_only_lock(path: Path, *args: Any, **kwargs: Any) -> None:
            if path.name == ".import-lock":
                raise PermissionError("synthetic read-only mount")
            original_mkdir(path, *args, **kwargs)

        with patch.object(Path, "mkdir", read_only_lock):
            if os.name == "nt":
                with pytest.raises(MetricsError, match="lock unavailable"):
                    self._compare(run(7))
            else:
                assert self._compare(run(7))["state"] == "NO_BASELINE"
        assert not (self.history / ".import-lock").exists()

    @unittest.skipIf(os.name == "nt", "POSIX shared locks are required")
    def test_stalled_portable_writer_does_not_block_read_only_baseline(self) -> None:
        """F15: a stalled .import-lock must not hold a POSIX exclusive flock."""
        from scripts import ci_regression_metrics as metrics

        self.history.mkdir()
        writer_waiting = Event()
        release_portable = Event()
        original = metrics._history_directory_lock

        @contextmanager
        def observe_wait(history: Path) -> Iterator[None]:
            writer_waiting.set()
            if not release_portable.wait(15):
                raise AssertionError("synthetic portable lock was never released")
            with original(history):
                yield

        def writer() -> None:
            with metrics._history_lock(self.history):
                pass

        # Deterministic two-worker handoff: the writer is paused before the
        # portable lock while the independent POSIX reader must complete.
        # No real stale lock or 60-second retry cycle is necessary.
        with (
            patch.object(metrics, "_history_directory_lock", observe_wait),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            waiting_writer = pool.submit(writer)
            try:
                assert writer_waiting.wait(15), "writer never reached portable lock"
                reader = pool.submit(self._compare, run(7))
                assert reader.result(timeout=15)["state"] == "NO_BASELINE"
            finally:
                release_portable.set()
            waiting_writer.result(timeout=15)
        assert not (self.history / ".import-lock").exists()

    def test_failed_multi_case_ingest_rolls_back_all_new_records(self) -> None:
        candidate = run(1)
        second = deepcopy(candidate["scenarios"][0]["cases"][0])
        second["id"] = "respond-twice"
        second["case_hash"] = "c" * 64
        candidate["scenarios"][0]["cases"].append(second)
        from scripts import ci_regression_metrics as metrics

        original = metrics._write_once
        calls = 0

        def fail_second(path: Path, data: dict[str, Any]) -> bool:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("synthetic disk full")
            return original(path, data)

        with (
            patch.object(metrics, "_write_once", side_effect=fail_second),
            pytest.raises(MetricsError, match="write failed"),
        ):
            self._ingest(candidate)
        assert not list((self.history / "records").glob("*.json"))
        assert not (self.history / ".import-incomplete").exists()
        assert self._compare(run(7))["state"] == "NO_BASELINE"

    def test_failed_rollback_quarantines_offline_history(self) -> None:
        candidate = run(1)
        second = deepcopy(candidate["scenarios"][0]["cases"][0])
        second["id"] = "respond-twice"
        second["case_hash"] = "c" * 64
        candidate["scenarios"][0]["cases"].append(second)
        from scripts import ci_regression_metrics as metrics

        original_write = metrics._write_once
        original_unlink = Path.unlink
        calls = 0

        def fail_second(path: Path, data: dict[str, Any]) -> bool:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("synthetic disk full")
            return original_write(path, data)

        def deny_rollback(path: Path, *args: Any, **kwargs: Any) -> None:
            if path.suffix == ".json" and path.parent.name == "records":
                raise PermissionError("synthetic rollback denied")
            original_unlink(path, *args, **kwargs)

        with (
            patch.object(metrics, "_write_once", side_effect=fail_second),
            patch.object(Path, "unlink", deny_rollback),
            pytest.raises(MetricsError, match="rollback incomplete"),
        ):
            self._ingest(candidate)
        assert (self.history / ".import-incomplete").exists()
        with pytest.raises(MetricsError, match="incomplete import"):
            self._compare(run(7))

    def test_four_green_runs_are_no_baseline_five_are_exact_median(self) -> None:
        for i, metric in enumerate((90, 100, 500, 110), 1):
            self._ingest(run(i, metric))
        assert self._compare(run(7))["state"] == "NO_BASELINE"
        self._ingest(run(5, 80))
        result = self._compare(run(7, 100))
        assert result["baseline_count"] == 5
        assert result["metrics"]["input_tokens"]["baseline"]["median"] == 100
        assert result["policy"].startswith("ADVISORY")

    def test_three_repeat_median_smooths_outlier_but_not_sustained_regression(self) -> None:
        self._five()
        candidate = run(7)
        metrics = [a["metrics"] for a in candidate["scenarios"][0]["cases"][0]["attempts"]]
        for m, value in zip(metrics, (100, 300, 100), strict=True):
            m["input_tokens"] = value
            m["wall_seconds"] = value
        result = self._compare(candidate)
        assert result["metrics"]["input_tokens"]["state"] == "OK"
        assert result["metrics"]["input_tokens"]["candidate"]["median"] == 100
        for m in metrics:
            m["input_tokens"] = 106
            m["wall_seconds"] = 106
        result = self._compare(candidate)
        assert result["metrics"]["input_tokens"]["state"] == "WARN"
        assert result["metrics"]["wall_seconds"]["delta_percent"] == 6

    def test_single_repeat_nightlies_never_form_three_repeat_baseline(self) -> None:
        for index in range(1, 6):
            assert self._ingest(run(index, repeats=1))["inserted"] == 1
        result = self._compare(run(7, repeats=3))
        assert result["state"] == "NO_BASELINE"
        assert result["baseline_count"] == 0

    def test_candidate_requires_exactly_three_completed_repeats(self) -> None:
        self._five()
        for repeats in (1, 2, 4):
            with pytest.raises(MetricsError, match="three completed repeats"):
                self._compare(run(7, repeats=repeats))

    def test_exact_five_percent_allowed_critical_above_twenty_both_directions(self) -> None:
        self._five()
        assert self._compare(run(7, 105))["metrics"]["input_tokens"]["state"] == "OK"
        assert self._compare(run(7, 120))["metrics"]["input_tokens"]["state"] == "WARN"
        assert self._compare(run(7, 120.1))["metrics"]["input_tokens"]["state"] == "CRITICAL"
        low = self._compare(run(7, 79))
        assert low["metrics"]["input_tokens"]["state"] == "CRITICAL"
        assert "truncation" in low["metrics"]["input_tokens"]["note"]
        assert low["metrics"]["complete_seconds"]["state"] == "OK"

    def test_accuracy_falls_and_resources_use_a_calibrated_limit(self) -> None:
        self._five()
        candidate = run(7)
        for repeat in candidate["scenarios"][0]["cases"][0]["attempts"]:
            repeat["metrics"]["accuracy_score"] = 0.84
            repeat["metrics"]["peak_rss_bytes"] = 450_000
        result = self._compare(candidate)["metrics"]
        assert result["accuracy_score"]["state"] == "WARN"
        # The limit is the baseline median plus three MADs, from measured evidence.
        assert result["peak_rss_bytes"]["limit"] == 400_000
        assert result["peak_rss_bytes"]["state"] == "WARN"
        assert "calibrated" in result["peak_rss_bytes"]["note"]
        assert result["cost_usd"]["state"] == "NO_BASELINE"

    def test_a_resource_within_its_calibrated_limit_is_not_flagged(self) -> None:
        self._five()
        candidate = run(7)
        for repeat in candidate["scenarios"][0]["cases"][0]["attempts"]:
            repeat["metrics"]["peak_rss_bytes"] = 400_000
        assert self._compare(candidate)["metrics"]["peak_rss_bytes"]["state"] == "OK"

    def test_signed_rss_growth_delta_keeps_its_direction_with_a_negative_baseline(self) -> None:
        # Negative growth means memory shrank; a less-negative candidate is a regression.
        for i in range(1, 6):
            baseline = run(i)
            for attempt in baseline["scenarios"][0]["cases"][0]["attempts"]:
                attempt["metrics"]["rss_growth_bytes"] = -1000
            self._ingest(baseline)

        candidate = run(7)
        for attempt in candidate["scenarios"][0]["cases"][0]["attempts"]:
            attempt["metrics"]["rss_growth_bytes"] = -500
        increase = self._compare(candidate)["metrics"]["rss_growth_bytes"]
        assert increase["baseline"]["median"] == -1000
        assert increase["delta"] == 500
        assert increase["delta_percent"] == 50
        assert increase["direction"] == "increase"
        assert increase["state"] == "CRITICAL"

        for attempt in candidate["scenarios"][0]["cases"][0]["attempts"]:
            attempt["metrics"]["rss_growth_bytes"] = -1500
        decrease = self._compare(candidate)["metrics"]["rss_growth_bytes"]
        assert decrease["delta"] == -500
        assert decrease["delta_percent"] == -50
        assert decrease["direction"] == "decrease"
        assert decrease["state"] == "OK"

    def test_latency_noise_is_judged_by_a_threshold_tuned_from_its_variance(self) -> None:
        for i, value in enumerate((70, 80, 100, 120, 130), 1):
            self._ingest(run(i, value))
        # Relative MAD is 20%, so the tuned bar is 3 x 20% = 60%, never below 5%.
        near = self._compare(run(7, 160))["metrics"]
        assert near["wall_seconds"]["threshold_percent"] == 60
        assert near["wall_seconds"]["state"] == "OK"
        assert "tuned" in near["wall_seconds"]["note"]
        assert near["input_tokens"]["state"] == "CRITICAL"
        # Past the bar but inside its escalation margin, a warning stays a warning (#2004 F1).
        assert self._compare(run(9, 170))["metrics"]["wall_seconds"]["state"] == "WARN"
        far = self._compare(run(8, 200))["metrics"]
        assert far["wall_seconds"]["state"] == "CRITICAL"

    def test_latency_allowance_is_capped_so_the_reference_stays_loadable(self) -> None:
        """A relative MAD above 33% must not persist a tolerance the loader rejects (F36)."""
        noisy = (100, 100, 400, 700, 700)
        for i, value in enumerate(noisy, 1):
            self._ingest(run(i, value))
        # Sixth cohort confirms inside the (clamped) band: 400 <= 420 for tokens,
        # 400 <= 1300 for the unclamped wall_seconds bar.
        self._ingest(run(6, 400))
        confirmed = self._compare(run(7, 500))
        wall = confirmed["metrics"]["wall_seconds"]
        assert wall["best_verified"]["tolerance_percent"] == 100.0
        assert wall["best_verified"]["limit"] == 800.0
        # The confirmed reference persists and reloads on the next comparison.
        again = self._compare(run(8, 500))
        assert again["metrics"]["wall_seconds"]["best_verified"]["tolerance_percent"] == 100.0

    def test_a_warning_escalates_past_its_own_bar_not_a_raw_twenty_percent(self) -> None:
        # A tuned latency bar above 20% used to consume its whole warning band: WARN was
        # unreachable for exactly the noisy metrics the tuning exists for (#2004 F1).
        assert not _escalates(current=170.0, percent=70.0, limit=None, threshold=60.0)
        assert _escalates(current=173.0, percent=73.0, limit=None, threshold=60.0)
        # A resource escalates 20% of its calibrated limit past that limit.
        assert not _escalates(current=450_000.0, percent=12.5, limit=400_000.0, threshold=5.0)
        assert _escalates(current=481_000.0, percent=20.25, limit=400_000.0, threshold=5.0)
        # A signed baseline that makes the limit negative escalates by its magnitude, not
        # towards the baseline.
        assert not _escalates(current=-60.0, percent=40.0, limit=-70.0, threshold=5.0)
        assert _escalates(current=-50.0, percent=50.0, limit=-70.0, threshold=5.0)
        # The default 5% bar keeps the historical 20-point escalation in both directions.
        assert not _escalates(current=120.0, percent=20.0, limit=None, threshold=5.0)
        assert _escalates(current=120.1, percent=20.1, limit=None, threshold=5.0)
        assert _escalates(current=79.0, percent=-21.0, limit=None, threshold=5.0)
        # A zero bar and an undecidable percentage cannot escalate.
        assert not _escalates(current=1.0, percent=None, limit=0.0, threshold=5.0)
        assert not _escalates(current=5.0, percent=None, limit=None, threshold=5.0)

    def test_a_stable_latency_keeps_the_proposed_five_percent_bar(self) -> None:
        self._five()
        result = self._compare(run(7, 106))["metrics"]["wall_seconds"]
        assert result["threshold_percent"] == 5
        assert result["limit"] is None
        assert result["state"] == "WARN"

    def test_even_repeat_extreme_finite_median_is_safe_to_store_and_read(self) -> None:
        candidate = run(1, repeats=4)
        for attempt in candidate["scenarios"][0]["cases"][0]["attempts"]:
            attempt["metrics"]["input_tokens"] = 1e308
        record = extract(candidate, SHA)[0]
        assert record["medians"]["input_tokens"] == 1e308
        assert self._ingest(candidate)["inserted"] == 1
        # The 4-repeat run cannot seed the three-repeat baseline, but is readable.
        assert self._compare(run(7))["state"] == "NO_BASELINE"

    def test_subnormal_even_repeat_median_does_not_underflow_to_zero(self) -> None:
        candidate = run(1, repeats=2)
        tiny = 5e-324
        for attempt in candidate["scenarios"][0]["cases"][0]["attempts"]:
            attempt["metrics"]["input_tokens"] = tiny
        record = extract(candidate, SHA)[0]
        assert record["medians"]["input_tokens"] == tiny
        assert record["medians"]["input_tokens"] > 0
        assert self._ingest(candidate)["inserted"] == 1
        # Read the stored median back through the semantic history validator.
        assert self._compare(run(7))["state"] == "NO_BASELINE"

    def test_large_finite_signed_rss_growth_delta_fails_closed(self) -> None:
        for i in range(1, 6):
            historical = run(i)
            for attempt in historical["scenarios"][0]["cases"][0]["attempts"]:
                attempt["metrics"]["rss_growth_bytes"] = -1e308
            self._ingest(historical)
        candidate = run(7)
        for attempt in candidate["scenarios"][0]["cases"][0]["attempts"]:
            attempt["metrics"]["rss_growth_bytes"] = 1e308
        with pytest.raises(MetricsError, match="derived metric arithmetic"):
            self._compare(candidate)

    def test_large_finite_percentage_is_reported_when_ratio_is_representable(self) -> None:
        for i in range(1, 6):
            historical = run(i)
            for attempt in historical["scenarios"][0]["cases"][0]["attempts"]:
                attempt["metrics"]["input_tokens"] = 1e308
            self._ingest(historical)
        candidate = run(7)
        for attempt in candidate["scenarios"][0]["cases"][0]["attempts"]:
            attempt["metrics"]["input_tokens"] = 1.5e308
        metric = self._compare(candidate)["metrics"]["input_tokens"]
        assert metric["delta_percent"] == pytest.approx(50)
        assert metric["state"] == "CRITICAL"

    def test_large_finite_token_percentage_fails_closed(self) -> None:
        for i in range(1, 6):
            historical = run(i)
            for attempt in historical["scenarios"][0]["cases"][0]["attempts"]:
                attempt["metrics"]["input_tokens"] = 1e-300
            self._ingest(historical)
        candidate = run(7)
        for attempt in candidate["scenarios"][0]["cases"][0]["attempts"]:
            attempt["metrics"]["input_tokens"] = 1e308
        with pytest.raises(MetricsError, match="derived metric arithmetic"):
            self._compare(candidate)

    def test_signed_rss_growth_mad_overflow_fails_closed(self) -> None:
        for i in range(1, 6):
            historical = run(i)
            for attempt in historical["scenarios"][0]["cases"][0]["attempts"]:
                attempt["metrics"]["rss_growth_bytes"] = -1e308 if i <= 3 else 1e308
            self._ingest(historical)
        candidate = run(7)
        for attempt in candidate["scenarios"][0]["cases"][0]["attempts"]:
            attempt["metrics"]["rss_growth_bytes"] = -1e308
        with pytest.raises(MetricsError, match="derived metric arithmetic"):
            self._compare(candidate)

    def test_exact_comparability_key_prevents_wrong_history(self) -> None:
        self._five()
        for field, new in (("backend", "cli"), ("model", "model-2"), ("platform", "windows")):
            candidate = run(7)
            candidate[field] = new
            assert self._compare(candidate)["state"] == "NO_BASELINE"
        candidate = run(7)
        candidate["scenarios"][0]["cases"][0]["case_hash"] = "c" * 64
        assert self._compare(candidate)["state"] == "NO_BASELINE"
        candidate = run(7)
        candidate["environment"]["id"] = "new-runner-image"
        assert self._compare(candidate)["state"] == "NO_BASELINE"
        candidate = run(7)
        candidate["environment"]["os_version"] = "Ubuntu 26.04"
        assert self._compare(candidate)["state"] == "NO_BASELINE"
        candidate = run(7)
        candidate["judge"]["rubric_version"] = "rubric-2"
        assert self._compare(candidate)["state"] == "NO_BASELINE"

    def test_case_level_baseline_key_must_agree_with_run_header(self) -> None:
        candidate = run(1)
        candidate["scenarios"][0]["cases"][0]["baseline_key"] = {
            "platform": "linux",
            "backend": "other-backend",
            "agent": "openai",
            "model": "fixed-model",
            "judge_model": "fixed-judge",
            "rubric_version": "rubric-1",
        }
        with pytest.raises(MetricsError, match="baseline_key"):
            extract(candidate, SHA)

    def test_failed_probation_and_incomplete_evidence_never_enter_history(self) -> None:
        assert self._ingest(run(1, verdict="FAIL"))["eligible"] == 0
        candidate = run(2)
        candidate["scenarios"][0]["cases"][0]["status"] = "probation"
        assert self._ingest(candidate)["eligible"] == 0
        mutations: tuple[Callable[[dict[str, Any]], Any], ...] = (
            lambda r: r.pop("schema_version"),
            lambda r: r["scenarios"][0]["cases"][0].pop("case_hash"),
            lambda r: r["scenarios"][0]["cases"][0]["attempts"][0]["metrics"].pop("input_tokens"),
            lambda r: r.pop("environment"),
            lambda r: r["scenarios"][0]["cases"][0].update(attempts=[]),
        )
        for mutation in mutations:
            candidate = run(3)
            mutation(candidate)
            with pytest.raises(MetricsError):
                self._ingest(candidate)
        with pytest.raises(MetricsError, match="stale"):
            extract(run(3), "c" * 40)

    def test_nonfinite_negative_and_missing_cost_represented_safely(self) -> None:
        for value in (float("nan"), float("inf"), -3, "5", True):
            candidate = run(1)
            candidate["scenarios"][0]["cases"][0]["attempts"][0]["metrics"]["input_tokens"] = value
            with pytest.raises(MetricsError):
                extract(candidate, SHA)
        candidate = run(1)
        candidate["scenarios"][0]["cases"][0]["attempts"][0]["metrics"]["rss_growth_bytes"] = -200
        record = extract(candidate, SHA)[0]
        assert record["medians"].get("cost_usd") is None
        candidate = run(2)
        candidate["scenarios"][0]["cases"][0]["attempts"][0]["metrics"]["cost_usd"] = 0.01
        with pytest.raises(MetricsError, match="cost_model"):
            extract(candidate, SHA)
        candidate["cost_model"] = {"revision": "pricing-2026-10"}
        assert extract(candidate, SHA)[0]["key"]["cost_model_revision"] == "pricing-2026-10"

    def test_markdown_report_is_safe_and_links_evidence_identity(self) -> None:
        self._five()
        text = markdown_summary(self._compare(run(7, 110)))
        assert "Prior median" in text
        assert "SHA:" in text
        assert HASH in text
        assert "TOP_SECRET_REAL_PROMPT" not in text

    def test_two_runners_same_result_are_deduplicated_and_collision_refused(self) -> None:
        report = run(1)
        assert self._ingest(report)["inserted"] == 1
        assert self._ingest(deepcopy(report))["duplicate"] == 1
        altered = run(1, 101)
        with pytest.raises(MetricsError, match="collision"):
            self._ingest(altered)
        assert len(list((self.history / "records").glob("*.json"))) == 1

    def test_tamper_detected_and_private_prompt_never_saved(self) -> None:
        self._ingest(run(1))
        artifact = next((self.history / "records").glob("*.json"))
        assert "TOP_SECRET_REAL_PROMPT" not in artifact.read_text()
        content = json.loads(artifact.read_text())
        content["record"]["medians"]["input_tokens"] = 1
        artifact.write_text(json.dumps(content))
        with pytest.raises(MetricsError, match="integrity"):
            self._compare(run(7))

    def test_rehashed_imported_history_rejects_extra_private_fields(self) -> None:
        self._ingest(run(1))
        artifact = next((self.history / "records").glob("*.json"))
        original = json.loads(artifact.read_text())
        for location, message in (
            ("record", "historical record fields"),
            ("envelope", "historical envelope fields"),
        ):
            content = deepcopy(original)
            target = content["record"] if location == "record" else content
            target["private_prompt"] = "NEVER_PUBLISH_PRIVATE_DATA"
            content["digest"] = _digest(content["record"])
            artifact.write_text(json.dumps(content))
            with pytest.raises(MetricsError, match=message):
                self._compare(run(7))

    def test_ingest_and_history_reader_agree_on_repeat_limit(self) -> None:
        assert self._ingest(run(1, repeats=1000))["inserted"] == 1
        with pytest.raises(MetricsError, match="too many repeats"):
            self._ingest(run(2, repeats=1001))
        assert self._compare(run(7))["state"] == "NO_BASELINE"

    def test_rehashed_imported_history_recomputes_medians_and_sample_count(self) -> None:
        self._ingest(run(1))
        artifact = next((self.history / "records").glob("*.json"))
        original = json.loads(artifact.read_text())
        for defect, message in (
            ("median", "median disagrees"),
            ("samples", "sample count mismatch"),
            ("count", "repeat count"),
            ("cost", "cost needs"),
        ):
            content = deepcopy(original)
            record = content["record"]
            if defect == "median":
                record["medians"]["input_tokens"] = 10000.0
            elif defect == "samples":
                record["samples"]["input_tokens"].pop()
            elif defect == "count":
                record["repeat_count"] = True
            else:
                record["samples"]["cost_usd"][0] = 1.0
            content["digest"] = _digest(content["record"])
            artifact.write_text(json.dumps(content))
            with pytest.raises(MetricsError, match=message):
                self._compare(run(7))
        artifact.write_text(json.dumps(original))
        assert self._compare(run(7))["state"] == "NO_BASELINE"

    def test_untrusted_identity_cannot_inject_text_or_secrets_in_report(self) -> None:
        for malicious in ("model|prompt", "foo\nsecret", "sk-" + "x" * 40):
            candidate = run(7)
            candidate["model"] = malicious
            with pytest.raises(MetricsError, match="unsafe"):
                extract(candidate, SHA)
        candidate = run(7)
        candidate["scenarios"][0]["id"] = "sk-" + "a" * 40
        with pytest.raises(MetricsError, match="case identity"):
            extract(candidate, SHA)

    def test_secret_detection_covers_additional_tokens_without_false_positives(self) -> None:
        for valid in ("task-model-v2", "risk-model-v3", "task-runner-x64"):
            candidate = run(7)
            candidate["model"] = valid
            assert extract(candidate, SHA)[0]["key"]["model"] == valid
        # Assemble *synthetic* credential shapes at runtime. Never check in a
        # whole token-like fixture that the repository's gitleaks gate flags.
        slack_prefix = "xoxb"
        for credential in (
            "AK" + "IA" + "ABCDEFGHIJKLMNOP",
            f"{slack_prefix}-123456789012-123456789012-abcdefghijklmno",
            ".".join(
                ("eyJ" + "hbGciOiJIUzI1NiJ9", "eyJ" + "zdWIiOiJkYXRhIn0", "signature1234567890")
            ),
            "project/" + "sk-" + "x" * 40,
            "openai" + "sk-" + "a" * 40,
            "sk-" + "ant-api03-" + "a" * 48,
            "sk-" + "or-v1-" + "b" * 48,
            "prefix" + "AK" + "IA" + "ABCDEFGHIJKLMNOP" + "TAIL",
        ):
            candidate = run(7)
            candidate["model"] = credential
            with pytest.raises(MetricsError, match="unsafe"):
                extract(candidate, SHA)

    def test_json_exponent_overflow_fails_as_evidence_error(self) -> None:
        file = self.path / "overflow.json"
        file.write_text(json.dumps(run(1)).replace('"input_tokens": 100', '"input_tokens": 1e999'))
        with pytest.raises(MetricsError, match="JSON"):
            ingest(self.history, file, SHA)
        # A corrupted downloaded history must not escape as a raw ValueError or traceback.
        self._ingest(run(1))
        artifact = next((self.history / "records").glob("*.json"))
        artifact.write_text(
            artifact.read_text().replace('"input_tokens":100.0', '"input_tokens":1e999')
        )
        with pytest.raises(MetricsError, match="JSON"):
            self._compare(run(7))

    def test_reset_marker_digest_rejects_tampered_cutoff(self) -> None:
        self._five()
        candidate = extract(run(7), SHA)[0]
        marker = (
            self.history
            / "resets"
            / reset(
                self.history,
                candidate,
                "model backend intentionally changed",
                "maintainer",
                old_bound=100.0,
                new_bound=105.0,
                changed_scope="model backend migration",
            )
        )
        content = json.loads(marker.read_text())
        content["created_at"] = "2100-01-01T00:00:00+00:00"
        marker.write_text(json.dumps(content))
        with pytest.raises(MetricsError, match="tampered reset"):
            compare(self.history, candidate)

    def test_reset_uses_evidence_time_not_reset_host_clock(self) -> None:
        # A far-future runner clock must not let already-known evidence survive reset.
        for i in range(1, 6):
            historical = run(i)
            historical["finished_at"] = f"2099-10-{i:02}T12:00:00Z"
            historical["started_at"] = f"2099-10-{i:02}T11:00:00Z"
            self._ingest(historical)
        candidate = run(7)
        candidate["finished_at"] = "2099-10-07T12:00:00Z"
        candidate["started_at"] = "2099-10-07T11:00:00Z"
        selected = extract(candidate, SHA)[0]
        assert compare(self.history, selected)["baseline_count"] == 5
        reset(
            self.history,
            selected,
            "restart after calibrated scenario update",
            "maintainer",
            old_bound=100.0,
            new_bound=105.0,
            changed_scope="calibrated scenario update",
        )
        assert compare(self.history, selected)["state"] == "NO_BASELINE"

    def test_reset_lagging_candidate_clock_cannot_preserve_existing_history(self) -> None:
        self._five()
        old = run(7)
        old["started_at"] = "2026-09-30T11:00:00Z"
        old["finished_at"] = "2026-09-30T12:00:00Z"
        reset(
            self.history,
            extract(old, SHA)[0],
            "restart after slow-clock executor migration",
            "maintainer",
            old_bound=100.0,
            new_bound=105.0,
            changed_scope="executor migration",
        )
        later = run(8)
        later["started_at"] = "2026-12-08T11:00:00Z"
        later["finished_at"] = "2026-12-08T12:00:00Z"
        assert self._compare(later)["baseline_count"] == 0

    def test_reset_excludes_preexisting_fast_clock_history_by_identity(self) -> None:
        for i in range(1, 6):
            fast = run(i)
            fast["started_at"] = f"2099-10-{i:02}T11:00:00Z"
            fast["finished_at"] = f"2099-10-{i:02}T12:00:00Z"
            self._ingest(fast)
        reset(
            self.history,
            extract(run(7), SHA)[0],
            "restart after future-clock executor migration",
            "maintainer",
            old_bound=100.0,
            new_bound=105.0,
            changed_scope="executor migration",
        )
        very_late = run(8)
        very_late["started_at"] = "2100-10-08T11:00:00Z"
        very_late["finished_at"] = "2100-10-08T12:00:00Z"
        assert self._compare(very_late)["baseline_count"] == 0

    def test_reset_fast_candidate_clock_does_not_suppress_new_normal_runs(self) -> None:
        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz: tzinfo | None = None) -> Self:
                return cls(2026, 10, 24, tzinfo=UTC)

        self._five()
        fast_candidate = run(7)
        fast_candidate["started_at"] = "2099-10-07T11:00:00Z"
        fast_candidate["finished_at"] = "2099-10-07T12:00:00Z"
        # The synthetic December runs must stay eligible even if CI executes
        # after December 2026; never compare them against the real wall clock.
        with patch("scripts.ci_regression_metrics.datetime", FrozenDatetime):
            reset(
                self.history,
                extract(fast_candidate, SHA)[0],
                "restart after future-dated worker evidence",
                "maintainer",
                old_bound=100.0,
                new_bound=105.0,
                changed_scope="worker evidence",
            )
        for i in range(8, 13):
            later = run(i)
            later["started_at"] = f"2026-12-{i:02}T11:00:00Z"
            later["finished_at"] = f"2026-12-{i:02}T12:00:00Z"
            assert self._ingest(later)["inserted"] == 1
        candidate = run(20)
        candidate["started_at"] = "2026-12-20T11:00:00Z"
        candidate["finished_at"] = "2026-12-20T12:00:00Z"
        assert self._compare(candidate)["baseline_count"] == 5

    def test_reset_selected_candidate_identity_excluded_on_later_import(self) -> None:
        self._five()
        selected = run(7)
        selected["started_at"] = "2099-10-07T11:00:00Z"
        selected["finished_at"] = "2099-10-07T12:00:00Z"
        reset(
            self.history,
            extract(selected, SHA)[0],
            "restart and exclude selected candidate evidence",
            "maintainer",
            old_bound=100.0,
            new_bound=105.0,
            changed_scope="candidate evidence",
        )
        assert self._ingest(selected)["inserted"] == 1
        future = run(8)
        future["started_at"] = "2100-10-08T11:00:00Z"
        future["finished_at"] = "2100-10-08T12:00:00Z"
        assert self._compare(future)["baseline_count"] == 0

    def test_long_benign_identifiers_accepted_without_masking_secret_shapes(self) -> None:
        for valid in (
            "task-model-2026-10-24-experimental-v2",
            "disk-image-linux-2026-10-24-experimental-x64",
        ):
            candidate = run(7)
            candidate["model"] = valid
            assert extract(candidate, SHA)[0]["key"]["model"] == valid
        for unsafe in (
            "openai" + "sk-" + "x" * 40,
            "openai" + "sk-proj-" + "X9" * 20,
        ):
            candidate = run(7)
            candidate["model"] = unsafe
            with pytest.raises(MetricsError, match="unsafe"):
                extract(candidate, SHA)

    def test_baseline_reset_requires_audit_reason_and_preserves_history(self) -> None:
        self._five()
        candidate = extract(run(7), SHA)[0]
        with pytest.raises(MetricsError, match="specific reason"):
            reset(
                self.history,
                candidate,
                "reset",
                "maintainer",
                old_bound=100.0,
                new_bound=105.0,
                changed_scope="scope",
            )
        with pytest.raises(MetricsError, match="explicit old_bound"):
            reset(
                self.history,
                candidate,
                "backend kernel upgraded",
                "maintainer",
                old_bound=None,
                new_bound=105.0,
                changed_scope="scope",
            )
        audit = reset(
            self.history,
            candidate,
            "backend kernel upgraded",
            "maintainer",
            old_bound=100.0,
            new_bound=105.0,
            changed_scope="kernel upgrade",
        )
        assert (self.history / "resets" / audit).is_file()
        assert len(list((self.history / "records").glob("*.json"))) == 5
        assert compare(self.history, candidate)["state"] == "NO_BASELINE"

    def test_counterexample_best_verified_no_cumulative_tolerance_drift(self) -> None:
        """Reference 100 with 5% tolerance gives candidates 104/105/109 = pass/pass/fail."""
        # Six cohorts of 100 establish confirmed best-verified reference 100:
        for i in range(1, 7):
            self._ingest(run(i, 100))
        # Five intervening runs of 104 shift the rolling-five diagnostic trend to 104:
        for i in range(7, 12):
            self._ingest(run(i, 104))
        # Candidate 104 passes:
        c104 = self._compare(run(20, 104))
        assert c104["metrics"]["input_tokens"]["state"] == "OK"
        # Candidate 105 passes (100 * 1.05 = 105):
        c105 = self._compare(run(20, 105))
        assert c105["metrics"]["input_tokens"]["state"] == "OK"
        # Candidate 109 MUST FAIL (109 > 105) even though rolling-five is 104 (104 * 1.05 = 109.2):
        c109 = self._compare(run(20, 109))
        assert c109["metrics"]["input_tokens"]["state"] == "WARN"
        assert c109["best_verified"]["metrics"]["input_tokens"]["reference"] == 100
        # Rolling-five median is preserved as diagnostic trend:
        assert c109["metrics"]["input_tokens"]["baseline"]["median"] == 104

    def test_markdown_baseline_column_is_the_acceptance_reference(self) -> None:
        """F38: the rendered baseline must be the reference the delta is computed against."""
        for i in range(1, 7):
            self._ingest(run(i, 100))
        for i in range(7, 12):
            self._ingest(run(i, 104))
        report = self._compare(run(20, 104))
        assert report["metrics"]["input_tokens"]["baseline"]["median"] == 104
        assert report["metrics"]["input_tokens"]["best_verified"]["reference"] == 100
        summary = markdown_summary(report)
        assert "| Metric | Reference | Prior median (n=5) |" in summary
        assert "| `input_tokens` | 100.000 | 104.000 |" in summary

        flagged = compare_scenario(self.history, [extract(run(20, 109), SHA)[0]])
        scenario = scenario_markdown(flagged)
        assert "| Case | Metric | Reference | Prior median |" in scenario
        assert "| 100.000 | 104.000 |" in scenario

    def test_sudden_regression_escalates_to_critical(self) -> None:
        """A worsening metric deviation greater than 20% escalates to CRITICAL."""
        for i in range(1, 7):
            self._ingest(run(i, 100))
        result = self._compare(run(20, 125))["metrics"]["input_tokens"]
        assert result["state"] == "CRITICAL"
        assert result["delta_percent"] == 25.0

    def test_real_improvement_with_confirmation_updates_best_verified_conservatively(self) -> None:
        """Real improvement confirmed by a subsequent cohort updates best verified reference."""
        for i in range(1, 7):
            self._ingest(run(i, 100))
        # Initial reference is 100
        initial_ref = self._compare(run(20, 100))["best_verified"]["metrics"]["input_tokens"]
        assert initial_ref["reference"] == 100

        # Run 7 is an apparent improvement (90), but not yet confirmed:
        self._ingest(run(7, 90))
        rep7 = self._compare(run(20, 100))
        assert rep7["best_verified"]["metrics"]["input_tokens"]["reference"] == 100

        # Run 8 confirms within variability allowance (92):
        self._ingest(run(8, 92))
        rep8 = self._compare(run(20, 100))
        # Conservative pair reducer max(90, 92) = 92
        assert rep8["best_verified"]["metrics"]["input_tokens"]["reference"] == 92
        assert rep8["best_verified"]["revision"] == 2

        # Under new reference 92 (limit 92 * 1.05 = 96.6):
        assert self._compare(run(20, 96))["metrics"]["input_tokens"]["state"] == "OK"
        assert self._compare(run(20, 98))["metrics"]["input_tokens"]["state"] == "WARN"

    def test_lucky_low_outlier_cannot_establish_best(self) -> None:
        """An unconfirmed lucky low outlier cannot establish or lower a reference."""
        for i in range(1, 7):
            self._ingest(run(i, 100))
        # Run 7 is a lucky low outlier (50):
        self._ingest(run(7, 50))
        # Run 8 does not confirm (100):
        self._ingest(run(8, 100))
        rep = self._compare(run(20, 102))
        assert rep["best_verified"]["metrics"]["input_tokens"]["reference"] == 100
        assert rep["metrics"]["input_tokens"]["state"] == "OK"

    def test_accepted_worse_observations_never_relax_reference(self) -> None:
        """Accepted worse observations never relax the verified reference."""
        for i in range(1, 7):
            self._ingest(run(i, 100))
        for i in range(7, 13):
            self._ingest(run(i, 104))
        rep = self._compare(run(20, 105))
        assert rep["best_verified"]["metrics"]["input_tokens"]["reference"] == 100
        assert rep["metrics"]["input_tokens"]["state"] == "OK"
        # 106 exceeds reference 100 * 1.05 = 105:
        assert self._compare(run(20, 106))["metrics"]["input_tokens"]["state"] == "WARN"

    def test_accuracy_higher_is_better_and_conservative_reduction(self) -> None:
        """Accuracy score is higher-is-better; confirmed pairs use min reducer."""
        for i in range(1, 6):
            r = run(i)
            for a in r["scenarios"][0]["cases"][0]["attempts"]:
                a["metrics"]["accuracy_score"] = 0.95
            self._ingest(r)
        r6 = run(6)
        for a in r6["scenarios"][0]["cases"][0]["attempts"]:
            a["metrics"]["accuracy_score"] = 0.94
        self._ingest(r6)
        # Conservative pair min(0.95, 0.94) = 0.94
        cand = run(20)
        for a in cand["scenarios"][0]["cases"][0]["attempts"]:
            a["metrics"]["accuracy_score"] = 0.90
        rep = self._compare(cand)
        assert rep["best_verified"]["metrics"]["accuracy_score"]["reference"] == 0.94
        # 5% floor: 0.94 * 0.95 = 0.893; 0.90 >= 0.893 -> OK
        assert rep["metrics"]["accuracy_score"]["state"] == "OK"

        # Below floor: 0.88 < 0.893 -> WARN
        for a in cand["scenarios"][0]["cases"][0]["attempts"]:
            a["metrics"]["accuracy_score"] = 0.88
        assert self._compare(cand)["metrics"]["accuracy_score"]["state"] == "WARN"

        # Real improvement with confirmation:
        r7 = run(7)
        for a in r7["scenarios"][0]["cases"][0]["attempts"]:
            a["metrics"]["accuracy_score"] = 0.98
        self._ingest(r7)
        r8 = run(8)
        for a in r8["scenarios"][0]["cases"][0]["attempts"]:
            a["metrics"]["accuracy_score"] = 0.97
        self._ingest(r8)
        # min(0.98, 0.97) = 0.97; updates reference to 0.97
        rep_updated = self._compare(cand)
        assert rep_updated["best_verified"]["metrics"]["accuracy_score"]["reference"] == 0.97
        # New floor: 0.97 * 0.95 = 0.9215; 0.90 now fails
        for a in cand["scenarios"][0]["cases"][0]["attempts"]:
            a["metrics"]["accuracy_score"] = 0.90
        assert self._compare(cand)["metrics"]["accuracy_score"]["state"] == "WARN"

    def test_bootstrap_requires_five_cohorts_and_sixth_confirmation(self) -> None:
        """Initial reference uses 5 cohorts (provisional) and 6th confirms."""
        for i in range(1, 5):
            self._ingest(run(i, 100))
        assert self._compare(run(20, 100))["state"] == "NO_BASELINE"

        # 5th run makes provisional
        self._ingest(run(5, 100))
        rep5 = self._compare(run(20, 100))
        assert rep5["best_verified"]["state"] == "PROVISIONAL"
        assert rep5["best_verified"]["cohort_count"] == 5

        # 6th run that breaches variability band (e.g. 150 vs 100) fails confirmation
        self._ingest(run(6, 150))
        rep6 = self._compare(run(20, 100))
        assert rep6["best_verified"]["state"] == "NO_BASELINE"
        assert rep6["best_verified"]["reason"] == "bootstrap_confirmation_failed"

    def test_inherited_envelope_across_successive_bridges(self) -> None:
        """Successive bridges must carry forward inherited performance envelope."""
        for i in range(1, 7):
            self._ingest(run(i, 100))
        rec_a = extract(run(1), SHA)[0]
        key_a = rec_a["key"]

        # Stratum B: changed model
        r_b1 = run(10, 104)
        r_b1["model"] = "candidate-model-v2"
        rec_b = extract(r_b1, SHA)[0]
        key_b = rec_b["key"]

        from scripts.ci_regression_metrics import register_bridge

        # Register bridge A -> B with inherited envelope 100 (limit 105)
        register_bridge(
            self.history,
            from_key=key_a,
            to_key=key_b,
            retained_workload="core-confidence/respond-once",
            inherited_envelope={
                "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}
            },
        )
        # Six cohorts in B with 104 (within limit 105)
        for i in range(10, 16):
            r = run(i, 104)
            r["model"] = "candidate-model-v2"
            self._ingest(r)

        cand_b = run(30, 104)
        cand_b["model"] = "candidate-model-v2"
        rep_b = self._compare(cand_b)
        assert rep_b["best_verified"]["state"] == "CONFIRMED"
        assert rep_b["best_verified"]["metrics"]["input_tokens"]["limit"] <= 105.0

        # Stratum C: changed model again
        r_c1 = run(20, 108)
        r_c1["model"] = "candidate-model-v3"
        rec_c = extract(r_c1, SHA)[0]
        key_c = rec_c["key"]

        # Register bridge B -> C carrying original inherited envelope (limit 105)
        register_bridge(
            self.history,
            from_key=key_b,
            to_key=key_c,
            retained_workload="core-confidence/respond-once",
            inherited_envelope={
                "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}
            },
        )
        # In stratum C, runs have 108 (which exceeds inherited limit 105)
        for i in range(20, 26):
            r = run(i, 108)
            r["model"] = "candidate-model-v3"
            self._ingest(r)

        cand_c = run(27, 108)
        cand_c["model"] = "candidate-model-v3"
        rep_c = self._compare(cand_c)
        # 108 breaches inherited envelope 105 without owner approval -> BLOCKED!
        assert rep_c["state"] == "BLOCKED"
        assert rep_c["best_verified"]["state"] == "BLOCKED"

    def test_100_to_200_cost_change_cannot_bootstrap_worse_reference(self) -> None:
        """A 100-to-200 change cannot bootstrap a worse reference without owner approval."""
        for i in range(1, 7):
            self._ingest(run(i, 100))
        rec_a = extract(run(1), SHA)[0]
        key_a = rec_a["key"]

        r_d = run(10, 200)
        r_d["model"] = "expensive-model"
        key_d = extract(r_d, SHA)[0]["key"]

        from scripts.ci_regression_metrics import register_bridge

        register_bridge(
            self.history,
            from_key=key_a,
            to_key=key_d,
            retained_workload="core-confidence/respond-once",
            inherited_envelope={
                "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}
            },
        )
        for i in range(10, 16):
            r = run(i, 200)
            r["model"] = "expensive-model"
            self._ingest(r)

        cand_d = run(30, 200)
        cand_d["model"] = "expensive-model"
        rep_d = self._compare(cand_d)
        assert rep_d["state"] == "BLOCKED"
        assert rep_d["best_verified"]["reason"] == "inherited_envelope_breached"

    def test_owner_approved_reset_and_bridge_audit(self) -> None:
        """Explicit owner approval allows regressing bridge and audited reset."""
        for i in range(1, 7):
            self._ingest(run(i, 100))
        rec_a = extract(run(1), SHA)[0]
        key_a = rec_a["key"]

        r_e = run(10, 200)
        r_e["model"] = "approved-model"
        key_e = extract(r_e, SHA)[0]["key"]

        from scripts.ci_regression_metrics import register_bridge

        register_bridge(
            self.history,
            from_key=key_a,
            to_key=key_e,
            retained_workload="core-confidence/respond-once",
            inherited_envelope={
                "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}
            },
            owner_approval={
                "approved_by": "maintainer-owner",
                "reason": "upgraded reasoning model with higher context requirement",
                "old_bound": 105.0,
                "replacement_bound": 210.0,
                "changed_scope": "core-confidence complex reasoning",
                "retained_history": True,
            },
        )
        for i in range(10, 16):
            r = run(i, 200)
            r["model"] = "approved-model"
            self._ingest(r)

        cand_e = run(30, 200)
        cand_e["model"] = "approved-model"
        rep_e = self._compare(cand_e)
        assert rep_e["best_verified"]["state"] == "CONFIRMED"
        assert rep_e["metrics"]["input_tokens"]["state"] == "OK"

        # Audited reset with old and replacement bounds
        audit_file = reset(
            self.history,
            extract(cand_e, SHA)[0],
            "calibrated environment updated to new runner image",
            "maintainer-owner",
            old_bound=105.0,
            new_bound=210.0,
            changed_scope="standard runner pool",
        )
        assert (self.history / "resets" / audit_file).is_file()
        reset_text = (self.history / "resets" / audit_file).read_text(encoding="utf-8")
        reset_content = json.loads(reset_text)
        assert reset_content["old_bound"] == 105.0
        assert reset_content["new_bound"] == 210.0
        assert reset_content["changed_scope"] == "standard runner pool"
        assert reset_content["old_bound"] == 105.0
        assert reset_content["new_bound"] == 210.0
        assert reset_content["changed_scope"] == "standard runner pool"

    def test_export_confirmed_reference_integrates_with_promotion_consumer(self) -> None:
        """Exported confirmed reference conforms to #2054 complete-cadence contract."""
        for i in range(1, 7):
            r = run(i, 100)
            r["cost_model"] = {"revision": "pricing-v1"}
            for a in r["scenarios"][0]["cases"][0]["attempts"]:
                a["metrics"]["cost_usd"] = 0.01
            self._ingest(r)

        from scripts.ci_regression_metrics import export_confirmed_reference

        source_meta = {
            "artifact_id": 1234,
            "artifact_sha256": "f" * 64,
            "workflow": ".github/workflows/nightly.yml",
            "run_id": 5678,
            "attempt": 1,
            "sha": SHA,
            "measurement_source": "synthetic-provider",
        }
        with pytest.raises(MetricsError, match="explicit source_metadata"):
            export_confirmed_reference(self.history, ["core-confidence/respond-once"])

        ref_payload = export_confirmed_reference(
            self.history, ["core-confidence/respond-once"], source_metadata=source_meta
        )
        assert ref_payload["state"] == "CONFIRMED"
        assert ref_payload["cohort_count"] >= 6
        assert "core-confidence/respond-once" in ref_payload["cases"]

    def test_f1_confirmation_failure_fails_closed_without_drifting_rolling_median(self) -> None:
        """When 6th cohort fails confirmation, candidate evaluation returns NO_BASELINE."""
        for i in range(1, 6):
            self._ingest(run(i, 100))
        # 6th cohort breaches variability
        self._ingest(run(6, 160))
        cand = run(20, 100)
        rep = self._compare(cand)
        assert rep["best_verified"]["state"] != "CONFIRMED"
        assert rep["state"] == "NO_BASELINE"
        assert rep["metrics"]["input_tokens"]["state"] == "NO_BASELINE"

    def test_f2_unconfirmed_optional_metric_omitted_from_confirmed_reference(self) -> None:
        """Optional metric that is absent or breaches during confirmation is omitted."""
        from scripts.ci_regression_metrics import resolve_best_verified_reference

        cohorts = []
        for i in range(1, 6):
            c = extract(run(i, 100), SHA)[0]
            c["medians"]["cost_usd"] = 0.05
            cohorts.append(c)
        # 6th cohort confirms standard metrics, but omits cost_usd
        c6 = extract(run(6, 100), SHA)[0]
        c6["medians"]["cost_usd"] = None
        cohorts.append(c6)

        key = cohorts[0]["key"]
        ref = resolve_best_verified_reference(self.history, key, cohorts)
        assert ref["state"] == "CONFIRMED"
        assert "input_tokens" in ref["metrics"]
        assert "cost_usd" not in ref["metrics"]

    def test_f3_inherited_envelope_applied_to_candidate_acceptance(self) -> None:
        """Candidate breaching inherited envelope limit is flagged WARN/CRITICAL."""
        for i in range(1, 7):
            self._ingest(run(i, 100))
        key_a = extract(run(1), SHA)[0]["key"]

        r_new = run(10, 102)
        r_new["model"] = "bridged-model"
        key_new = extract(r_new, SHA)[0]["key"]

        from scripts.ci_regression_metrics import register_bridge

        register_bridge(
            self.history,
            from_key=key_a,
            to_key=key_new,
            retained_workload="core-confidence/respond-once",
            inherited_envelope={
                "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}
            },
        )
        for i in range(10, 16):
            r = run(i, 102)
            r["model"] = "bridged-model"
            self._ingest(r)

        # Candidate with 108 exceeds envelope limit 105 (even though 108 is within 6% of 102)
        cand = run(30, 108)
        cand["model"] = "bridged-model"
        rep = self._compare(cand)
        assert rep["metrics"]["input_tokens"]["state"] in ("WARN", "CRITICAL")

    def test_escalation_uses_the_tighter_own_bar_not_the_inherited_envelope(self) -> None:
        """F37: a loose inherited envelope must not downgrade a breach of the metric's own bar."""
        for i in range(1, 7):
            self._ingest(run(i, 100))
        key_a = extract(run(1), SHA)[0]["key"]

        r_new = run(10, 100)
        r_new["model"] = "bridged-model"
        key_new = extract(r_new, SHA)[0]["key"]

        from scripts.ci_regression_metrics import register_bridge

        register_bridge(
            self.history,
            from_key=key_a,
            to_key=key_new,
            retained_workload="core-confidence/respond-once",
            inherited_envelope={
                "input_tokens": {"reference": 100.0, "limit": 210.0, "tolerance": 1.0}
            },
        )
        for i in range(10, 16):
            r = run(i, 100)
            r["model"] = "bridged-model"
            self._ingest(r)

        # Reference 100, own bar 105, inherited envelope 210: candidate 130 breaches the
        # own bar past its 20% escalation margin (126) but not the envelope (252).
        cand = run(30, 130)
        cand["model"] = "bridged-model"
        assert self._compare(cand)["metrics"]["input_tokens"]["state"] == "CRITICAL"

    def test_f4_f5_f12_export_confirmed_reference_validation(self) -> None:
        """export_confirmed_reference enforces single stratum, known cases, and metadata."""
        from scripts.ci_regression_metrics import export_confirmed_reference

        for i in range(1, 7):
            self._ingest(run(i, 100))

        valid_source_meta = {
            "artifact_id": 1234,
            "artifact_sha256": "f" * 64,
            "workflow": ".github/workflows/nightly.yml",
            "run_id": 5678,
            "attempt": 1,
            "sha": SHA,
        }

        # Unknown case
        with pytest.raises(MetricsError, match="no records found in history for requested case"):
            export_confirmed_reference(
                self.history,
                ["nonexistent-scenario/unknown-case"],
                source_metadata=valid_source_meta,
            )

        # Missing source_metadata
        with pytest.raises(MetricsError, match="explicit source_metadata"):
            export_confirmed_reference(self.history, ["core-confidence/respond-once"])

        # Multiple strata for same case without expected_key
        r_other = run(20, 100)
        r_other["model"] = "other-stratum-model"
        self._ingest(r_other)
        with pytest.raises(MetricsError, match="multiple strata"):
            export_confirmed_reference(
                self.history, ["core-confidence/respond-once"], source_metadata=valid_source_meta
            )

    def test_f6_cli_bridge_action(self) -> None:
        """CLI bridge action registers a valid bridge record."""
        from scripts.ci_regression_metrics import main

        run_a = self.path / "run_a.json"
        run_a.write_text(json.dumps(run(1, 100)))
        run_b = self.path / "run_b.json"
        rb = run(2, 102)
        rb["model"] = "model-b"
        run_b.write_text(json.dumps(rb))

        env_file = self.path / "envelope.json"
        env_file.write_text(
            json.dumps({"input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}})
        )

        main(
            [
                "bridge",
                "--history",
                str(self.history),
                "--from-run",
                str(run_a),
                "--run",
                str(run_b),
                "--expected-sha",
                SHA,
                "--retained-workload",
                "core-confidence/respond-once",
                "--inherited-envelope",
                str(env_file),
                "--actor",
                "bridge-maintainer",
                "--reason",
                "hardware migration to new runner",
            ]
        )
        bridges = list((self.history / "bridges").glob("*.json"))
        assert len(bridges) == 1
        content = json.loads(bridges[0].read_text())
        assert content["retained_workload"] == "core-confidence/respond-once"
        assert content["inherited_envelope"]["input_tokens"]["limit"] == 105.0

    def test_f40_cli_bridge_accepts_a_from_run_on_a_different_commit(self) -> None:
        """Bridges span commits: --from-run needs its own trusted SHA (F40)."""
        from_sha = "b" * 40
        run_a = self.path / "run_a.json"
        ra = run(1, 100)
        ra["sha"] = from_sha
        run_a.write_text(json.dumps(ra))
        run_b = self.path / "run_b.json"
        rb = run(2, 102)
        rb["model"] = "model-b"
        run_b.write_text(json.dumps(rb))

        env_file = self.path / "envelope.json"
        env_file.write_text(
            json.dumps({"input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}})
        )

        def bridge_args(*extra: str) -> list[str]:
            return [
                "bridge",
                "--history",
                str(self.history),
                "--from-run",
                str(run_a),
                "--run",
                str(run_b),
                "--expected-sha",
                SHA,
                "--retained-workload",
                "core-confidence/respond-once",
                "--inherited-envelope",
                str(env_file),
                *extra,
            ]

        # Without the override the cross-commit --from-run is refused as stale evidence.
        assert metrics_main(bridge_args()) == 2
        assert metrics_main(bridge_args("--from-expected-sha", from_sha)) == 0
        content = json.loads(next((self.history / "bridges").glob("*.json")).read_text())
        assert content["from_key"]["model"] == "fixed-model"
        assert content["to_key"]["model"] == "model-b"

    def test_f10_reset_requires_bounds_and_scope(self) -> None:
        """reset() fails closed when quantified bounds or scope are omitted."""
        candidate = extract(run(1), SHA)[0]
        with pytest.raises(MetricsError, match="explicit old_bound, new_bound, and changed_scope"):
            reset(
                self.history,
                candidate,
                "reinitialize after verified model upgrade",
                "maintainer",
                old_bound=None,
                new_bound=105.0,
                changed_scope="scope",
            )
        with pytest.raises(MetricsError, match="finite numeric"):
            reset(
                self.history,
                candidate,
                "reinitialize after verified model upgrade",
                "maintainer",
                old_bound="not-a-number",
                new_bound=105.0,
                changed_scope="scope",
            )

    def test_f11_corrupt_bridge_json_rejected(self) -> None:
        """Corrupt bridge file in history/bridges is rejected."""
        from scripts.ci_regression_metrics import _load_bridges

        bridges_dir = self.history / "bridges"
        bridges_dir.mkdir(parents=True, exist_ok=True)
        bad_bridge = bridges_dir / "bad_bridge.json"
        bad_bridge.write_text("{corrupt json")
        with pytest.raises(MetricsError, match="unreadable JSON artifact"):
            _load_bridges(self.history)

    def test_f13_scenario_markdown_renders_blocked_state(self) -> None:
        """scenario_markdown explicitly formats BLOCKED scenario state."""
        report = {
            "schema_version": 1,
            "scenario_id": "core-confidence",
            "state": "BLOCKED",
            "basis": "deterministic_measurement",
            "reason": "inherited envelope breached",
            "candidate": {"sha": SHA},
            "summary": {"cases": 0, "with_baseline": 0, "without_baseline": 0},
            "cases": [],
        }
        md = scenario_markdown(report)
        assert "## core-confidence — BLOCKED" in md
        assert "SCENARIO BLOCKED: an inherited performance envelope was breached" in md
        assert "No metric breached the advisory bar." not in md

    def test_f15_reference_persisted_and_prevents_rebootstrap_on_pruned_history(self) -> None:
        """Best reference is persisted; pruning earlier records retains baseline and fails 109."""
        for i in range(1, 7):
            self._ingest(run(i, 100))
        cand_104 = run(20, 104)
        rep1 = self._compare(cand_104)
        assert rep1["best_verified"]["state"] == "CONFIRMED"
        assert rep1["best_verified"]["metrics"]["input_tokens"]["reference"] == 100.0
        assert rep1["metrics"]["input_tokens"]["state"] == "OK"

        ref_files = list((self.history / "references").glob("*.json"))
        assert len(ref_files) == 1

        records_dir = self.history / "records"
        for rf in list(records_dir.glob("*.json")):
            data = json.loads(rf.read_text())
            rec = data.get("record", data)
            if rec.get("run_id") in ("run-1", "run-2", "run-3", "run-4"):
                rf.unlink()

        self._ingest(run(7, 104))
        self._ingest(run(8, 104))
        self._ingest(run(9, 104))

        cand_109 = run(21, 109)
        rep_109 = self._compare(cand_109)
        assert rep_109["best_verified"]["metrics"]["input_tokens"]["reference"] == 100.0
        assert rep_109["metrics"]["input_tokens"]["state"] == "WARN"

    def test_f16_bootstrap_anchored_does_not_slide_into_regressed_baseline(self) -> None:
        """Bootstrap anchors to earliest cohorts; subsequent regressed cohorts fail confirmation."""
        for i in range(1, 6):
            self._ingest(run(i, 100))
        for i in range(6, 10):
            self._ingest(run(i, 160))

        cand = run(20, 160)
        rep = self._compare(cand)
        assert rep["best_verified"]["state"] != "CONFIRMED"
        assert rep["state"] == "NO_BASELINE"

    def test_f17_successive_bridges_inherit_prior_stratum_envelope_and_prevent_drift(self) -> None:
        """Successive bridge B->C must inherit envelope from A->B, rejecting 100->104->108 creep."""
        from scripts.ci_regression_metrics import register_bridge

        for i in range(1, 7):
            self._ingest(run(i, 100))
        cand_a = extract(run(1, 100), SHA)[0]

        rb = run(2, 104)
        rb["model"] = "model-b"
        cand_b = extract(rb, SHA)[0]

        rc = run(3, 108)
        rc["model"] = "model-c"
        cand_c = extract(rc, SHA)[0]

        register_bridge(
            self.history,
            from_key=cand_a["key"],
            to_key=cand_b["key"],
            inherited_envelope={
                "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}
            },
            retained_workload="core-confidence/respond-once",
        )

        with pytest.raises(MetricsError, match="relaxes inherited limit"):
            register_bridge(
                self.history,
                from_key=cand_b["key"],
                to_key=cand_c["key"],
                inherited_envelope={
                    "input_tokens": {"reference": 104.0, "limit": 109.0, "tolerance": 0.05}
                },
                retained_workload="core-confidence/respond-once",
            )

    def test_f18_owner_approval_applies_only_to_breached_metric(self) -> None:
        """Owner approval applies replacement_bound without corrupting accuracy floor."""
        from scripts.ci_regression_metrics import resolve_best_verified_reference

        key = extract(run(1), SHA)[0]["key"]
        bridges = [
            {
                "to_key": key,
                "inherited_envelope": {
                    "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05},
                    "accuracy_score": {"reference": 0.95, "limit": 0.90, "tolerance": 0.05},
                },
                "owner_approval": {
                    "approved_by": "lead",
                    "reason": "token expansion for feature",
                    "old_bound": 105.0,
                    "replacement_bound": 210.0,
                    "changed_scope": "model-v2",
                    "retained_history": True,
                },
            }
        ]
        cohorts = []
        for i in range(1, 7):
            c = extract(run(i, 200), SHA)[0]
            c["medians"]["accuracy_score"] = 0.95
            cohorts.append(c)

        ref = resolve_best_verified_reference(None, key, cohorts, bridges=bridges)
        assert ref["state"] == "CONFIRMED"
        assert ref["metrics"]["input_tokens"]["limit"] == 210.0
        assert ref["metrics"]["accuracy_score"]["limit"] < 1.0

    def test_f19_register_bridge_validates_envelope_schema_at_write_time(self) -> None:
        """register_bridge rejects malformed metric spec before writing."""
        from scripts.ci_regression_metrics import register_bridge

        k1 = extract(run(1), SHA)[0]["key"]
        r2 = run(2)
        r2["model"] = "other"
        k2 = extract(r2, SHA)[0]["key"]

        with pytest.raises(MetricsError, match="corrupt bridge evidence: invalid reference"):
            register_bridge(
                self.history,
                from_key=k1,
                to_key=k2,
                inherited_envelope={"input_tokens": {"limit": 105.0}},
                retained_workload="core-confidence/respond-once",
            )
        with pytest.raises(MetricsError, match="corrupt bridge evidence: invalid tolerance"):
            register_bridge(
                self.history,
                from_key=k1,
                to_key=k2,
                inherited_envelope={
                    "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 1.5}
                },
                retained_workload="core-confidence/respond-once",
            )

    def test_f21_bridge_cli_missing_file_or_malformed_json_raises_metrics_error(self) -> None:
        """CLI bridge action catches malformed JSON or missing envelope file as MetricsError."""
        import io
        from contextlib import redirect_stderr

        from scripts.ci_regression_metrics import main

        run_a = self.path / "run_a.json"
        run_a.write_text(json.dumps(run(1, 100)))
        run_b = self.path / "run_b.json"
        rb = run(2, 102)
        rb["model"] = "model-b"
        run_b.write_text(json.dumps(rb))

        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            ret1 = main(
                [
                    "bridge",
                    "--history",
                    str(self.history),
                    "--from-run",
                    str(run_a),
                    "--run",
                    str(run_b),
                    "--expected-sha",
                    SHA,
                    "--retained-workload",
                    "core-confidence/respond-once",
                    "--inherited-envelope",
                    str(self.path / "nonexistent.json"),
                    "--actor",
                    "maintainer",
                    "--reason",
                    "hardware change",
                ]
            )
        assert ret1 == 2
        assert "envelope file not found" in err_buf.getvalue()

        err_buf2 = io.StringIO()
        with redirect_stderr(err_buf2):
            ret2 = main(
                [
                    "bridge",
                    "--history",
                    str(self.history),
                    "--from-run",
                    str(run_a),
                    "--run",
                    str(run_b),
                    "--expected-sha",
                    SHA,
                    "--retained-workload",
                    "core-confidence/respond-once",
                    "--inherited-envelope",
                    "{not valid json",
                    "--actor",
                    "maintainer",
                    "--reason",
                    "hardware change",
                ]
            )
        assert ret2 == 2
        assert "invalid JSON envelope" in err_buf2.getvalue()

    def test_f22_signed_growth_metric_records_confirmed_improvement(self) -> None:
        """rss_growth_bytes records confirmed improvement when two cohorts show lower growth."""
        for i in range(1, 7):
            r = run(i)
            for a in r["scenarios"][0]["cases"][0]["attempts"]:
                a["metrics"]["rss_growth_bytes"] = 1000.0
            self._ingest(r)

        initial = self._compare(run(20))["best_verified"]["metrics"]["rss_growth_bytes"]
        assert initial["reference"] == 1000.0

        r7 = run(7)
        for a in r7["scenarios"][0]["cases"][0]["attempts"]:
            a["metrics"]["rss_growth_bytes"] = 500.0
        self._ingest(r7)
        assert (
            self._compare(run(20))["best_verified"]["metrics"]["rss_growth_bytes"]["reference"]
            == 1000.0
        )

        r8 = run(8)
        for a in r8["scenarios"][0]["cases"][0]["attempts"]:
            a["metrics"]["rss_growth_bytes"] = 520.0
        self._ingest(r8)

        updated = self._compare(run(20))["best_verified"]["metrics"]["rss_growth_bytes"]
        assert updated["reference"] == 520.0

    def test_f23_non_finite_relative_mad_handled_gracefully(self) -> None:
        """Extreme historical values that would overflow relative_mad do not crash."""
        import math

        from scripts.ci_regression_metrics import resolve_best_verified_reference

        key = extract(run(1), SHA)[0]["key"]
        cohorts = []
        for i in range(1, 6):
            c = extract(run(i, 100), SHA)[0]
            c["medians"]["cost_usd"] = 1e-300 if i <= 3 else 1e308
            cohorts.append(c)

        ref = resolve_best_verified_reference(None, key, cohorts)
        cost_nc = ref["metrics"]["cost_usd"]["noise_calibration"]
        assert cost_nc["relative_mad"] is None or math.isfinite(cost_nc["relative_mad"])

    def test_f18_multi_metric_breach_without_per_metric_approval_blocks(self) -> None:
        """When multiple metrics breach inherited envelope, unapproved breaches return BLOCKED."""
        from scripts.ci_regression_metrics import resolve_best_verified_reference

        key = extract(run(1), SHA)[0]["key"]
        bridges = [
            {
                "to_key": key,
                "inherited_envelope": {
                    "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05},
                    "accuracy_score": {"reference": 0.95, "limit": 0.90, "tolerance": 0.05},
                },
                "owner_approval": {
                    "approved_by": "lead",
                    "reason": "token expansion for feature",
                    "old_bound": 105.0,
                    "replacement_bound": 210.0,
                    "changed_scope": "model-v2",
                    "retained_history": True,
                },
            }
        ]
        cohorts = []
        for i in range(1, 7):
            c = extract(run(i, 200), SHA)[0]
            c["medians"]["accuracy_score"] = 0.80
            cohorts.append(c)

        ref = resolve_best_verified_reference(None, key, cohorts, bridges=bridges)
        assert ref["state"] == "BLOCKED"
        assert ref["reason"] == "inherited_envelope_breached"

    def test_f24_bridge_chain_never_reuses_ancestor_owner_approval(self) -> None:
        """A->B owner approval cannot be adopted by B->C to approve a breach in stratum C."""
        from scripts.ci_regression_metrics import resolve_best_verified_reference

        ra = run(1, 100)
        ka = extract(ra, SHA)[0]["key"]
        rb = run(2, 104)
        rb["model"] = "model-b"
        kb = extract(rb, SHA)[0]["key"]
        rc = run(3, 108)
        rc["model"] = "model-c"
        kc = extract(rc, SHA)[0]["key"]

        bridges = [
            {
                "from_key": ka,
                "to_key": kb,
                "created_at": "2026-10-01T12:00:00Z",
                "inherited_envelope": {
                    "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}
                },
                "owner_approval": {
                    "approved_by": "lead",
                    "reason": "approved for B only",
                    "old_bound": 105.0,
                    "replacement_bound": 210.0,
                    "changed_scope": "model-b",
                    "retained_history": True,
                },
            },
            {
                "from_key": kb,
                "to_key": kc,
                "created_at": "2026-10-02T12:00:00Z",
                "inherited_envelope": {
                    "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}
                },
                "owner_approval": None,
            },
        ]
        cohorts_c = [extract(run(i, 200), SHA)[0] for i in range(1, 7)]
        for c in cohorts_c:
            c["key"] = kc

        ref_c = resolve_best_verified_reference(None, kc, cohorts_c, bridges=bridges)
        assert ref_c["state"] == "BLOCKED"
        assert ref_c["reason"] == "inherited_envelope_breached"

    def test_f25_persist_reference_atomic_rollback_guard(self) -> None:
        """Older revision or worse reference cannot overwrite an existing better reference."""
        from scripts.ci_regression_metrics import _load_persisted_reference, _persist_reference

        key = extract(run(1), SHA)[0]["key"]
        ref_dir = self.history / "references"
        ref_dir.mkdir(parents=True, exist_ok=True)

        payload_good = {
            "state": "CONFIRMED",
            "cohort_count": 6,
            "revision": 2,
            "metrics": {
                "input_tokens": {
                    "reference": 92.0,
                    "limit": 96.6,
                    "tolerance": 0.05,
                    "direction": "lower",
                    "noise_calibration": {
                        "mad": 1.0,
                        "variability_allowance": 0.05,
                        "tuned_threshold": 5.0,
                    },
                }
            },
        }
        _persist_reference(self.history, key, payload_good)

        payload_stale = {
            "state": "CONFIRMED",
            "cohort_count": 6,
            "revision": 1,
            "metrics": {
                "input_tokens": {
                    "reference": 100.0,
                    "limit": 105.0,
                    "tolerance": 0.05,
                    "direction": "lower",
                    "noise_calibration": {
                        "mad": 1.0,
                        "variability_allowance": 0.05,
                        "tuned_threshold": 5.0,
                    },
                }
            },
        }
        _persist_reference(self.history, key, payload_stale)

        loaded = _load_persisted_reference(self.history, key)
        assert loaded is not None
        assert loaded["revision"] == 2
        assert loaded["metrics"]["input_tokens"]["reference"] == 92.0

    def test_f26_read_only_history_does_not_crash_comparison(self) -> None:
        """A read-only archive where persist fails with PermissionError does not crash."""
        for i in range(1, 7):
            self._ingest(run(i, 100))

        with patch(
            "scripts.ci_regression_metrics._atomic_report",
            side_effect=PermissionError("read-only filesystem"),
        ):
            cand = run(20, 104)
            rep = self._compare(cand)
            assert rep["best_verified"]["state"] == "CONFIRMED"
            assert rep["metrics"]["input_tokens"]["state"] == "OK"

        # Also verify when _history_lock raises MetricsError (read-only archive lock failure)
        with patch(
            "scripts.ci_regression_metrics._history_lock",
            side_effect=MetricsError("history directory is locked or inaccessible: [Errno 30]"),
        ):
            cand = run(21, 104)
            rep = self._compare(cand)
            assert rep["best_verified"]["state"] == "CONFIRMED"
            assert rep["metrics"]["input_tokens"]["state"] == "OK"

    def test_f27_non_numeric_bridge_approval_bounds_rejected(self) -> None:
        """register_bridge rejects non-numeric old_bound/replacement_bound at validation time."""
        from scripts.ci_regression_metrics import register_bridge

        k1 = extract(run(1), SHA)[0]["key"]
        r2 = run(2)
        r2["model"] = "other"
        k2 = extract(r2, SHA)[0]["key"]

        with pytest.raises(MetricsError, match="invalid old_bound in owner_approval"):
            register_bridge(
                self.history,
                from_key=k1,
                to_key=k2,
                inherited_envelope={
                    "input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}
                },
                retained_workload="core-confidence/respond-once",
                owner_approval={
                    "approved_by": "lead",
                    "reason": "feature expansion",
                    "old_bound": "not-a-number",
                    "replacement_bound": 210.0,
                    "changed_scope": "scope",
                    "retained_history": True,
                },
            )

    def test_f28_signed_growth_negative_bridge_envelope_permitted(self) -> None:
        """Bridge envelope with negative reference/limit for rss_growth_bytes is accepted."""
        from scripts.ci_regression_metrics import register_bridge

        k1 = extract(run(1), SHA)[0]["key"]
        r2 = run(2)
        r2["model"] = "other"
        k2 = extract(r2, SHA)[0]["key"]

        name = register_bridge(
            self.history,
            from_key=k1,
            to_key=k2,
            inherited_envelope={
                "rss_growth_bytes": {"reference": -1000.0, "limit": -500.0, "tolerance": 0.05}
            },
            retained_workload="core-confidence/respond-once",
        )
        assert name.endswith(".json")

    def test_f29_higher_is_better_escalates_to_critical_on_severe_regression(self) -> None:
        """Candidate accuracy score far below envelope floor escalates to CRITICAL."""
        r20 = run(20)
        cand = extract(r20, SHA)[0]
        cand["medians"]["accuracy_score"] = 0.50
        cand["samples"]["accuracy_score"] = [0.50, 0.50, 0.50]
        cand["repeat_count"] = 3

        records = [extract(run(i), SHA)[0] for i in range(1, 6)]
        for rec in records:
            rec["medians"]["accuracy_score"] = 0.95
            rec["repeat_count"] = 3

        bridges = [
            {
                "to_key": cand["key"],
                "inherited_envelope": {
                    "accuracy_score": {"reference": 0.95, "limit": 0.90, "tolerance": 0.05}
                },
            }
        ]
        rep = _compare_from_snapshot(cand, records, (None, set()), bridges=bridges, history=None)
        assert rep["metrics"]["accuracy_score"]["state"] == "CRITICAL"

    def test_f30_persisted_reference_tampered_digest_rejected(self) -> None:
        """Persisted reference with missing/mismatched digest fails closed."""
        from scripts.ci_regression_metrics import FORMAT, _load_persisted_reference

        key = extract(run(1), SHA)[0]["key"]
        ref_dir = self.history / "references"
        ref_dir.mkdir(parents=True, exist_ok=True)
        ref_file = ref_dir / f"{_digest(key)}.json"

        # Missing digest
        ref_file.write_text(
            json.dumps(
                {
                    "format": FORMAT,
                    "key": key,
                    "metrics": {
                        "input_tokens": {
                            "reference": 100.0,
                            "limit": 105.0,
                            "tolerance": 0.05,
                            "noise_calibration": {
                                "mad": 0.0,
                                "variability_allowance": 0.05,
                                "tuned_threshold": 5.0,
                            },
                        }
                    },
                }
            )
        )
        with pytest.raises(MetricsError, match="missing or invalid digest"):
            _load_persisted_reference(self.history, key)

        # Mismatched digest
        ref_file.write_text(
            json.dumps(
                {
                    "format": FORMAT,
                    "key": key,
                    "digest": "bad" * 21 + "b",
                    "metrics": {
                        "input_tokens": {
                            "reference": 100.0,
                            "limit": 105.0,
                            "tolerance": 0.05,
                            "noise_calibration": {
                                "mad": 0.0,
                                "variability_allowance": 0.05,
                                "tuned_threshold": 5.0,
                            },
                        }
                    },
                }
            )
        )
        with pytest.raises(MetricsError, match="digest mismatch"):
            _load_persisted_reference(self.history, key)

        # Missing variability_allowance in noise_calibration
        raw_body = {
            "format": FORMAT,
            "key": key,
            "metrics": {
                "input_tokens": {
                    "reference": 100.0,
                    "limit": 105.0,
                    "tolerance": 0.05,
                    "noise_calibration": {"mad": 0.0},
                }
            },
        }
        ref_file.write_text(
            json.dumps(
                {
                    "digest": _digest(raw_body),
                    **raw_body,
                }
            )
        )
        with pytest.raises(MetricsError, match="invalid noise_calibration"):
            _load_persisted_reference(self.history, key)

    def test_f31_reset_without_optional_keyword_bounds_succeeds(self) -> None:
        """reset() without optional bounds remains valid for backward compatibility."""
        candidate = extract(run(1), SHA)[0]
        marker = reset(
            self.history,
            candidate,
            "reinitialize after verified model upgrade",
            "maintainer",
        )
        assert marker.endswith(".json")
        data = json.loads((self.history / "resets" / marker).read_text())
        assert data["actor"] == "maintainer"
        assert "old_bound" not in data

    def test_f32_cli_bridge_with_string_approval_bounds(self) -> None:
        """CLI bridge with string --old-bound/--new-bound registers bridge cleanly."""
        from scripts.ci_regression_metrics import main as metrics_main

        run_a = self.path / "run_a.json"
        ra = run(1)
        run_a.write_text(json.dumps(ra))
        run_b = self.path / "run_b.json"
        rb = run(2)
        rb["model"] = "model-b"
        run_b.write_text(json.dumps(rb))

        env_file = self.path / "envelope.json"
        env_file.write_text(
            json.dumps({"input_tokens": {"reference": 100.0, "limit": 105.0, "tolerance": 0.05}})
        )

        ret = metrics_main(
            [
                "bridge",
                "--history",
                str(self.history),
                "--from-run",
                str(run_a),
                "--run",
                str(run_b),
                "--expected-sha",
                SHA,
                "--retained-workload",
                "core-confidence/respond-once",
                "--inherited-envelope",
                str(env_file),
                "--actor",
                "maintainer",
                "--reason",
                "model upgrade",
                "--old-bound",
                "105.0",
                "--new-bound",
                "210.0",
                "--changed-scope",
                "model-b",
            ]
        )
        assert ret == 0
        bridges_dir = self.history / "bridges"
        assert list(bridges_dir.glob("*.json"))

    def test_f33_reset_and_rebootstrap_persists_new_reference(self) -> None:
        """Reset allows re-bootstrapped reference to persist and ignores stale compare."""
        from scripts.ci_regression_metrics import _load_persisted_reference, _persist_reference

        # Bootstrap initial baseline at 100
        for i in range(1, 7):
            self._ingest(run(i, 100))
        cand = run(20, 104)
        rep1 = self._compare(cand)
        assert rep1["best_verified"]["state"] == "CONFIRMED"
        assert rep1["best_verified"]["metrics"]["input_tokens"]["reference"] == 100.0

        key = extract(run(1), SHA)[0]["key"]
        ref_file = self.history / "references" / f"{_digest(key)}.json"
        assert ref_file.exists()
        persisted1 = _load_persisted_reference(self.history, key)
        assert persisted1 is not None
        assert persisted1["metrics"]["input_tokens"]["reference"] == 100.0

        # Audited reset to higher bound (200)
        marker = reset(
            self.history,
            extract(run(1), SHA)[0],
            "approved baseline shift",
            "lead",
            old_bound=105.0,
            new_bound=210.0,
            changed_scope="model-upgrade",
        )
        assert marker.endswith(".json")

        # Simulate a racing compare from before the reset attempting to persist pre-reset cohorts:
        stale_payload = {
            "state": "CONFIRMED",
            "cohort_count": 6,
            "revision": 1,
            "revisions": [
                {
                    "revision": 1,
                    "cohorts": [
                        {
                            "sha": SHA,
                            "run_id": f"run-old-{i}",
                            "finished_at": "2026-01-01T00:00:00Z",
                        }
                        for i in range(1, 6)
                    ],
                    "confirmation_cohort": {
                        "sha": SHA,
                        "run_id": "run-old-6",
                        "finished_at": "2026-01-01T00:01:00Z",
                    },
                    "metrics": {
                        "input_tokens": {
                            "reference": 100.0,
                            "limit": 105.0,
                            "tolerance": 0.05,
                            "direction": "lower",
                        }
                    },
                }
            ],
            "metrics": {
                "input_tokens": {
                    "reference": 100.0,
                    "limit": 105.0,
                    "tolerance": 0.05,
                    "direction": "lower",
                }
            },
        }
        _persist_reference(self.history, key, stale_payload)

        # Ingest 6 new cohorts at 200 (post-reset: finished_at in 2027)
        for i in range(10, 16):
            r = run(i, 200)
            r["started_at"] = f"2027-01-{i:02}T11:00:00Z"
            r["finished_at"] = f"2027-01-{i:02}T12:00:00Z"
            for att in r["scenarios"][0]["cases"][0]["attempts"]:
                att["started_at"] = f"2027-01-{i:02}T11:00:00Z"
                att["finished_at"] = f"2027-01-{i:02}T12:00:00Z"
            self._ingest(r)

        cand2 = run(30, 204)
        cand2["started_at"] = "2027-02-01T11:00:00Z"
        cand2["finished_at"] = "2027-02-01T12:00:00Z"
        for att in cand2["scenarios"][0]["cases"][0]["attempts"]:
            att["started_at"] = "2027-02-01T11:00:00Z"
            att["finished_at"] = "2027-02-01T12:00:00Z"
        rep2 = self._compare(cand2)
        assert rep2["best_verified"]["state"] == "CONFIRMED"
        assert rep2["best_verified"]["metrics"]["input_tokens"]["reference"] == 200.0

        # Verify that the post-reset reference was successfully persisted
        persisted2 = _load_persisted_reference(self.history, key)
        assert persisted2 is not None
        assert persisted2["metrics"]["input_tokens"]["reference"] == 200.0

        # Simulate racing compare whose cohorts have future timestamps but are in excluded:
        future_stale = {
            "state": "CONFIRMED",
            "cohort_count": 6,
            "revision": 3,
            "revisions": [
                {
                    "revision": 3,
                    "cohorts": [
                        {
                            "sha": SHA,
                            "run_id": f"run-{i}",
                            "finished_at": "2099-01-01T00:00:00Z",
                        }
                        for i in range(1, 6)
                    ],
                    "confirmation_cohort": {
                        "sha": SHA,
                        "run_id": "run-6",
                        "finished_at": "2099-01-01T00:01:00Z",
                    },
                    "metrics": {
                        "input_tokens": {
                            "reference": 80.0,
                            "limit": 84.0,
                            "tolerance": 0.05,
                            "direction": "lower",
                        }
                    },
                }
            ],
            "metrics": {
                "input_tokens": {
                    "reference": 80.0,
                    "limit": 84.0,
                    "tolerance": 0.05,
                    "direction": "lower",
                }
            },
        }
        _persist_reference(self.history, key, future_stale)
        persisted_after_race = _load_persisted_reference(self.history, key)
        assert persisted_after_race is not None
        assert persisted_after_race["metrics"]["input_tokens"]["reference"] == 200.0

    def test_f35_comparator_zero_reference_higher_is_better_metric(self) -> None:
        """Accuracy score with zero best-verified reference treats positive candidate as OK."""
        cand = extract(run(20), SHA)[0]
        cand["medians"]["accuracy_score"] = 0.90
        records = [extract(run(i), SHA)[0] for i in range(1, 6)]
        for rec in records:
            rec["medians"]["accuracy_score"] = 0.0

        rep = _compare_from_snapshot(cand, records, (None, set()), bridges=[], history=None)
        assert rep["metrics"]["accuracy_score"]["state"] == "OK"


class TestScenarioComparison(unittest.TestCase):
    """Per-scenario trends keep each case's own baseline (#1287).

    Every fixture here is synthetic: no runner, model, network or Actions access is involved.
    """

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.history = self.path / "shared-artifacts"

    def _ingest(self, report: dict[str, Any]) -> dict[str, int]:
        file = self.path / "run.json"
        file.write_text(json.dumps(report))
        return ingest(self.history, file, SHA)

    def _five(self, values: dict[str, float] | None = None) -> None:
        case_values = values or {"respond-once": 100, "recall-once": 300}
        for index in range(1, 6):
            candidate = scenario_run(index, case_values)
            assert self._ingest(candidate)["inserted"] == len(case_values)

    def _scenario(self, candidate: dict[str, Any]) -> dict[str, Any]:
        return compare_scenario(self.history, extract(candidate, SHA))

    def test_each_case_keeps_its_own_five_run_baseline(self) -> None:
        self._five()
        result = self._scenario(scenario_run(7, {"respond-once": 100, "recall-once": 300}))
        assert result["state"] == "OK"
        assert result["summary"] == {"cases": 2, "with_baseline": 2, "without_baseline": 0}
        medians = {
            case["case_id"]: case["metrics"]["input_tokens"]["baseline"]["median"]
            for case in result["cases"]
        }
        assert medians == {
            "core-confidence/recall-once": 300,
            "core-confidence/respond-once": 100,
        }
        assert result["policy"].startswith("ADVISORY")

    def test_concurrent_import_cannot_mix_case_baseline_counts(self) -> None:
        """A fifth run arriving between cases must not make half a scenario eligible."""
        for index in range(1, 5):
            assert (
                self._ingest(scenario_run(index, {"respond-once": 100, "recall-once": 300}))[
                    "inserted"
                ]
                == 2
            )
        original = _compare_from_snapshot
        called = 0

        def insert_after_first(
            candidate: dict[str, Any],
            records: list[dict[str, Any]],
            reset_info: tuple[datetime | None, set[str]],
            *args: Any,
            **kwargs: Any,
        ) -> dict[str, Any]:
            nonlocal called
            result = original(candidate, records, reset_info, *args, **kwargs)
            called += 1
            if called == 1:
                assert (
                    self._ingest(scenario_run(5, {"respond-once": 100, "recall-once": 300}))[
                        "inserted"
                    ]
                    == 2
                )
            return result

        with patch(
            "scripts.ci_regression_metrics._compare_from_snapshot",
            side_effect=insert_after_first,
        ):
            result = self._scenario(scenario_run(7, {"respond-once": 100, "recall-once": 300}))
        assert called == 2
        assert result["state"] == "NO_BASELINE"
        assert [case["baseline_count"] for case in result["cases"]] == [4, 4]
        assert (
            self._scenario(scenario_run(7, {"respond-once": 100, "recall-once": 300}))["state"]
            == "OK"
        )

    def test_concurrent_reset_cannot_mix_case_history(self) -> None:
        """An audited reset between case calculations cannot rewrite a captured view."""
        self._five()
        candidate_run = scenario_run(7, {"respond-once": 100, "recall-once": 300})
        reset_target = next(
            item
            for item in extract(candidate_run, SHA)
            if item["key"]["case_id"] == "core-confidence/respond-once"
        )
        original = _compare_from_snapshot
        called = 0

        def reset_after_first(
            candidate: dict[str, Any],
            records: list[dict[str, Any]],
            reset_info: tuple[datetime | None, set[str]],
            *args: Any,
            **kwargs: Any,
        ) -> dict[str, Any]:
            nonlocal called
            result = original(candidate, records, reset_info, *args, **kwargs)
            called += 1
            if called == 1:
                reset(
                    self.history,
                    reset_target,
                    "calibrated backend revision changed",
                    "test-maintainer",
                    old_bound=100.0,
                    new_bound=105.0,
                    changed_scope="calibrated backend revision",
                )
            return result

        with patch(
            "scripts.ci_regression_metrics._compare_from_snapshot",
            side_effect=reset_after_first,
        ):
            result = self._scenario(candidate_run)
        assert called == 2
        assert result["state"] == "OK"
        assert [case["baseline_count"] for case in result["cases"]] == [5, 5]
        assert compare(self.history, reset_target)["state"] == "NO_BASELINE"

    def test_a_critical_case_decides_the_scenario_state(self) -> None:
        self._five()
        result = self._scenario(scenario_run(7, {"respond-once": 130, "recall-once": 300}))
        assert result["state"] == "CRITICAL"
        assert result["cases"][1]["case_id"] == "core-confidence/respond-once"
        assert result["cases"][1]["metrics"]["input_tokens"]["state"] == "CRITICAL"
        assert result["cases"][0]["metrics"]["input_tokens"]["state"] == "OK"

    def test_a_warn_alone_leaves_the_scenario_at_warn(self) -> None:
        self._five()
        result = self._scenario(scenario_run(7, {"respond-once": 110, "recall-once": 300}))
        assert result["state"] == "WARN"

    def test_a_new_case_makes_the_scenario_incomplete(self) -> None:
        self._five()
        result = self._scenario(scenario_run(7, {"brand-new-case": 50, "respond-once": 100}))
        assert result["state"] == "INCOMPLETE"
        assert result["summary"]["without_baseline"] == 1
        states = {case["case_id"]: case["state"] for case in result["cases"]}
        assert states == {
            "core-confidence/brand-new-case": "NO_BASELINE",
            "core-confidence/respond-once": "ADVISORY",
        }

    def test_an_incomplete_scenario_still_shows_a_baselined_case_regression(self) -> None:
        self._five()
        report = self._scenario(scenario_run(7, {"brand-new-case": 50, "respond-once": 130}))
        assert report["state"] == "INCOMPLETE"
        text = scenario_markdown(report)
        assert "NO_BASELINE for 1/2 cases" in text
        assert "| `core-confidence/respond-once` | `input_tokens` |" in text
        assert "| CRITICAL |" in text

    def test_no_history_is_no_baseline_not_a_pass(self) -> None:
        result = self._scenario(scenario_run(7, {"respond-once": 100}))
        assert result["state"] == "NO_BASELINE"
        assert result["summary"]["with_baseline"] == 0
        text = scenario_markdown(result)
        assert "NO_BASELINE for 1/1 cases" in text
        assert "No metric breached" not in text

    def test_cases_of_two_scenarios_are_refused(self) -> None:
        first = extract(scenario_run(7, {"respond-once": 100}), SHA)
        second = extract(scenario_run(7, {"respond-once": 100}, scenario="other-scenario"), SHA)
        with pytest.raises(MetricsError, match="exactly one scenario"):
            compare_scenario(self.history, first + second)

    def test_cases_of_two_runs_are_refused(self) -> None:
        first = extract(scenario_run(7, {"respond-once": 100}), SHA)
        second = extract(scenario_run(8, {"recall-once": 300}), SHA)
        with pytest.raises(MetricsError, match="one candidate run"):
            compare_scenario(self.history, first + second)

    def test_a_duplicated_case_is_refused(self) -> None:
        records = extract(scenario_run(7, {"respond-once": 100}), SHA)
        with pytest.raises(MetricsError, match="distinct cases"):
            compare_scenario(self.history, records + records)

    def test_an_empty_selection_is_refused(self) -> None:
        with pytest.raises(MetricsError, match="at least one"):
            compare_scenario(self.history, [])

    def test_markdown_links_sha_fixture_and_cost_model(self) -> None:
        self._five()
        report = self._scenario(scenario_run(7, {"respond-once": 130, "recall-once": 300}))
        text = scenario_markdown(report)
        assert text.startswith("## core-confidence — CRITICAL")
        assert f"Candidate SHA: `{SHA}`" in text
        for case in report["cases"]:
            assert f"`{case['key']['case_hash']}`" in text
        assert "`unreported`" in text  # the synthetic run carries no cost model
        assert "| `core-confidence/respond-once` | `input_tokens` |" in text
        assert "Policy: advisory, never a release gate" in text
        assert "TOP_SECRET_REAL_PROMPT" not in text
        assert len(text.splitlines()) >= 8

    def test_markdown_judges_calibrated_resources_instead_of_excluding_them(self) -> None:
        self._five()
        text = scenario_markdown(self._scenario(scenario_run(7, {"respond-once": 100})))
        assert "No metric breached the advisory bar." in text
        # Only metrics with no baseline are set aside; a calibrated resource is judged.
        not_judged = next(line for line in text.splitlines() if line.startswith("Not judged:"))
        assert "`peak_rss_bytes`" not in not_judged
        assert "without a baseline" in not_judged
        assert "Baseline runs (newest first, per case):" in text

    def test_cli_scenario_report_writes_json_and_markdown(self) -> None:
        self._five()
        run_file = self.path / "candidate.json"
        run_file.write_text(json.dumps(scenario_run(7, {"respond-once": 100, "recall-once": 300})))
        report = self.path / "report.json"
        markdown = self.path / "report.md"
        code = metrics_main(
            [
                "compare",
                "--history",
                str(self.history),
                "--run",
                str(run_file),
                "--expected-sha",
                SHA,
                "--scenario",
                "core-confidence",
                "--out",
                str(report),
                "--markdown-out",
                str(markdown),
            ]
        )
        assert code == 0
        assert json.loads(report.read_text(encoding="utf-8"))["scenario_id"] == "core-confidence"
        assert markdown.read_text(encoding="utf-8").startswith("## core-confidence")

    def test_cli_refuses_both_selectors_and_a_scenario_reset(self) -> None:
        run_file = self.path / "candidate.json"
        run_file.write_text(json.dumps(scenario_run(7, {"respond-once": 100})))
        common = [
            "--history",
            str(self.history),
            "--run",
            str(run_file),
            "--expected-sha",
            SHA,
        ]
        both = metrics_main(
            [
                "compare",
                *common,
                "--case",
                "core-confidence/respond-once",
                "--scenario",
                "core-confidence",
            ]
        )
        assert both == 2
        scenario_reset = metrics_main(
            [
                "reset",
                *common,
                "--scenario",
                "core-confidence",
                "--reason",
                "runner image replaced",
                "--actor",
                "maintainer",
            ]
        )
        assert scenario_reset == 2

    def test_cli_refuses_a_scenario_the_run_does_not_contain(self) -> None:
        run_file = self.path / "candidate.json"
        run_file.write_text(json.dumps(scenario_run(7, {"respond-once": 100})))
        stderr = io.StringIO()
        with patch.object(sys, "stderr", stderr):
            code = metrics_main(
                [
                    "compare",
                    "--history",
                    str(self.history),
                    "--run",
                    str(run_file),
                    "--expected-sha",
                    SHA,
                    "--scenario",
                    "no-such-scenario",
                ]
            )
        assert code == 2
        assert "at least one passing active case" in stderr.getvalue()


class TestMeasuredBasis(unittest.TestCase):
    """A #594 soft finding has no path into measured evidence (#1287)."""

    SOFT = "TOP_SECRET_SOFT_FINDING_PROSE"

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.history = self.path / "shared-artifacts"

    def _ingest(self, report: dict[str, Any]) -> dict[str, int]:
        file = self.path / "run.json"
        file.write_text(json.dumps(report))
        return ingest(self.history, file, SHA)

    def _with_findings(self, report: dict[str, Any]) -> dict[str, Any]:
        """Attach a #594-shaped finding at every level a reader might look for one."""
        findings = [{"severity": "critical", "symptom": self.SOFT, "file": "src/example.py"}]
        report["findings"] = findings
        scenario = report["scenarios"][0]
        scenario["findings"] = findings
        case = scenario["cases"][0]
        case["findings"] = findings
        for attempt in case["attempts"]:
            attempt["findings"] = findings
            attempt["metrics"]["finding_severity"] = "critical"  # not a metric name
        return report

    def test_a_finding_changes_no_record_and_no_reported_value(self) -> None:
        plain = extract(run(1), SHA)
        with_findings = extract(self._with_findings(run(1)), SHA)
        assert with_findings == plain
        assert self.SOFT not in json.dumps(with_findings)

    def test_each_report_declares_its_basis_and_keeps_findings_out(self) -> None:
        for index in range(1, 6):
            assert self._ingest(run(index))["inserted"] == 1
        candidate = extract(self._with_findings(run(7)), SHA)
        report = compare(self.history, candidate[0])
        assert report["basis"] == "deterministic_measurement"
        assert report["policy"].startswith("ADVISORY")
        text = markdown_summary(report)
        assert "Basis: deterministic measurements of the exported run" in text
        assert "#594 nightly soft finding is a" in text
        assert self.SOFT not in text
        assert "TOP_SECRET_REAL_PROMPT" not in text

        scenario_report = compare_scenario(self.history, candidate)
        assert scenario_report["basis"] == "deterministic_measurement"
        scenario_text = scenario_markdown(scenario_report)
        assert "Basis: deterministic measurements of the exported run" in scenario_text
        assert self.SOFT not in scenario_text


if __name__ == "__main__":
    unittest.main()
