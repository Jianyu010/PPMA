"""Pure/offline regression, matching and idempotence tests for Nightly performance alerts."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scripts.ci_nightly_perf import alert_title, assess, notify, previous_reports


def report(
    day: int,
    *,
    model: str = "m",
    passed: bool = True,
    p95: float | None = 10.0,
    tokens: float = 2000.0,
    errors: float = 0.0,
) -> dict[str, Any]:
    when = (datetime(2026, 10, 20, tzinfo=UTC) + timedelta(days=day)).isoformat()
    return {
        "passed": passed,
        "run": {
            "started_at": when,
            "agent": "openai",
            "agent_model": model,
            "max_calls": 300,
            "agent_timeout": None,
            "inference": "record",
        },
        "metrics": {
            "asks": 10,
            "model_calls": 10,
            "model_latency_p95_s": p95,
            "tokens_per_ask": tokens,
            "failed_ask_rate": errors,
        },
    }


def test_median_alert_and_noise_floor() -> None:
    history = [report(x) for x in (1, 2, 3)]
    assert assess(report(4, p95=12, tokens=2200), history)["status"] == "STABLE"
    raised = assess(report(4, p95=25, tokens=4000), history)
    assert raised["status"] == "REGRESSION"
    assert raised["breaches"] == ["model_latency_p95_s", "tokens_per_ask"]
    assert raised["metrics"]["model_latency_p95_s"]["baseline_median"] == 10


def test_missing_latency_does_not_claim_stable_and_does_not_invent_zero() -> None:
    history = [report(x, p95=None) for x in (1, 2, 3)]
    result = assess(report(4, p95=60), history)
    assert result["status"] == "INCOMPLETE"
    assert result["metrics"]["model_latency_p95_s"]["samples"] == 0
    assert assess(report(4), history[:1])["status"] == "INCOMPLETE"


def test_fake_or_replay_cannot_supply_real_model_evidence() -> None:
    history = [report(x) for x in (1, 2, 3)]
    for wrong in ("fake", "replay"):
        current = report(4, model=wrong)
        current["run"]["inference"] = wrong
        try:
            assess(current, history)
        except ValueError as exc:
            assert "passing real-model" in str(exc)
        else:
            raise AssertionError("fake/replay run must not be admitted")


def test_prior_reports_only_same_model_budget_real_passed_older_and_unique_nights(
    tmp_path: Path,
) -> None:
    current = report(6)
    path = tmp_path / "soak-20261026T000000000000Z.json"
    path.write_text(json.dumps(current))
    fixtures = [
        ("20261023", report(3)),
        ("20261024", report(4)),
        ("20261025", report(5)),
        ("20261025b", report(5)),
        ("20261022", report(2, model="other")),
        ("20261021", report(1, passed=False)),
    ]
    for ix, (_, value) in enumerate(fixtures):
        (tmp_path / f"soak-2026102{ix}T000000000000Z.json").write_text(json.dumps(value))
    selected = previous_reports(current, tmp_path, path)
    assert len(selected) == 3
    assert {row["run"]["started_at"] for row in selected} == {
        report(x)["run"]["started_at"] for x in (3, 4, 5)
    }


class FakeGH:
    def __init__(self, opened: bool = False, body: str = "", title: str = "") -> None:
        self.opened = opened
        self.body = body
        self.title = title
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, path, body))
        if path.startswith("/issues?"):
            if not self.opened:
                return []
            return [
                {"number": 77, "title": self.title, "body": self.body}
            ]
        if path.endswith("/comments?per_page=100"):
            return []
        if method == "POST" and path == "/issues":
            return {"number": 77}
        return None


def test_alert_deduplicates_run_and_recovery_needs_complete_baseline() -> None:
    bad = assess(report(4, p95=99), [report(x) for x in (1, 2, 3)])
    title = alert_title(bad)
    gh = FakeGH()
    assert "opened #77" in notify(gh, bad, "https://github.com/o/r/actions/runs/9", "a" * 40, "9")
    assert len([x for x in gh.calls if x[1] == "/issues"]) == 1
    gh = FakeGH(opened=True, body="<!-- nightly-model-perf-run:9 -->", title=title)
    assert "already reported" in notify(
        gh, bad, "https://github.com/o/r/actions/runs/9", "a" * 40, "9"
    )
    assert not any(x[0] == "POST" for x in gh.calls)
    gh = FakeGH(opened=True, title=title)
    pending = assess(report(4), [report(1)])
    assert "incomplete" in notify(gh, pending, "url", "a" * 40, "10")
    assert not any(x[0] == "PATCH" for x in gh.calls)
    stable = assess(report(4), [report(x) for x in (1, 2, 3)])
    assert "closed #77" in notify(gh, stable, "url", "a" * 40, "11")


def test_switching_model_cannot_reuse_or_close_old_alert() -> None:
    baseline = [report(x) for x in (1, 2, 3)]
    old = assess(report(4, p95=50), baseline)
    new = assess(report(4, model="new"), [report(x, model="new") for x in (1, 2, 3)])
    assert alert_title(old) != alert_title(new)
    gh = FakeGH(opened=True, title=alert_title(old))
    assert notify(gh, new, "url", "a" * 40, "12") == "stable; no open alert"
    assert not any(method == "PATCH" for method, _, _ in gh.calls)
