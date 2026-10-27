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
    expected = f"{prefix}-{run['id']}-{run.get('attempt') or 1}"
    return next((a for a in run.get("artifacts") or [] if a.get("name") == expected
                 and not a.get("expired")), None)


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
        if len(entries) != 1 or entries[0].filename != "report.json" or entries[0].file_size > 64 * 1024:
            return None
        doc = json.loads(archive.read(entries[0]).decode("utf-8"))
    if (not isinstance(doc, dict) or doc.get("lane") != "live-app-e2e" or
            doc.get("source") != "external-app-evidence-required" or
            not isinstance(doc.get("runner"), str) or not doc["runner"]):
        return None
    if (doc.get("tested_sha") != run.get("sha") or
            doc.get("run_id") != str(run.get("id")) or
            doc.get("attempt") != str(run.get("attempt") or 1) or
            not SHA.fullmatch(str(doc.get("tested_sha") or ""))):
        return None
    status = doc.get("status")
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


SHA256 = re.compile(r"[a-f0-9]{64}\Z")


def _stage(run, key, title, kind, app_report=None):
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
    if key == "live_app" and app_report:
        base.update(status=app_report["status"], reason=app_report["reason"],
                    counts={k: app_report[k] for k in ("executed", "passed", "failed", "pass_rate_pct")},
                    artifact_url=app_report["url"])
    elif base["status"] == "PASS":
        base.update(status="UNVERIFIED", reason="仅 job 成功，尚无可核验的逐用例回执")
    return base


def build(runs, rules, default_branch, *, app_report=None, limit=10):
    """Keep latest main Nightly attempts, never mixing PR/fork/manual branch runs."""
    nights = [r for r in nightly_runs(runs, rules) if r.get("branch") == default_branch]
    history = []
    for i, run in enumerate(nights[:limit]):
        stages = [_stage(run, key, title, kind, app_report if i == 0 else None)
                  for key, title, kind in STAGES]
        history.append({"id": run["id"], "attempt": run.get("attempt") or 1,
                        "sha": run.get("sha"), "created_at": run.get("created_at"),
                        "event": run.get("event"), "url": run.get("url"),
                        "conclusion": run.get("conclusion"), "status": run.get("status"),
                        "stages": stages})
    return {"source": "Nightly Actions jobs and exact-run artifacts",
            "total_nightly": len(nights), "history": history, "latest": history[0] if history else None,
            "definitions": [{"key": key, "title": title, "kind": kind} for key, title, kind in STAGES]}
