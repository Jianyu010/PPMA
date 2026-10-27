from datetime import datetime, timezone
import unittest

from gsb.morning import (build_morning, classify_job, next_version, nightly_runs,
                         proof, release_day, trend)
from gsb.project import select_detailed_runs

NOW = datetime(2026, 10, 26, 1, 0, tzinfo=timezone.utc)  # 09:00 Asia/Shanghai
RULES = {"gate": ["^CI$"], "daily": ["^Nightly$"], "release": ["^Release PPMA$"]}


def job(name, conclusion="success", steps=None, failed_steps=None):
    return {"name": name, "status": "completed", "conclusion": conclusion,
            "url": f"https://github.com/o/r/actions/runs/1/job/{name}", "failed_steps": failed_steps or [],
            "steps": [{"name": step, "conclusion": state} for step, state in (steps or [])]}


def run(ident, name="Nightly", created="2026-10-25T18:00:00Z", conclusion="success", event="schedule",
        jobs=None, attempt=1, sha="a" * 40, branch="main"):
    return {"id": ident, "name": name, "workflow_id": 2 if name == "Nightly" else 9, "event": event,
            "status": "completed", "conclusion": conclusion, "branch": branch, "sha": sha,
            "created_at": created, "updated_at": created, "attempt": attempt,
            "url": f"https://github.com/o/r/actions/runs/{ident}", "jobs": jobs or [],
            "jobs_status": "available" if jobs else None, "channel": "daily"}


def night(*jobs, **kw):
    # A run whose job failed did not conclude successfully, even if the helper did not say so.
    if "conclusion" not in kw and any(j["conclusion"] in ("failure", "timed_out") for j in jobs):
        kw["conclusion"] = "failure"
    return run(1, jobs=list(jobs), **kw)


def proved_jobs():
    return [job("check", steps=[("Test", "success")]),
            job("soak", steps=[("Soak night (make soak)", "success")]),
            job("live", steps=[("Live tests (make live)", "success")])]


def doc(runs=(), issues=(), prs=(), releases=()):
    return {"quality": {"runs": list(runs)}, "releases": list(releases),
            "sections": {"ci": {"data": {"red_streak_main": 0}},
                         "issues": {"data": {"items": list(issues)}},
                         "prs": {"data": {"items": list(prs)}}}}


class NightlyTests(unittest.TestCase):
    def test_only_the_nightly_workflow_is_the_daily_build(self):
        rows = [run(1, "Nightly"), run(2, "Nightly watch"), run(3, "Nightly", event="workflow_call"),
                run(4, "Daily"), run(5, "Nightly", created="2026-10-24T18:00:00Z")]
        self.assertEqual([row["id"] for row in nightly_runs(rows, RULES)], [1, 5])

    def test_latest_attempt_wins(self):
        rows = [run(1, attempt=1, conclusion="failure"), run(1, attempt=2, conclusion="success")]
        self.assertEqual(nightly_runs(rows, RULES)[0]["conclusion"], "success")

    def test_proof_needs_both_steps_not_just_the_jobs(self):
        self.assertEqual(proof(night(job("soak", steps=[("The soak is off", "success")]),
                                          job("live", steps=[("The live tests are off", "success")]))),
                         {"soak": False, "live": False, "proved": False})
        self.assertEqual(proof(night(*proved_jobs())), {"soak": True, "live": True, "proved": True})
        self.assertEqual(proof(run(2, jobs=[])), {"soak": None, "live": None, "proved": None})

    def test_trend_ignores_cancelled_nights_in_the_green_streak(self):
        rows = [run(1, created="2026-10-25T18:00:00Z"), run(2, created="2026-10-24T18:00:00Z", conclusion="cancelled"),
                run(3, created="2026-10-23T18:00:00Z"), run(4, created="2026-10-22T18:00:00Z", conclusion="failure"),
                run(5, created="2026-10-21T18:00:00Z")]
        result = trend(rows, NOW)
        self.assertEqual((result["green_streak"], result["success"], result["failure"]), (2, 3, 1))
        self.assertEqual(result["success_rate"], 75.0)

    def test_mttr_is_the_gap_to_the_next_success(self):
        rows = [run(1, created="2026-10-20T18:00:00Z", conclusion="failure"),
                run(2, created="2026-10-21T18:00:00Z")]
        self.assertEqual(trend(rows, NOW)["mttr_hours"], 24.0)


class TriageTests(unittest.TestCase):
    def test_timeout_is_infrastructure_and_a_model_job_is_model(self):
        self.assertEqual(classify_job(job("build", "timed_out")), "infra")
        self.assertEqual(classify_job(job("soak", "failure", failed_steps=["make soak"])), "model")
        self.assertEqual(classify_job(job("test", "failure", failed_steps=["pytest"])), "regression")

    def test_a_job_that_passed_the_previous_night_is_a_flake_candidate(self):
        previous = run(9, jobs=[job("check")])
        self.assertEqual(classify_job(job("check", "failure", failed_steps=["pytest"]), [previous]), "flake")

    def test_findings_are_deduped_by_fingerprint_and_keep_severity(self):
        issue = {"number": 12, "title": "Nightly finding (high): leaked value in log",
                 "body": "<!-- nightly-finding: abcdef0123456789 -->\n**Symptom:** a token appeared",
                 "labels": [{"name": "source/nightly"}, {"name": "type/bug"}],
                 "comments": 2, "url": "https://github.com/o/r/issues/12",
                 "created_at": "2026-10-24T00:00:00Z", "updated_at": "2026-10-25T00:00:00Z"}
        latest = night(job("check", "failure", failed_steps=["pytest"]))
        result = build_morning(doc([latest], [issue]), now=NOW, rules=RULES)
        items = {item["fingerprint"]: item for item in result["triage"]}
        finding = items["abcdef0123456789"]
        self.assertEqual((finding["severity"], finding["kind"], finding["count"]), ("high", "regression", 3))
        self.assertEqual(finding["detail"], "a token appeared")

    def test_a_failed_main_run_is_critical_without_the_ci_streak(self):
        rows = [run(7, name="CI", event="push", conclusion="failure",
                    jobs=[job("Test", "failure", failed_steps=["pytest"])])]
        result = build_morning(doc(rows), now=NOW, rules=RULES)
        item = next(item for item in result["triage"] if item["fingerprint"] == "main-test")
        self.assertEqual(item["severity"], "critical")

    def test_an_undecided_main_run_is_not_its_own_previous_run(self):
        rows = [run(3, name="CI", event="push", conclusion="cancelled", created="2026-10-25T20:00:00Z"),
                run(2, name="CI", event="push", conclusion="failure", created="2026-10-25T10:00:00Z",
                    jobs=[job("Test", "failure", failed_steps=["pytest"])]),
                run(1, name="CI", event="push", conclusion="success", created="2026-10-24T10:00:00Z",
                    jobs=[job("Test")])]
        result = build_morning(doc(rows), now=NOW, rules=RULES)
        item = next(item for item in result["triage"] if item["fingerprint"] == "main-test")
        self.assertEqual(item["count"], 1)

    def test_a_green_job_with_a_failed_optional_step_is_not_a_failure(self):
        releases = [{"tag": "ppma-v0.1.0", "published_at": "2026-10-24T00:00:00Z"}]
        rows = [night(*proved_jobs(), job("report", failed_steps=["upload (continue-on-error)"]))]
        result = build_morning(doc(rows, releases=releases), now=NOW, rules=RULES)
        fingerprints = {item["fingerprint"] for item in result["triage"]}
        self.assertNotIn("nightly-report", fingerprints)
        self.assertIn("nightly-optional-report", fingerprints)
        self.assertEqual(result["verdict"]["level"], "good")

    def test_a_finding_with_two_type_labels_keeps_one_kind(self):
        issue = {"number": 3, "title": "Nightly finding (high): flaky",
                 "body": "<!-- nightly-finding: 0123456789abcdef -->",
                 "labels": [{"name": "source/nightly"}, {"name": "type/ci"}, {"name": "type/bug"}],
                 "url": "u", "created_at": "2026-10-24T00:00:00Z", "updated_at": "2026-10-25T00:00:00Z"}
        result = build_morning(doc([night()], issues=[issue]), now=NOW, rules=RULES)
        item = next(item for item in result["triage"] if item["fingerprint"] == "0123456789abcdef")
        # ``type/bug`` sorts first, so the kind does not follow the hash seed.
        self.assertEqual(item["kind"], "regression")

    def test_the_findings_trend_counts_only_issues_triage_accepts(self):
        unlabelled = {"number": 4, "title": "Nightly finding (high): no label or marker",
                      "body": "no marker", "labels": [], "url": "u",
                      "created_at": "2026-10-24T00:00:00Z", "updated_at": "2026-10-25T00:00:00Z"}
        result = build_morning(doc([night()], issues=[unlabelled]), now=NOW, rules=RULES)
        self.assertEqual(result["trends"]["findings"]["open"], 0)

    def test_two_issues_with_one_marker_are_one_finding_in_the_trend(self):
        def issue(number):
            return {"number": number, "title": f"Nightly finding (high): repeats {number}",
                    "body": "<!-- nightly-finding: fedcba9876543210 -->",
                    "labels": [{"name": "source/nightly"}], "url": f"u{number}",
                    "created_at": "2026-10-24T00:00:00Z", "updated_at": "2026-10-25T00:00:00Z"}
        result = build_morning(doc([night()], issues=[issue(1), issue(2)]), now=NOW, rules=RULES)
        self.assertEqual(len([item for item in result["triage"]
                              if item["fingerprint"] == "fedcba9876543210"]), 1)
        self.assertEqual(result["trends"]["findings"]["open"], 1)

    def test_a_failed_main_run_without_jobs_is_still_red(self):
        releases = [{"tag": "ppma-v0.1.0", "published_at": "2026-10-24T00:00:00Z"}]
        rows = [night(*proved_jobs()),
                run(9, name="CI", event="workflow_dispatch", conclusion="failure", jobs=[])]
        result = build_morning(doc(rows, releases=releases), now=NOW, rules=RULES)
        self.assertIn("main-failed-9", {item["fingerprint"] for item in result["triage"]})
        self.assertEqual(result["verdict"]["level"], "critical")

    def test_a_blocked_release_is_an_action_item_not_only_a_headline(self):
        releases = [{"tag": "ppma-v0.1.0", "published_at": "2026-10-09T00:00:00Z"}]
        result = build_morning(doc([night(job("check"))], releases=releases), now=NOW, rules=RULES)
        self.assertEqual(result["release"]["status"], "blocked")
        self.assertIn("release-blocked", {item["fingerprint"] for item in result["triage"]})
        self.assertIn("1 个阻塞项", result["verdict"]["headline"])
        texts = [reason["text"] for reason in result["verdict"]["reasons"]]
        self.assertEqual(len(texts), len(set(texts)))

    def test_a_failed_nightly_creates_one_item_per_failed_job(self):
        latest = night(job("check", "failure", failed_steps=["pytest"]),
                       job("soak", "failure", failed_steps=["make soak"]),
                       job("live", "success", steps=[("Live tests (make live)", "success")]))
        result = build_morning(doc([latest]), now=NOW, rules=RULES)
        # The fixture has no release at all, so the owed release is blocked too: the
        # blocker belongs in the action list next to the job failures.
        self.assertEqual({item["fingerprint"] for item in result["triage"]},
                         {"nightly-check", "nightly-soak", "release-blocked"})
        self.assertEqual(result["verdict"]["level"], "critical")


class ReleaseTests(unittest.TestCase):
    def test_release_day_is_every_other_friday(self):
        self.assertEqual(release_day(datetime(2026, 10, 23).date()).isoformat(), "2026-10-23")
        self.assertEqual(release_day(datetime(2026, 11, 5).date()).isoformat(), "2026-10-23")
        self.assertEqual(release_day(datetime(2026, 11, 6).date()).isoformat(), "2026-11-06")

    def test_next_version_bumps_the_minor(self):
        self.assertEqual(next_version(["ppma-v0.1.0", "contracts-v0.6.0"]), "0.2.0")
        self.assertEqual(next_version([]), "0.1.0")

    def test_a_proved_nightly_is_a_release_candidate(self):
        releases = [{"tag": "ppma-v0.1.0", "published_at": "2026-10-09T00:00:00Z",
                     "url": "https://github.com/o/r/releases/tag/ppma-v0.1.0"}]
        result = build_morning(doc([night(*proved_jobs())], releases=releases), now=NOW, rules=RULES)
        self.assertTrue(result["release"]["owed"])
        self.assertEqual(result["release"]["status"], "ready")
        self.assertEqual(result["release"]["candidate"]["sha"], "aaaaaaa")
        self.assertEqual(result["release"]["next_version"], "0.2.0")

    def test_soak_off_is_not_a_candidate(self):
        releases = [{"tag": "ppma-v0.1.0", "published_at": "2026-10-09T00:00:00Z"}]
        rows = [night(job("soak", steps=[("The soak is off", "success")]),
                      job("live", steps=[("The live tests are off", "success")]))]
        result = build_morning(doc(rows, releases=releases), now=NOW, rules=RULES)
        self.assertEqual(result["release"]["status"], "blocked")
        self.assertIsNone(result["release"]["candidate"])
        self.assertEqual(result["verdict"]["level"], "critical")
        self.assertIn("nightly-soak-off", {item["fingerprint"] for item in result["triage"]})

    def test_a_candidate_proved_before_the_last_release_is_not_reused(self):
        releases = [{"tag": "ppma-v0.1.0", "published_at": "2026-10-09T08:00:00Z"}]
        rows = [night(*proved_jobs(), created="2026-10-08T18:00:00Z")]
        result = build_morning(doc(rows, releases=releases), now=NOW, rules=RULES)
        self.assertIsNone(result["release"]["candidate"])
        self.assertEqual(result["release"]["status"], "blocked")

    def test_a_failed_night_proved_or_not_is_not_a_release_candidate(self):
        releases = [{"tag": "ppma-v0.1.0", "published_at": "2026-10-09T00:00:00Z"}]
        rows = [night(*proved_jobs(), conclusion="failure")]
        result = build_morning(doc(rows, releases=releases), now=NOW, rules=RULES)
        self.assertIsNone(result["release"]["candidate"])
        self.assertEqual(result["release"]["status"], "blocked")

    def test_a_prerelease_is_not_the_last_stable_release(self):
        releases = [{"tag": "ppma-v0.2.0-rc1", "published_at": "2026-10-24T00:00:00Z", "prerelease": True},
                    {"tag": "ppma-v0.1.0", "published_at": "2026-10-09T00:00:00Z"}]
        result = build_morning(doc([night(*proved_jobs())], releases=releases), now=NOW, rules=RULES)
        self.assertTrue(result["release"]["owed"])
        self.assertEqual(result["release"]["last_tag"], "ppma-v0.1.0")

    def test_the_release_pr_is_the_ppma_train_not_the_contracts_one(self):
        releases = [{"tag": "ppma-v0.1.0", "published_at": "2026-10-09T00:00:00Z"}]
        prs = [{"number": 5, "head": "release-pr/contracts-v0.7.0", "title": "chore(release): contracts 0.7.0"},
               {"number": 6, "head": "release-pr/ppma-v0.2.0", "title": "chore(release): PPMA 0.2.0"}]
        result = build_morning(doc([night(*proved_jobs())], prs=prs, releases=releases), now=NOW, rules=RULES)
        self.assertEqual(result["release"]["pr"]["number"], 6)

    def test_a_lone_contracts_release_pr_is_not_shown_as_ppma_s(self):
        releases = [{"tag": "ppma-v0.1.0", "published_at": "2026-10-09T00:00:00Z"}]
        prs = [{"number": 5, "head": "release-pr/contracts-v0.7.0", "title": "chore(release): contracts 0.7.0"}]
        result = build_morning(doc([night(*proved_jobs())], prs=prs, releases=releases), now=NOW, rules=RULES)
        self.assertIsNone(result["release"]["pr"])
        self.assertNotEqual(result["release"]["status"], "pr_failing")

    def test_a_nightly_on_another_branch_is_not_the_daily_build(self):
        rows = [run(1, branch="feature", created="2026-10-25T18:00:00Z", jobs=proved_jobs()),
                run(2, created="2026-10-24T18:00:00Z")]
        result = build_morning(doc(rows), now=NOW, rules=RULES)
        self.assertEqual(result["nightly"]["latest"]["id"], 2)


class SelectionTests(unittest.TestCase):
    def test_nightly_is_inspected_before_the_gate_fan_out(self):
        gate = [run(100 + index, name="CI", event="workflow_dispatch",
                    created=f"2026-10-25T2{index % 10}:00:00Z") for index in range(20)]
        picked = select_detailed_runs([*gate, run(1, created="2026-10-25T18:00:00Z")],
                                      RULES, "main", limit=4)
        self.assertIn(1, [item["id"] for item in picked])
        self.assertLessEqual(len(picked), 4)

    def test_latest_attempt_is_inspected(self):
        rows = [run(1, attempt=1, conclusion="failure"), run(1, attempt=2)]
        picked = select_detailed_runs(rows, RULES, "main", limit=2)
        self.assertEqual([(item["id"], item["attempt"]) for item in picked], [(1, 2)])

    def test_the_nightly_slots_go_to_the_default_branch(self):
        rows = [run(1, branch="feature", created="2026-10-25T19:00:00Z", event="workflow_dispatch"),
                run(2, created="2026-10-25T18:00:00Z")]
        picked = select_detailed_runs(rows, RULES, "main", limit=1)
        self.assertEqual([item["id"] for item in picked], [2])


class MissingDataTests(unittest.TestCase):
    def test_missing_nightly_is_red_not_green(self):
        result = build_morning(doc([]), now=NOW, rules=RULES)
        self.assertEqual(result["nightly"]["outcome"], "missing")
        self.assertEqual(result["verdict"]["level"], "critical")
        self.assertIn("nightly-missing", {item["fingerprint"] for item in result["triage"]})

    def test_missing_sections_do_not_raise(self):
        result = build_morning({"quality": {"runs": []}}, now=NOW, rules=None)
        self.assertIn("verdict", result)
        self.assertEqual(result["release"]["status"], "blocked")

    def test_a_main_failure_is_red_even_without_the_ci_streak(self):
        rows = [run(7, name="CI", event="push", conclusion="failure",
                    jobs=[job("Test", "failure", failed_steps=["pytest"])])]
        result = build_morning(doc(rows), now=NOW, rules=RULES)
        self.assertEqual(result["verdict"]["level"], "critical")
        self.assertIn("main-test", {item["fingerprint"] for item in result["triage"]})


if __name__ == "__main__":
    unittest.main()
