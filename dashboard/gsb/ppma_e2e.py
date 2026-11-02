"""PPMA Nightly E2E evidence: a read-only, fail-closed dashboard projection.

Run and job conclusions are not real-app receipts. In particular, the existing
``live`` job exercises a real model with synthetic inputs; only the separate
trusted Nightly classifier can attest an external-app execution.
"""
from __future__ import annotations

import io
import json
import math
import re
import zipfile

from .morning import PROOF_STEPS, nightly_runs

STAGES = (
    ("soak", "Soak（真实模型负载）", "model-synthetic"),
    ("live_model", "Live model（合成输入）", "model-synthetic"),
    ("gui_fake", "GUI（Fake 浏览器）", "simulated"),
    ("live_app", "Live app（真实连接器）", "real-app"),
    ("scenario", "受控场景 E2E", "scenario"),
)
FINAL = {"success": "PASS", "failure": "FAIL", "timed_out": "FAIL",
         "startup_failure": "FAIL", "cancelled": "BLOCKED", "skipped": "NOT_RUN"}
APP_STATUSES = {"PASS", "FAIL", "BLOCKED", "NOT_RUN", "STALE"}
SHA = re.compile(r"[a-f0-9]{40}\Z")


GUI_PROOF_STEPS = (
    "Execute isolated EN/ZH request-box and Settings control cases",
    "Validate both exact-SHA, exact-case report-only contracts",
    "Execute canonical fake GUI scenario cases (report-only)",
    "Verify both canonical cases and SHA-bound zero-call receipts",
    "Upload synthetic browser evidence (not release evidence)",
)


def _stage_jobs(jobs, key):
    if key == "soak":
        return [j for j in jobs if (j.get("name") or "").lower() == "soak"]
    if key == "live_model":
        return [j for j in jobs if (j.get("name") or "").lower() in
                ("live", "live model (synthetic inputs, real engine)")]
    if key == "gui_fake":
        return [j for j in jobs if (j.get("name") or "").lower().startswith("gui controls (fake")]
    if key == "live_app":
        return [j for j in jobs if (j.get("name") or "").lower().startswith("live app e2e")]
    return [j for j in jobs if (j.get("name") or "").lower().startswith("e2e-evidence")]


def _artifact(run, prefix):
    attempt = run.get("attempt") or 1
    if prefix not in {"gui-report", "live-app-e2e"}:
        expected = f"{prefix}-{run['id']}-{attempt}"
        return next((a for a in run.get("artifacts") or []
                     if a.get("name") == expected and not a.get("expired")), None)

    # A re-run of failed jobs advances the workflow attempt but keeps the successful
    # GUI/app job from attempt 1. Only that same job's time-bounded, exact-run
    # artifact is reusable. A newly executed job cannot inherit an older PASS.
    if prefix == "gui-report":
        pattern = re.compile(rf"gui-report-{re.escape(str(run.get('sha') or ''))}-(\d+)-{run['id']}\Z")
        jobs = [j for j in _stage_jobs(run.get("jobs") or [], "gui_fake")
                if (j.get("name") or "").lower().endswith("/ report")]
    else:
        pattern = re.compile(rf"live-app-e2e-{run['id']}-(\d+)\Z")
        jobs = _stage_jobs(run.get("jobs") or [], "live_app")
    if not jobs:
        return None
    matches = []
    for artifact in run.get("artifacts") or []:
        name = artifact.get("name") or ""
        found = pattern.fullmatch(name)
        if not found or artifact.get("expired"):
            continue
        evidence_attempt = int(found.group(1))
        if not 1 <= evidence_attempt <= attempt:
            continue
        eligible = []
        for job in jobs:
            # Old-attempt evidence is reusable only from a successful, untouched
            # job. A current-attempt live-app failure can still upload a valid
            # FAIL/BLOCKED classifier receipt; it must not lose that detail.
            if (evidence_attempt < attempt or prefix == "gui-report") and job.get("conclusion") != "success":
                continue
            started, completed = job.get("started_at"), job.get("completed_at")
            created = artifact.get("created_at")
            if started and completed and created and started <= created <= completed:
                eligible.append(job)
            elif (attempt == 1 and len(jobs) == 1 and job.get("conclusion") == "success"
                  and not started and not completed and not created):
                # Legacy current-attempt API fixtures without timestamp metadata.
                eligible.append(job)
        if len(eligible) > 1 and prefix == "live-app-e2e":
            # A reusable-workflow parent may overlap its leaf report job.
            # Prefer the unique report producer, never an arbitrary sibling.
            leaves = [j for j in eligible if (j.get("name") or "").lower().endswith("/ report")]
            if len(leaves) == 1:
                eligible = leaves
        if len(eligible) != 1:
            continue
        matches.append((evidence_attempt, {**artifact, "evidence_job_conclusion": eligible[0].get("conclusion")}))
    if not matches:
        return None
    latest = max(number for number, _ in matches)
    candidates = [artifact for number, artifact in matches if number == latest]
    return {**candidates[0], "evidence_attempt": latest} if len(candidates) == 1 else None


def read_real_app_report(gh, cfg, run):
    """Download at most one small classifier artifact for the *latest* Nightly.

    This is reporting, not authentication of arbitrary user-provided JSON. A
    PASS must be backed by the trusted Nightly's own exact-run classifier output.
    Malformed/stale evidence is ignored and never becomes green.
    """
    artifact = _artifact(run, "live-app-e2e")
    if artifact is None or not isinstance(artifact.get("size"), int) or artifact["size"] > 1024 * 1024:
        return None
    blob = gh.download_artifact(cfg.repo, artifact["id"], max_bytes=1024 * 1024)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        entries = [item for item in archive.infolist() if not item.is_dir()]
        names = [item.filename for item in entries]
        # Nightly uploads the classifier and an optional read-only Obsidian preflight.
        # Neither the second file nor a green job is a real-app PASS receipt.
        if (not names or len(names) != len(set(names)) or "report.json" not in names
                or not set(names) <= {"report.json", "preflight.json"}
                or any(item.file_size > 64 * 1024 for item in entries)):
            return None
        doc = json.loads(archive.read("report.json").decode("utf-8"))
    if (not isinstance(doc, dict) or doc.get("lane") != "live-app-e2e" or
            doc.get("source") != "external-app-evidence-required" or
            not isinstance(doc.get("runner"), str) or not doc["runner"]):
        return None
    if (doc.get("tested_sha") != run.get("sha") or
            doc.get("run_id") != str(run.get("id")) or
            doc.get("attempt") != str(artifact["evidence_attempt"]) or
            not SHA.fullmatch(str(doc.get("tested_sha") or ""))):
        return None
    status = doc.get("status")
    # A failing classifier may still explain FAIL/BLOCKED/NOT_RUN, but cannot
    # confer PASS on a workflow whose evidence-producing job did not succeed.
    if status == "PASS" and artifact.get("evidence_job_conclusion") != "success":
        return None
    count = doc.get("executed")
    passed = doc.get("passed")
    failed = doc.get("failed")
    rate = doc.get("pass_rate_pct")
    if (status not in APP_STATUSES or any(type(v) is not int or v < 0 for v in (count, passed, failed))
            or count > 64 or passed + failed > count):
        return None
    if status in {"PASS", "FAIL"}:
        # A green job or a self-asserted 100% is not sufficient. Require the
        # trusted classifier's receipt digest and a nonempty, consistent count.
        digest = doc.get("receipt_sha256")
        if (not count or passed + failed != count or
                not isinstance(rate, (int, float)) or isinstance(rate, bool) or not math.isfinite(rate) or
                abs(rate - round(passed * 100 / count, 1)) > 0.01 or
                not isinstance(digest, str) or not SHA256.fullmatch(digest) or
                not isinstance(doc.get("scenario_ids"), list) or
                len(set(str(i) for i in doc["scenario_ids"])) != count or
                len(doc["scenario_ids"]) != count or
                status != ("FAIL" if failed else "PASS")):
            return None
    elif count or passed or failed or rate is not None:
        return None
    return {"status": status, "executed": count, "passed": passed, "failed": failed,
            "pass_rate_pct": rate, "reason": str(doc.get("reason") or "")[:240],
            "url": artifact["url"], "artifact_id": artifact["id"]}



def read_gui_report(gh, cfg, run):
    """Read the authenticated Nightly's fake-browser evidence, never live GUI proof."""
    jobs = _stage_jobs(run.get("jobs") or [], "gui_fake")
    report_jobs = [j for j in jobs if (j.get("name") or "").lower().endswith("/ report")]
    if len(report_jobs) != 1 or report_jobs[0].get("conclusion") != "success":
        return None
    steps = {item.get("name"): item.get("conclusion")
             for item in report_jobs[0].get("steps") or []}
    if any(steps.get(name) != "success" for name in GUI_PROOF_STEPS):
        return None
    artifact = _artifact(run, "gui-report")
    if (artifact is None or not isinstance(artifact.get("size"), int)
            or not 0 < artifact["size"] <= 2 * 1024 * 1024):
        return None
    blob = gh.download_artifact(cfg.repo, artifact["id"], max_bytes=2 * 1024 * 1024)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        entries = [entry for entry in archive.infolist() if not entry.is_dir()]
        names = [entry.filename for entry in entries]
        needed = ("web-request-box/report.json", "settings-controls/report.json",
                  "scenario-runner/scenario-execution.json")
        if (len(entries) > 256 or len(names) != len(set(names))
                or any(name not in names for name in needed)
                or any(archive.getinfo(name).file_size > 64 * 1024 for name in needed)):
            return None
        reports = [json.loads(archive.read(name).decode("utf-8")) for name in needed]

    matrix = {("en", "normal"): "PASS", ("en", "broken-route"): "FAIL",
              ("zh", "normal"): "PASS", ("zh", "broken-route"): "FAIL"}
    for report in reports[:2]:
        if (not isinstance(report, dict) or report.get("head_sha") != run.get("sha")
                or report.get("status") != "PASS" or report.get("report_only") is not True
                or report.get("release_evidence") is not False):
            return None
        rows = report.get("checks")
        if not isinstance(rows, list) or len(rows) != len(matrix):
            return None
        verified = set()
        for row in rows:
            if not isinstance(row, dict):
                return None
            key = (row.get("language"), row.get("mode"))
            if (key not in matrix or key in verified or row.get("expect") != matrix[key]
                    or row.get("observed") != matrix[key] or row.get("verified") is not True):
                return None
            verified.add(key)
        if verified != set(matrix):
            return None

    canonical = reports[2]
    if not isinstance(canonical, dict):
        return None
    cases = canonical.get("cases")
    if (canonical.get("candidate_sha") != run.get("sha")
            or canonical.get("backend") != "fake"
            or canonical.get("observed_calls_complete") is not True
            or type(canonical.get("observed_calls_used")) is not int
            or canonical["observed_calls_used"] != 0
            or not isinstance(cases, list)
            or type(canonical.get("selected_cases")) is not int
            or len(cases) != canonical["selected_cases"]):
        return None
    case_ids = set()
    for case in cases:
        if not isinstance(case, dict):
            return None
        key = (case.get("scenario_id"), case.get("case_id"))
        if (key in case_ids or case.get("state") != "OBSERVED_PASS"
                or type(case.get("calls_used")) is not int or case["calls_used"] != 0):
            return None
        case_ids.add(key)
    if not {("gui-controls", "web-request-box"),
            ("gui-controls", "settings-controls")} <= case_ids:
        return None
    return {"status": "PASS", "reason": "已核验 2 个 Fake GUI 场景的中英双语正常/故障路由（8 项）；不代表真实模型或 Electron 验收",
            "executed": 8, "passed": 8, "failed": 0, "pass_rate_pct": 100.0,
            "url": artifact["url"]}


SHA256 = re.compile(r"[a-f0-9]{64}\Z")


def _stage(run, key, title, kind, app_report=None, gui_report=None):
    jobs = _stage_jobs(run.get("jobs") or [], key)
    artifacts = {"soak": "soak", "live_model": "live", "live_app": "live-app-e2e"}
    artifact = _artifact(run, artifacts[key]) if key in artifacts else None
    base = {"key": key, "title": title, "kind": kind, "status": "UNKNOWN",
            "reason": "该次运行的 job 明细未采集", "job_url": None,
            "artifact_url": artifact["url"] if artifact else None, "counts": None}
    if not jobs:
        if run.get("jobs_status") == "available":
            base.update(status="NOT_RUN", reason="该次 Nightly 没有对应 job")
        return base
    job = next((j for j in jobs if j.get("name", "").lower().endswith("/ report")), jobs[-1])
    base["job_url"] = job.get("url")
    conclusion = job.get("conclusion")
    base["status"] = FINAL.get(conclusion, "RUNNING" if job.get("status") in ("in_progress", "queued", "waiting") else "UNKNOWN")
    base["reason"] = f"job: {conclusion or job.get('status') or '未知'}"
    if key in ("soak", "live_model"):
        proof = PROOF_STEPS[0 if key == "soak" else 1]
        steps = [s for j in jobs for s in (j.get("steps") or []) if s.get("name") == proof]
        if steps and steps[-1].get("conclusion") == "success":
            base.update(status="PASS", reason=f"执行步骤已成功：{proof}")
        elif base["status"] == "PASS":
            base.update(status="BLOCKED", reason=f"job 成功，但未验证执行步骤 {proof}")
        return base
    if key == "gui_fake" and gui_report and base["status"] == "PASS":
        base.update(status=gui_report["status"], reason=gui_report["reason"],
                    counts={k: gui_report[k] for k in ("executed", "passed", "failed", "pass_rate_pct")},
                    artifact_url=gui_report["url"])
    elif key == "live_app" and app_report:
        base.update(status=app_report["status"], reason=app_report["reason"],
                    counts={k: app_report[k] for k in ("executed", "passed", "failed", "pass_rate_pct")},
                    artifact_url=app_report["url"])
    elif base["status"] == "PASS":
        base.update(status="UNVERIFIED", reason="仅 job 成功，尚无可核验的逐用例回执")
    return base


def build(runs, rules, default_branch, *, app_report=None, gui_report=None, limit=10):
    """Keep latest main Nightly attempts, never mixing PR/fork/manual branch runs."""
    nights = [r for r in nightly_runs(runs, rules) if r.get("branch") == default_branch]
    history = []
    for i, run in enumerate(nights[:limit]):
        stages = [_stage(run, key, title, kind, app_report if i == 0 else None,
                         gui_report if i == 0 else None)
                  for key, title, kind in STAGES]
        history.append({"id": run["id"], "attempt": run.get("attempt") or 1,
                        "sha": run.get("sha"), "created_at": run.get("created_at"),
                        "event": run.get("event"), "url": run.get("url"),
                        "conclusion": run.get("conclusion"), "status": run.get("status"),
                        "stages": stages})
    return {"source": "Nightly Actions jobs and exact-run artifacts",
            "total_nightly": len(nights), "history": history, "latest": history[0] if history else None,
            "definitions": [{"key": key, "title": title, "kind": kind} for key, title, kind in STAGES]}
