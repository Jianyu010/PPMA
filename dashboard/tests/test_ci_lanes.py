from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gsb.ci_lanes import build_lanes, lane_of, pr_number, window_start
from gsb.collectors import Context, collect_ci
from gsb.config import Config
from gsb.history import encode
from gsb.incremental_project import build_snapshot
from gsb.sync import Sync
from test_incremental import Source, REPO

ROOT = Path(__file__).resolve().parents[1]
RULES = json.loads((ROOT / 'board-config.json').read_text())['workflows']
# 2026-09-22 20:00 in UTC+8: the window runs from 8/24 to 9/22.
NOW = datetime(2026, 9, 22, 12, tzinfo=timezone.utc)


def run(ident, name='CI', event='pull_request', created='2026-09-22T03:00:00Z', branch='feat', conclusion='success',
        status='completed', attempt=1, pull_requests=(), **extra):
    return dict(id=ident, attempt=attempt, name=name, workflow_id={'CI': 1, 'Nightly': 2, 'Release': 3}.get(name, 9),
                event=event, status=status, conclusion=conclusion, branch=branch, sha=f'{ident:040d}', created_at=created,
                url=f'https://github.com/{REPO}/actions/runs/{ident}', pull_requests=list(pull_requests), title=f'run {ident}',
                **extra)


def lanes(runs, **kw):
    doc = build_lanes(runs, default_branch='main', now=NOW, rules=RULES, **kw)
    return doc, {lane['key']: lane for lane in doc['lanes']}


def points(lane):
    return [cell['id'] for column in lane['days'] for cell in column]


class LaneClassificationTests(unittest.TestCase):
    def test_lanes_follow_how_actions_are_triggered(self):
        cases = [
            ('CI', 'pull_request', 'feat', 'pr'),
            ('CI', 'pull_request_target', 'feat', 'pr'),
            ('Nightly', 'workflow_call', 'main', None),
            ('Release', 'workflow_call', 'main', None),
            ('CI', 'push', 'main', 'main'),
            ('CI', 'workflow_dispatch', 'main', 'main'),
            ('CI', 'push', 'master', None),
            ('Nightly', 'schedule', 'main', 'daily'),
            ('Nightly', 'workflow_dispatch', 'main', 'daily'),
            # The periodic layers (#1468): the longer cadence wins a shared word.
            ('Weekly soak', 'schedule', 'main', 'weekly'),
            ('Bi-weekly soak', 'schedule', 'main', 'biweekly'),
            ('Biweekly regression', 'workflow_dispatch', 'main', 'biweekly'),
            ('每周回归', 'schedule', 'main', 'weekly'),
            ('每两周回归', 'schedule', 'main', 'biweekly'),
            ('Nightly', 'workflow_call', 'main', None),
            ('Release', 'push', '0.3.0', 'release'),
            ('CI', 'workflow_call', 'main', None),
            # A CI run carrying its caller's trigger can only be a reusable call.
            ('CI', 'schedule', 'main', None),
            ('.github/workflows/test-policy.yml', 'push', 'feat', None),
        ]
        for name, event, branch, expected in cases:
            with self.subTest(name=name, event=event):
                self.assertEqual(lane_of(dict(name=name, event=event, branch=branch), RULES, 'main'), expected)

    def test_missing_trigger_degrades_without_guessing(self):
        self.assertEqual(lane_of(dict(name='CI', event=None, branch='feat', pull_requests=[5]), RULES, 'main'), 'pr')
        self.assertEqual(lane_of(dict(name='CI', event=None, branch='main'), RULES, 'main'), None)
        self.assertEqual(lane_of(dict(name='CI', branch='main'), None, 'main'), None)

    def test_merge_group_precedes_every_workflow_name_rule(self):
        runs = [run(i, name, 'merge_group') for i, name in enumerate(('CI', 'Nightly', 'Release', 'Maintenance'), 1)]
        doc, by_key = lanes(runs)
        self.assertEqual([(lane['key'], lane['label']) for lane in doc['lanes']],
                         [('pr', 'PR'), ('main', '主干'), ('merge_queue', '合并队列'), ('daily', 'Daily'),
                          ('weekly', 'Weekly'), ('biweekly', 'Bi-weekly'), ('release', '版本')])
        self.assertEqual(points(by_key['merge_queue']), [1, 2, 3, 4])
        self.assertTrue(all(not points(lane) for key, lane in by_key.items() if key != 'merge_queue'))

    def test_periodic_layers_carry_their_calendar_cadence(self):
        # Only the scheduled layers promise a run every N days; an event lane has no
        # cadence to be short of (#1468).
        _, by_key = lanes([])
        self.assertEqual({key: lane['cadence_days'] for key, lane in by_key.items()},
                         {'pr': None, 'main': None, 'merge_queue': None, 'daily': 1,
                          'weekly': 7, 'biweekly': 14, 'release': None})

    def test_weekly_and_biweekly_runs_keep_their_own_lanes(self):
        doc, by_key = lanes([run(1, 'Weekly soak', 'schedule', branch='main'),
                             run(2, 'Bi-weekly soak', 'schedule', branch='main')])
        self.assertEqual(points(by_key['weekly']), [1])
        self.assertEqual(points(by_key['biweekly']), [2])
        self.assertEqual(points(by_key['daily']), [])
        self.assertEqual(points(by_key['main']), [])

    def test_hidden_categories_have_no_points_or_excluded_counts(self):
        visible = [run(1, 'Nightly', 'schedule'), run(2, 'Release', 'push')]
        hidden = [run(3, 'CI', 'workflow_call'), run(4, 'CI', 'schedule'),
                  run(5, 'CI', 'push', branch='other'), run(6, event=None),
                  run(7, 'Maintenance', 'push'), run(8, 'Nightly', 'workflow_call')]
        doc, by_key = lanes([*visible, *hidden, dict(hidden[0], attempt=2)])
        self.assertEqual(sorted(ident for lane in by_key.values() for ident in points(lane)), [1, 2])
        self.assertNotIn('excluded', doc)

    def test_release_branch_keeps_manually_dispatched_nightly_in_daily(self):
        doc = build_lanes([run(37845266203, 'Nightly', 'workflow_dispatch', branch='releases/v0.3.0.beta')],
                          default_branch='releases/v0.3.0.beta', now=NOW, rules=RULES)
        daily = next(lane for lane in doc['lanes'] if lane['key'] == 'daily')
        self.assertEqual(points(daily), [37845266203])
        self.assertTrue(daily['days'][-1][0]['manual'])
        self.assertNotIn('excluded', doc)

    def test_path_named_startup_failure_stays_with_its_workflow(self):
        # GitHub names a run after its file when the workflow does not parse.
        broken = run(2, '.github/workflows/ci.yml', conclusion='startup_failure')
        broken['workflow_id'] = 1
        _, by_key = lanes([run(1), broken])
        self.assertEqual(points(by_key['pr']), [1, 2])
        self.assertEqual(by_key['pr']['days'][-1][1]['workflow'], 'CI')
        self.assertEqual(by_key['pr']['summary']['failure'], 1)

    def test_manual_dispatch_is_flagged(self):
        _, by_key = lanes([run(1, 'CI', 'workflow_dispatch', branch='main'), run(2, 'Nightly', 'workflow_dispatch', branch='main')])
        self.assertTrue(by_key['main']['days'][-1][0]['manual'])
        self.assertTrue(by_key['daily']['days'][-1][0]['manual'])


class LaneLayoutTests(unittest.TestCase):
    def test_all_lanes_share_one_calendar_axis(self):
        runs = [run(1, 'CI', 'pull_request', '2026-09-21T02:00:00Z'),
                run(2, 'CI', 'push', '2026-09-21T09:00:00Z', 'main'),
                run(3, 'Nightly', 'schedule', '2026-09-21T01:00:00Z', 'main'),
                run(4, 'Release', 'push', '2026-09-21T10:00:00Z', '0.3.0'),
                run(5, 'CI', 'pull_request', '2026-08-23T15:00:00Z')]  # 8/23 23:00, before the window
        doc, by_key = lanes(runs)
        self.assertEqual(len(doc['days']), 30)
        self.assertEqual((doc['days'][0], doc['days'][-1]), ('2026-08-24', '2026-09-22'))
        steps = {(datetime.fromisoformat(b) - datetime.fromisoformat(a)).days for a, b in zip(doc['days'], doc['days'][1:])}
        self.assertEqual(steps, {1})
        column = doc['days'].index('2026-09-21')
        for key, ident in (('pr', 1), ('main', 2), ('daily', 3), ('release', 4)):
            lane = by_key[key]
            self.assertEqual(len(lane['days']), 30)
            self.assertEqual([cell['id'] for cell in lane['days'][column]], [ident], key)
            self.assertEqual(sum(len(cells) for cells in lane['days']), 1, key)
        self.assertEqual(window_start(NOW), datetime(2026, 8, 23, 16, tzinfo=timezone.utc))

    def test_same_day_runs_stack_earliest_first_in_display_zone(self):
        runs = [run(1, created='2026-09-22T11:59:00Z'),
                run(2, created='2026-09-21T17:30:00Z'),  # 9/22 01:30 in UTC+8
                run(3, created='2026-09-22T03:00:00Z'),
                run(4, created='2026-09-21T15:00:00Z'),  # 9/21 23:00 in UTC+8
                run(5, created='2026-09-22T03:00:00Z')]  # same second: id breaks the tie
        doc, by_key = lanes(runs)
        today, yesterday = by_key['pr']['days'][-1], by_key['pr']['days'][-2]
        self.assertEqual([cell['id'] for cell in today], [2, 3, 5, 1])
        self.assertEqual([cell['time'] for cell in today], ['01:30', '11:00', '11:00', '19:59'])
        self.assertEqual([cell['id'] for cell in yesterday], [4])
        self.assertEqual(doc['order'], 'earliest_first')

    def test_rerun_uses_latest_attempt_on_creation_day(self):
        first = run(1, created='2026-09-20T03:00:00Z', conclusion='failure')
        rerun = dict(first, attempt=2, conclusion='success')
        doc, by_key = lanes([rerun, first])
        column = doc['days'].index('2026-09-20')
        self.assertEqual([(c['attempt'], c['outcome']) for c in by_key['pr']['days'][column]], [(2, 'success')])
        self.assertEqual(by_key['pr']['summary']['total'], 1)

    def test_lane_without_runs_is_empty_not_failed(self):
        _, by_key = lanes([run(1)])
        queue = by_key['merge_queue']
        self.assertEqual(queue['days'], [[] for _ in range(30)])
        self.assertEqual(queue['summary'], dict(total=0, success=0, failure=0, cancelled=0, running=0, other=0, success_rate=None, median_duration_s=None))

    def test_summary_counts_each_outcome_and_completed_success_rate(self):
        results = [('success', 'completed'), ('failure', 'completed'), ('timed_out', 'completed'), ('startup_failure', 'completed'),
                   ('cancelled', 'completed'), ('skipped', 'completed'), (None, 'in_progress'), (None, 'queued'),
                   ('action_required', 'completed')]
        _, by_key = lanes([run(i, conclusion=c, status=s) for i, (c, s) in enumerate(results, 1)])
        self.assertEqual(by_key['pr']['summary'], dict(total=9, success=1, failure=3, cancelled=2, running=2, other=1, success_rate=25.0, median_duration_s=None))
        self.assertEqual([c['outcome'] for c in by_key['pr']['days'][-1]][-3:], ['running', 'running', 'other'])

    def test_days_before_collected_history_are_marked_per_lane(self):
        # Each lane pages its own trigger, so each lane flags its own unread days.
        _, by_key = lanes([run(1)], collected_since={'pr': '2026-09-10T00:00:00Z'})
        self.assertEqual(by_key['pr']['collected_since'], '2026-09-10')
        self.assertIsNone(by_key['main']['collected_since'])
        _, by_key = lanes([run(1)], collected_since={'pr': '2026-01-01T00:00:00Z'})
        self.assertIsNone(by_key['pr']['collected_since'])
        # A bound on the window's first day leaves part of that day unread, so it stays.
        _, by_key = lanes([run(1)], collected_since={'pr': '2026-08-24T01:00:00Z'})
        self.assertEqual(by_key['pr']['collected_since'], '2026-08-24')
        # A single instant still applies to every lane (the incremental path passes one).
        doc, _ = lanes([run(1)], collected_since='2026-09-10T00:00:00Z')
        self.assertEqual({lane['collected_since'] for lane in doc['lanes']}, {'2026-09-10'})


class StoredHistoryTests(unittest.TestCase):
    """Days the daily store holds (#1468) carry counts where this collection has no runs."""

    BUCKET = dict(success=3, failure=1, cancelled=0, running=0, other=0)

    def test_each_day_carries_the_bucket_the_store_holds(self):
        doc, by_key = lanes([run(1)], history={'2026-09-20': {'pr': dict(self.BUCKET)}})
        # The axis is 30 days ending 9/22, so 9/20 is its third day from the end.
        self.assertEqual(by_key['pr']['history'][-3], self.BUCKET)
        self.assertIsNone(by_key['pr']['history'][-1])
        # A day without a stored bucket stays null so the page can hatch it instead.
        self.assertEqual(by_key['main']['history'], [None] * 30)
        self.assertEqual(len(doc['days']), 30)

    def test_no_store_leaves_the_lanes_as_they_were(self):
        _, by_key = lanes([run(1)])
        self.assertNotIn('history', by_key['pr'])

    def test_stored_counts_join_the_summary_only_where_no_runs_were_read(self):
        _, by_key = lanes([run(1)], history={'2026-09-20': {'pr': dict(self.BUCKET)}})
        self.assertEqual(by_key['pr']['summary']['total'], 5)
        self.assertEqual(by_key['pr']['summary']['success'], 4)
        self.assertEqual(by_key['pr']['summary']['success_rate'], 80.0)

    def test_a_day_with_runs_is_not_counted_twice(self):
        _, by_key = lanes([run(1)], history={'2026-09-22': {'pr': dict(self.BUCKET)}})
        self.assertEqual(by_key['pr']['summary']['total'], 1)


class DurationTests(unittest.TestCase):
    def test_each_run_carries_its_duration_and_each_lane_the_median(self):
        runs = [run(1, duration_s=600), run(2, conclusion='failure', duration_s=300),
                run(3, started_at='2026-09-22T03:00:00Z', updated_at='2026-09-22T03:20:30Z'),
                run(4, conclusion='cancelled', duration_s=5), run(5, status='in_progress', conclusion=None, duration_s=99)]
        _, by_key = lanes(runs)
        cells = {cell['id']: cell['duration_s'] for column in by_key['pr']['days'] for cell in column}
        # A recorded duration wins; otherwise start to last update; a running attempt has none yet.
        self.assertEqual(cells, {1: 600, 2: 300, 3: 1230, 4: 5, 5: None})
        # Cancelled runs stopped early and do not pull the median down.
        self.assertEqual(by_key['pr']['summary']['median_duration_s'], 600)


class PullRequestNumberTests(unittest.TestCase):
    PRS = [dict(number=7, head='feat', head_repo='fork-a/source', head_sha='a' * 40, title='Add feature',
                created_at='2026-09-20T00:00:00Z', closed_at=None),
           dict(number=8, head='feat', head_repo='fork-b/source', head_sha='b' * 40, title='Other feature',
                created_at='2026-09-20T00:00:00Z', closed_at=None),
           dict(number=6, head='fix', head_repo=None, head_sha='c' * 40, title='Old fix',
                created_at='2026-09-01T00:00:00Z', closed_at='2026-09-02T00:00:00Z')]

    def test_linked_pull_request_wins(self):
        self.assertEqual(pr_number(run(1, pull_requests=[42]), self.PRS), 42)
        self.assertEqual(pr_number(run(1, pull_requests=[{'number': 43}]), self.PRS), 43)

    def test_fork_run_matches_head_repository_then_sha(self):
        self.assertEqual(pr_number(run(1, branch='feat', head_repo='fork-b/source'), self.PRS), 8)
        self.assertEqual(pr_number(dict(run(1, branch='feat'), sha='a' * 40), self.PRS), 7)

    def test_ambiguous_closed_or_non_pr_runs_get_no_number(self):
        self.assertIsNone(pr_number(run(1, branch='feat'), self.PRS))
        self.assertIsNone(pr_number(run(1, branch='fix'), self.PRS))
        self.assertIsNone(pr_number(run(1, 'CI', 'push', branch='feat', head_repo='fork-a/source'), self.PRS))

    def test_lane_cells_mark_inferred_numbers(self):
        _, by_key = lanes([run(1, branch='feat', head_repo='fork-a/source'), run(2, pull_requests=[9])], prs=self.PRS)
        cells = by_key['pr']['days'][-1]
        self.assertEqual([(c['pr'], c['pr_linked']) for c in cells], [(7, False), (9, True)])


class SnapshotLaneTests(unittest.TestCase):
    def setUp(self):
        (ROOT / '.tmp').mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / '.tmp')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def source(self):
        def raw(ident, name, event, branch, minutes, **extra):
            created = (NOW - timedelta(minutes=minutes)).isoformat().replace('+00:00', 'Z')
            return dict(id=ident, run_attempt=1, name=name, workflow_id=ident, event=event, status='completed',
                        conclusion='success', head_branch=branch, head_sha='d' * 40, display_title=f'{name} {ident}',
                        html_url=f'https://github.com/{REPO}/actions/runs/{ident}', created_at=created, updated_at=created,
                        run_started_at=created, pull_requests=[], **extra)
        gh = Source()
        gh.runs = [raw(1, 'CI', 'pull_request', 'feat', 50, head_repository={'full_name': 'fork/source'}),
                   raw(2, 'CI', 'push', 'main', 40), raw(3, 'Nightly', 'schedule', 'main', 30),
                   raw(4, 'Release', 'push', '0.3.0', 20), raw(5, 'CI', 'workflow_dispatch', 'main', 10)]
        gh.prs = [dict(number=7, title='Feature', state='open', body='', user={'login': 'person'}, created_at='2026-09-20T00:00:00Z',
                       updated_at='2026-09-21T00:00:00Z', closed_at=None, merged_at=None, html_url=f'https://github.com/{REPO}/pull/7',
                       head={'ref': 'feat', 'sha': 'd' * 40, 'repo': {'full_name': 'fork/source'}}, base={'ref': 'main'})]
        return gh

    def snapshot(self, sync):
        with patch('gsb.incremental_project.public_ops', return_value={}), patch('gsb.incremental_project.public_tests', return_value={}):
            return build_snapshot(sync)

    def test_snapshot_lanes_use_history_records_even_with_old_index_shards(self):
        sync = Sync(self.source(), self.root, REPO, settings={'workflows': RULES}, now=NOW).collect()
        ci = self.snapshot(sync)['sections']['ci']['data']
        lanes_by_key = {lane['key']: lane for lane in ci['lanes']['lanes']}
        self.assertEqual({k: points(v) for k, v in lanes_by_key.items()},
                         {'pr': [1], 'main': [2, 5], 'merge_queue': [], 'daily': [3], 'weekly': [],
                          'biweekly': [], 'release': [4]})
        self.assertEqual(lanes_by_key['pr']['days'][-1][0]['pr'], 7)
        self.assertEqual(ci['pull_request']['total'], 1)
        for name, content in sync.files().items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        # Shards written before "event" joined the index still classify correctly.
        for path in (self.root / 'site/data/history/index/runs').glob('*.json'):
            rows = json.loads(path.read_text())
            path.write_text(encode({key: {k: v for k, v in row.items() if k != 'event'} for key, row in rows.items()}))
        (self.root / 'site/data/snapshot.json').unlink(missing_ok=True)
        sync = Sync(self.source(), self.root, REPO, settings={'workflows': RULES}, now=NOW)
        sync.meta = sync.gh.get('/repos/' + REPO)
        ci = self.snapshot(sync)['sections']['ci']['data']
        self.assertEqual(ci['pull_request']['total'], 1)
        self.assertEqual(points(ci['lanes']['lanes'][0]), [1])
        # Those rows are rewritten from the records once; records are untouched.
        self.assertTrue(any('/index/' in name for name in sync.history.changed))
        self.assertFalse(any('/records/' in name for name in sync.history.changed))


class MainAggregateTests(unittest.TestCase):
    class GH:
        def get(self, path, params=None):
            if path.endswith('/actions/workflows'):
                return {'workflows': []}
            if '/jobs' in path:
                return {'jobs': []}
            raise AssertionError(path)

    @staticmethod
    def raw(ident, name, event, conclusion, created, branch='main'):
        return {'id': ident, 'name': name, 'event': event, 'head_branch': branch,
                'status': 'completed', 'conclusion': conclusion, 'created_at': created,
                'updated_at': created, 'run_started_at': created, 'run_attempt': 1,
                'workflow_id': 1, 'head_sha': 'a' * 40, 'display_title': name,
                'html_url': f'https://github.com/{REPO}/actions/runs/{ident}'}

    def ci_for(self, runs):
        return collect_ci(Context(gh=self.GH(), cfg=Config(repo=REPO), now=NOW,
                                  repo_meta={'default_branch': 'main'}, rules=RULES, lane_runs=runs))

    def test_scheduled_runs_do_not_count_as_main(self):
        # A failed Nightly is newer than the last gate run: it belongs to the daily
        # lane and must not turn the main aggregate or red streak red.
        runs = [self.raw(1, 'CI', 'push', 'success', '2026-09-22T04:00:00Z'),
                self.raw(2, 'Nightly', 'schedule', 'failure', '2026-09-22T05:00:00Z')]
        ci = self.ci_for(runs)
        self.assertEqual([row['id'] for row in ci['main_timeline']], [1])
        self.assertEqual((ci['main']['failure'], ci['main']['success_rate']), (0, 100.0))
        self.assertEqual(ci['red_streak_main'], 0)
        self.assertEqual(ci['overall']['failure'], 1)

    def test_a_dispatch_on_another_branch_does_not_count_as_main(self):
        # A full gate on a long-lived branch is a manual dispatch; the trunk cards
        # describe main, so a failed branch dispatch must not turn them red.
        runs = [self.raw(1, 'CI', 'push', 'success', '2026-09-22T04:00:00Z'),
                self.raw(2, 'CI', 'workflow_dispatch', 'failure', '2026-09-22T05:00:00Z',
                         branch='feat/long-lived')]
        ci = self.ci_for(runs)
        self.assertEqual([row['id'] for row in ci['main_timeline']], [1])
        self.assertEqual(ci['red_streak_main'], 0)
        self.assertEqual(ci['latest_main']['run']['id'], 1)

    def test_a_startup_failure_keeps_its_place_in_the_trunk_timeline(self):
        # GitHub names a run by its workflow file when the file cannot be parsed. The
        # calendar resolves it by workflow id, so the trunk cards must too: falling back
        # to an older success would contradict the lane that draws the failure.
        runs = [self.raw(1, 'CI', 'push', 'success', '2026-09-22T04:00:00Z'),
                self.raw(2, '.github/workflows/ci.yml', 'push', 'startup_failure', '2026-09-22T05:00:00Z')]
        ci = self.ci_for(runs)
        self.assertEqual([row['id'] for row in ci['main_timeline']], [2, 1])
        self.assertEqual(ci['latest_main']['run']['id'], 2)

    def test_a_startup_failure_trunk_run_makes_the_streak_and_rate_red(self):
        # The F8 fix is what lets this run reach the trunk cards; the streak and the rate
        # must read the same outcomes the lane summary does, or the page shows a failed
        # newest trunk run next to a green rate.
        runs = [self.raw(1, 'CI', 'push', 'success', '2026-09-22T04:00:00Z'),
                self.raw(2, '.github/workflows/ci.yml', 'push', 'startup_failure', '2026-09-22T05:00:00Z')]
        ci = self.ci_for(runs)
        self.assertEqual(ci['red_streak_main'], 1)
        self.assertEqual((ci['main']['total'], ci['main']['failure'], ci['main']['success_rate']), (2, 1, 50.0))
        # The 7-day tile and the recent-failure list read the same set as the rate.
        self.assertEqual(ci['failures_7d'], 1)
        self.assertEqual([r['id'] for r in ci['recent_failures']], [2])

    def test_a_timed_out_trunk_run_does_not_end_the_red_streak(self):
        # rate() already counted a timed-out run as a failure; the streak broke on it.
        runs = [self.raw(1, 'CI', 'push', 'success', '2026-09-22T03:00:00Z'),
                self.raw(2, 'CI', 'push', 'failure', '2026-09-22T04:00:00Z'),
                self.raw(3, 'CI', 'push', 'timed_out', '2026-09-22T05:00:00Z')]
        ci = self.ci_for(runs)
        self.assertEqual(ci['red_streak_main'], 2)


class LatestDailyTests(unittest.TestCase):
    """The daily lane's newest completed run is exposed with its jobs, so the overview can name
    the failing job and step instead of only saying the nightly is red."""

    class GH:
        def get(self, path, params=None):
            if path.endswith('/actions/workflows'):
                return {'workflows': []}
            if path.endswith('/jobs'):
                ident = int(path.split('/actions/runs/')[1].split('/')[0])
                if ident != 2:
                    return {'jobs': []}
                return {'jobs': [
                    {'name': 'nightly-e2e', 'conclusion': 'failure', 'status': 'completed',
                     'html_url': 'https://example.test/job/1',
                     'started_at': '2026-09-22T05:00:00Z', 'completed_at': '2026-09-22T05:30:00Z',
                     'steps': [{'name': 'Run E2E', 'conclusion': 'failure'},
                               {'name': 'Upload report', 'conclusion': 'skipped'}]},
                    {'name': 'nightly-check', 'conclusion': 'success', 'status': 'completed',
                     'html_url': 'https://example.test/job/2', 'started_at': '2026-09-22T05:00:00Z',
                     'completed_at': '2026-09-22T05:05:00Z', 'steps': []},
                ]}
            raise AssertionError(path)

    def test_the_newest_completed_daily_run_carries_its_failed_steps(self):
        raw = MainAggregateTests.raw
        running = raw(3, 'Nightly', 'schedule', None, '2026-09-22T06:00:00Z')
        running['status'] = 'in_progress'
        runs = [raw(1, 'CI', 'push', 'success', '2026-09-22T04:00:00Z'),
                raw(2, 'Nightly', 'schedule', 'failure', '2026-09-22T05:00:00Z'),
                # A newer Nightly that is still running: the card describes the last finished one.
                running]
        ci = collect_ci(Context(gh=self.GH(), cfg=Config(repo=REPO), now=NOW,
                                repo_meta={'default_branch': 'main'}, rules=RULES, lane_runs=runs))
        daily = ci['latest_daily']
        self.assertEqual(daily['run']['id'], 2)
        bad = [j for j in daily['jobs'] if j['conclusion'] == 'failure']
        self.assertEqual([j['name'] for j in bad], ['nightly-e2e'])
        self.assertEqual(bad[0]['failed_steps'], ['Run E2E'])
        self.assertEqual(bad[0]['duration_s'], 1800)

    def test_no_daily_run_leaves_the_card_empty(self):
        runs = [MainAggregateTests.raw(1, 'CI', 'push', 'success', '2026-09-22T04:00:00Z')]
        ci = collect_ci(Context(gh=self.GH(), cfg=Config(repo=REPO), now=NOW,
                                repo_meta={'default_branch': 'main'}, rules=RULES, lane_runs=runs))
        self.assertIsNone(ci['latest_daily'])


if __name__ == '__main__':
    unittest.main()
