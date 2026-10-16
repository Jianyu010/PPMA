"""Coverage ownership, issue cohort semantics, incomplete evidence and HTML safety."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import issue_metrics, module_ut, quality_dashboard
from scripts.quality_evidence import source_identity


@pytest.fixture
def measured(tmp_path: Path) -> tuple[list[dict[str, Any]], dict[str, Any], Path]:
    source = tmp_path / "src/sample.py"
    source.parent.mkdir()
    source.write_text("value = 1\n")
    return (
        [{"id": "sample", "sources": ["src"], "tests": [], "line_floor": 90, "branch_floor": 85}],
        {
            "files": {
                "src/sample.py": {
                    "summary": {
                        "covered_lines": 90,
                        "num_statements": 100,
                        "covered_branches": 85,
                        "num_branches": 100,
                    }
                }
            }
        },
        tmp_path,
    )


def test_module_ratchet_cannot_hide_behind_aggregate_coverage(
    measured: tuple[list[dict[str, Any]], dict[str, Any], Path],
) -> None:
    modules, report, root = measured
    assert module_ut.summarize(modules, report, root)[0]["ratchet_passed"]
    report["files"]["src/sample.py"]["summary"]["covered_branches"] = 84
    assert not module_ut.summarize(modules, report, root)[0]["ratchet_passed"]


@pytest.mark.parametrize("mutation", ["missing", "negative", "boolean", "excess"])
def test_invalid_module_coverage_fails(
    measured: tuple[list[dict[str, Any]], dict[str, Any], Path], mutation: str
) -> None:
    modules, report, root = measured
    if mutation == "missing":
        report["files"] = {}
    else:
        report["files"]["src/sample.py"]["summary"]["covered_lines"] = {
            "negative": -1,
            "boolean": True,
            "excess": 101,
        }[mutation]
    with pytest.raises(ValueError, match=r"unmeasured|invalid|exceed"):
        module_ut.summarize(modules, report, root)


def test_no_executable_lines_are_na(
    measured: tuple[list[dict[str, Any]], dict[str, Any], Path],
) -> None:
    modules, report, root = measured
    summary = report["files"]["src/sample.py"]["summary"]
    for key in summary:
        summary[key] = 0
    assert module_ut.summarize(modules, report, root)[0]["line_pct"] is None


def test_registry_accounts_for_current_sources_and_disjoint_memory() -> None:
    modules = module_ut.load_modules(module_ut.ROOT)
    owner = [m["id"] for m in modules if module_ut.owns(m, "src/ppma/core/memory/item.py")]
    assert owner == ["memory"]
    assert {m["id"] for m in modules} >= {"api", "runtime", "ci", "conformance", "cli"}


@pytest.mark.parametrize("mutation", ["unowned", "duplicate", "invalid_floor", "missing_test"])
def test_registry_rejects_incomplete_or_invalid_catalogue(tmp_path: Path, mutation: str) -> None:
    (tmp_path / "ci").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("value = 1")
    entry = '[[modules]]\nid="a"\nsources=["src"]\ntests=[]\nline_floor=90\nbranch_floor=85\n'
    if mutation == "unowned":
        entry = entry.replace('["src"]', '["other"]')
    elif mutation == "duplicate":
        entry += entry
    elif mutation == "invalid_floor":
        entry = entry.replace("line_floor=90", "line_floor=101")
    else:
        entry = entry.replace("tests=[]", 'tests=["missing.py"]')
    (tmp_path / module_ut.POLICY).write_text(entry)
    with pytest.raises(ValueError, match=r"owner|duplicate|invalid"):
        module_ut.load_modules(tmp_path)


def issue(number: int, state: str = "closed", **updates: Any) -> dict[str, Any]:
    return {
        "number": number,
        "created_at": "2026-10-01T00:00:00Z",
        "closed_at": "2026-10-02T00:00:00Z" if state == "closed" else None,
        "state": state,
        "state_reason": "completed",
        "labels": ["module:api"],
        **updates,
    }


def snapshot(*items: dict[str, Any]) -> dict[str, Any]:
    return {
        "repository": issue_metrics.REPOSITORY,
        "collected_at": "2026-10-15T00:00:00Z",
        "issues": list(items),
    }


def test_closure_cohort_reopens_cancellations_and_prs_are_distinct() -> None:
    data = snapshot(
        issue(1),
        issue(2, "open"),
        issue(3, state_reason="not_planned"),
        issue(4, pull_request={}),
        issue(5, state_reason=None),
    )
    row = issue_metrics.summarize(data, ["api"], {})["modules"]["api"]
    assert row["completed_count"] == 1
    assert row["cycle_p50_hours"] == 24
    assert row["cycle_p90_hours"] == 24
    assert row["open_count"] == 1
    assert row["open_age_p90_hours"] == 14 * 24
    assert row["excluded_closures"] == 2


def test_unknown_attribution_is_visible_and_multimodule_totals_are_unique() -> None:
    data = snapshot(issue(1, labels=[]), issue(2, labels=[]))
    result = issue_metrics.summarize(data, ["api", "ci"], {"1": ["api", "ci"]})
    assert result["unique_issue_count"] == 2
    assert result["modules"]["unassigned"]["issues"] == [2]
    assert result["modules"]["api"]["completed_count"] == 1


def test_no_closures_in_window_are_not_zero_hours() -> None:
    result = issue_metrics.summarize(snapshot(issue(1, "open")), ["api"], {})
    assert result["modules"]["api"]["cycle_p50_hours"] is None
    assert issue_metrics.percentile([1, 2, 3, 100], 0.9) == 100


@pytest.mark.parametrize(
    "mutation",
    [
        "repo",
        "naive",
        "future",
        "reversed",
        "duplicate",
        "unknown_module",
        "missing_closed",
        "state",
    ],
)
def test_invalid_issue_snapshot_fails(mutation: str) -> None:
    data = snapshot(issue(1))
    row = data["issues"][0]
    if mutation == "repo":
        data["repository"] = "other/repo"
    elif mutation == "duplicate":
        data["issues"].append(copy.deepcopy(row))
    else:
        key, value = {
            "naive": ("created_at", "2026-10-01T00:00:00"),
            "future": ("created_at", "2027-10-01T00:00:00Z"),
            "reversed": ("closed_at", "2026-09-01T00:00:00Z"),
            "unknown_module": ("labels", ["module:unknown"]),
            "missing_closed": ("closed_at", None),
            "state": ("state", "done"),
        }[mutation]
        row[key] = value
    with pytest.raises(ValueError, match=r"invalid|timezone|after|unknown|duplicate"):
        issue_metrics.summarize(data, ["api"], {})


def test_collector_paginates_and_does_not_keep_old_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "snapshot.json"
    commands: list[list[str]] = []

    def run(command: list[str], **kwargs: Any) -> SimpleNamespace:
        assert kwargs["encoding"] == "utf-8"
        commands.append(command)
        return SimpleNamespace(returncode=0, stdout=json.dumps([[issue(1)], [issue(2)]]))

    monkeypatch.setattr(subprocess, "run", run)
    issue_metrics.collect(output)
    assert "--paginate" in commands[0]
    assert len(json.loads(output.read_text())["issues"]) == 2
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1))
    with pytest.raises(ValueError, match="unavailable"):
        issue_metrics.collect(output)
    assert not output.exists()


def test_dashboard_escapes_content_and_labels_unavailable_issue_evidence(
    measured: tuple[list[dict[str, Any]], dict[str, Any], Path],
) -> None:
    modules, report, root = measured
    rows = module_ut.summarize(modules, report, root)
    rows[0]["module"] = "<script>bad</script>"
    ut = {
        "passed": True,
        "modules": rows,
        "source": {"sha": "x", "worktree_dirty": True, "source_sha256": "y"},
    }
    page, md = quality_dashboard.render(ut, None)
    assert "&lt;script&gt;bad" in page
    assert "<script>bad</script>" not in page
    assert "未采集" in md
    assert "N/A" in md


def test_dashboard_rejects_stale_ut_and_removes_old_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quality_dashboard, "OUT", tmp_path)
    (tmp_path / "dashboard.html").write_text("old green")
    (tmp_path / "module-ut.json").write_text(json.dumps({"source": {"sha": "old"}}))
    assert quality_dashboard.main() == 1
    assert not (tmp_path / "dashboard.html").exists()


@pytest.mark.parametrize("test_code", [0, 1])
def test_unit_runner_uses_fresh_evidence_and_propagates_test_failure(
    measured: tuple[list[dict[str, Any]], dict[str, Any], Path],
    monkeypatch: pytest.MonkeyPatch,
    test_code: int,
) -> None:
    modules, report, root = measured
    identity = {"sha": "test", "worktree_dirty": True, "source_sha256": "digest"}
    monkeypatch.setattr(module_ut, "ROOT", root)
    monkeypatch.setattr(module_ut, "load_modules", lambda path: modules)
    monkeypatch.setattr(module_ut, "source_identity", lambda: identity)

    def run(command: list[str], **kwargs: Any) -> SimpleNamespace:
        assert "not live" in command
        (root / module_ut.OUT / "module-ut-coverage.json").write_text(json.dumps(report))
        return SimpleNamespace(returncode=test_code)

    monkeypatch.setattr(subprocess, "run", run)
    assert module_ut.main() == test_code
    result = json.loads((root / module_ut.OUT / "module-ut.json").read_text())
    assert result["passed"] is (test_code == 0)


def test_unit_runner_missing_report_stays_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module_ut, "ROOT", tmp_path)
    monkeypatch.setattr(module_ut, "source_identity", lambda: {})
    monkeypatch.setattr(module_ut, "load_modules", lambda root: [])
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    assert module_ut.main() == 1
    result = json.loads((tmp_path / module_ut.OUT / "module-ut.json").read_text())
    assert not result["passed"]


def test_dashboard_writes_live_issue_cohort_and_current_unit_evidence(
    measured: tuple[list[dict[str, Any]], dict[str, Any], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modules, report, root = measured
    identity = source_identity()
    ut = {"passed": True, "source": identity, "modules": module_ut.summarize(modules, report, root)}
    metrics = issue_metrics.summarize(snapshot(issue(1, labels=[])), ["sample"], {"1": ["sample"]})
    monkeypatch.setattr(quality_dashboard, "OUT", root)
    (root / "module-ut.json").write_text(json.dumps(ut))
    (root / "issue-metrics.json").write_text(json.dumps(metrics))
    assert quality_dashboard.main() == 0
    assert "24.00h" in (root / "dashboard.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("command", ["collect", "report"])
def test_issue_cli_collects_or_reports_without_writing_to_github(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    (tmp_path / "ci").mkdir()
    (tmp_path / "ci/quality-modules.toml").write_text('[[modules]]\nid="api"\n')
    (tmp_path / "ci/issue-module-map.toml").write_text("[issues]\n")
    sample = tmp_path / "issues.json"
    output = tmp_path / "metrics.json"
    sample.write_text(json.dumps(snapshot(issue(1))))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["issue_metrics", command, "--snapshot", str(sample), "--output", str(output)]
    )
    monkeypatch.setattr(issue_metrics, "collect", lambda path: None)
    assert issue_metrics.main() == 0
    if command == "report":
        assert json.loads(output.read_text())["modules"]["api"]["completed_count"] == 1


def test_issue_cli_unavailable_snapshot_removes_old_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "metrics.json"
    output.write_text("old green")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["issue_metrics", "report", "--output", str(output)])
    assert issue_metrics.main() == 1
    assert not output.exists()


def test_empty_source_module_is_not_a_successful_zero_denominator(
    measured: tuple[list[dict[str, Any]], dict[str, Any], Path],
) -> None:
    modules, report, root = measured
    modules[0]["sources"] = ["nonexistent"]
    with pytest.raises(ValueError, match="empty source module"):
        module_ut.summarize(modules, report, root)


def test_changed_source_during_ut_invalidates_otherwise_passing_evidence(
    measured: tuple[list[dict[str, Any]], dict[str, Any], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modules, report, root = measured
    identities = iter([{"source_sha256": "before"}, {"source_sha256": "after"}])
    monkeypatch.setattr(module_ut, "ROOT", root)
    monkeypatch.setattr(module_ut, "load_modules", lambda path: modules)
    monkeypatch.setattr(module_ut, "source_identity", lambda: next(identities))

    def passing_tests(command: list[str], **kwargs: Any) -> SimpleNamespace:
        (root / module_ut.OUT / "module-ut-coverage.json").write_text(json.dumps(report))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", passing_tests)
    assert module_ut.main() == 1
    result = json.loads((root / module_ut.OUT / "module-ut.json").read_text())
    assert result["test_exit_code"] == 0
    assert result["modules"][0]["ratchet_passed"]
    assert not result["passed"]
    assert "ValueError" in result["error"]
