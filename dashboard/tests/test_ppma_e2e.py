"""Fail-closed PPMA E2E board semantics (all fixtures are offline)."""
import io
import json
import unittest
import zipfile
from types import SimpleNamespace

from gsb.ppma_e2e import GUI_PROOF_STEPS, build, read_gui_report, read_real_app_report


SHA = "a" * 40
RULES = {"daily": [r"^Nightly$"]}


def job(name, conclusion="success", steps=(), *, started_at=None, completed_at=None):
    return {"name": name, "status": "completed", "conclusion": conclusion,
            "started_at": started_at, "completed_at": completed_at,
            "url": f"https://github.com/o/r/actions/jobs/{name}",
            "steps": [{"name": n, "conclusion": s} for n, s in steps]}


def night(ident=1, *, jobs=None, attempt=1, branch="main", conclusion="success", artifacts=None):
    return {"id": ident, "attempt": attempt, "sha": SHA, "name": "Nightly",
            "branch": branch, "event": "schedule", "created_at": "2026-10-27T02:00:00Z",
            "status": "completed", "conclusion": conclusion, "jobs": jobs or [],
            "jobs_status": "available" if jobs is not None else "not_inspected",
            "url": f"https://github.com/o/r/actions/runs/{ident}", "artifacts": artifacts or []}


def fixture_zip(doc):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("report.json", json.dumps(doc))
    return buffer.getvalue()



def gui_zip(*, sha=SHA, incomplete=False):
    checks = [{"language": language, "mode": mode,
               "expect": expected, "observed": expected, "verified": True}
              for language in ("en", "zh")
              for mode, expected in (("normal", "PASS"), ("broken-route", "FAIL"))]
    case_report = {"head_sha": sha, "status": "PASS", "report_only": True,
                   "release_evidence": False, "checks": checks}
    canonical = {"candidate_sha": sha, "backend": "fake", "selected_cases": 2,
                 "observed_calls_used": 0, "observed_calls_complete": True,
                 "cases": [{"scenario_id": "gui-controls", "case_id": name,
                            "state": "OBSERVED_PASS", "calls_used": 0}
                           for name in ("web-request-box", "settings-controls")]}
    if incomplete:
        canonical["observed_calls_complete"] = False
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in ("web-request-box", "settings-controls"):
            archive.writestr(f"{name}/report.json", json.dumps(case_report))
        archive.writestr("scenario-runner/scenario-execution.json", json.dumps(canonical))
    return buffer.getvalue()


class PPMAE2ETests(unittest.TestCase):
    def test_real_model_steps_do_not_prove_real_app(self):
        row = night(jobs=[job("soak", steps=[("Soak night (make soak)", "success")]),
                          job("live", steps=[("Live tests (make live)", "success")]),
                          job("GUI controls (fake, report-only) / report", "failure"),
                          job("Live app E2E (external connector; report-only)")])
        stages = {r["key"]: r for r in build([row], RULES, "main")["latest"]["stages"]}
        self.assertEqual(stages["soak"]["status"], "PASS")
        self.assertEqual(stages["live_model"]["status"], "PASS")
        self.assertEqual(stages["gui_fake"]["status"], "FAIL")
        self.assertEqual(stages["live_app"]["status"], "UNVERIFIED")
        self.assertIsNone(stages["live_app"]["counts"])

    def test_green_jobs_without_steps_are_not_execution_proof(self):
        stages = {r["key"]: r for r in build([night(jobs=[job("soak"), job("live")])], RULES, "main")["latest"]["stages"]}
        self.assertEqual(stages["soak"]["status"], "BLOCKED")
        self.assertEqual(stages["live_model"]["status"], "BLOCKED")
        self.assertEqual(stages["live_app"]["status"], "NOT_RUN")

    def test_unknown_when_jobs_not_collected(self):
        stages = build([night()], RULES, "main")["latest"]["stages"]
        self.assertTrue(all(row["status"] == "UNKNOWN" for row in stages))

    def test_latest_attempt_and_main_only(self):
        rows = [night(1, attempt=1), night(1, attempt=2, jobs=[job("soak", "failure")]),
                night(2, branch="feature", jobs=[job("soak")])]
        result = build(rows, RULES, "main")
        self.assertEqual([r["id"] for r in result["history"]], [1])
        self.assertEqual(result["latest"]["attempt"], 2)
        self.assertEqual(result["latest"]["stages"][0]["status"], "FAIL")

    def test_explicit_classifier_not_run_cannot_become_pass(self):
        row = night(jobs=[job("Live app E2E (external connector; report-only)")])
        report = {"status": "NOT_RUN", "executed": 0, "passed": 0, "failed": 0,
                  "pass_rate_pct": None, "reason": "No authorized real-app execution", "url": "https://example.test/report"}
        stage = build([row], RULES, "main", app_report=report)["latest"]["stages"][3]
        self.assertEqual(stage["status"], "NOT_RUN")
        self.assertIsNone(stage["counts"]["pass_rate_pct"])

    def test_exact_run_report_and_rejection_of_stale_or_fake_pass(self):
        row = night(jobs=[job("Live app E2E (external connector; report-only)" )],
                    artifacts=[{"id": 99, "name": "live-app-e2e-1-1", "url": "https://example.test/a", "size": 1200}])
        doc = {"lane": "live-app-e2e", "source": "external-app-evidence-required",
               "runner": "test-runner", "status": "BLOCKED", "tested_sha": SHA,
               "run_id": "1", "attempt": "1", "executed": 0, "passed": 0,
               "failed": 0, "pass_rate_pct": None, "reason": "No receipt"}
        class GitHub:
            def __init__(self, report):
                self.report = report
                self.calls = 0

            def download_artifact(self, repo, artifact_id, *, max_bytes):
                self.calls += 1
                self.assert_values = (repo, artifact_id, max_bytes)
                return fixture_zip(self.report)

        gh = GitHub(doc)
        report = read_real_app_report(gh, SimpleNamespace(repo="o/r"), row)
        self.assertEqual((report["status"], report["url"]), ("BLOCKED", "https://example.test/a"))
        self.assertEqual(gh.assert_values, ("o/r", 99, 1024 * 1024))
        gh.report = {**doc, "status": "PASS", "executed": 1, "passed": 1,
                     "pass_rate_pct": 100.0, "receipt_sha256": None}
        self.assertIsNone(read_real_app_report(gh, SimpleNamespace(repo="o/r"), row))
        gh.report = {**doc, "run_id": "2"}
        self.assertIsNone(read_real_app_report(gh, SimpleNamespace(repo="o/r"), row))

    def test_no_ambiguous_or_expired_artifact_download(self):
        row = night(jobs=[], artifacts=[{"id": 4, "name": "live-app-e2e-1-1",
                                             "expired": True, "size": 9}])
        class NoNetwork:
            def download_artifact(self, *args, **kwargs):
                raise AssertionError("expired evidence must not be downloaded")
        self.assertIsNone(read_real_app_report(NoNetwork(), SimpleNamespace(repo="o/r"), row))


    def test_real_app_classifier_accepts_optional_preflight_not_a_fake_pass(self):
        row = night(jobs=[job("Live app E2E (external connector; report-only)")],
                    artifacts=[{"id": 2, "name": "live-app-e2e-1-1",
                                "size": 1000, "url": "https://example.test/app"}])
        doc = {"lane": "live-app-e2e", "source": "external-app-evidence-required",
               "runner": "r1", "status": "NOT_RUN", "tested_sha": SHA,
               "run_id": "1", "attempt": "1", "executed": 0, "passed": 0,
               "failed": 0, "pass_rate_pct": None, "reason": "owner disabled"}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("report.json", json.dumps(doc))
            archive.writestr("preflight.json", '{"state":"disabled"}')
        class GitHub:
            def download_artifact(self, *args, **kwargs):
                return buf.getvalue()
        report = read_real_app_report(GitHub(), SimpleNamespace(repo="o/r"), row)
        self.assertEqual(report["status"], "NOT_RUN")
        self.assertEqual(build([row], RULES, "main", app_report=report)["latest"]["stages"][3]["status"],
                         "NOT_RUN")

    def test_gui_fake_exact_sha_and_step_bound_receipt(self):
        gui_job = job("GUI controls (fake, report-only) / report",
                      steps=[(name, "success") for name in GUI_PROOF_STEPS])
        row = night(jobs=[gui_job], artifacts=[
            {"id": 5, "name": f"gui-report-{SHA}-1-1",
             "size": 5000, "url": "https://example.test/gui"}])
        class GitHub:
            def __init__(self):
                self.blob = gui_zip()
                self.calls = 0
            def download_artifact(self, *args, **kwargs):
                self.calls += 1
                return self.blob
        gh = GitHub()
        report = read_gui_report(gh, SimpleNamespace(repo="o/r"), row)
        self.assertEqual(report["status"], "PASS")
        stages = {stage["key"]: stage for stage in
                  build([row], RULES, "main", gui_report=report)["latest"]["stages"]}
        self.assertEqual(stages["gui_fake"]["counts"]["passed"], 8)
        self.assertEqual(stages["gui_fake"]["artifact_url"], "https://example.test/gui")
        self.assertEqual(gh.calls, 1)

        # A job that only succeeded is not evidence, even if the archive exists.
        row["jobs"][0]["steps"] = []
        self.assertIsNone(read_gui_report(gh, SimpleNamespace(repo="o/r"), row))
        self.assertEqual(gh.calls, 1)
        row["jobs"][0]["steps"] = [{"name": name, "conclusion": "success"}
                                  for name in GUI_PROOF_STEPS]
        gh.blob = gui_zip(incomplete=True)
        self.assertIsNone(read_gui_report(gh, SimpleNamespace(repo="o/r"), row))
        gh.blob = gui_zip(sha="b" * 40)
        self.assertIsNone(read_gui_report(gh, SimpleNamespace(repo="o/r"), row))

    def test_failed_jobs_rerun_reuses_only_the_unchanged_successful_job_evidence(self):
        """Nightly #580: attempt 2 re-ran scenarios, not GUI or the disabled app."""
        gui_job = job("GUI controls (fake, report-only) / report",
                      steps=[(name, "success") for name in GUI_PROOF_STEPS],
                      started_at="2026-11-02T00:06:20Z", completed_at="2026-11-02T00:10:05Z")
        app_job = job("Live app E2E (external connector; report-only)",
                      started_at="2026-11-02T00:06:09Z", completed_at="2026-11-02T00:06:23Z")
        gui_artifact = {"id": 5, "name": f"gui-report-{SHA}-1-580", "size": 5000,
                        "created_at": "2026-11-02T00:10:00Z", "url": "https://example.test/gui"}
        app_artifact = {"id": 6, "name": "live-app-e2e-580-1", "size": 1000,
                        "created_at": "2026-11-02T00:06:16Z", "url": "https://example.test/app"}
        row = night(580, attempt=2, jobs=[gui_job, app_job],
                    artifacts=[gui_artifact, app_artifact])
        doc = {"lane": "live-app-e2e", "source": "external-app-evidence-required",
               "runner": "runner-1", "status": "NOT_RUN", "tested_sha": SHA,
               "run_id": "580", "attempt": "1", "executed": 0, "passed": 0,
               "failed": 0, "pass_rate_pct": None, "reason": "owner disabled"}
        class GitHub:
            def download_artifact(self, repo, artifact_id, *, max_bytes):
                return gui_zip() if artifact_id == 5 else fixture_zip(doc)
        gh = GitHub()
        self.assertEqual(read_gui_report(gh, SimpleNamespace(repo="o/r"), row)["status"], "PASS")
        self.assertEqual(read_real_app_report(gh, SimpleNamespace(repo="o/r"), row)["status"], "NOT_RUN")

        # Re-running the GUI job must invalidate the older attempt's report.
        gui_job["started_at"] = "2026-11-02T01:03:10Z"
        gui_job["completed_at"] = "2026-11-02T01:04:02Z"
        self.assertIsNone(read_gui_report(gh, SimpleNamespace(repo="o/r"), row))
        gui_job["started_at"] = "2026-11-02T00:06:20Z"
        gui_job["completed_at"] = "2026-11-02T00:10:05Z"
        gui_artifact["name"] = f"gui-report-{'b' * 40}-1-580"
        self.assertIsNone(read_gui_report(gh, SimpleNamespace(repo="o/r"), row))
        gui_artifact["name"] = f"gui-report-{SHA}-1-580"
        app_artifact["created_at"] = "2026-11-02T01:04:00Z"
        self.assertIsNone(read_real_app_report(gh, SimpleNamespace(repo="o/r"), row))

    def test_current_attempt_failed_app_job_keeps_its_time_bound_classifier_receipt(self):
        app_job = job("Live app E2E (external connector; report-only)", "failure",
                      started_at="2026-11-02T01:04:00Z", completed_at="2026-11-02T01:06:00Z")
        artifact = {"id": 7, "name": "live-app-e2e-580-2", "size": 400,
                    "created_at": "2026-11-02T01:05:00Z", "url": "https://example.test/failure"}
        row = night(580, attempt=2, jobs=[app_job], artifacts=[artifact])
        doc = {"lane": "live-app-e2e", "source": "external-app-evidence-required",
               "runner": "app-runner", "status": "BLOCKED", "tested_sha": SHA,
               "run_id": "580", "attempt": "2", "executed": 0, "passed": 0,
               "failed": 0, "pass_rate_pct": None, "reason": "connector unavailable"}

        class GitHub:
            def download_artifact(self, repo, artifact_id, *, max_bytes):
                return fixture_zip(doc)

        gh = GitHub()
        report = read_real_app_report(gh, SimpleNamespace(repo="o/r"), row)
        self.assertEqual((report["status"], report["reason"]), ("BLOCKED", "connector unavailable"))
        artifact["created_at"] = "2026-11-02T01:06:01Z"
        self.assertIsNone(read_real_app_report(gh, SimpleNamespace(repo="o/r"), row))
        artifact["created_at"] = "2026-11-02T01:05:00Z"
        artifact["name"] = "live-app-e2e-580-1"
        self.assertIsNone(read_real_app_report(gh, SimpleNamespace(repo="o/r"), row))
        artifact["name"] = "live-app-e2e-580-2"
        doc.update(status="PASS", executed=1, passed=1, pass_rate_pct=100.0,
                   receipt_sha256="0" * 64, scenario_ids=["app-case"])
        self.assertIsNone(read_real_app_report(gh, SimpleNamespace(repo="o/r"), row))

    def test_multi_job_live_app_receipt_selects_the_leaf_or_unique_time_window(self):
        parent = job("Live app E2E (external connector; report-only)",
                     started_at="2026-11-02T00:04:00Z", completed_at="2026-11-02T00:12:00Z")
        leaf = job("Live app E2E (external connector; report-only) / report",
                   started_at="2026-11-02T00:06:00Z", completed_at="2026-11-02T00:07:00Z")
        artifact = {"id": 8, "name": "live-app-e2e-580-1", "size": 400,
                    "created_at": "2026-11-02T00:06:30Z", "url": "https://example.test/leaf"}
        row = night(580, jobs=[parent, leaf], artifacts=[artifact])
        doc = {"lane": "live-app-e2e", "source": "external-app-evidence-required",
               "runner": "app-runner", "status": "NOT_RUN", "tested_sha": SHA,
               "run_id": "580", "attempt": "1", "executed": 0, "passed": 0,
               "failed": 0, "pass_rate_pct": None, "reason": "disabled"}

        class GitHub:
            def download_artifact(self, repo, artifact_id, *, max_bytes):
                return fixture_zip(doc)

        gh = GitHub()
        self.assertEqual(read_real_app_report(gh, SimpleNamespace(repo="o/r"), row)["status"],
                         "NOT_RUN")
        # A non-overlapping sibling does not invalidate the exact producer.
        leaf["name"] = "Live app E2E / sibling"
        leaf["started_at"] = "2026-11-02T00:08:00Z"
        self.assertEqual(read_real_app_report(gh, SimpleNamespace(repo="o/r"), row)["status"],
                         "NOT_RUN")
        # Two indistinguishable overlapping siblings are ambiguous: fail closed.
        leaf["started_at"] = "2026-11-02T00:06:00Z"
        self.assertIsNone(read_real_app_report(gh, SimpleNamespace(repo="o/r"), row))




if __name__ == "__main__":
    unittest.main()
