"""The overview page's two dispatch buttons: guards, dispatch, and the HTTP wrapper."""
import http.client
import json
import tempfile
import threading
import unittest
import urllib.error
from datetime import datetime, timezone
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from server import LANES, DashboardHandler, GitHubAPI, Runner, api_response

REPO = 'Jianyu010/PPMA'


def run(ident, *, status='completed', conclusion='success', event='schedule', created='2026-10-30T08:00:00Z'):
    return {'id': ident, 'status': status, 'conclusion': conclusion, 'event': event,
            'created_at': created, 'html_url': 'https://github.com/%s/actions/runs/%d' % (REPO, ident),
            'display_title': 'Nightly'}


def listing(*runs):
    return 200, {'workflow_runs': list(runs)}


class FakeAPI:
    """Answers the two calls the board makes, and records them without touching the network."""

    def __init__(self, answers, *, token='test-token', dispatch_status=204, message=''):
        self.token = token
        self.answers = list(answers)
        self.dispatch_status = dispatch_status
        self.message = message
        self.calls = []
        self.listings = 0

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == 'POST':
            return (204, None) if self.dispatch_status == 204 else (self.dispatch_status, {'message': self.message})
        answer = self.answers[min(self.listings, len(self.answers) - 1)]
        self.listings += 1
        return answer

    def dispatched(self):
        return [call for call in self.calls if call[0] == 'POST']


def runner(api, **kw):
    # No waiting and no clock: the run lookup is a listing, not a sleep, in a test.
    return Runner(api, REPO, 'main', retries=2, pause=lambda seconds: None, **kw)


class StatusTests(unittest.TestCase):
    def test_the_latest_run_of_each_lane_and_whether_it_is_active(self):
        api = FakeAPI([listing(run(1)), listing(run(2, status='in_progress', conclusion=None))])
        doc = runner(api).status()
        self.assertTrue(doc['can_dispatch'])
        self.assertEqual(doc['ref'], 'main')
        self.assertEqual(doc['lanes']['nightly']['latest']['id'], 1)
        self.assertFalse(doc['lanes']['nightly']['active'])
        self.assertTrue(doc['lanes']['weekly']['active'])
        self.assertEqual(api.calls[0][1], '/repos/%s/actions/workflows/nightly.yml/runs?per_page=1' % REPO)

    def test_an_unreadable_workflow_is_named_and_never_fatal(self):
        api = FakeAPI([(404, {'message': 'Not Found'}), listing(run(2))])
        doc = runner(api).status()
        self.assertEqual(doc['lanes']['nightly']['error'], 'Not Found')
        self.assertIsNone(doc['lanes']['nightly']['latest'])
        self.assertEqual(doc['lanes']['weekly']['latest']['id'], 2)

    def test_no_token_means_no_dispatch(self):
        doc = runner(FakeAPI([listing()], token='')).status()
        self.assertFalse(doc['can_dispatch'])

    def test_a_transport_failure_is_an_error_not_an_exception(self):
        class Broken:
            token = 'test-token'

            def request(self, method, path, body=None):
                return None, {'message': 'timed out'}

        self.assertEqual(runner(Broken()).status()['lanes']['nightly']['error'], 'timed out')


class DispatchTests(unittest.TestCase):
    def test_nightly_is_dispatched_with_the_input_its_jobs_require(self):
        # The run the API reports after the dispatch must look like it was just created.
        created = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
        api = FakeAPI([listing(run(1)), listing(run(9, event='workflow_dispatch', created=created), run(1))])
        status, doc = runner(api).dispatch('nightly')
        self.assertEqual(status, 200)
        self.assertTrue(doc['ok'])
        self.assertEqual(doc['run']['id'], 9)
        (method, path, body), = api.dispatched()
        self.assertEqual(path, '/repos/%s/actions/workflows/nightly.yml/dispatches' % REPO)
        # nightly.yml gates every job on `schedule || inputs.night`: a bare dispatch starts nothing.
        self.assertEqual(body, {'ref': 'main', 'inputs': {'night': 'true'}})

    def test_weekly_dispatches_the_cadence_evidence_lane_without_inputs(self):
        api = FakeAPI([listing(), listing(run(3, event='workflow_dispatch'))])
        status, _ = runner(api).dispatch('weekly')
        self.assertEqual(status, 200)
        self.assertEqual(api.dispatched()[0][2], {'ref': 'main'})
        self.assertEqual(LANES['weekly']['workflow'], 'cadence-evidence.yml')

    def test_an_active_lane_is_never_dispatched_twice(self):
        api = FakeAPI([listing(run(1, status='queued', conclusion=None))])
        status, doc = runner(api).dispatch('nightly')
        self.assertEqual(status, 409)
        self.assertEqual(doc['error'], 'already_running')
        self.assertIn('/actions/runs/1', doc['run_url'])
        self.assertEqual(api.dispatched(), [])

    def test_an_unknown_lane_never_reaches_github(self):
        api = FakeAPI([listing()])
        self.assertEqual(runner(api).dispatch('release')[0], 404)
        self.assertEqual(api.calls, [])

    def test_a_missing_token_refuses_before_any_call(self):
        api = FakeAPI([listing()], token='')
        self.assertEqual(runner(api).dispatch('nightly')[0], 503)
        self.assertEqual(api.calls, [])

    def test_a_rejected_dispatch_reports_githubs_reason(self):
        api = FakeAPI([listing()], dispatch_status=403, message='Resource not accessible by personal access token')
        status, doc = runner(api).dispatch('nightly')
        self.assertEqual(status, 502)
        self.assertEqual(doc['status'], 403)
        self.assertIn('not accessible', doc['message'])

    def test_the_token_never_enters_a_path_or_a_response(self):
        api = FakeAPI([listing(), listing(run(9, event='workflow_dispatch'))])
        status, doc = runner(api).dispatch('nightly')
        self.assertEqual(status, 200)
        self.assertNotIn('test-token', json.dumps(doc))
        self.assertFalse([call for call in api.calls if 'test-token' in call[1]])

    def test_api_headers_carry_the_token_once(self):
        calls = []

        class Answer:
            status = 200

            def read(self, limit):
                return b'{"workflow_runs": []}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake_urlopen(request, timeout=None):
            calls.append(request)
            return Answer()

        with patch('server.urllib.request.urlopen', fake_urlopen):
            GitHubAPI('secret-token').request('GET', '/repos/x/actions/workflows/nightly.yml/runs')
        self.assertEqual(calls[0].get_header('Authorization'), 'Bearer secret-token')
        self.assertNotIn('secret-token', calls[0].full_url)

    def test_a_response_cut_short_is_a_transport_failure_not_a_crash(self):
        def fake_urlopen(request, timeout=None):
            raise http.client.IncompleteRead(b'{"id": ')

        with patch('server.urllib.request.urlopen', fake_urlopen):
            github = GitHubAPI('secret-token')
            status, doc = github.request('POST', '/repos/x/dispatches', {'ref': 'main'})
        self.assertIsNone(status)
        self.assertTrue(doc['message'])

    def test_a_transport_failure_whose_reason_is_not_text_is_still_reported(self):
        def fake_urlopen(request, timeout=None):
            raise urllib.error.URLError(TimeoutError('timed out'))

        with patch('server.urllib.request.urlopen', fake_urlopen):
            github = GitHubAPI('secret-token')
            status, doc = github.request('GET', '/repos/x/runs')
        self.assertIsNone(status)
        self.assertEqual(doc['message'], 'timed out')


class ApiRequestTests(unittest.TestCase):
    """The HTTP surface: the same answers, and the guards a browser page cannot skip."""

    def post(self, body, headers=None, api=None):
        api = api if api is not None else FakeAPI([listing(), listing(run(9, event='workflow_dispatch'))])
        merged = {'Host': '113.44.239.137', 'X-PPMA-Run': '1', 'Content-Type': 'application/json',
                  'Origin': 'http://113.44.239.137:8088'}
        merged.update(headers or {})
        return api_response('POST', '/api/run', merged, body, runner(api))

    def test_get_without_a_token_still_answers(self):
        status, doc = api_response('GET', '/api/run', {}, b'', None)
        self.assertEqual(status, 200)
        self.assertFalse(doc['can_dispatch'])
        self.assertEqual(doc['lanes'], {})

    def test_a_post_without_a_token_is_refused_not_answered_ok(self):
        status, doc = api_response('POST', '/api/run', {}, b'{"lane": "nightly"}', None)
        self.assertEqual(status, 503)
        self.assertFalse(doc['ok'])
        self.assertEqual(doc['error'], 'no_token')

    def test_a_method_the_page_never_sends_is_refused_even_without_a_token(self):
        self.assertEqual(api_response('PUT', '/api/run', {}, b'', None)[0], 405)

    def test_the_static_copy_has_no_endpoint(self):
        self.assertEqual(api_response('GET', '/data/snapshot.json', {}, b'', None)[0], 404)

    def test_the_dispatch_header_is_required(self):
        status, doc = self.post(b'{"lane": "nightly"}', {'X-PPMA-Run': ''})
        self.assertEqual(status, 403)
        self.assertEqual(doc['error'], 'missing_request_header')

    def test_another_origin_is_refused(self):
        status, doc = self.post(b'{"lane": "nightly"}', {'Origin': 'https://evil.example'})
        self.assertEqual(status, 403)
        self.assertEqual(doc['error'], 'cross_origin')

    def test_a_form_cannot_dispatch(self):
        status, doc = self.post(b'lane=nightly', {'Content-Type': 'application/x-www-form-urlencoded'})
        self.assertEqual(status, 415)
        self.assertEqual(doc['error'], 'unsupported_media_type')

    def test_the_body_must_name_a_lane(self):
        self.assertEqual(self.post(b'{}')[0], 400)
        self.assertEqual(self.post(b'not json')[0], 400)
        self.assertEqual(self.post(b'{"lane": "release"}')[0], 404)

    def test_an_oversized_body_is_refused(self):
        self.assertEqual(self.post(b'{"lane": "' + b'x' * 5000 + b'"}')[0], 413)

    def test_a_dispatch_from_the_page_succeeds(self):
        api = FakeAPI([listing(), listing(run(9, event='workflow_dispatch'))])
        status, doc = self.post(b'{"lane": "nightly"}', api=api)
        self.assertEqual(status, 200)
        self.assertTrue(doc['ok'])
        self.assertEqual(len(api.dispatched()), 1)


class HttpTests(unittest.TestCase):
    """One real socket, so the handler's reading of the request is covered too."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        (Path(self.directory.name) / 'index.html').write_text('<html>board</html>', encoding='utf-8')
        self.api = FakeAPI([listing(), listing(run(9, event='workflow_dispatch'))])

        class Handler(DashboardHandler):
            runner = runner(self.api)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=self.directory.name))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.directory.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            answer = connection.getresponse()
            return answer.status, answer.getheader('Content-Type'), answer.read()
        finally:
            connection.close()

    def test_the_static_site_is_still_served(self):
        status, kind, body = self.request('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn('board', body.decode('utf-8'))

    def test_get_api_run_answers_json_without_caching(self):
        status, kind, body = self.request('GET', '/api/run')
        self.assertEqual(status, 200)
        self.assertIn('application/json', kind)
        self.assertTrue(json.loads(body)['can_dispatch'])

    def test_a_post_over_the_socket_dispatches_once(self):
        body = json.dumps({'lane': 'nightly'})
        status, _, answer = self.request('POST', '/api/run', body=body, headers={
            'Content-Type': 'application/json', 'X-PPMA-Run': '1'})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(answer)['ok'])
        self.assertEqual(len(self.api.dispatched()), 1)

    def test_a_post_without_the_header_is_refused_over_the_socket(self):
        status, _, answer = self.request('POST', '/api/run', body='{"lane": "nightly"}',
                                         headers={'Content-Type': 'application/json'})
        self.assertEqual(status, 403)
        self.assertEqual(self.api.dispatched(), [])

    def test_a_post_to_a_static_path_is_not_a_file_upload(self):
        status, _, _ = self.request('POST', '/index.html', body='x')
        self.assertEqual(status, 404)


if __name__ == '__main__':
    unittest.main()
