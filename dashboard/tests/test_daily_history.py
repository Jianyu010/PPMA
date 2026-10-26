"""The per-day store (#1468): complete days only, idempotent item rows, trend series."""
from datetime import date, timezone
import json
from pathlib import Path
import tempfile
import unittest

from gsb import daily_history

ZONE = timezone.utc


def run(ident, created, *, conclusion='success', event='push', branch='main', name='CI', attempt=1, status='completed'):
    return {'id': ident, 'name': name, 'event': event, 'status': status, 'conclusion': conclusion,
            'created_at': created, 'head_branch': branch, 'run_attempt': attempt}


def frozen(runs, through, **kwargs):
    store = daily_history.empty()
    daily_history.freeze(store, runs, through=through, zone=ZONE, **kwargs)
    return store


class FreezeTests(unittest.TestCase):
    def test_one_day_is_bucketed_per_lane_and_outcome(self):
        store = frozen([run(1, '2026-10-20T01:00:00Z'),
                        run(2, '2026-10-20T02:00:00Z', conclusion='failure'),
                        run(3, '2026-10-20T03:00:00Z', event='merge_group', name='Gate queue')],
                       date(2026, 10, 20))
        self.assertEqual(store['runs']['2026-10-20']['main'], {'success': 1, 'failure': 1, 'cancelled': 0, 'running': 0, 'other': 0})
        self.assertEqual(store['runs']['2026-10-20']['merge_queue']['success'], 1)
        self.assertEqual(store['final_through'], '2026-10-20')

    def test_days_after_the_frozen_day_are_left_out(self):
        store = frozen([run(1, '2026-10-20T01:00:00Z'), run(2, '2026-10-22T01:00:00Z')], date(2026, 10, 21))
        self.assertEqual(list(store['runs']), ['2026-10-20'])
        self.assertEqual(store['final_through'], '2026-10-21')

    def test_the_latest_attempt_is_the_one_counted(self):
        store = frozen([run(1, '2026-10-20T01:00:00Z', conclusion='failure', attempt=1),
                        run(1, '2026-10-20T01:00:00Z', conclusion='success', attempt=2)], date(2026, 10, 20))
        self.assertEqual(store['runs']['2026-10-20']['main']['success'], 1)
        self.assertEqual(store['runs']['2026-10-20']['main']['failure'], 0)

    def test_runs_outside_the_lanes_are_not_stored(self):
        store = frozen([run(1, '2026-10-20T01:00:00Z', branch='feat/x')], date(2026, 10, 20))
        self.assertEqual(store['runs'], {})
        # The day was still read completely, so the frontier moves past it.
        self.assertEqual(store['final_through'], '2026-10-20')

    def test_a_later_read_replaces_a_day_instead_of_adding_to_it(self):
        store = frozen([run(1, '2026-10-20T01:00:00Z'), run(2, '2026-10-20T02:00:00Z')], date(2026, 10, 20))
        daily_history.freeze(store, [run(2, '2026-10-20T02:00:00Z')], through=date(2026, 10, 20), zone=ZONE)
        self.assertEqual(store['runs']['2026-10-20']['main']['success'], 1)

    def test_days_below_the_covered_start_keep_what_was_stored(self):
        # A read that started on 10-20 still carries 10-19's tail: that day was stored
        # whole by an earlier read and must not shrink to the tail's count.
        store = frozen([run(1, '2026-10-19T01:00:00Z'), run(2, '2026-10-19T02:00:00Z')], date(2026, 10, 19))
        daily_history.freeze(store, [run(1, '2026-10-19T01:00:00Z'),
                                     run(3, '2026-10-20T01:00:00Z', conclusion='failure')],
                             since=date(2026, 10, 20), through=date(2026, 10, 21), zone=ZONE)
        self.assertEqual(store['runs']['2026-10-19']['main']['success'], 2)
        self.assertEqual(store['runs']['2026-10-20']['main']['failure'], 1)
        self.assertEqual(store['final_through'], '2026-10-21')

    def test_a_read_that_stopped_above_the_frontier_leaves_the_gap(self):
        # 10-20 and 10-21 were never read: the frontier must not jump over them.
        store = frozen([run(1, '2026-10-19T01:00:00Z')], date(2026, 10, 19))
        daily_history.freeze(store, [run(2, '2026-10-22T01:00:00Z')],
                             since=date(2026, 10, 22), through=date(2026, 10, 23), zone=ZONE)
        self.assertEqual(store['final_through'], '2026-10-19')
        self.assertEqual(store['first_day'], '2026-10-19')
        self.assertIn('2026-10-22', store['runs'])

    def test_a_path_named_run_is_classified_by_its_workflow_id(self):
        # GitHub names a run after its workflow file when the file fails to parse; the
        # store has to put it in the lane the calendar puts it in.
        store = frozen([run(1, '2026-10-20T01:00:00Z'),
                        {**run(2, '2026-10-20T02:00:00Z'), 'name': '.github/workflows/quality.yml', 'workflow_id': 42},
                        {**run(3, '2026-10-20T03:00:00Z'), 'workflow_id': 42}], date(2026, 10, 20))
        self.assertEqual(store['runs']['2026-10-20']['main']['success'], 3)

    def test_the_first_day_and_frontier_never_move_backwards(self):
        store = frozen([run(1, '2026-10-20T01:00:00Z')], date(2026, 10, 20))
        daily_history.freeze(store, [run(2, '2026-10-21T01:00:00Z')], through=date(2026, 10, 21), zone=ZONE)
        daily_history.freeze(store, [run(3, '2026-10-01T01:00:00Z')], through=date(2026, 10, 19), zone=ZONE)
        self.assertEqual(store['first_day'], '2026-10-01')
        self.assertEqual(store['final_through'], '2026-10-21')

    def test_display_zone_decides_the_day(self):
        # 17:00 UTC is the next day in UTC+8.
        store = daily_history.empty()
        daily_history.freeze(store, [run(1, '2026-10-20T17:00:00Z')], through=date(2026, 10, 21))
        self.assertIn('2026-10-21', store['runs'])


class ItemTests(unittest.TestCase):
    def items(self):
        return [{'number': 1, 'created_at': '2026-10-20T01:00:00Z', 'closed_at': '2026-10-21T01:00:00Z',
                 'merged_at': '2026-10-21T01:00:00Z'},
                {'number': 2, 'created_at': '2026-10-20T02:00:00Z', 'closed_at': None, 'merged_at': None}]

    def test_rows_keep_the_days_of_each_transition(self):
        store = daily_history.empty()
        self.assertEqual(daily_history.record_items(store, 'prs', self.items(), zone=ZONE), 2)
        self.assertEqual(store['items']['prs']['1'], {'created': '2026-10-20', 'closed': '2026-10-21', 'merged': '2026-10-21'})
        self.assertEqual(store['items']['prs']['2'], {'created': '2026-10-20'})

    def test_reading_the_same_items_again_changes_nothing(self):
        store = daily_history.empty()
        daily_history.record_items(store, 'prs', self.items(), zone=ZONE)
        self.assertEqual(daily_history.record_items(store, 'prs', self.items(), zone=ZONE), 0)

    def test_an_issue_has_no_merged_field(self):
        store = daily_history.empty()
        daily_history.record_items(store, 'issues', [self.items()[0]], zone=ZONE)
        self.assertEqual(store['items']['issues']['1'], {'created': '2026-10-20', 'closed': '2026-10-21'})

    def test_the_aggregate_is_what_the_trend_reads(self):
        store = daily_history.empty()
        daily_history.record_items(store, 'prs', self.items(), zone=ZONE)
        self.assertEqual(daily_history.aggregate(store, 'prs'), {
            'prs:created_at:2026-10-20': 2, 'prs:closed_at:2026-10-21': 1, 'prs:merged_at:2026-10-21': 1})


class TrendTests(unittest.TestCase):
    def store(self):
        store = daily_history.empty()
        daily_history.record_items(store, 'prs', ItemTests().items(), zone=ZONE)
        return store

    def test_the_series_covers_every_day_to_today(self):
        trend = daily_history.trend(self.store(), 'prs', '2026-10-23')
        self.assertEqual(trend['start'], '2026-10-20')
        self.assertEqual(trend['end'], '2026-10-23')
        # The store's days are the board's display days, not UTC ones.
        self.assertEqual(trend['timezone'], 'UTC+8')
        self.assertEqual(trend['opened'], [2, 0, 0, 0])
        self.assertEqual(trend['merged'], [0, 1, 0, 0])
        self.assertEqual(trend['open'], [2, 1, 1, 1])

    def test_an_empty_store_has_no_series(self):
        self.assertIsNone(daily_history.trend(daily_history.empty(), 'issues', '2026-10-23'))

    def test_the_backfill_flag_marks_the_series_complete(self):
        store = self.store()
        self.assertFalse(daily_history.trend(store, 'prs', '2026-10-23')['complete'])
        store['backfilled'] = True
        self.assertTrue(daily_history.trend(store, 'prs', '2026-10-23')['complete'])

    def test_item_rows_read_to_the_end_are_complete_without_the_run_days(self):
        # PPMA fans out thousands of runs a day, so its run read pages forever while the pull and
        # issue lists finish in one go; the trend cards draw the item rows only.
        store = self.store()
        store['items_complete'] = True
        self.assertTrue(daily_history.trend(store, 'prs', '2026-10-23')['complete'])
        self.assertTrue(daily_history.totals(store)['items_complete'])


class StoreTests(unittest.TestCase):
    def test_a_missing_file_loads_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = daily_history.load(Path(tmp) / 'history.json')
        self.assertEqual(set(store), {'schema', 'first_day', 'final_through', 'backfilled', 'items_complete',
                                      'runs_exhausted', 'runs', 'items', 'synced'})

    def test_a_write_and_read_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'nested' / 'history.json'
            store = frozen([run(1, '2026-10-20T01:00:00Z')], date(2026, 10, 20))
            daily_history.record_items(store, 'prs', ItemTests().items(), zone=ZONE)
            store['backfilled'] = True
            daily_history.save(path, store)
            self.assertEqual(daily_history.load(path), store)
            # No temporary file is left beside the store.
            self.assertEqual([p.name for p in path.parent.iterdir()], ['history.json'])

    def test_another_schema_or_broken_json_loads_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'history.json'
            path.write_text(json.dumps({'schema': 99, 'runs': {'2026-10-20': {'main': {}}}}), encoding='utf-8')
            self.assertEqual(daily_history.load(path)['runs'], {})
            path.write_text('{not json', encoding='utf-8')
            self.assertEqual(daily_history.load(path)['runs'], {})

    def test_a_store_with_wrong_container_types_loads_empty(self):
        # Valid JSON of the wrong shape must not abort the collection with an AttributeError.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'history.json'
            path.write_text(json.dumps({'schema': 1, 'runs': [], 'items': [], 'synced': 7}), encoding='utf-8')
            store = daily_history.load(path)
        self.assertEqual((store['runs'], store['items'], store['synced']),
                         ({}, {'prs': {}, 'issues': {}}, {}))

    def test_totals_describe_what_the_store_holds(self):
        store = frozen([run(1, '2026-10-20T01:00:00Z'), run(2, '2026-10-21T01:00:00Z')], date(2026, 10, 21))
        daily_history.record_items(store, 'issues', ItemTests().items(), zone=ZONE)
        self.assertEqual(daily_history.totals(store), {'first_day': '2026-10-20', 'final_through': '2026-10-21',
                                                       'backfilled': False, 'items_complete': False,
                                                       'run_days': 2, 'runs': 2, 'prs': 0, 'issues': 2})


if __name__ == '__main__':
    unittest.main()
