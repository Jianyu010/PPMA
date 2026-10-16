"""The soak's metrics and the night-to-night comparison (#330)."""

import json
from pathlib import Path
from typing import Any

from tests.soak.checks import Check
from tests.soak.driver import Observation
from tests.soak.metrics import THRESHOLDS, compare, measure
from tests.soak.report import build_report, previous_report, write_report


def _observation() -> Observation:
    return Observation(
        ledger=[
            {"kind": "event", "type": "diet.photo_uploaded", "source_app": "diet"},
            {"kind": "event", "type": "mail.message_sent", "source_app": "mail"},
            {"kind": "decision", "activation": "update_state"},
            {"kind": "decision", "activation": "noop"},
            {"kind": "command"},
            {"kind": "outcome"},
            {"kind": "event", "type": "ppma.trigger_failed", "source_app": "ppma"},
            {"kind": "memory"},
        ],
        status={
            "inference": {
                "live": {"asks": 6, "calls": 8, "input_tokens": 100, "output_tokens": 10},
                "hits": {"asks": 0, "calls": 0, "input_tokens": 0, "output_tokens": 0},
                "misses": 0,
                "failures": {"transient": 2, "permanent": 1},
                "tasks": {"ingest.gate": {"live": 2, "hits": 0, "calls": 2}},
            }
        },
        phases={"history": 1.0, "operations": 2.5},
    )


def test_measure_counts_calls_reasks_retries_and_decisions() -> None:
    metrics = measure(_observation())
    assert {name: metrics[name] for name in THRESHOLDS} == {
        "model_calls": 8,
        "correction_rate": 0.3333,
        "retries": 2,
        "failed_asks": 1,
        "failed_decisions": 1,
        "empty_decisions": 1,
        "asks_per_event": 2.0,
    }
    assert metrics["reasks"] == 2
    assert metrics["events"] == 3, "two app events and one outcome; PPMA's own event is not one"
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
