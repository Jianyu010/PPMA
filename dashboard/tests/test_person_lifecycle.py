"""Offline regressions for the dashboard's per-person Issue and PR lifecycle counters (#1726)."""

from datetime import datetime, timezone
import unittest

from gsb.collectors import (
    _person_logins,
    _person_search_counts,
    summarize_issues,
    summarize_prs,
)
from gsb.config import Config
from gsb.github import GitHubError


NOW = datetime(2026, 10, 27, tzinfo=timezone.utc)
CFG = Config(repo="o/r")


def issue(author, assignees, number=1):
    return {
        "author": author, "assignees": assignees, "number": number,
        "labels": [], "milestone": None, "comments": 1, "age_days": 2,
        "idle_days": 1, "created_at": "2026-10-25T00:00:00Z",
        "updated_at": "2026-10-26T00:00:00Z",
    }


def pr(author, number=1, *, merged_at=None, closed_at=None):
    return {
        "author": author, "number": number, "draft": False,
        "review_decision": None, "reviews": [], "requested_reviewers": [],
        "ci": {"state": None}, "created_at": "2026-10-20T00:00:00Z",
        "updated_at": "2026-10-26T00:00:00Z", "merged_at": merged_at,
        "closed_at": closed_at, "age_days": 7,
    }


class GraphQL:
    def __init__(self, data=None, fail=False):
        self.data = data or {}
        self.fail = fail
        self.query = None

    def graphql(self, query, variables):
        self.query = query
        assert variables == {}
        if self.fail:
            raise GitHubError("query denied", kind="forbidden")
        return self.data


class PersonLifecycleTests(unittest.TestCase):
    def test_issue_author_and_assignee_are_independent_and_multi_assignments_count(self):
        issues = [issue("Filer", ["Alice", "Bob"]), issue("Alice", ["Bob"], 2)]
        closed = [issue("Filer", ["Alice"], 3)]
        result = summarize_issues(
            issues, closed, [], {}, CFG,
            person_counts={
                "Alice": {"closed_claimed": 8, "filed_total": 12},
                "Bob": {"closed_claimed": 1, "filed_total": 2},
                "Filer": {"closed_claimed": 0, "filed_total": 99},
            },
        )
        by_login = {p["login"]: p for p in result["people"]}
        self.assertEqual(by_login["Alice"]["open_claimed"], 1)
        self.assertEqual(by_login["Bob"]["open_claimed"], 2)
        self.assertEqual(by_login["Filer"]["open_claimed"], 0)
        self.assertEqual(by_login["Alice"]["closed_claimed"], 8)
        self.assertEqual(by_login["Filer"]["filed_total"], 99)
        self.assertEqual(result["open_count"], 2)

    def test_missing_or_truncated_data_never_looks_like_an_exact_zero(self):
        result = summarize_issues([issue("Author", ["Alice"])], [], [], {}, CFG, truncated=True)
        alice = next(p for p in result["people"] if p["login"] == "Alice")
        self.assertIsNone(alice["open_claimed"])
        self.assertEqual(alice["open_claimed_sample"], 1)
        self.assertIsNone(alice["closed_claimed"])
        self.assertIsNone(alice["filed_total"])

    def test_graphql_person_search_is_batched_and_bots_stay_unknown(self):
        gh = GraphQL({"p0_closed_claimed": {"issueCount": 0},
                      "p0_filed_total": {"issueCount": 41}})
        notes = []
        result = _person_search_counts(
            gh, "o/r", ["Alice", "dependabot[bot]"],
            {"closed_claimed": "is:issue is:closed assignee:{login}",
             "filed_total": "is:issue author:{login}"}, notes, "issues",
        )
        self.assertIn("repo:o/r is:issue is:closed assignee:Alice", gh.query)
        self.assertIn("repo:o/r is:issue author:Alice", gh.query)
        self.assertNotIn("dependabot", gh.query)
        self.assertEqual(result["Alice"], {"closed_claimed": 0, "filed_total": 41})
        self.assertIsNone(result["dependabot[bot]"]["filed_total"])
        self.assertEqual(notes, [])

    def test_graphql_refused_or_missing_count_fails_open_to_unknown_not_zero(self):
        queries = {"merged_30d": "is:pr is:merged author:{login}",
                   "closed_unmerged_30d": "is:pr is:closed is:unmerged author:{login}"}
        notes = []
        missing = _person_search_counts(GraphQL({"p0_merged_30d": {"issueCount": 3}}),
                                        "o/r", ["Alice"], queries, notes, "prs")
        self.assertEqual(missing["Alice"]["merged_30d"], 3)
        self.assertIsNone(missing["Alice"]["closed_unmerged_30d"])
        self.assertTrue(notes)
        denied = _person_search_counts(GraphQL(fail=True), "o/r", ["Alice"], queries, [], "prs")
        self.assertIsNone(denied["Alice"]["merged_30d"])

    def test_pr_merged_and_closed_unmerged_are_distinct_and_open_counts_not_mixed(self):
        prs = [pr("Alice"), pr("Alice", 2), pr("Bob", 3)]
        closed = [pr("Alice", 4, merged_at="2026-10-24T00:00:00Z",
                     closed_at="2026-10-24T00:00:00Z"),
                  pr("Alice", 5, closed_at="2026-10-23T00:00:00Z")]
        summary = summarize_prs(
            prs, closed, CFG, NOW,
            person_counts={
                "Alice": {"merged_30d": 21, "closed_unmerged_30d": 4},
                "Bob": {"merged_30d": 0, "closed_unmerged_30d": 0},
            },
        )
        alice = next(p for p in summary["people"] if p["login"] == "Alice")
        self.assertEqual(alice["open"], 2)
        self.assertEqual(alice["merged_30d"], 21)
        self.assertEqual(alice["closed_unmerged_30d"], 4)
        self.assertEqual(summary["open_count"], 3)
        self.assertIsNone(summarize_prs(prs, [], CFG, NOW)["people"][0]["merged_30d"])

    def test_person_cohort_is_stable_bounded_and_bot_is_marked(self):
        active = [issue("Reporter", [f"dev-{n}"], n) for n in range(25)]
        active.append(issue("dependabot[bot]", []))
        first, limited = _person_logins(active, [])
        again, _ = _person_logins(active, [])
        self.assertEqual(first, again)
        self.assertEqual(len(first), 15)
        self.assertTrue(limited)
        self.assertNotIn("dependabot[bot]", first)


if __name__ == "__main__":
    unittest.main()
