"""The lane run window (#1468): every lane's own trigger is paged, not the newest runs."""
from datetime import datetime, timedelta, timezone
import unittest

from gsb.github import GitHubError
from gsb.run_window import collect

NOW = datetime(2026, 9, 24, 12, tzinfo=timezone.utc)
PAGE = 2
SLICES = (('schedule', 2), ('workflow_dispatch', 1), ('push', 1), ('merge_group', 1))


def stamp(days_ago, hour=1):
    moment = (NOW - timedelta(days=days_ago)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return moment.strftime('%Y-%m-%dT%H:%M:%SZ')


def run(ident, days_ago, event):
    return {'id': ident, 'name': 'CI', 'event': event, 'created_at': stamp(days_ago)}


class FakeGH:
    """Serves ``pages[(event, page)]``; an unset page is empty, an error is raised."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, path, params=None):
        event, page = (params or {}).get('event'), (params or {}).get('page', 1)
        self.calls.append((event, page))
        answer = self.pages.get((event, page), [])
        if isinstance(answer, Exception):
            raise answer
        return {'workflow_runs': answer}


def collect_with(pages, **kwargs):
    gh = FakeGH(pages)
    runs, coverage = collect(gh, 'o/r', NOW, slices=SLICES, page_size=PAGE, **kwargs)
    return runs, coverage, gh


class CollectTests(unittest.TestCase):
    def test_each_trigger_is_paged_and_a_short_page_ends_it(self):
        runs, _, gh = collect_with({
            ('schedule', 1): [run(1, 1, 'schedule')],
            ('workflow_dispatch', 1): [run(3, 2, 'workflow_dispatch')],
            ('push', 1): [run(4, 3, 'push')],
            (None, 1): [run(5, 0, 'pull_request')],
        })
        self.assertEqual(sorted(runs), [1, 3, 4, 5])
        # A short page means the trigger's history is exhausted: no second request.
        self.assertNotIn(('schedule', 2), gh.calls)

    def test_a_run_seen_in_two_queries_is_kept_once(self):
        runs, _, _ = collect_with({
            ('workflow_dispatch', 1): [run(7, 1, 'workflow_dispatch')],
            (None, 1): [run(7, 1, 'workflow_dispatch')],
        })
        self.assertEqual(list(runs), [7])

    def test_a_truncated_trigger_marks_only_its_lanes(self):
        # schedule reaches the window start; push and the newest page stop early.
        _, coverage, _ = collect_with({
            ('schedule', 1): [run(1, 1, 'schedule'), run(2, 2, 'schedule')],
            ('schedule', 2): [run(3, 40, 'schedule'), run(4, 41, 'schedule')],
            ('workflow_dispatch', 1): [run(5, 1, 'workflow_dispatch')],
            ('push', 1): [run(6, 1, 'push'), run(7, 2, 'push')],
            (None, 1): [run(8, 0, 'pull_request'), run(9, 0, 'pull_request')],
        })
        self.assertIsNone(coverage['daily'])
        self.assertEqual(coverage['pr'], '2026-09-24T01:00:00+00:00')
        self.assertEqual(coverage['main'], '2026-09-22T01:00:00+00:00')
        self.assertEqual(coverage['release'], '2026-09-22T01:00:00+00:00')

    def test_a_lane_is_read_only_back_to_its_shallowest_feed(self):
        # push stopped at 3 days and the manual slice at 6: the days between were read for
        # dispatches only, so the lanes must hatch them rather than call them quiet.
        _, coverage, _ = collect_with({
            ('push', 1): [run(1, 2, 'push'), run(2, 3, 'push')],
            ('workflow_dispatch', 1): [run(3, 5, 'workflow_dispatch'), run(4, 6, 'workflow_dispatch')],
            (None, 1): [run(5, 0, 'pull_request')],
        })
        self.assertEqual(coverage['main'], '2026-09-21T01:00:00+00:00')
        self.assertEqual(coverage['release'], '2026-09-21T01:00:00+00:00')
        # The schedule was never paged, so only the manual slice bounds the night's lane.
        self.assertEqual(coverage['daily'], '2026-09-18T01:00:00+00:00')

    def test_the_scheduled_layers_share_their_feeds(self):
        # Daily, weekly and bi-weekly read the same two feeds — the schedule and a manual
        # dispatch — so one read sets all three: a slot that was read and did not run is an
        # empty cell, not a gap.
        _, coverage, _ = collect_with({
            ('schedule', 1): [run(1, 1, 'schedule'), run(2, 2, 'schedule')],
            ('schedule', 2): [run(3, 40, 'schedule'), run(4, 41, 'schedule')],
        })
        self.assertEqual([coverage[key] for key in ('daily', 'weekly', 'biweekly')], [None, None, None])
        # A manual page that stopped early bounds all three, not only the night's lane.
        _, coverage, _ = collect_with({
            ('schedule', 1): [run(1, 40, 'schedule')],
            ('workflow_dispatch', 1): [run(5, 1, 'workflow_dispatch'), run(6, 2, 'workflow_dispatch')],
        })
        self.assertEqual([coverage[key] for key in ('daily', 'weekly', 'biweekly')],
                         ['2026-09-22T01:00:00+00:00'] * 3)

    def test_paging_stops_at_the_window_start(self):
        _, coverage, gh = collect_with({
            ('schedule', 1): [run(1, 1, 'schedule'), run(2, 5, 'schedule')],
            ('schedule', 2): [run(3, 40, 'schedule'), run(4, 41, 'schedule')],
            (None, 1): [run(5, 0, 'pull_request')],
        })
        self.assertIn(('schedule', 2), gh.calls)
        self.assertIsNone(coverage['daily'])

    def test_a_refused_trigger_leaves_a_gap_instead_of_failing(self):
        runs, coverage, _ = collect_with({
            ('schedule', 1): GitHubError('boom'),
            ('workflow_dispatch', 1): [run(1, 1, 'workflow_dispatch')],
            (None, 1): [run(2, 0, 'pull_request')],
        })
        self.assertEqual(sorted(runs), [1, 2])
        # A refused first page read none of the window: hatch all of it, never claim
        # the night did not run.
        self.assertEqual(coverage['daily'], NOW.isoformat())

    def test_a_truncated_manual_slice_bounds_every_lane_it_feeds(self):
        # The schedule is exhausted and push is a short page, but the dispatch page
        # stopped early, so the lanes it feeds must still hatch their older days.
        _, coverage, _ = collect_with({
            ('workflow_dispatch', 1): [run(1, 1, 'workflow_dispatch'), run(2, 2, 'workflow_dispatch')],
            ('push', 1): [run(3, 1, 'push')],
            (None, 1): [run(4, 0, 'pull_request')],
        })
        self.assertEqual(coverage['main'], '2026-09-22T01:00:00+00:00')
        self.assertEqual(coverage['daily'], '2026-09-22T01:00:00+00:00')
        self.assertEqual(coverage['release'], '2026-09-22T01:00:00+00:00')

    def test_the_push_slice_keeps_only_the_board_workflows(self):
        # A branch pushing an unrelated workflow file must not flood the main lane.
        runs, _, _ = collect_with({
            ('push', 1): [run(1, 1, 'push'), {**run(2, 1, 'push'), 'name': '.github/workflows/nightly.yml'}],
        }, patterns=('^CI$',))
        self.assertEqual(list(runs), [1])

    def test_a_path_named_startup_failure_stays_with_its_lane(self):
        # GitHub names a run by its workflow path when the file fails to parse; the
        # broken workflow must be visible, not filtered out as an unrelated push.
        broken = {**run(2, 1, 'push'), 'name': '.github/workflows/broken.yml',
                  'conclusion': 'startup_failure'}
        runs, _, _ = collect_with({
            ('push', 1): [run(1, 1, 'push'), broken],
        }, patterns=('^CI$',))
        self.assertEqual(sorted(runs), [1, 2])

    def test_the_newest_runs_are_required(self):
        with self.assertRaises(GitHubError):
            collect_with({(None, 1): GitHubError('boom')})


if __name__ == '__main__':
    unittest.main()
