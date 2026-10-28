"""Nightly's delayed scheduled fallback must not supersede the real night."""

from datetime import datetime, timezone
import unittest

from gsb.morning import build_morning, nightly_runs
from gsb.ppma_e2e import build as build_e2e


RULES = {"daily": [r"^Nightly$"]}
NOW = datetime(2026, 10, 28, 1, 0, tzinfo=timezone.utc)


def night(ident, created, *, event="schedule", conclusion="success", branch="main", jobs=None):
    return {"id": ident, "name": "Nightly", "event": event,
            "created_at": created, "updated_at": created, "status": "completed",
            "conclusion": conclusion, "branch": branch, "attempt": 1,
            "sha": "a" * 40, "jobs": jobs or [],
            "jobs_status": "available" if jobs else "not_inspected",
            "url": f"https://github.com/o/r/actions/runs/{ident}"}


def real_night(conclusion="success", *, branch="main"):
    jobs = [{"name": "soak", "conclusion": "success", "steps": [
        {"name": "Soak night (make soak)", "conclusion": "success"}]},
        {"name": "Live model (synthetic inputs, real engine)",
         "conclusion": "success", "steps": [
             {"name": "Live tests (make live)", "conclusion": "success"}]}]
    return night(100, "2026-10-27T18:00:00Z", event="workflow_dispatch",
                 conclusion=conclusion, branch=branch, jobs=jobs)


def guard_cancel():
    return night(101, "2026-10-27T21:37:21Z", conclusion="cancelled")


class NightlyFallbackTests(unittest.TestCase):
    def test_late_guard_cancel_does_not_replace_completed_nightly(self):
        rows = [guard_cancel(), real_night()]
        self.assertEqual([r["id"] for r in nightly_runs(rows, RULES)], [100])

        brief = build_morning({"quality": {"runs": rows}}, now=NOW,
                              rules=RULES, default_branch="main")
        self.assertEqual(brief["nightly"]["outcome"], "success")
        self.assertEqual(brief["nightly"]["latest"]["id"], 100)
        self.assertTrue(brief["nightly"]["proof"]["proved"])
        self.assertEqual(brief["trends"]["nightly"]["cancelled"], 0)

        e2e = build_e2e(rows, RULES, "main")
        self.assertEqual(e2e["latest"]["id"], 100)
        self.assertEqual(e2e["latest"]["stages"][0]["status"], "PASS")

    def test_duplicate_guard_does_not_hide_a_failed_real_night(self):
        rows = [guard_cancel(), real_night(conclusion="failure")]
        brief = build_morning({"quality": {"runs": rows}}, now=NOW,
                              rules=RULES, default_branch="main")
        self.assertEqual(brief["nightly"]["outcome"], "failure")
        self.assertEqual(brief["nightly"]["latest"]["id"], 100)

    def test_real_cancellation_without_same_night_dispatch_remains_visible(self):
        previous_day = night(99, "2026-10-26T18:00:00Z", event="workflow_dispatch")
        rows = [guard_cancel(), previous_day]
        self.assertEqual([r["id"] for r in nightly_runs(rows, RULES)], [101, 99])
        brief = build_morning({"quality": {"runs": rows}}, now=NOW,
                              rules=RULES, default_branch="main")
        self.assertEqual(brief["nightly"]["outcome"], "cancelled")

    def test_other_branch_or_unknown_time_cannot_suppress_cancel(self):
        wrong_branch = real_night(branch="feature")
        self.assertEqual([r["id"] for r in nightly_runs([guard_cancel(), wrong_branch], RULES)],
                         [101, 100])
        unknown_time = {**real_night(), "created_at": ""}
        self.assertEqual([r["id"] for r in nightly_runs([guard_cancel(), unknown_time], RULES)],
                         [101, 100])


if __name__ == "__main__":
    unittest.main()
