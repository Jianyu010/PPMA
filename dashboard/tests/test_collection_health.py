"""Collection credibility stays explicit even when APIs or history reads are partial."""
import json
import unittest

from gsb.ci_lanes import LANES
from gsb.collection_health import collection_quality
from gsb.daily_history import empty


class GitHub:
    calls = 17
    token = "ghp_never_export_this_secret"
    rate = {
        "core": {"limit": 5000, "remaining": 12, "reset": 1790000000,
                 "authorization": "Bearer ghp_never_export_this_secret"},
        "bad resource with spaces": {"remaining": 3, "limit": 99},
        "graphql": {"limit": 5000, "remaining": -1, "reset": "not-a-timestamp"},
    }


class CollectionQualityTests(unittest.TestCase):
    def test_successful_window_and_sync_remain_distinct_from_full_backfill(self):
        store = empty()
        store.update(first_day="2026-10-01", final_through="2026-10-26", items_complete=True)
        result = collection_quality(
            GitHub(), {"generated_at": "2026-10-27T10:00:00+00:00",
                       "quality": {"status": "available"}, "sections": {"ci": {"status": "ok"}}},
            coverage={key: None for key, _ in LANES},
            history_enabled=True, history_store=store,
            history_summary={"runs_stop": "done", "prs_stop": "end", "issues_stop": "end"},
            completed_at="2026-10-27T10:02:00+00:00")
        self.assertEqual(result["history"]["state"], "complete")
        self.assertFalse(result["history"]["backfilled"])
        self.assertEqual(result["history"]["first_day"], "2026-10-01")
        self.assertEqual(result["history"]["final_through"], "2026-10-26")
        self.assertEqual(result["sections"]["actions"], "ok")
        self.assertTrue(all(value["state"] == "complete" for value in result["lane_coverage"].values()))
        self.assertEqual(result["rate"]["core"]["remaining"], 12)
        self.assertEqual(result["rate"]["graphql"]["remaining"], None)
        self.assertNotIn("bad resource", result["rate"])
        self.assertNotIn("ghp_never_export_this_secret", json.dumps(result))

    def test_failed_actions_and_missing_history_are_unknown_not_zero(self):
        result = collection_quality(
            GitHub(), {"quality": {"status": "unavailable"}, "sections": {"ci": {"status": "error"}}},
            coverage={}, history_enabled=True, history_summary=None,
            history_store=None, completed_at=None)
        self.assertEqual(result["history"]["state"], "unknown")
        self.assertIsNone(result["history"]["backfilled"])
        self.assertIsNone(result["history"]["final_through"])
        self.assertEqual(result["sections"]["actions"], "unknown")
        self.assertEqual(result["sections"]["ci"], "error")
        self.assertTrue(all(value["state"] == "unknown" for value in result["lane_coverage"].values()))

    def test_partial_page_budget_cannot_claim_complete_history_or_lane(self):
        result = collection_quality(
            GitHub(), {"quality": {"status": "available"}},
            coverage={"daily": "2026-10-27T02:00:00+00:00", "main": None},
            history_enabled=True, history_summary={"runs_stop": "pages", "prs_stop": "done",
                                                   "issues_stop": "rate_limited"})
        self.assertEqual(result["history"]["state"], "partial")
        self.assertEqual(result["history"]["sync"]["runs"], "pages")
        self.assertEqual(result["history"]["sync"]["issues"], "rate_limited")
        self.assertEqual(result["lane_coverage"]["daily"]["state"], "partial")
        self.assertEqual(result["lane_coverage"]["main"]["state"], "complete")
        self.assertEqual(result["lane_coverage"]["pr"]["state"], "unknown")
        self.assertEqual(result["sections"]["actions"], "partial")

    def test_absent_quota_headers_are_unknown_even_when_api_calls_counted(self):
        class NoHeaders:
            calls = 0

        result = collection_quality(NoHeaders(), {"quality": {"status": "available"}},
                                    coverage={}, history_enabled=False)
        self.assertEqual(result["api_calls"], 0)
        self.assertEqual(result["rate"], {})
        self.assertEqual(result["history"]["state"], "unconfigured")
        self.assertEqual(result["lane_coverage"]["daily"]["state"], "unknown")

    def test_malformed_quota_and_coverage_cannot_be_confused_with_zero(self):
        class BadHeaders:
            calls = "unknown"
            rate = {"core": {"limit": True, "remaining": "0", "reset": -1}}

        result = collection_quality(BadHeaders(), {"quality": {"status": "available"}},
                                    coverage={"daily": "not-an-iso-date"}, history_enabled=True)
        self.assertIsNone(result["api_calls"])
        self.assertEqual(result["rate"]["core"], {"limit": None, "remaining": None, "reset": None})
        self.assertEqual(result["lane_coverage"]["daily"]["state"], "unknown")


if __name__ == "__main__":
    unittest.main()
