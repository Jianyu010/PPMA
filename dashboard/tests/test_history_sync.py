"""Reading the repository's history (#1468): one full walk, then the days since the last one."""
from datetime import date, datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from gsb import daily_history, history_sync
from gsb.github import GitHubError

NOW = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
PAGE = 2


def stamp(days_ago, hour=1):
    moment = (NOW - timedelta(days=days_ago)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return moment.strftime('%Y-%m-%dT%H:%M:%SZ')


def run(ident, days_ago, event='push'):
    return {'id': ident, 'name': 'CI', 'event': event, 'status': 'completed', 'conclusion': 'success',
            'created_at': stamp(days_ago), 'head_branch': 'main', 'run_attempt': 1}


def issue(number, days_ago, *, pull_request=False):
    row = {'number': number, 'created_at': stamp(days_ago), 'closed_at': None}
    if pull_request:
        row['pull_request'] = {'url': 'https://example.invalid/pulls/%d' % number}
    return row


class FakeGH:
    """Serves the three lists page by page; an entry that is an exception is raised.

    ``failures`` holds errors raised before anything is served, in order.
    """

    def __init__(self, runs=(), pulls=(), issues=()):
        self.pages = {'runs': list(runs), 'pulls': list(pulls), 'issues': list(issues)}
        self.calls = []
        self.failures = []

    def get(self, path, params=None):
        kind = path.rsplit('/', 1)[-1]
        page = (params or {}).get('page', 1)
        self.calls.append((kind, page, dict(params or {})))
        if self.failures:
            raise self.failures.pop(0)
        pages = self.pages.get(kind, [])
        rows = pages[page - 1] if page <= len(pages) else []
        if isinstance(rows, Exception):
            raise rows
        return {'workflow_runs': rows} if kind == 'runs' else rows


def sync_with(gh, store=None, **kwargs):
    store = store if store is not None else daily_history.empty()
    return history_sync.sync(gh, 'o/r', store, now=NOW, **kwargs), store


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.page = history_sync.PAGE
        history_sync.PAGE = PAGE

    def tearDown(self):
        history_sync.PAGE = self.page

    def test_a_full_read_walks_to_the_end_and_freezes_through_yesterday(self):
        gh = FakeGH(runs=[[run(1, 0), run(2, 1)], [run(3, 2)]])
        summary, store = sync_with(gh, full=True)
        self.assertEqual(summary['runs'], 3)
        self.assertTrue(summary['complete'])
        self.assertTrue(store['backfilled'])
        # Today is not frozen: only a finished day is complete.
        self.assertNotIn('2026-10-26', store['runs'])
        self.assertEqual(store['final_through'], '2026-10-25')
        self.assertEqual(sorted(store['runs']), ['2026-10-24', '2026-10-25'])

    def test_an_incremental_read_stops_at_what_the_store_holds(self):
        # The store already reaches back past the displayed window, so the read only has to
        # cover the days since its frontier.
        store = daily_history.empty()
        daily_history.freeze(store, [run(9, 1), run(8, 2), run(7, 35)], through=date(2026, 10, 25),
                             zone=history_sync.DISPLAY_ZONE)
        gh = FakeGH(runs=[[run(1, 0), run(2, 1)], [run(3, 2), run(4, 3)]])
        summary, store = sync_with(gh, store)
        self.assertEqual([call[:2] for call in gh.calls if call[0] == 'runs'], [('runs', 1), ('runs', 2)])
        self.assertTrue(summary['complete'])
        # The day the store already holds is recounted from this read, not added to it.
        self.assertEqual(store['runs']['2026-10-25']['main']['success'], 1)
        self.assertTrue(store['backfilled'] is False)

    def test_a_fresh_store_stops_at_the_displayed_window(self):
        # The window start is 30 days back; this page already reaches past it, so the
        # walk ends after one request instead of reading the whole list.
        gh = FakeGH(runs=[[run(1, 1), run(2, 35)]])
        _, store = sync_with(gh)
        self.assertEqual([call[:2] for call in gh.calls if call[0] == 'runs'], [('runs', 1)])
        self.assertFalse(store['backfilled'])

    def test_a_refused_page_keeps_what_was_read_and_reports_the_shortfall(self):
        gh = FakeGH(runs=[[run(1, 0), run(2, 1)], GitHubError('boom')],
                    pulls=[[issue(7, 2)]], issues=[[issue(5, 2)]])
        summary, store = sync_with(gh, full=True)
        self.assertFalse(summary['complete'])
        self.assertFalse(store['backfilled'])
        # The page ended inside 10-25, so no day below it was read whole: nothing is frozen
        # and there is no day to name.
        self.assertIsNone(summary['through'])
        self.assertEqual(store['runs'], {})
        # Pull requests and issues are read on their own, so a refused run page does not cost them.
        self.assertEqual(sorted(store['items']['prs']), ['7'])
        self.assertEqual(sorted(store['items']['issues']), ['5'])

    def test_the_page_cap_never_freezes_a_partly_read_day(self):
        gh = FakeGH(runs=[[run(1, 0), run(2, 1)], [run(3, 2), run(4, 3)]])
        summary, store = sync_with(gh, full=True, run_pages=1)
        self.assertFalse(summary['complete'])
        self.assertIsNone(summary['through'])
        self.assertEqual(store['runs'], {})

    def test_a_page_that_stops_inside_a_day_never_shrinks_a_stored_day(self):
        # 10-24 was stored whole by an earlier read; this page holds only its tail. The day
        # keeps its stored count, while the days this read covered whole are recounted.
        store = daily_history.empty()
        daily_history.freeze(store, [run(9, 1), run(8, 2), run(7, 2), run(6, 2), run(5, 35)],
                             through=date(2026, 10, 25), zone=history_sync.DISPLAY_ZONE)
        gh = FakeGH(runs=[[run(1, 0), run(2, 1)], [run(3, 1), run(4, 2)]])
        summary, store = sync_with(gh, store)
        self.assertEqual(summary['runs_stop'], 'done')
        self.assertTrue(summary['complete'])
        self.assertEqual(store['runs']['2026-10-24']['main']['success'], 3)
        self.assertEqual(store['runs']['2026-10-25']['main']['success'], 2)

    def test_a_read_that_stopped_above_the_frontier_keeps_the_gap_open(self):
        # The page budget ran out above the stored frontier: the days this read covered are
        # kept, but the frontier stays where it was so the next read fills the gap.
        store = daily_history.empty()
        daily_history.freeze(store, [run(9, 6)], through=date(2026, 10, 20), zone=history_sync.DISPLAY_ZONE)
        gh = FakeGH(runs=[[run(1, 1), run(2, 2)]])
        summary, store = sync_with(gh, store, run_pages=1)
        self.assertFalse(summary['complete'])
        self.assertEqual(summary['through'], '2026-10-25')
        self.assertEqual(store['final_through'], '2026-10-20')
        self.assertEqual(sorted(store['runs']), ['2026-10-20', '2026-10-25'])

    def test_a_first_read_that_stopped_early_keeps_walking_to_the_window_start(self):
        # The page budget ran out on a fresh store: the read covered the newest days only,
        # yet the frontier moved to yesterday. The next read must still walk past that
        # frontier down to the window start, or the older window is never read at all.
        gh = FakeGH(runs=[[run(1, 1), run(2, 2)]])
        summary, store = sync_with(gh, run_pages=1)
        self.assertEqual(summary['runs_stop'], 'pages')
        self.assertEqual(store['final_through'], '2026-10-25')
        self.assertEqual(store['first_day'], '2026-10-25')
        gh = FakeGH(runs=[[run(3, 3), run(4, 4)], [run(5, 5)]])
        _, store = sync_with(gh, store)
        # A read that stopped at the frontier would have asked for page 1 only.
        self.assertEqual([call[:2] for call in gh.calls if call[0] == 'runs'], [('runs', 1), ('runs', 2)])
        self.assertEqual(store['first_day'], '2026-10-21')
        self.assertEqual(sorted(store['runs']), ['2026-10-21', '2026-10-22', '2026-10-23', '2026-10-25'])

    def test_a_store_that_reached_the_window_start_stops_at_the_frontier(self):
        # first_day sits on the window floor, so there is nothing left to walk down to: the
        # read stops where the frontier is instead of re-paging the whole window every time.
        store = daily_history.empty()
        store['first_day'] = '2026-09-26'
        store['final_through'] = '2026-10-25'
        gh = FakeGH(runs=[[run(1, 0), run(2, 1)], [run(3, 2), run(4, 3)], [run(5, 4), run(6, 5)]])
        summary, store = sync_with(gh, store)
        self.assertEqual(summary['runs_stop'], 'done')
        self.assertEqual([call[1] for call in gh.calls if call[0] == 'runs'], [1, 2])

    def test_a_repository_younger_than_the_window_stops_trying_to_fill_it(self):
        # The run list ended above the window floor because the repository is younger than
        # the window: nothing older exists, so later collections stop at the frontier too
        # instead of walking the whole list again on every collection.
        gh = FakeGH(runs=[[run(1, 0), run(2, 1)], [run(3, 2)]])
        summary, store = sync_with(gh)
        self.assertEqual(summary['runs_stop'], 'end')
        self.assertTrue(store['runs_exhausted'])
        self.assertEqual(store['first_day'], '2026-10-24')
        gh = FakeGH(runs=[[run(4, 0), run(5, 1)], [run(6, 2), run(7, 3)], [run(8, 4), run(9, 5)]])
        summary, store = sync_with(gh, store)
        self.assertEqual(summary['runs_stop'], 'done')
        self.assertEqual([call[1] for call in gh.calls if call[0] == 'runs'], [1, 2])

    def test_a_short_item_read_never_reports_the_history_complete(self):
        # The run history finished, but a refused pulls page leaves the trend cards short:
        # the read is not complete and the backfill flag must not be set.
        gh = FakeGH(runs=[[run(1, 1)]], pulls=[GitHubError('boom')], issues=[[issue(5, 2)]])
        summary, store = sync_with(gh, full=True)
        self.assertEqual(summary['runs_stop'], 'end')
        self.assertEqual(summary['prs_stop'], 'error')
        self.assertFalse(summary['complete'])
        self.assertFalse(store['backfilled'])

    def test_a_short_issue_read_never_reports_the_history_complete(self):
        gh = FakeGH(runs=[[run(1, 1)]], pulls=[[issue(7, 2)]], issues=[GitHubError('boom')])
        summary, store = sync_with(gh, full=True)
        self.assertEqual(summary['runs_stop'], 'end')
        self.assertEqual(summary['issues_stop'], 'error')
        self.assertFalse(summary['complete'])
        self.assertFalse(store['backfilled'])

    def test_finished_item_lists_mark_the_trends_complete_even_when_runs_page_on(self):
        # PPMA fans out thousands of runs a day: the run walk can stop at the page budget for
        # many collections while the pull and issue lists already reached their end, and the
        # trend cards draw only those rows.
        gh = FakeGH(runs=[[run(1, 0), run(2, 1)], [run(3, 2)]], pulls=[[issue(7, 2)]], issues=[[issue(5, 2)]])
        summary, store = sync_with(gh, full=True, run_pages=1)
        self.assertEqual(summary['runs_stop'], 'pages')
        self.assertFalse(summary['complete'])
        self.assertFalse(store['backfilled'])
        self.assertTrue(store['items_complete'])
        self.assertTrue(daily_history.trend(store, 'prs', '2026-10-25')['complete'])

    def test_pull_requests_and_issues_are_stored_apart(self):
        gh = FakeGH(runs=[[run(1, 1)]], pulls=[[issue(7, 2), issue(8, 3)]],
                    issues=[[issue(5, 2), issue(6, 1, pull_request=True)]])
        summary, store = sync_with(gh, full=True)
        self.assertEqual(summary['prs'], 2)
        self.assertEqual(summary['issues'], 1)
        self.assertEqual(sorted(store['items']['prs']), ['7', '8'])
        self.assertEqual(sorted(store['items']['issues']), ['5'])

    def test_a_flaky_page_is_retried_instead_of_ending_the_list(self):
        gh = FakeGH(runs=[[run(1, 0), run(2, 1)], [run(3, 2)]])
        gh.failures = [GitHubError('handshake', kind='network')]
        with patch.object(history_sync, 'sleep') as sleep:
            summary, store = sync_with(gh, full=True)
        sleep.assert_called_once()
        self.assertEqual(summary['runs'], 3)
        self.assertEqual(summary['runs_stop'], 'end')
        self.assertTrue(summary['complete'])

    def test_a_refused_request_is_not_retried(self):
        gh = FakeGH(runs=[[run(1, 0)]])
        gh.failures = [GitHubError('not found', kind='not_found')]
        summary, _ = sync_with(gh, full=True)
        self.assertEqual(summary['runs'], 0)
        self.assertEqual(summary['runs_stop'], 'not_found')
        self.assertFalse(summary['complete'])
        self.assertEqual([call[:2] for call in gh.calls if call[0] == 'runs'], [('runs', 1)])

    def test_an_incremental_item_read_asks_only_for_recent_changes(self):
        store = daily_history.empty()
        store['synced'] = {'prs': stamp(1), 'issues': stamp(2)}
        gh = FakeGH(runs=[[run(1, 1)]], pulls=[[issue(7, 2)]], issues=[[issue(5, 2)]])
        sync_with(gh, store)
        self.assertIn(('issues', 1, {'state': 'all', 'sort': 'updated', 'direction': 'desc', 'since': stamp(2),
                                     'per_page': PAGE, 'page': 1}),
                      [call for call in gh.calls if call[0] == 'issues'])


if __name__ == '__main__':
    unittest.main()
