"""Relevance re-checks (#1027): body format, validation, request trigger and bounded context.

python3 -m unittest discover tests"""
import importlib.machinery
import importlib.util
import re
import unittest
from pathlib import Path

_path = Path(__file__).resolve().parent.parent / "bin/review-pr"
_loader = importlib.machinery.SourceFileLoader("review_pr_relevance", str(_path))
_spec = importlib.util.spec_from_loader("review_pr_relevance", _loader)
rp = importlib.util.module_from_spec(_spec)
_loader.exec_module(rp)

SHA = "b" * 40
SINCE = "2026-10-01T00:00:00Z"


def review_body(verdict, reason=""):
    return rp.review_body(SHA, "s", [], [], "m", [], outcome={"blocking": []},
                          relevance={"verdict": verdict, "reason": reason, "since": SINCE})


class Body(unittest.TestCase):
    def test_first_two_non_empty_lines_stay_the_heading_and_verdict(self):
        for verdict in rp.RELEVANCE_VERDICTS:
            lines = [line for line in review_body(verdict, "drift").splitlines() if line.strip()]
            self.assertEqual(lines[0], "### OpenCode review")
            self.assertTrue(lines[1].startswith("**Verdict:"))
            self.assertTrue(lines[2].startswith("**Relevance:"))

    def test_each_verdict_has_its_line_and_marker(self):
        cases = {
            "current": ("**Relevance: ✅ still applies to current main and its linked Issues.**",
                        "current"),
            "stale": ("**Relevance: ⚠️ may be stale: newer work does this**", "stale"),
            "unknown": ("**Relevance: not judged.**", "unknown"),
        }
        for verdict, (line, marker) in cases.items():
            body = review_body(verdict, "newer work does this" if verdict == "stale" else "")
            self.assertIn(line, body)
            self.assertEqual(rp.RELEVANCE_RE.findall(body), [(marker, SINCE)])

    def test_stale_without_a_reason_still_reads(self):
        self.assertIn("may be stale: no reason given", review_body("stale"))

    def test_an_unreviewable_head_gets_no_clean_verdict(self):
        # F2: the no-textual-changes body has no verdict line, so the gate never reads it as clean.
        body = rp.review_body(SHA, "This PR has no textual changes that can be reviewed.", [], [],
                              "m", [])
        lines = [line for line in body.splitlines() if line.strip()]
        self.assertFalse(lines[1].startswith("**Verdict:"))
        self.assertEqual(rp.RELEVANCE_RE.findall(body), [])


class Validation(unittest.TestCase):
    def test_only_current_and_stale_are_accepted(self):
        bad = [{}, {"relevance": None}, {"relevance": "current"},
               {"relevance": {"verdict": "maybe", "reason": "x"}}]
        for data in bad:
            self.assertEqual(rp.validate_relevance(data), {"verdict": "unknown", "reason": ""})
        self.assertEqual(rp.validate_relevance({"relevance": {"verdict": "CURRENT"}}),
                         {"verdict": "current", "reason": ""})
        self.assertEqual(rp.validate_relevance({"relevance": {"verdict": "stale", "reason": "x"}}),
                         {"verdict": "stale", "reason": "x"})

    def test_reason_is_cleaned_and_capped(self):
        got = rp.validate_relevance({"relevance": {"verdict": "stale",
                                                   "reason": "@dev <!--x--> " + "y" * 600}})
        self.assertEqual(got["verdict"], "stale")
        self.assertNotIn("@dev", got["reason"])
        self.assertNotIn("<!--", got["reason"])
        self.assertLessEqual(len(got["reason"]), 501)

    def test_a_batched_review_prefers_stale(self):
        self.assertEqual(rp.merge_relevance([{"verdict": "current"}, {"verdict": "stale"}])["verdict"],
                         "stale")
        self.assertEqual(rp.merge_relevance([{"verdict": "bogus"}, {"verdict": "current"}])["verdict"],
                         "current")
        self.assertEqual(rp.merge_relevance([None])["verdict"], "unknown")


def review(sha=SHA, submitted="2026-10-10T00:00:00Z"):
    return {"submitted_at": submitted, "body": rp.MARKER.format(sha=sha)}


def request(created="2026-10-11T00:00:00Z", sha=SHA):
    return {"sha": sha, "since": SINCE, "created_at": created}


class Trigger(unittest.TestCase):
    def test_a_newer_trusted_request_reviews_again(self):
        reviews = [review()]
        self.assertTrue(rp.needs_review(False, reviews, [request("2026-10-11T00:00:00Z")], SHA))
        self.assertFalse(rp.needs_review(False, reviews, [request("2026-10-09T00:00:00Z")], SHA))
        self.assertFalse(rp.needs_review(False, reviews, [], SHA))
        self.assertTrue(rp.needs_review(True, reviews, [request("2026-10-09T00:00:00Z")], SHA))

    def test_the_newest_review_of_the_head_is_the_baseline(self):
        reviews = [review(submitted="2026-10-10T00:00:00Z"),
                   review(submitted="2026-10-12T00:00:00Z")]
        self.assertFalse(rp.needs_review(False, reviews, [request("2026-10-11T00:00:00Z")], SHA))
        self.assertTrue(rp.needs_review(False, reviews, [request("2026-10-13T00:00:00Z")], SHA))

    def test_a_request_for_another_head_does_not_count(self):
        self.assertFalse(rp.needs_review(False, [review()], [request(sha="c" * 40)], SHA))

    def test_untrusted_comments_are_not_requests(self):
        class GH:
            repo = "o/r"

            def paginate(self, path, limit=3000):
                return [
                    {"user": {"login": "mallory"}, "created_at": "2026-10-12T00:00:00Z",
                     "body": f"<!-- opencode-relevance:request sha={SHA} since={SINCE} -->"},
                    {"user": {"login": "github-actions[bot]"}, "created_at": "2026-10-09T00:00:00Z",
                     "body": f"<!-- opencode-relevance:request sha={SHA} since={SINCE} -->"},
                ]

        found = rp.relevance_comments(GH(), 7)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["created_at"], "2026-10-09T00:00:00Z")
        self.assertFalse(rp.needs_review(False, [review()], found, SHA))

    def test_since_comes_from_the_request_else_the_pr(self):
        pr = {"created_at": "2026-09-01T00:00:00Z"}
        self.assertEqual(rp.relevance_since(pr, request("2026-10-11T00:00:00Z")), SINCE)
        self.assertEqual(rp.relevance_since(pr, None), "2026-09-01T00:00:00Z")


class Context(unittest.TestCase):
    class GH:
        repo = "o/r"

        def __init__(self):
            self.pull_pages = 0
            self.file_calls = 0
            self.merged = [{"number": n, "title": f"PR {n}", "merged_at": "2026-10-20T00:00:00Z",
                            "updated_at": "2026-10-20T00:00:00Z"} for n in range(1, 46)]

        def request(self, method, path, body=None, **kw):
            if "pulls?state=closed" in path or "pulls?page=" in path:
                self.pull_pages += 1
                if self.pull_pages == 1:
                    return self.merged[:25], ('<https://api.github.com/repos/o/r/pulls?page=2>; '
                                              'rel="next"')
                return self.merged[25:], ""
            match = re.search(r"/pulls/(\d+)/files", path)
            if match:
                self.file_calls += 1
                return [{"filename": f"src/f{n}.py" if n else "src/a.py"} for n in range(100)], ""
            raise AssertionError(path)

        def get(self, path):
            match = re.search(r"/issues/(\d+)$", path)
            if match:
                number = int(match.group(1))
                return {"title": f"Issue {number}", "state": "open",
                        "body": "z" * 5000 if number == 5 else f"body {number}"}
            raise AssertionError(path)

    def test_merged_context_is_bounded_and_overlap_is_marked(self):
        gh = self.GH()
        pr = {"body": "\n".join(["Closes #1", "Fixes #2", "Part of #3", "refs #4", "resolve #5",
                                 "fixes #6", "closes #7"])}
        files = [{"filename": "src/a.py"}]
        ctx = rp.relevance_context(gh, pr, files, SINCE)
        self.assertEqual(gh.pull_pages, 2)  # read until the listing ends
        self.assertEqual(len(ctx["merged"]), rp.MAX_MERGED_PRS)
        self.assertEqual(gh.file_calls, rp.MAX_MERGED_FILE_CALLS)
        self.assertTrue(all(len(p["paths"]) <= rp.MAX_MERGED_PATHS for p in ctx["merged"]))
        self.assertTrue(any(item["overlaps"] and item["path"] == "src/a.py"
                            for item in ctx["merged"][0]["paths"]))
        self.assertEqual([i["number"] for i in ctx["issues"]], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(ctx["merged_total"], 45)
        self.assertTrue(ctx["complete"])
        self.assertTrue(all(len(i["body"]) <= rp.MAX_ISSUE_BODY for i in ctx["issues"]))

        bundle = rp.build_bundle(
            {"title": "t", "body": "", "base": {"ref": "main"}, "head": {"sha": SHA}},
            [{"filename": "src/a.py", "status": "modified", "_rendered": ["     1 + x"]}],
            {}, [], relevance=ctx)
        self.assertIn("## Relevance context", bundle)
        self.assertIn("* src/a.py", bundle)
        self.assertIn(f"PRs merged into main since the checkpoint: 45 (the newest "
                      f"{rp.MAX_MERGED_PRS} listed)", bundle)
        self.assertIn("### #5 Issue 5 (state: open)", bundle)

    def test_the_listing_is_read_back_to_the_checkpoint_or_marked_incomplete(self):
        # F10: a merge past the second page is still seen; past the page cap it is incomplete.
        class Endless(self.GH):
            def request(self, method, path, body=None, **kw):
                if "pulls?" in path:
                    self.pull_pages += 1
                    row = {"number": self.pull_pages, "title": "t", "merged_at": None,
                           "updated_at": "2026-10-20T00:00:00Z"}
                    return [row], '<https://api.github.com/repos/o/r/pulls?page=9>; rel="next"'
                return super().request(method, path, body, **kw)

        gh = Endless()
        ctx = rp.relevance_context(gh, {"body": ""}, [], SINCE)
        self.assertEqual(gh.pull_pages, rp.MAX_CLOSED_PAGES)
        self.assertFalse(ctx["complete"])

        class Old(self.GH):
            def request(self, method, path, body=None, **kw):
                if "pulls?" in path:
                    self.pull_pages += 1
                    row = {"number": 1, "title": "t", "merged_at": None,
                           "updated_at": "2026-09-01T00:00:00Z"}
                    return [row], '<https://api.github.com/repos/o/r/pulls?page=9>; rel="next"'
                return super().request(method, path, body, **kw)

        gh = Old()
        ctx = rp.relevance_context(gh, {"body": ""}, [], SINCE)
        self.assertEqual(gh.pull_pages, 1)  # the page predates the checkpoint: nothing older
        self.assertTrue(ctx["complete"])

    def test_issues_follow_the_gates_links_and_declared_dependencies(self):
        # F9: the reviewer reads the Issues the gate judged: qualified links and dependencies.
        bodies = {1: "Depends on: #8, #9", 8: "Blocked by: #10", 9: "", 10: "",
                  11: "Parent: other/repo#3"}

        class Linked(self.GH):
            def get(self, path):
                number = int(re.search(r"/issues/(\d+)$", path).group(1))
                return {"title": f"Issue {number}", "state": "open", "body": bodies[number]}

        ctx = rp.relevance_context(Linked(), {"body": "Closes o/r#1. Part of other/repo#2"}, [],
                                   SINCE)
        self.assertEqual([i["number"] for i in ctx["issues"]], [1, 8, 9, 10])
        # The Issue metadata the gate watches (labels, milestone, assignees) reaches the model.
        bundle = "\n".join(rp.relevance_section(
            {**ctx, "issues": [{**ctx["issues"][0], "labels": ["type/bug"], "milestone": "M3",
                                "assignees": ["dev"]}]}, "B", "E"))
        self.assertIn("labels: type/bug; milestone: M3; assignees: dev", bundle)
        self.assertTrue(ctx["complete"])
        ctx = rp.relevance_context(Linked(), {"body": "Refs #11"}, [], SINCE)
        self.assertFalse(ctx["complete"])  # an external dependency the gate cannot verify

    def test_a_failed_read_marks_the_context_incomplete(self):
        # F4: a `current` verdict on partial evidence must not attest (review_pr downgrades it).
        gh = self.GH()
        self.assertTrue(rp.relevance_context(gh, {"body": "Closes #1"}, [], SINCE)["complete"])

        class Failing(self.GH):
            def get(self, path):
                raise rp.ReviewError("rate limited")

        ctx = rp.relevance_context(Failing(), {"body": "Closes #1"}, [], SINCE)
        self.assertFalse(ctx["complete"])
        self.assertEqual(ctx["issues"], [])

class E2E(unittest.TestCase):
    """A request comment makes review_pr post again for an already-reviewed head."""

    class GH:
        repo = "o/r"

        def __init__(self):
            self.head = SHA
            self.reviews = []
            self.comments = []

        def request(self, method, path, body=None, **kw):
            if method == "POST" and path.endswith("/reviews"):
                review = dict(body, id=len(self.reviews) + 1,
                              user={"login": "github-actions[bot]", "type": "Bot"},
                              submitted_at="2026-10-10T00:00:00Z" if not self.reviews
                              else "2026-10-12T00:00:00Z")
                self.reviews.append(review)
                return review, ""
            if path == "/graphql":
                return {"data": {"repository": {"pullRequest": {"reviewThreads": {
                    "pageInfo": {"hasNextPage": False}, "nodes": []}}}}}, ""
            return self.get(path), ""

        def get(self, path):
            if re.search(r"/pulls/\d+$", path):
                return {"state": "open", "title": "t", "body": "",
                        "base": {"ref": "main"}, "head": {"sha": self.head},
                        "created_at": "2026-09-01T00:00:00Z"}
            if path.startswith("/repos/o/r/pulls?"):
                return []
            raise AssertionError(path)

        def paginate(self, path, limit=3000):
            if path.endswith("/reviews"):
                return list(self.reviews)
            if path.endswith("/files"):
                return [{"filename": "src/a.py", "status": "modified",
                         "patch": "@@ -1,1 +1,2 @@\n a\n+b", "changes": 2}]
            if "/issues/" in path and "/comments" in path:
                return list(self.comments)
            raise AssertionError(path)

        def file_at(self, path, ref):
            return None

    def setUp(self):
        self.saved = (rp.run_opencode, rp.preflight_llm, rp._deadline, rp.SLOTS)
        rp.preflight_llm = lambda url: None
        rp._deadline = rp.time.monotonic() + 1000
        rp.SLOTS = 0

        def reply(bundle, home, model, timeout):
            return '{"summary": "s", "findings": [], "relevance": {"verdict": "current"}}'

        rp.run_opencode = reply

    def tearDown(self):
        rp.run_opencode, rp.preflight_llm, rp._deadline, rp.SLOTS = self.saved

    def comment(self, author, created, sha=SHA):
        return {"user": {"login": author}, "created_at": created,
                "body": f"<!-- opencode-relevance:request sha={sha} since={SINCE} -->"}

    def test_newer_trusted_request_posts_a_second_review(self):
        gh = self.GH()
        rp.review_pr(gh, 7, False, Path("."), "m", "u")
        self.assertEqual(len(gh.reviews), 1)
        self.assertEqual(rp.RELEVANCE_RE.findall(gh.reviews[0]["body"]),
                         [("current", "2026-09-01T00:00:00Z")])

        gh.comments = [self.comment("mallory", "2026-10-12T00:00:00Z"),
                       self.comment("github-actions[bot]", "2026-10-09T00:00:00Z")]
        rp.review_pr(gh, 7, False, Path("."), "m", "u")
        self.assertEqual(len(gh.reviews), 1)  # untrusted, and the trusted one is older

        gh.comments = [self.comment("github-actions[bot]", "2026-10-11T00:00:00Z")]
        rp.review_pr(gh, 7, False, Path("."), "m", "u")
        self.assertEqual(len(gh.reviews), 2)
        self.assertEqual(rp.RELEVANCE_RE.findall(gh.reviews[-1]["body"]),
                         [("current", SINCE)])

    def test_a_binary_only_pr_is_judged_on_its_metadata(self):
        # #1419: a PDF-only PR got no verdict, so merge-gate stayed pending with nothing to push.
        gh = self.GH()
        bundles = []
        rp.run_opencode = lambda bundle, *a: bundles.append(bundle) or (
            '{"summary": "s", "findings": [], "relevance": {"verdict": "current"}}')
        gh.paginate = lambda path, limit=3000: (
            [{"filename": "docs/deck.pdf", "status": "added", "changes": 0}]
            if path.endswith("/files") else [])
        rp.review_pr(gh, 7, False, Path("."), "m", "u")
        self.assertEqual(len(bundles), 1)
        self.assertIn("docs/deck.pdf (added, no textual diff)", bundles[0])
        body = gh.reviews[0]["body"]
        self.assertEqual([line for line in body.splitlines() if line.strip()][1],
                         rp.verdict_line([]))
        self.assertEqual(rp.RELEVANCE_RE.findall(body), [("current", "2026-09-01T00:00:00Z")])

    def test_text_left_out_for_size_still_gets_no_verdict(self):
        gh = self.GH()
        saved = rp.BATCH_TOKENS
        rp.BATCH_TOKENS = 10
        rp.run_opencode = lambda *a: self.fail("nothing reviewable was sent to the model")
        gh.paginate = lambda path, limit=3000: (
            [{"filename": "docs/deck.pdf", "status": "added", "changes": 0},
             {"filename": "src/a.py", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"}]
            if path.endswith("/files") else [])
        try:
            rp.review_pr(gh, 7, False, Path("."), "m", "u")
        finally:
            rp.BATCH_TOKENS = saved
        lines = [line for line in gh.reviews[0]["body"].splitlines() if line.strip()]
        self.assertFalse(lines[1].startswith("**Verdict:"))

    def test_a_text_diff_github_would_not_inline_gets_no_verdict(self):
        # F1: the files API omits `patch` for an oversized text diff too; `changes` tells them apart.
        gh = self.GH()
        rp.run_opencode = lambda *a: self.fail("nothing reviewable was sent to the model")
        gh.paginate = lambda path, limit=3000: (
            [{"filename": "docs/deck.pdf", "status": "added", "changes": 0},
             {"filename": "uv.lock", "status": "modified", "changes": 40000}]
            if path.endswith("/files") else [])
        rp.review_pr(gh, 7, False, Path("."), "m", "u")
        lines = [line for line in gh.reviews[0]["body"].splitlines() if line.strip()]
        self.assertFalse(lines[1].startswith("**Verdict:"))


if __name__ == "__main__":
    unittest.main()
