import json
from datetime import datetime, timezone
from pathlib import Path
import unittest

from gsb.config import Config
from gsb.github import GitHubError
from gsb.review_rounds import MAX_REVIEWS, collect, summarize, _rounds

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 10, 27, 4, 0, tzinfo=timezone.utc)


def review(sha, blocking=False, heading="### OpenCode review"):
    verdict = "**Verdict: ⛔ 2 blocking finding(s):** F1, F2." if blocking else "**Verdict: ✅ no blocking findings.**"
    return {"submittedAt": f"2026-10-2{sha[-1] if sha[-1].isdigit() else 0}T00:00:00Z",
            "body": f"{heading}\n\n{verdict}\n<!-- opencode-review:sha={sha} -->"}


def node(number, merged="2026-10-26T12:00:00Z", reviews=(), additions=10, deletions=2, files=3):
    return {"number": number, "title": f"PR {number}", "url": f"https://github.com/acme/app/pull/{number}",
            "mergedAt": merged, "additions": additions, "deletions": deletions, "changedFiles": files,
            "author": {"login": "dev"}, "reviews": {"nodes": list(reviews)}}


class RoundCountingTests(unittest.TestCase):
    def test_each_reviewed_commit_is_one_round(self):
        rounds, rejections, first = _rounds([review("aaaaaaa", True), review("bbbbbbb")])
        self.assertEqual((rounds, rejections), (2, 1))
        self.assertIsNotNone(first)

    def test_a_rerun_of_the_same_commit_is_not_a_new_round(self):
        rounds, rejections, _ = _rounds([review("aaaaaaa", True), review("aaaaaaa", True)])
        self.assertEqual((rounds, rejections), (1, 1))

    def test_the_latest_verdict_of_a_commit_counts(self):
        later = review("aaaaaaa", False)
        later["submittedAt"] = "2026-10-27T00:00:00Z"
        rounds, rejections, _ = _rounds([review("aaaaaaa", True), later])
        self.assertEqual((rounds, rejections), (1, 0))

    def test_other_reviews_are_ignored(self):
        rounds, rejections, first = _rounds([
            {"submittedAt": "2026-10-26T00:00:00Z", "body": "人类评审：改个名字"},
            {"submittedAt": "2026-10-26T00:00:00Z", "body": "### OpenCode review\nno marker here"},
        ])
        self.assertEqual((rounds, rejections, first), (0, 0, None))


class SummaryTests(unittest.TestCase):
    def test_stats_skip_prs_without_a_review(self):
        rows = [{"rounds": 1, "rejections": 0, "additions": 1, "deletions": 0},
                {"rounds": 2, "rejections": 1, "additions": 5, "deletions": 1},
                {"rounds": 0, "rejections": 0, "additions": 9, "deletions": 9}]
        out = summarize(rows, days=30, since="s", until="u", source="test", notes=[])
        self.assertEqual(out["window"]["reviewed"], 2)
        self.assertEqual(out["stats"]["mean"], 1.5)
        self.assertEqual(out["stats"]["median"], 1.5)
        self.assertEqual(out["stats"]["p95"], 2)
        self.assertEqual(out["stats"]["max"], 2)
        self.assertEqual(out["stats"]["rejections_mean"], 0.5)
        self.assertEqual([bucket["count"] for bucket in out["distribution"]], [1, 1, 0, 0, 0, 0])

    def test_nearest_rank_p95_and_the_open_ended_bucket(self):
        rows = [{"rounds": value, "rejections": 0, "additions": 0, "deletions": 0} for value in
                [1, 1, 1, 2, 2, 3, 3, 4, 5, 6, 7]]
        out = summarize(rows, days=30, since="s", until="u", source="test", notes=[])
        # ceil(0.95 * 11) = 11 -> the largest sample.
        self.assertEqual(out["stats"]["p95"], 7)
        self.assertEqual(out["distribution"][-1], {"rounds": "6+", "count": 2})

    def test_rows_are_ordered_by_rounds_then_rejections_then_size(self):
        rows = [{"number": 1, "rounds": 2, "rejections": 1, "additions": 5, "deletions": 0},
                {"number": 2, "rounds": 2, "rejections": 2, "additions": 5, "deletions": 0},
                {"number": 3, "rounds": 3, "rejections": 0, "additions": 1, "deletions": 0}]
        out = summarize(rows, days=30, since="s", until="u", source="test", notes=[])
        self.assertEqual([row["number"] for row in out["rows"]], [3, 2, 1])


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Config(repo="acme/app")

    def collect(self, nodes=None, *, graphql_error=None, rest=None):
        class GH:
            def __init__(self):
                self.queries = []
                self.rest = []

            def graphql(self, query, variables=None):
                self.queries.append(variables)
                if graphql_error:
                    raise GitHubError("graphql down", kind="network")
                return {"search": {"nodes": nodes if nodes is not None else []}}

            def get(self, path, params=None):
                self.rest.append((path, params))
                return rest(path, params) if rest else {"items": []}

        gh = GH()
        out = collect(gh, self.cfg, NOW)
        out["_gh"] = (len(gh.queries), gh.rest)
        out["_query"] = (gh.queries[0] or {}).get("q", "") if gh.queries else ""
        return out

    def test_one_search_reads_the_window(self):
        out = self.collect([node(1, reviews=[review("aaaaaaa"), review("bbbbbbb")]),
                            node(2, reviews=[]),
                            node(3, merged="2026-09-01T00:00:00Z", reviews=[review("ccccccc")])])
        queries, rest = out["_gh"]
        self.assertEqual(queries, 1)
        self.assertEqual(rest, [])
        self.assertEqual(out["window"]["prs"], 2)  # the September PR is outside 30 days
        self.assertEqual(out["window"]["reviewed"], 1)
        self.assertEqual(out["rows"][0]["rounds"], 2)
        self.assertTrue(any("1 个没有 OpenCode 评审记录" in note for note in out["notes"]))
        self.assertIn("merged:>=2026-09-27", out["_query"])
        self.assertIn("is:merged", out["_query"])

    def test_a_pr_past_the_review_page_is_flagged_and_says_so(self):
        reviews = [review(f"{index:07x}") for index in range(MAX_REVIEWS)]
        out = self.collect([node(1, reviews=reviews)])
        self.assertTrue(out["rows"][0]["truncated"])
        self.assertTrue(any("超过 100 条" in note for note in out["notes"]))

    def test_a_pr_below_the_cap_is_not_flagged(self):
        out = self.collect([node(1, reviews=[review("aaaaaaa")])])
        self.assertFalse(out["rows"][0]["truncated"])
        self.assertFalse(any("超过" in note for note in out["notes"]))

    def test_a_search_without_results_says_so(self):
        out = self.collect([])
        self.assertEqual(out["window"]["prs"], 0)
        self.assertIsNone(out["stats"]["mean"])
        self.assertTrue(any("没有可读的已合并 PR" in note for note in out["notes"]))

    def test_graphql_failure_falls_back_to_a_bounded_rest_read(self):
        def rest(path, params):
            if path == "/search/issues":
                return {"items": [{"number": 7, "title": "PR 7", "html_url": "u",
                                   "pull_request": {"merged_at": "2026-10-26T00:00:00Z"},
                                   "closed_at": "2026-10-26T00:00:00Z", "user": {"login": "dev"}}]}
            return [{"submitted_at": "2026-10-26T00:00:00Z", "user": {"login": "github-actions"},
                     "body": review("ddddddd", True)["body"]}]

        out = self.collect(graphql_error=True, rest=rest)
        self.assertEqual(out["rows"][0]["rounds"], 1)
        self.assertEqual(out["rows"][0]["rejections"], 1)
        self.assertTrue(any("GraphQL 不可用" in note for note in out["notes"]))
        self.assertEqual(len(out["_gh"][1]), 2)

    def test_needs_a_config(self):
        with self.assertRaises(ValueError):
            collect(None, None, NOW)


class WiringTests(unittest.TestCase):
    def test_the_pr_tab_renders_the_rounds_panel(self):
        script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function renderReviewRounds(sec)", script)
        self.assertIn("renderReviewRounds(STATE.snap?.sections?.review_rounds)", script)

    def test_the_project_adds_the_section(self):
        source = (ROOT / "gsb" / "project.py").read_text(encoding="utf-8")
        self.assertIn('doc["sections"]["review_rounds"]', source)
        self.assertIn("collect_review_rounds", source)


if __name__ == "__main__":
    unittest.main()
