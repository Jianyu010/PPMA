"""PPMA's exact-run CI case totals must fail closed without a JUnit artifact."""
import io
import json
import unittest
import zipfile

from gsb.ci_pytest import summarize
from gsb.config import Config
from gsb.project import run_details, select_detailed_runs, slim_run
from gsb.reports import parse_report_zip


SHA = "a" * 40


def run(number=10, *, event="push", branch="main", status="completed", conclusion="success", attempt=1):
    return {
        "id": number, "name": "CI", "event": event, "branch": branch, "sha": SHA,
        "attempt": attempt, "status": status, "conclusion": conclusion,
        "created_at": f"2026-10-28T01:{number % 60:02d}:00Z",
        "url": f"https://github.com/Jianyu010/PPMA/actions/runs/{number}",
        "jobs_status": "available", "jobs": [{
            "steps": [{"name": "Tests (make test)", "conclusion": "success"}],
        }], "tests": [],
    }


def artifact(r, passed=8, failed=1, skipped=2, flaky=0, *, status="available", expired=False):
    return {
        "name": f"ut-junit-{r['id']}-{r['attempt']}", "status": status, "expired": expired,
        "counts": {"tests": passed + failed + skipped + flaky, "passed": passed,
                   "failed": failed, "skipped": skipped, "flaky": flaky},
        "cache_key": [r["id"], r["attempt"], 100, None, None, 1],
        "url": r["url"] + "/artifacts/100",
    }


class PytestCountTests(unittest.TestCase):
    def test_bounded_summary_zip_is_an_existing_supported_report(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("dashboard-summary.json", json.dumps(
                dict(tests=11, passed=8, failed=1, skipped=2, flaky=0)))
        parsed = parse_report_zip(stream.getvalue())
        self.assertEqual(parsed["format"], "summary")
        self.assertEqual(parsed["passed"], 8)

    def test_exact_main_and_pr_scopes(self):
        main = run(20)
        main["conclusion"] = "failure"
        main["jobs"][0]["steps"][0]["conclusion"] = "failure"
        main["tests"].append(artifact(main))
        pr = run(21, event="pull_request", branch="fix/example")
        pr["tests"].append(artifact(pr, passed=4, failed=0, skipped=1))
        summary = summarize([pr, main], "main")
        self.assertEqual(summary["main"]["counts"], dict(tests=11, passed=8, failed=1, skipped=2, flaky=0))
        self.assertEqual(summary["main"]["status"], "available")
        self.assertEqual(summary["pr"]["counts"]["passed"], 4)
        self.assertEqual(summary["pr"]["status"], "self_reported")
        self.assertEqual(summary["main"]["run"]["sha"], SHA)
        self.assertIn("/artifacts/100", summary["main"]["report_url"])

    def test_nightly_is_explicit_and_never_borrows_main_counts(self):
        main = run(20)
        main["conclusion"] = "failure"
        main["jobs"][0]["steps"][0]["conclusion"] = "failure"
        main["tests"].append(artifact(main))
        night = run(22, event="workflow_dispatch")
        night["name"] = "Nightly"
        report = artifact(night, passed=5, failed=0, skipped=1)
        night["tests"].append(report)
        result = summarize([main, night], "main", nightly=night)
        self.assertEqual(result["nightly"]["counts"]["passed"], 5)
        self.assertEqual(result["main"]["counts"]["passed"], 8)
        self.assertEqual(summarize([main], "main")["nightly"]["status"], "unknown")

    def test_newer_missing_never_inherits_old_green(self):
        old = run(20)
        old["tests"] = [artifact(old, passed=300, failed=0, skipped=0)]
        new = run(21)
        result = summarize([old, new], "main")["main"]
        self.assertEqual(result["status"], "missing")
        self.assertIsNone(result["counts"])
        self.assertEqual(result["run"]["id"], 21)

    def test_queued_or_cancelled_is_not_previous_success(self):
        for status, conclusion, expected in (("in_progress", None, "running"),
                                             ("completed", "cancelled", "not_run"),
                                             ("completed", "skipped", "not_run")):
            with self.subTest(status=status, conclusion=conclusion):
                item = run(22, status=status, conclusion=conclusion)
                item["tests"].append(artifact(item))
                result = summarize([item], "main")["main"]
                self.assertEqual(result["status"], expected)
                self.assertIsNone(result["counts"])

    def test_zero_actual_cases_is_not_a_green_pass(self):
        item = run()
        item["tests"] = [artifact(item, passed=0, failed=0, skipped=3)]
        result = summarize([item], "main")["main"]
        self.assertEqual(result["status"], "no_cases")
        self.assertEqual(result["counts"]["passed"], 0)

    def test_test_step_and_junit_must_agree_before_displaying_counts(self):
        for step, passed, failed in (("failure", 9, 0), ("success", 8, 1)):
            for event in ("push", "pull_request"):
                with self.subTest(step=step, event=event):
                    item = run(event=event, conclusion="failure" if step == "failure" else "success")
                    item["jobs"][0]["steps"][0]["conclusion"] = step
                    item["tests"] = [artifact(item, passed=passed, failed=failed)]
                    view = summarize([item], "main")["main" if event == "push" else "pr"]
                    self.assertEqual(view["status"], "inconsistent")
                    self.assertIsNone(view["counts"])

    def test_artifact_without_test_step_cannot_attest(self):
        item = run()
        item["tests"] = [artifact(item, passed=9, failed=0, skipped=0)]
        item["jobs"] = []
        item["jobs_status"] = "unavailable"
        result = summarize([item], "main")["main"]
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["counts"])

    def test_invalid_expired_and_wrong_attempt_cannot_attest(self):
        for mutation in (lambda r, a: a["counts"].update(tests=99),
                         lambda r, a: a["counts"].update(passed=True),
                         lambda r, a: a.update(expired=True),
                         lambda r, a: a["cache_key"].__setitem__(1, 8),
                         lambda r, a: a.update(name="ut-junit-10-8")):
            item = run()
            proof = artifact(item)
            mutation(item, proof)
            item["tests"] = [proof]
            with self.subTest(proof=proof):
                result = summarize([item], "main")["main"]
                self.assertEqual(result["status"], "missing")
                self.assertIsNone(result["counts"])

    def test_skipped_test_step_and_unreadable_jobs(self):
        item = run()
        item["jobs"][0]["steps"][0]["conclusion"] = "skipped"
        self.assertEqual(summarize([item], "main")["main"]["status"], "not_run")
        item["jobs"] = []
        item["jobs_status"] = "unavailable"
        self.assertEqual(summarize([item], "main")["main"]["status"], "unknown")

    def test_ignores_other_branch_workflow_and_no_main(self):
        unrelated = run(15, branch="release")
        nightly = run(16)
        nightly["name"] = "Nightly"
        summary = summarize([unrelated, nightly], "main")
        self.assertEqual(summary["main"]["status"], "unknown")
        self.assertIsNone(summary["main"]["run"])

    def test_details_budget_prioritizes_ci_in_both_scopes(self):
        nightly = run(30)
        nightly.update(name="Nightly", event="workflow_dispatch")
        main = run(29)
        pr = run(28, branch="fix/one", event="pull_request")
        other = run(27)
        other["name"] = "Gate queue"
        selected = select_detailed_runs([other, pr, main, nightly], {"daily": ["Nightly"]}, "main", limit=3)
        self.assertEqual([r["id"] for r in selected], [30, 29, 28])

    def test_junit_upload_is_parsed_with_exact_run_metadata(self):
        raw = dict(id=15, name="CI", event="push", head_branch="main", head_sha=SHA,
                   status="completed", conclusion="success", run_attempt=2,
                   html_url="https://github.com/Jianyu010/PPMA/actions/runs/15",
                   created_at="2026-10-28T01:00:00Z", run_started_at="2026-10-28T01:01:00Z")
        report = io.BytesIO()
        with zipfile.ZipFile(report, "w") as archive:
            archive.writestr("ppma-pytest.xml", '<testsuite><testcase name="a"/><testcase name="b"><failure/></testcase><testcase name="c"><skipped/></testcase></testsuite>')

        class GitHub:
            def paginate(self, path, **kwargs):
                if path.endswith("/jobs"):
                    return [dict(name="check", status="completed", conclusion="failure", steps=[
                        dict(name="Tests (make test)", conclusion="failure")])]
                return [dict(id=300, name="ut-junit-15-2", size_in_bytes=300, expired=False,
                             created_at="2026-10-28T01:02:00Z",
                             workflow_run={"id": 15, "head_sha": SHA})]

            def download_artifact(self, *args, **kwargs):
                return report.getvalue()

        detail = run_details(GitHub(), Config(repo="Jianyu010/PPMA"), slim_run(raw, {}))
        summary = summarize([detail], "main")["main"]
        self.assertEqual(detail["jobs"][0]["steps"][0]["name"], "Tests (make test)")
        self.assertEqual(summary["status"], "available")
        self.assertEqual(summary["counts"], dict(tests=3, passed=1, failed=1, skipped=1, flaky=0))


if __name__ == "__main__":
    unittest.main()
