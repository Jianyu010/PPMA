"""The release windows the board reads (#1896).

A nightly publishes a prerelease every night, so a page of the newest releases can hold no stable
one; the window then keeps the newest stable release besides it, or the board owes a release every
night and names none. The ops card, which shows its own page of 20, asks for the newest stable
release when that page holds none — GitHub's latest, then one wider page, since a contracts
release can be *Latest* — rather than calling the newest nightly or contracts release *latest*.
"""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from gsb.collectors import Context, _ops_releases
from gsb.config import Config
from gsb.github import GitHubError
from gsb.incremental_project import release_window
from gsb.project import collect_releases

NOW = datetime(2026, 10, 28, tzinfo=timezone.utc)


def release(tag, published, *, prerelease=False, draft=False, assets=()):
    return {"tag_name": tag, "name": tag, "prerelease": prerelease, "draft": draft,
            "published_at": published, "assets": list(assets),
            "html_url": f"https://github.com/example/repo/releases/{tag}"}


def nightlies(count, *, start=28):
    return [release(f"ppma-v0.1.{start - n}", f"2026-10-{start - n:02d}T18:00:00Z", prerelease=True)
            for n in range(count)]


STABLE = release("ppma-v0.1.0", "2026-10-09T09:00:00Z",
                 assets=[{"name": "ppma-connectors.tar.gz", "download_count": 5, "size": 10}])
CONTRACTS = release("contracts-v0.7.0", "2026-10-26T16:05:00Z")


class GH:
    def __init__(self, page, *, wider=None, fail_wider=False):
        self.page, self.wider, self.fail_wider = page, wider, fail_wider
        self.calls = []

    def get(self, path, params=None):
        if path.endswith("/releases"):
            per_page = (params or {}).get("per_page")
            self.calls.append(per_page)
            if per_page != 15:
                if self.fail_wider:
                    raise GitHubError("boom")
                return self.wider or []
            return self.page
        if "/commits/" in path:
            return {"sha": path.rsplit("/", 1)[-1] + "-sha"}
        raise AssertionError(path)


class History:
    """The part of ``gsb.history.History`` ``release_window`` reads: newest first, a predicate."""

    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def select(self, kind, predicate=lambda row: True, limit=None):
        self.calls.append(limit)
        found = [row for row in self.rows if predicate(row)]
        return found if limit is None else found[:limit]


class ReleaseWindowTests(unittest.TestCase):
    def test_a_nightly_a_night_does_not_push_the_stable_release_out(self):
        gh = GH(nightlies(15), wider=nightlies(15) + [STABLE])
        tags = [item["tag"] for item in collect_releases(gh, "example/repo")]
        self.assertEqual(tags[-1], "ppma-v0.1.0")
        self.assertEqual(len(tags), 16)
        self.assertEqual(gh.calls, [15, 100])

    def test_a_stable_release_in_the_page_costs_no_second_read(self):
        gh = GH([STABLE] + nightlies(14))
        self.assertIn("ppma-v0.1.0", [item["tag"] for item in collect_releases(gh, "example/repo")])
        self.assertEqual(gh.calls, [15])

    def test_an_unreadable_wider_page_keeps_the_window(self):
        gh = GH(nightlies(15), fail_wider=True)
        self.assertEqual(len(collect_releases(gh, "example/repo")), 15)

    def test_drafts_are_never_collected(self):
        gh = GH([release("ppma-v0.1.9", "2026-10-27T18:00:00Z", prerelease=True, draft=True)])
        self.assertEqual(collect_releases(gh, "example/repo"), [])

    def test_the_incremental_window_keeps_the_newest_stable_too(self):
        rows = [{"tag": f"ppma-v0.1.{28 - n}", "prerelease": True} for n in range(30)]
        rows.append({"tag": "ppma-v0.1.0", "prerelease": False})
        tags = [row["tag"] for row in release_window(History(rows))]
        self.assertEqual(tags[-1], "ppma-v0.1.0")
        self.assertEqual(len(tags), 31)

    def test_the_incremental_window_in_a_window_with_a_stable_reads_once(self):
        history = History([{"tag": "ppma-v0.2.0", "prerelease": False}]
                          + [{"tag": f"ppma-v0.1.{n}", "prerelease": True} for n in range(1, 4)])
        release_window(history)
        self.assertEqual(history.calls, [30])


class Ops:
    """The part of ``gsb.github.GitHub`` the ops releases block reads."""

    def __init__(self, page, *, latest=STABLE, wider=None, fail_latest=False, fail_wider=False):
        self.page, self.latest, self.wider = page, latest, wider
        self.fail_latest, self.fail_wider = fail_latest, fail_wider
        self.pages, self.gets = [], []

    def paginate(self, path, params=None, max_pages=1):
        self.pages.append(path)
        return self.page if path.endswith("/releases") else []

    def get(self, path, params=None):
        self.gets.append(path)
        if path.endswith("/releases/latest"):
            if self.fail_latest:
                raise GitHubError("boom")
            return self.latest
        if path.endswith("/releases"):
            if self.fail_wider:
                raise GitHubError("boom")
            return self.wider or []
        if "/compare/" in path:
            return {"total_commits": 7, "html_url": "https://github.com/example/repo/compare/x"}
        raise AssertionError(path)


def ops(gh):
    return Context(gh, Config(repo="example/repo"), NOW)


class OpsReleaseTests(unittest.TestCase):
    def test_a_page_of_nightlies_still_names_the_newest_stable_latest(self):
        gh = Ops(nightlies(20))
        doc = _ops_releases(ops(gh), [])
        self.assertEqual(doc["latest"]["tag"], "ppma-v0.1.0")
        self.assertIn("/repos/example/repo/releases/latest", gh.gets)
        self.assertIn("/repos/example/repo/compare/ppma-v0.1.0...main", gh.gets)
        self.assertEqual(doc["unreleased"]["commits"], 7)
        self.assertEqual(doc["total_downloads"], 5)  # the stable release's assets, off the page

    def test_a_page_that_holds_a_stable_release_reads_no_latest(self):
        gh = Ops([STABLE] + nightlies(19))
        doc = _ops_releases(ops(gh), [])
        self.assertEqual(doc["latest"]["tag"], "ppma-v0.1.0")
        self.assertEqual(gh.gets, ["/repos/example/repo/compare/ppma-v0.1.0...main"])

    def test_the_cadence_is_the_stable_releases_own_interval(self):
        newer = release("ppma-v0.2.0", "2026-10-23T09:00:00Z")
        doc = _ops_releases(ops(Ops([newer, STABLE] + nightlies(18))), [])
        self.assertEqual(doc["cadence_days"], 14.0)

    def test_one_stable_release_in_the_window_makes_no_cadence(self):
        doc = _ops_releases(ops(Ops(nightlies(20))), [])  # the stable one is off the page
        self.assertIsNone(doc["cadence_days"])

    def test_a_contracts_release_is_never_mistaken_for_the_stable_release(self):
        gh = Ops(nightlies(20), latest=CONTRACTS, wider=nightlies(20) + [CONTRACTS, STABLE])
        doc = _ops_releases(ops(gh), [])
        self.assertEqual(doc["latest"]["tag"], "ppma-v0.1.0")
        self.assertIn("/repos/example/repo/releases", gh.gets)

    def test_when_no_stable_release_is_readable_the_card_names_none(self):
        gh, notes = Ops(nightlies(3), fail_latest=True, fail_wider=True), []
        doc = _ops_releases(ops(gh), notes)
        self.assertIsNone(doc["latest"])
        self.assertIsNone(doc["unreleased"])
        self.assertEqual([item["key"] for item in notes], ["latest_release"])
