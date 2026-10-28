"""The soak's metrics and the night-to-night comparison (#330)."""

import json
from pathlib import Path
from typing import Any

import pytest

from ppma.core.facade import JOINED_WAKE, NO_WAKE_DUE
from tests.soak.checks import Check
from tests.soak.driver import Observation
from tests.soak.metrics import THRESHOLDS, compare, measure
from tests.soak.report import build_report, git_head, previous_report, write_report


def _observation() -> Observation:
    return Observation(
        ledger=[
            {"kind": "event", "type": "diet.meal_logged", "source_app": "diet"},
            {"kind": "event", "type": "mail.message_sent", "source_app": "mail"},
            {"kind": "decision", "activation": "update_state"},
            {"kind": "decision", "activation": "noop"},
            {"kind": "command"},
            {"kind": "outcome"},
            {"kind": "failure", "reason": "broken"},
            {"kind": "memory"},
        ],
        status={
            "inference": {
                "live": {"asks": 6, "calls": 8, "input_tokens": 100, "output_tokens": 10},
                "hits": {"asks": 0, "calls": 0, "input_tokens": 0, "output_tokens": 0},
                "misses": 0,
                "failures": {"transient": 2, "permanent": 2, "not_cleared": 1},
                "tasks": {"ingest.gate": {"live": 2, "hits": 0, "calls": 2}},
            },
            "flow": {
                "holds": {
                    "total": 3,
                    "ask": 2,
                    "deny": 1,
                    "pairs": [{"label": "health", "target": "calendar", "ask": 2, "deny": 1}],
                },
                "refused": {"total": 1, "tasks": {"ingest.extract": 1}},
            },
        },
        phases={"history": 1.0, "operations": 2.5},
    )


def test_measure_counts_calls_reasks_retries_and_decisions() -> None:
    metrics = measure(_observation())
    assert {name: metrics[name] for name in THRESHOLDS} == {
        "model_calls": 11,  # 8 live + 3 failed asks, less the refusal that reached no engine
        "correction_rate": 0.3333,
        "retries": 2,
        "failed_asks": 2,
        "failed_decisions": 1,
        "empty_decisions": 1,
        "asks_per_event": 2.0,
        "flow_holds": 3,
        "engine_refusals": 1,
    }
    assert (metrics["flow_holds_ask"], metrics["flow_holds_deny"]) == (2, 1)
    assert metrics["flow"] == {
        "holds": [{"label": "health", "target": "calendar", "ask": 2, "deny": 1}],
        "refused": {"ingest.extract": 1},
    }
    assert metrics["reasks"] == 2, "of the answered asks"
    assert metrics["events"] == 3, "two app events and one outcome"
    assert metrics["decisions"] == 2
    assert metrics["commands"] == 1
    assert metrics["wall_seconds"] == 3.5
    assert metrics["tasks"] == {"ingest.gate": {"live": 2, "hits": 0, "calls": 2}}
    assert not any("usd" in name or "cost" in name for name in metrics)


def test_measure_of_an_empty_night_is_all_zero() -> None:
    metrics = measure(Observation())
    assert metrics["model_calls"] == 0
    assert metrics["correction_rate"] == 0.0
    assert metrics["asks_per_event"] == 0.0
    assert metrics["cache_read_tokens"] is None
    assert metrics["cache_miss_tokens"] is None
    assert metrics["cache_hit_ratio"] is None


def test_provider_cache_hit_miss_output_and_write_are_not_double_counted() -> None:
    seen = _observation()
    seen.status["inference"]["live"].update(
        {
            "cache_read_tokens": 60,
            "cache_write_tokens": 15,
            "cache_unreported": {"read": 0, "write": 0},
        }
    )
    metrics = measure(seen)
    assert metrics["cache_read_tokens"] == 60
    assert metrics["cache_miss_tokens"] == 40
    assert metrics["cache_write_tokens"] == 15  # subset of the 100 input tokens
    assert metrics["cache_hit_ratio"] == 0.6
    assert metrics["tokens_per_ask"] == round((60 + 40 + 10) / 6, 3)


@pytest.mark.parametrize(("read", "missing"), [(60, 1), (0, None), (None, 0), (101, 0), (True, 0)])
def test_partial_missing_or_invalid_prompt_cache_is_not_zero_miss(
    read: int | bool | None, missing: int | None
) -> None:
    seen = _observation()
    seen.status["inference"]["live"].update(
        {
            "cache_read_tokens": read,
            "cache_unreported": {"read": missing, "write": 0},
        }
    )
    metrics = measure(seen)
    assert metrics["cache_miss_tokens"] is None
    assert metrics["cache_hit_ratio"] is None


def test_reported_zero_cache_hit_is_distinct_from_no_telemetry() -> None:
    seen = _observation()
    seen.status["inference"]["live"].update(
        {
            "cache_read_tokens": 0,
            "cache_unreported": {"read": 0, "write": 0},
        }
    )
    metrics = measure(seen)
    assert metrics["cache_miss_tokens"] == 100
    assert metrics["cache_hit_ratio"] == 0.0


def _metrics(**values: float) -> dict[str, Any]:
    base: dict[str, Any] = {name: 0 for name in THRESHOLDS}
    base.update(model_calls=100, asks=90, correction_rate=0.1, asks_per_event=2.0)
    base.update(values)
    return base


def test_compare_lists_only_the_metrics_past_their_threshold() -> None:
    previous = _metrics(empty_decisions=4, retries=1)
    current = _metrics(
        model_calls=126, correction_rate=0.14, retries=3, empty_decisions=6, failed_decisions=1
    )
    result = compare(previous, current)
    assert result["breaches"] == ["model_calls", "failed_decisions"]
    assert result["metrics"]["model_calls"]["delta"] == 26
    assert not result["metrics"]["correction_rate"]["breached"], "+0.04 is within 0.05"
    assert not result["metrics"]["retries"]["breached"], "+2 is within 2"
    assert not result["metrics"]["empty_decisions"]["breached"], "+50% is not past 50%"


def test_compare_from_zero_breaches_on_any_relative_rise() -> None:
    assert compare(_metrics(model_calls=0), _metrics(model_calls=1))["breaches"] == ["model_calls"]


def test_a_metric_the_previous_night_lacked_has_no_baseline() -> None:
    """A metric added later (#437) is not compared against an invented zero."""
    previous = _metrics()
    del previous["flow_holds"], previous["engine_refusals"]
    result = compare(previous, _metrics(flow_holds=4, engine_refusals=1))
    assert "flow_holds" not in result["metrics"]
    assert result["breaches"] == []


def test_compare_with_no_previous_night_has_no_breaches() -> None:
    assert compare(None, _metrics()) == {"metrics": {}, "breaches": []}


def test_the_report_compares_with_the_newest_earlier_report(tmp_path: Path) -> None:
    ok = [Check("error_logs", "errors", True)]
    older = tmp_path / "soak-20261015T000000Z.json"
    newer = tmp_path / "soak-20261016T000000Z.json"
    write_report(older, build_report(run={}, checks=ok, metrics=_metrics(), previous=None))
    write_report(newer, build_report(run={}, checks=ok, metrics=_metrics(), previous=None))
    (tmp_path / "soak-20261017T000000Z.cassette.json").write_text("{}")
    current = tmp_path / "soak-20261017T000000Z.json"
    assert previous_report(tmp_path, before=current) == newer
    failed = [*ok, Check("no_stall", "dead_end", False, ("stuck",))]
    report = build_report(run={}, checks=failed, metrics=_metrics(model_calls=200), previous=newer)
    write_report(current, report)
    loaded = json.loads(current.read_text())
    assert loaded["passed"] is False
    assert loaded["previous"] == str(newer)
    assert loaded["comparison"]["breaches"] == ["model_calls"]


def test_an_unreadable_previous_report_costs_no_report(tmp_path: Path) -> None:
    ok = [Check("error_logs", "errors", True)]
    broken = tmp_path / "soak-20261016T000000Z.json"
    broken.write_text('{"metrics": {"model_calls"')
    not_metrics = tmp_path / "soak-20261016T000001Z.json"
    not_metrics.write_text('{"metrics": ["model_calls"]}')
    not_a_report = tmp_path / "soak-20261016T000002Z.json"
    not_a_report.write_text("[]")
    for previous in (broken, not_metrics, not_a_report, tmp_path / "missing.json"):
        report = build_report(run={}, checks=ok, metrics=_metrics(), previous=previous)
        assert report["passed"] is True
        assert report["previous"] is None
        assert str(previous) in report["previous_error"]
        assert report["comparison"] == {"metrics": {}, "breaches": []}


def test_a_report_is_written_whole_or_not_at_all(tmp_path: Path) -> None:
    path = tmp_path / "soak-20261017T000000Z.json"
    write_report(path, build_report(run={}, checks=[], metrics=_metrics(), previous=None))
    assert json.loads(path.read_text())["format"] == 1
    assert [p.name for p in tmp_path.iterdir()] == [path.name], "no partial file left behind"


def test_an_api_tarball_run_can_bind_its_exact_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    sha = "a" * 40
    monkeypatch.setenv("PPMA_TESTED_SHA", sha.upper())
    assert git_head() == sha


def test_an_invalid_explicit_test_commit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PPMA_TESTED_SHA", "main")
    with pytest.raises(ValueError, match="full 40-character"):
        git_head()


def test_wake_scheduling_noops_are_not_empty_decisions() -> None:
    """A surface change that arrives while a wake runs records a noop (it joins the next round),
    and one whose wake records an earlier wake already took records "no wake is due". How many of
    each a night has depends on timing, so counting them made two identical fake nights breach
    ``empty_decisions`` now and then under load (#384)."""
    seen = Observation(
        ledger=[
            {"kind": "decision", "activation": "noop", "rationale": "silence: nothing to do"},
            {"kind": "decision", "activation": "noop", "rationale": JOINED_WAKE},
            {"kind": "decision", "activation": "noop", "rationale": JOINED_WAKE},
            {"kind": "decision", "activation": "noop", "rationale": NO_WAKE_DUE},
        ]
    )
    metrics = measure(seen)
    assert metrics["empty_decisions"] == 1
    assert metrics["decisions"] == 4


def test_the_night_carries_the_workers_block_and_its_summary_line() -> None:
    from tests.soak.report import summary

    block = {
        "enabled": True,
        "live": {"idle": 2, "running": 1, "pending": 0},
        "routing": {"app_id": 3, "link": 0, "fresh": 5, "conflict": 1},
        "mission_cache": {"read_tokens": 12000, "write_tokens": 3000, "unreported": {}},
    }
    metrics = measure(Observation(status={"workers": block}))
    assert metrics["workers"] == block
    assert measure(Observation())["workers"] == {}
    report = {
        "passed": True,
        "run": {"agent": "openai", "agent_model": "m"},
        "metrics": metrics,
        "checks": [],
        "comparison": {"breaches": []},
        "previous": None,
    }
    line = next(row for row in summary(report).splitlines() if row.strip().startswith("workers"))
    assert "live idle=2 running=1 pending=0" in line
    assert "routing app_id=3 link=0 fresh=5 conflict=1" in line
    assert "mission_cache read=12000 write=3000" in line


def test_a_retried_transient_failure_is_not_a_failed_ask() -> None:
    """A lane that retried a transient error recovered the ask: it counts as ``retries`` (#1553).

    The soak accepts two transient retries (``THRESHOLDS['retries']``); a night that stays inside
    that tolerance must not read as a failed-ask rate and turn the Nightly red.
    """
    for transient in (1, 2):
        tally = {
            "live": {"asks": 6, "calls": 6},
            "failures": {"transient": transient, "permanent": 0},
        }
        measured = measure(Observation(status={"inference": tally}))
        assert measured["retries"] == transient
        assert measured["failed_ask_rate"] == 0.0


def test_a_permanent_failure_is_a_failed_ask() -> None:
    tally = {"live": {"asks": 6, "calls": 6}, "failures": {"transient": 0, "permanent": 1}}
    measured = measure(Observation(status={"inference": tally}))
    assert measured["failed_asks"] == 1
    assert measured["failed_ask_rate"] == round(1 / 7, 4)
    # Two retries beside the one permanent failure stay out of the rate.
    tally["failures"] = {"transient": 2, "permanent": 1}
    assert measure(Observation(status={"inference": tally}))["failed_ask_rate"] == round(1 / 7, 4)


def test_an_engine_refusal_never_reached_the_model_and_is_not_a_failed_ask() -> None:
    tally = {
        "live": {"asks": 6, "calls": 6},
        "failures": {"transient": 0, "permanent": 1, "not_cleared": 1},
    }
    measured = measure(Observation(status={"inference": tally}))
    assert measured["failed_ask_rate"] == 0.0


def test_real_model_latency_p95_and_token_rate_are_timed_without_prompts() -> None:
    from tests.soak.driver import _Latency

    seen = _observation()
    seen.ask_wall_seconds = [1.0, 2.0, 4.0, 8.0]
    measured = measure(seen)
    assert measured["model_latency_p95_s"] == 8.0
    assert measured["model_latency_samples"] == 4
    assert measured["tokens_per_ask"] == round(110 / 6, 3)
    assert measured["failed_ask_rate"] > 0
    assert measure(Observation())["model_latency_p95_s"] is None
    import logging

    capture = _Latency()
    capture.emit(
        logging.LogRecord(
            "ppma.core.asking",
            logging.INFO,
            "",
            1,
            "core ask completed task=ingest wall_s=12.34 calls=1",
            (),
            None,
        )
    )
    capture.emit(
        logging.LogRecord(
            "other",
            logging.INFO,
            "",
            1,
            "core ask completed task=ingest wall_s=99 calls=1",
            (),
            None,
        )
    )
    assert capture.samples == [12.34]
