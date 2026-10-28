"""Verified, per-attempt pytest counts for PPMA's CI dashboard.

This is deliberately narrower than ``make check``: only the pytest step has
machine-readable case counts. A successful Actions job is not a case report.
"""
from __future__ import annotations

CI_NAME = "CI"
TEST_STEP = "Tests (make test)"
REPORT_PREFIX = "ut-junit-"


def _valid_counts(value):
    if not isinstance(value, dict):
        return None
    keys = ("tests", "passed", "failed", "skipped", "flaky")
    if any(type(value.get(key)) is not int or value[key] < 0 for key in keys):
        return None
    if value["tests"] != sum(value[key] for key in keys if key != "tests"):
        return None
    return {key: value[key] for key in keys}


def _step_status(run):
    for job in run.get("jobs") or []:
        for step in job.get("steps") or []:
            if step.get("name") == TEST_STEP:
                return step.get("conclusion")
    return None


def _view(run):
    if run is None:
        return {"status": "unknown", "reason": "当前采集窗口没有对应 CI run", "run": None, "counts": None}
    info = {key: run.get(key) for key in ("id", "attempt", "sha", "branch", "event", "created_at", "url", "status", "conclusion")}
    result = {"status": "unknown", "reason": "尚未读取到可信的测试报告", "run": info, "counts": None, "report_url": None}
    if run.get("status") != "completed":
        result.update(status="running", reason="CI 尚未完成；不沿用上一轮测试用例数")
        return result
    if run.get("conclusion") in ("skipped", "cancelled"):
        result.update(status="not_run", reason="CI 已跳过或取消；没有本次用例结果")
        return result

    step = _step_status(run)
    name = f"{REPORT_PREFIX}{run['id']}-{run.get('attempt', 1)}"
    reports = [entry for entry in (run.get("tests") or []) if entry.get("name") == name]
    for report in reports:
        # run_details verifies Actions' SHA and attempt; repeat the cached
        # identity check here so an unrelated record cannot be selected.
        identity = report.get("cache_key")
        if identity and (len(identity) < 2 or identity[0:2] != [run["id"], run.get("attempt", 1)]):
            continue
        counts = _valid_counts(report.get("counts")) if report.get("status") == "available" else None
        if counts is None or report.get("expired"):
            continue
        # A report is not proof that pytest succeeded. A partial or modified
        # JUnit with zero failures must never paint a failed test step green.
        if step not in ("success", "failure"):
            continue
        if (step == "success") != (counts["failed"] == 0):
            result.update(status="inconsistent", reason="make test 结果与 JUnit 失败数不一致；不采信报告")
            return result
        executed = counts["passed"] + counts["failed"]
        state = ("self_reported" if run.get("event") == "pull_request" else "available") if executed else "no_cases"
        result.update(status=state,
                      reason="PR 分支自行生成的 pytest 报告，供参考" if state == "self_reported" else
                      "pytest JUnit · 本次 CI 的测试用例" if executed else "JUnit 未记录实际执行的通过/失败用例",
                      counts=counts, report_url=report.get("url"))
        return result

    if step == "skipped":
        result.update(status="not_run", reason="make test 步骤被跳过")
    elif step in ("success", "failure"):
        result.update(status="missing", reason="make test 已执行，但本次 JUnit 报告缺失或不可核验")
    elif run.get("jobs_status") == "available":
        result.update(status="not_run", reason="没有 make test 执行证据；可能在更早步骤结束")
    return result


def summarize(runs, default_branch, *, nightly=None):
    """One exact newest CI run per scope; never backfill current with stale success."""
    ordered = sorted(runs, key=lambda r: (r.get("created_at") or "", r.get("attempt") or 0), reverse=True)
    main = next((r for r in ordered if r.get("name") == CI_NAME and r.get("event") == "push"
                 and r.get("branch") == default_branch), None)
    pr = next((r for r in ordered if r.get("name") == CI_NAME and r.get("event") == "pull_request"), None)
    return {"main": _view(main), "pr": _view(pr), "nightly": _view(nightly),
            "default_branch": default_branch}
