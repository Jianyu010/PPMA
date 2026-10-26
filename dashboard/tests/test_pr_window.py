"""The 30-day PR window is counted by the search API, not by the newest closed page.

``/pulls?state=closed`` pages by *update* time, so on a busy repository its first page only
reaches back a day and under-counted merges (#807 board review). ``total_count`` is the number,
the sampled items only feed the merge-time medians.
"""
from datetime import datetime, timezone
import unittest

from gsb.collectors import Context, _slim_pr, collect_prs, summarize_prs
from gsb.config import Config
from gsb.github import GitHubError

REPO = 'o/r'
NOW = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
RULES = None


def raw_pr(number, *, merged_at=None, closed_at=None, created_at='2026-10-20T00:00:00Z', author='dev', title=None):
    return {
        'number': number, 'title': title or f'PR {number}', 'html_url': f'https://github.com/{REPO}/pull/{number}',
        'state': 'closed' if (merged_at or closed_at) else 'open', 'draft': False,
        'user': {'login': author}, 'labels': [], 'assignees': [], 'requested_reviewers': [],
        'base': {'ref': 'main'}, 'head': {'ref': 'feat', 'sha': 'a' * 40, 'repo': {'full_name': REPO}},
        'created_at': created_at, 'updated_at': created_at, 'merged_at': merged_at,
        'closed_at': closed_at or merged_at, 'comments': 0, 'body': '',
    }


def search_hit(number, merged_at, *, created_at='2026-10-20T00:00:00Z', author='dev'):
    return {
        'number': number, 'title': f'PR {number}', 'html_url': f'https://github.com/{REPO}/pull/{number}',
        'state': 'closed', 'user': {'login': author}, 'labels': [], 'assignees': [],
        'created_at': created_at, 'updated_at': merged_at, 'closed_at': merged_at, 'comments': 0, 'body': '',
        'pull_request': {'merged_at': merged_at, 'html_url': f'https://github.com/{REPO}/pull/{number}'},
    }


class GH:
    """Answers the open/closed list endpoints and the two search windows."""

    def __init__(self, *, merged_total=512, merged_items=(), unmerged_total=7, fail_search=False,
                 open_prs=(), closed_prs=()):
        self.merged_total = merged_total
        self.merged_items = list(merged_items)
        self.unmerged_total = unmerged_total
        self.fail_search = fail_search
        self.open_prs = list(open_prs)
        self.closed_prs = list(closed_prs)

    def get(self, path, params=None):
        if path != '/search/issues':
            raise AssertionError(path)
        if self.fail_search:
            raise GitHubError('search unavailable', kind='server')
        merged = 'is:merged' in params['q']
        return {'total_count': self.merged_total if merged else self.unmerged_total,
                'incomplete_results': False,
                'items': [] if not merged else self.merged_items[:(params.get('per_page') or 100)]}

    def paginate(self, path, params=None, *, max_pages=1, key=None):
        if path.endswith('/pulls'):
            return self.open_prs if params['state'] == 'open' else self.closed_prs
        if path == '/search/issues':
            return [] if 'is:unmerged' in params['q'] else self.merged_items
        raise AssertionError(path)

    def graphql(self, query, variables):
        raise GitHubError('graphql off', kind='error')


def collect(gh):
    return collect_prs(Context(gh=gh, cfg=Config(repo=REPO), now=NOW, repo_meta={'default_branch': 'main'},
                               rules=RULES, lane_runs=[]))


class SearchWindowTests(unittest.TestCase):
    def test_window_total_comes_from_search_not_from_the_page(self):
        items = [search_hit(3, '2026-10-25T00:00:00Z'), search_hit(2, '2026-10-24T00:00:00Z')]
        prs = collect(GH(merged_total=512, merged_items=items,
                         closed_prs=[raw_pr(3, merged_at='2026-10-25T00:00:00Z')]))
        self.assertEqual(prs['merged_30d'], 512)
        self.assertEqual(prs['closed_unmerged_30d'], 7)
        self.assertEqual(prs['merged_30d_sample'], 2)
        # total_count is the whole window, not a sample: only a truncated search is a lower bound.
        self.assertFalse(prs['merged_30d_incomplete'])
        self.assertEqual([p['number'] for p in prs['recent_merged']], [3, 2])
        # The overlap with the closed page keeps that row (it has the richer review data).
        self.assertIn('review_decision', prs['recent_merged'][0])

    def test_complete_sample_is_not_flagged_incomplete(self):
        items = [search_hit(1, '2026-10-25T00:00:00Z')]
        prs = collect(GH(merged_total=1, merged_items=items))
        self.assertFalse(prs['merged_30d_incomplete'])
        self.assertEqual(prs['median_time_to_merge_h'], prs['recent_merged'][0]['time_to_merge_h'])

    def test_search_failure_falls_back_to_the_closed_page(self):
        prs = collect(GH(fail_search=True, closed_prs=[
            raw_pr(1, merged_at='2026-10-25T00:00:00Z'),
            raw_pr(2, closed_at='2026-10-24T00:00:00Z'),
        ]))
        self.assertEqual(prs['merged_30d'], 1)
        self.assertEqual(prs['closed_unmerged_30d'], 1)
        self.assertFalse(prs['merged_30d_incomplete'])
        self.assertTrue(any(n['key'] == 'search:prs' for n in prs['notes']))


class SummarizeTests(unittest.TestCase):
    def test_without_a_window_it_counts_the_page_as_before(self):
        closed = [_slim_pr(raw_pr(1, merged_at='2026-10-25T00:00:00Z'), NOW),
                  _slim_pr(raw_pr(2, merged_at='2026-08-02T00:00:00Z', created_at='2026-07-01T00:00:00Z'), NOW)]
        out = summarize_prs([], closed, Config(repo=REPO), NOW)
        self.assertEqual(out['merged_30d'], 1)
        self.assertEqual(out['merged_30d_sample'], 2)  # both page rows feed the median
        self.assertEqual(len(out['recent_merged']), 2)


if __name__ == '__main__':
    unittest.main()
