"""#2061: the sustained-load benchmark entrypoint, rehearsed offline on the fake row.

No model call is spent anywhere here (invariant 12): a fresh PPMA on the fake engine over a
temporary data directory plays the seed event and the settle barrier, then the entrypoint's
measured burst issues the pinned question at the declared concurrency. The /proc sampler is
monkeypatched — these tests also run on hosts without /proc — and a rehearsal asserts the
receipt's exact shape, the load report's coherence, the refusal-before-build paths, and the
counterexamples: a server that loses requests records an honest truncation, a sampler that
cannot read /proc fails the load instead of fabricating samples, and the nearest-rank math is
pinned by a pure unit test.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.scenarios import benchmark_entrypoint as benchmark
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.schema import Case, Scenario, load_reservoir

ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = "tests/scenarios/benchmark_entrypoint.py::run_case"
REPORT_FIELDS = {
    "samples",
    "declared_samples",
    "concurrency",
    "max_inflight",
    "resource_samples",
    "mean_seconds",
    "p50_seconds",
    "p95_seconds",
    "min_seconds",
    "max_seconds",
    "throughput_rps",
    "queue_delay_seconds",
    "baseline_rss_bytes",
    "max_rss_bytes",
    "rss_growth_bytes",
    "idle_cpu_fraction",
    "measurement_source",
}


def _case(case_id: str) -> tuple[Scenario, Case]:
    for scenario, cases in load_reservoir(ROOT / "tests" / "scenarios"):
        for case, _ in cases:
            if case.id == case_id:
                return scenario, case
    raise AssertionError(case_id)


def _checked_in(case_id: str) -> Case:
    return _case(case_id)[1]


def _fake_context(tmp_path: Path) -> dict[str, Any]:
    return {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}


def _proc_reader(rss_bytes: int, cpu_step: float) -> Any:
    """A deterministic /proc stand-in: RSS grows by 4 KiB, CPU advances by ``cpu_step`` per read."""
    rss = [rss_bytes]
    cpu = [0.0]

    def read(pid: int) -> tuple[int, float] | None:
        rss[0] += 4096
        cpu[0] += cpu_step
        return rss[0], cpu[0]

    return read


def _rehearsal_case(load: dict[str, Any]) -> dict[str, Any]:
    """The checked-in case with a small pinned burst (20 requests, 10 samples) for a fast row."""
    body = _checked_in("sustained-request-load").model_dump(mode="json")
    body["setup"]["load"] = load
    body["predicates"] = [
        {"artifact": {"pattern": '"samples": 20', "files": "load-report.json", "count": 1}},
        {"artifact": {"pattern": '"p95_seconds": [0-9]', "files": "load-report.json", "count": 1}},
        {
            "artifact": {
                "pattern": '"throughput_rps": [0-9]',
                "files": "load-report.json",
                "count": 1,
            }
        },
        {
            "artifact": {
                "pattern": '"queue_delay_seconds": [0-9.]+',
                "files": "load-report.json",
                "count": 1,
            }
        },
        {
            "artifact": {
                "pattern": '"resource_samples": 10',
                "files": "load-report.json",
                "count": 1,
            }
        },
        {
            "artifact": {
                "pattern": '"rss_growth_bytes": -?[0-9]',
                "files": "load-report.json",
                "count": 1,
            }
        },
        {
            "artifact": {
                "pattern": '"idle_cpu_fraction": [0-9.]+',
                "files": "load-report.json",
                "count": 1,
            }
        },
        {"ledger": {"kind": "event", "type": "notes.page_saved", "count": "==1"}},
    ]
    return body


SMALL_LOAD = {
    "requests": 20,
    "concurrency": 2,
    "resource_samples": 10,
    "question": (
        "When is the Meridian wind-tunnel review, who leads it, and what is the budget cap?"
    ),
}


def _rehearse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(benchmark, "_read_proc", _proc_reader(100_000, 0.005))
    return benchmark.run_case(_rehearsal_case(SMALL_LOAD), _fake_context(tmp_path))


def test_the_rehearsal_returns_the_contract_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = _rehearse(tmp_path, monkeypatch)
    assert set(receipt) == {"steps", "predicates", "hard_invariants", "calls_used"}
    assert receipt["steps"] == [True, True]
    assert len(receipt["predicates"]) == 8
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0


def test_the_rehearsal_report_is_coherent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _rehearse(tmp_path, monkeypatch)
    report = json.loads((tmp_path / "load-report.json").read_text(encoding="utf-8"))
    assert set(report) == REPORT_FIELDS
    assert report["samples"] == 20
    assert report["declared_samples"] == 20
    assert report["concurrency"] == 2
    # F11: the burst ran no wider than the declared in-flight width, and (with decisions
    # slower than the 202-accepts) the semaphore saturates, so the widest width is exact.
    assert report["max_inflight"] == 2
    assert report["resource_samples"] == 10
    assert report["measurement_source"] == "benchmark_entrypoint_client_side"
    # The tail ordering holds, and every metric came from real completions.
    assert (
        report["max_seconds"]
        >= report["p95_seconds"]
        >= report["p50_seconds"]
        >= report["min_seconds"]
        > 0
    )
    assert report["mean_seconds"] > 0
    assert report["throughput_rps"] > 0
    assert report["queue_delay_seconds"] >= 0
    assert isinstance(report["rss_growth_bytes"], int)
    assert report["max_rss_bytes"] > report["baseline_rss_bytes"]
    assert 0.0 <= report["idle_cpu_fraction"] <= 1.0
    assert set(REQUIRED_FILES) <= {p.name for p in tmp_path.iterdir()}


def test_the_declared_cases_predicates_evaluate_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checked-in case, unchanged, passes its own artifact and ledger predicates."""
    case = _checked_in("sustained-request-load")
    assert [next(iter(p)) for p in case.predicates] == [
        "artifact",
        "artifact",
        "artifact",
        "artifact",
        "artifact",
        "artifact",
        "artifact",
        "artifact",
        "ledger",
    ]
    monkeypatch.setattr(benchmark, "_read_proc", _proc_reader(100_000, 0.005))
    receipt = benchmark.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True, True]
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0


def _mutated(case: Case, **fields: Any) -> dict[str, Any]:
    body = case.model_dump(mode="json")
    body.update(fields)
    return body


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"setup": {"profile": "fresh", "bogus": 1}}, "setup keys"),
        ({"setup": {"profile": "seeded"}}, "only a fresh profile"),
        (
            {"setup": {"profile": "fresh", "load": {**SMALL_LOAD, "requests": 19}}},
            "tail percentile",
        ),
        (
            {"setup": {"profile": "fresh", "load": {**SMALL_LOAD, "concurrency": 0}}},
            "load",
        ),
        (
            {"setup": {"profile": "fresh", "load": {**SMALL_LOAD, "resource_samples": 9}}},
            "load",
        ),
        (
            {"setup": {"profile": "fresh", "load": {**SMALL_LOAD, "question": ""}}},
            "load",
        ),
        ({"platforms": ["macos"]}, "Linux-only"),
        (
            {
                "steps": [
                    {"event": {"app": "notes", "type": "notes.page_saved", "payload": {}}},
                    {"request": "hello"},
                ]
            },
            "step request",
        ),
        (
            {"steps": [{"event": {"app": "notes", "type": "notes.page_saved", "payload": {}}}]},
            "wait",
        ),
    ],
)
def test_an_unsupported_case_is_refused_before_any_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, Any],
    reason: str,
) -> None:
    monkeypatch.setattr(benchmark, "build", lambda *a, **k: pytest.fail("built a refused case"))
    body = _rehearsal_case(SMALL_LOAD)
    body.update(change)
    receipt = benchmark.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0
    assert reason in receipt["blocked"]


def test_a_case_without_load_is_refused_before_any_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(benchmark, "build", lambda *a, **k: pytest.fail("built a refused case"))
    body = _rehearsal_case(SMALL_LOAD)
    del body["setup"]["load"]
    receipt = benchmark.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0
    assert "load" in receipt["blocked"]


def test_a_live_row_admits_before_build_and_validates_its_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Admission has no pre-build live refusal: a valid live context reaches the build.

    The build is patched to raise, so the test stays zero-call: (a) an out-of-range live call
    budget raises its budget ValueError before the build raiser can fire; (b) a valid live
    context proceeds to the build — the raiser firing proves admission did not decline it.
    """
    monkeypatch.setattr(
        benchmark,
        "build",
        lambda *a, **k: pytest.fail("the build ran; this test must stay zero-call"),
    )
    case = _rehearsal_case(SMALL_LOAD)
    with pytest.raises(ValueError, match="call budget"):
        benchmark.run_case(
            case,
            {
                "backend": "openai-compat",
                "agent": "openai",
                "max_calls": 10**9,  # far above the case's own budget.calls
                "artifact_dir": str(tmp_path),
            },
        )
    # pytest.fail's Failed derives from BaseException, so attempt()'s `except Exception` around
    # the build cannot swallow it: it must propagate out of run_case for this assertion.
    with pytest.raises(pytest.fail.Exception, match="zero-call"):
        benchmark.run_case(
            case,
            {
                "backend": "openai-compat",
                "agent": "openai",
                "max_calls": 10,
                "artifact_dir": str(tmp_path),
            },
        )


def test_a_missing_artifact_directory_raises(tmp_path: Path) -> None:
    case = _rehearsal_case(SMALL_LOAD)
    with pytest.raises(ValueError, match="artifact directory"):
        benchmark.run_case(case, {"backend": "fake", "agent": "fake", "max_calls": 0})


def test_a_losing_server_records_the_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stub upstream that loses every request: the load step fails with samples < declared."""
    monkeypatch.setattr(benchmark, "_read_proc", _proc_reader(100_000, 0.005))

    async def lose_every_request(app: Any, question: str) -> tuple[str | None, float]:
        return None, 0.0

    monkeypatch.setattr(benchmark, "_post_question", lose_every_request)
    receipt = benchmark.run_case(_rehearsal_case(SMALL_LOAD), _fake_context(tmp_path))
    assert set(receipt) == {"steps", "predicates", "hard_invariants", "calls_used", "failure_code"}
    assert receipt["steps"] == [True, True]
    # A truncated burst is a failed step, and every failure but the call-budget refusal is a
    # §7.2 hard-invariant breach, exactly as the live entrypoint classifies it.
    assert receipt["failure_code"] == "step_failed"
    assert receipt["hard_invariants"] is False
    report = json.loads((tmp_path / "load-report.json").read_text(encoding="utf-8"))
    assert report["samples"] == 0
    assert report["declared_samples"] == 20
    assert report["mean_seconds"] is None
    assert report["p95_seconds"] is None
    # No completed request, no invented queue delay or throughput.
    assert report["queue_delay_seconds"] is None
    assert report["throughput_rps"] is None
    assert not receipt["predicates"][0], "a truncated run must not present itself as full"


def test_a_failing_sampler_fails_the_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A host without /proc: fewer than 10 successful samples, never a fabricated report."""

    def unreadable(pid: int) -> tuple[int, float] | None:
        return None

    monkeypatch.setattr(benchmark, "_read_proc", unreadable)
    receipt = benchmark.run_case(_rehearsal_case(SMALL_LOAD), _fake_context(tmp_path))
    assert receipt["steps"] == [True, True]
    assert receipt["failure_code"] == "step_failed"
    assert receipt["hard_invariants"] is False
    report = json.loads((tmp_path / "load-report.json").read_text(encoding="utf-8"))
    assert report["resource_samples"] == 0
    assert report["rss_growth_bytes"] is None
    assert report["idle_cpu_fraction"] is None
    assert not receipt["predicates"][4], "the resource row must not pass on fabricated samples"


def test_a_short_sampler_fails_the_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Between zero and the floor is still a failure. The baseline read consumes one success,
    so the reader allows 10 in total: the sampler itself sees 9, below the floor of 10."""
    reads = {"count": 0}

    def nine_reads(pid: int) -> tuple[int, float] | None:
        reads["count"] += 1
        if reads["count"] > 10:
            return None
        return 100_000 + 4096 * reads["count"], 0.01

    monkeypatch.setattr(benchmark, "_read_proc", nine_reads)
    receipt = benchmark.run_case(_rehearsal_case(SMALL_LOAD), _fake_context(tmp_path))
    assert receipt["failure_code"] == "step_failed"
    report = json.loads((tmp_path / "load-report.json").read_text(encoding="utf-8"))
    assert report["resource_samples"] == 9


def test_nearest_rank_percentiles_do_not_interpolate() -> None:
    latencies = [float(value) for value in range(1, 21)]  # 1..20 seconds, sorted
    metrics = benchmark.tail_metrics(latencies)
    assert metrics["mean_seconds"] == 10.5
    assert metrics["min_seconds"] == 1.0
    assert metrics["max_seconds"] == 20.0
    # Nearest-rank: ceil(0.50 * 20) = 10th value; ceil(0.95 * 20) = 19th value.
    assert metrics["p50_seconds"] == 10.0
    assert metrics["p95_seconds"] == 19.0
    assert benchmark.nearest_rank(latencies, 100) == 20.0
    assert benchmark.nearest_rank([3.0], 95) == 3.0
    with pytest.raises(ValueError, match="at least one value"):
        benchmark.nearest_rank([], 50)


def test_read_proc_parses_a_comm_with_spaces_and_parentheses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F15: ``comm`` may contain spaces and parentheses; the CPU fields are read after the
    LAST ')', never by a naive whitespace split that a renamed or wrapped process would shift."""
    status = "Name:\tlauncher\nVmRSS:\t   100000 kB\n"
    # Fields 3..52 after the comm: state S, then zeros until utime=500 (field 14, rest[11])
    # and stime=60 (field 15, rest[12]).
    rest = ["S"] + ["0"] * 10 + ["500", "60"] + ["0"] * 25
    stat = "4242 (launcher (v2)) " + " ".join(rest) + "\n"

    def fake_read_text(self: Path, *args: object, **kwargs: object) -> str:
        return stat if str(self).endswith("/stat") else status

    monkeypatch.setattr(Path, "read_text", fake_read_text)
    read = benchmark._read_proc(4242)
    assert read is not None
    rss, cpu = read
    assert rss == 100_000 * 1024
    assert cpu == pytest.approx(560 / os.sysconf("SC_CLK_TCK"))


def test_the_entrypoint_is_the_declared_cases_entrypoint() -> None:
    case = _checked_in("sustained-request-load")
    assert case.entrypoint == ENTRYPOINT
    assert case.implementation == "automated"
    assert case.tier == "weekly"
    assert case.platforms == ["linux"]
    assert case.repeats == 3
