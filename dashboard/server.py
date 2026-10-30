#!/usr/bin/env python3
"""Loopback-only static preview, plus the overview page's two dispatch buttons.

The site itself is static (`publish.py` writes `dist/`); only the two buttons on the overview
page need a process that can reach api.github.com, so this server also answers:

    GET  /api/run   the latest run of each lane, and whether this copy may dispatch
    POST /api/run   dispatch one lane's workflow on `--ref` ({"lane": "nightly"|"weekly"})

The token comes from `GITHUB_TOKEN` in the environment (the unit's `EnvironmentFile`), rides in
the Authorization header only, and is never written to a response or a log line. Without a token
the page still serves and the buttons render disabled, as on the published static copy where
`/api/run` simply does not exist.
"""
import argparse
import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API = 'https://api.github.com'
API_PATH = '/api/run'
MAX_BODY = 4096
BODY_LIMIT = 64 * 1024
# A run in one of these states still owns the lane: a second dispatch would only queue beside it.
ACTIVE = frozenset(('queued', 'in_progress', 'pending', 'requested', 'waiting'))
LANES = {
    # `nightly.yml` gates its jobs on `schedule || inputs.night`, so a bare dispatch would start
    # nothing: the button passes the input the nightly's own timer resolves to true.
    'nightly': {'workflow': 'nightly.yml', 'inputs': {'night': 'true'}},
    # The weekly evidence lane is report-only and consumes the latest authenticated Nightly.
    'weekly': {'workflow': 'cadence-evidence.yml', 'inputs': {}},
}


def _bounded(text, limit=200):
    return ' '.join(str(text).split())[:limit]


def _error_message(raw):
    try:
        doc = json.loads(raw)
    except (TypeError, ValueError):
        return _bounded(raw)
    if isinstance(doc, dict) and doc.get('message'):
        return _bounded(doc['message'])
    return _bounded(raw)


def _moment(text):
    if not isinstance(text, str):
        return None
    try:
        return datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None


class GitHubAPI:
    """The only calls the board makes: one listing and one dispatch."""

    def __init__(self, token, *, api=API, timeout=20):
        self.token = (token or '').strip()
        self.api = api.rstrip('/')
        self.timeout = timeout

    def request(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode('utf-8')
        request = urllib.request.Request(self.api + path, data=data, method=method)
        request.add_header('Accept', 'application/vnd.github+json')
        request.add_header('X-GitHub-Api-Version', '2022-11-28')
        request.add_header('User-Agent', 'ppma-dashboard')
        # The token travels in a header, never in a URL, a log line or a subprocess's argv.
        if self.token:
            request.add_header('Authorization', 'Bearer ' + self.token)
        if data is not None:
            request.add_header('Content-Type', 'application/json')
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as answer:
                status, raw = answer.status, answer.read(1 << 20)
            if not raw:
                return status, None
            try:
                return status, json.loads(raw)
            except ValueError:
                return status, None
        except urllib.error.HTTPError as err:
            return err.code, {'message': _error_message(err.read(4096).decode('utf-8', 'replace'))}
        except (urllib.error.URLError, OSError) as err:
            return None, {'message': _error_message(getattr(err, 'reason', err))}
        except http.client.HTTPException as err:
            # A body cut short mid-read (`IncompleteRead`) or a garbled status line
            # (`BadStatusLine`) is not an OSError, so without this it escaped the handler and
            # an accepted dispatch — or a plain listing — surfaced as a 500.
            return None, {'message': _error_message(err)}


class Runner:
    """What the buttons can do, kept apart from the HTTP server so a test can drive it."""

    def __init__(self, api, repo, ref='main', lanes=None, *, retries=4, delay=1.0, pause=time.sleep):
        self.api = api
        self.repo = repo
        self.ref = ref
        self.lanes = dict(LANES if lanes is None else lanes)
        self.retries = retries
        self.delay = delay
        self.pause = pause

    def _workflow_path(self, workflow):
        return '/repos/%s/actions/workflows/%s' % (
            urllib.parse.quote(self.repo, safe='/'), urllib.parse.quote(workflow, safe=''))

    def _runs(self, workflow, count=1):
        return self.api.request('GET', self._workflow_path(workflow) + '/runs?per_page=%d' % count)

    def lane(self, key):
        workflow = self.lanes[key]['workflow']
        row = {'key': key, 'workflow': workflow,
               'workflow_url': 'https://github.com/%s/actions/workflows/%s' % (self.repo, workflow),
               'available': False, 'active': False, 'latest': None, 'error': None}
        status, doc = self._runs(workflow)
        if status != 200 or not isinstance(doc, dict):
            row['error'] = (doc or {}).get('message') if isinstance(doc, dict) else 'HTTP %s' % status
            return row
        row['available'] = True
        runs = doc.get('workflow_runs') or []
        if runs:
            latest = runs[0]
            row['active'] = latest.get('status') in ACTIVE
            row['latest'] = {'id': latest.get('id'), 'url': latest.get('html_url'),
                             'status': latest.get('status'), 'conclusion': latest.get('conclusion'),
                             'created_at': latest.get('created_at'), 'event': latest.get('event'),
                             'title': latest.get('display_title')}
        return row

    def status(self):
        return {'ok': True, 'repo': self.repo, 'ref': self.ref,
                'can_dispatch': bool(self.api.token),
                'lanes': dict((key, self.lane(key)) for key in self.lanes)}

    def dispatch(self, key):
        lane = self.lanes.get(key)
        if lane is None:
            return 404, {'ok': False, 'error': 'unknown_lane'}
        if not self.api.token:
            return 503, {'ok': False, 'error': 'no_token',
                         'message': 'the dashboard has no GITHUB_TOKEN, so it cannot dispatch'}
        state = self.lane(key)
        if state['error']:
            return 502, {'ok': False, 'error': 'unavailable', 'message': state['error']}
        if state['active']:
            # Dispatching again would queue or cancel beside a run someone already started.
            return 409, {'ok': False, 'error': 'already_running',
                         'message': 'this lane already has a run in progress',
                         'run_url': (state['latest'] or {}).get('url')}
        started = datetime.now(timezone.utc)
        body = {'ref': self.ref}
        if lane['inputs']:
            body['inputs'] = lane['inputs']
        status, doc = self.api.request('POST', self._workflow_path(lane['workflow']) + '/dispatches', body)
        if status != 204:
            return 502, {'ok': False, 'error': 'dispatch_failed', 'status': status,
                         'message': (doc or {}).get('message') if isinstance(doc, dict) else None}
        return 200, {'ok': True, 'lane': key, 'workflow': lane['workflow'],
                     'run': self._created(lane['workflow'], started)}

    def _created(self, workflow, since):
        """The run the dispatch just created. The API answers 204 with no body, so look it up."""
        for attempt in range(self.retries):
            status, doc = self._runs(workflow, 5)
            runs = (doc or {}).get('workflow_runs') if status == 200 and isinstance(doc, dict) else None
            for run in runs or []:
                created = _moment(run.get('created_at'))
                if run.get('event') == 'workflow_dispatch' and (
                        created is None or created >= since - timedelta(minutes=2)):
                    return {'id': run.get('id'), 'url': run.get('html_url'),
                            'status': run.get('status'), 'created_at': run.get('created_at')}
            if attempt + 1 < self.retries:
                self.pause(self.delay)
        return None


def api_response(method, path, headers, body, runner):
    """Every /api/run answer as plain data; the handler only serializes it."""
    if path.rstrip('/') != API_PATH.rstrip('/'):
        return 404, {'ok': False, 'error': 'not_found'}
    if method not in ('GET', 'POST'):
        return 405, {'ok': False, 'error': 'method_not_allowed'}
    if runner is None:
        # A token-less copy can still be read, so GET keeps its 200 and the buttons stay
        # disabled; a POST is not a successful no-op, it is a request this copy cannot serve,
        # and it is refused here exactly as `Runner.dispatch` refuses one.
        if method == 'GET':
            return 200, {'ok': True, 'can_dispatch': False, 'lanes': {}, 'error': 'no_token'}
        return 503, {'ok': False, 'can_dispatch': False, 'error': 'no_token',
                     'message': 'the dashboard has no GITHUB_TOKEN, so it cannot dispatch'}
    if method == 'GET':
        return 200, runner.status()
    # A form or an <img> cannot send this header, and a cross-origin fetch that could would
    # have to pass a CORS preflight: together they are the board's CSRF guard.
    if headers.get('X-PPMA-Run') != '1':
        return 403, {'ok': False, 'error': 'missing_request_header'}
    origin = headers.get('Origin')
    if origin and urllib.parse.urlsplit(origin).hostname != (headers.get('Host') or '').split(':')[0]:
        return 403, {'ok': False, 'error': 'cross_origin'}
    kind = (headers.get('Content-Type') or '').split(';')[0].strip().lower()
    if kind != 'application/json':
        return 415, {'ok': False, 'error': 'unsupported_media_type'}
    if len(body) > MAX_BODY:
        return 413, {'ok': False, 'error': 'body_too_large'}
    try:
        doc = json.loads(body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return 400, {'ok': False, 'error': 'bad_request'}
    key = doc.get('lane') if isinstance(doc, dict) else None
    if not isinstance(key, str):
        return 400, {'ok': False, 'error': 'missing_lane'}
    return runner.dispatch(key)


class DashboardHandler(SimpleHTTPRequestHandler):
    runner = None

    def _json(self, status, doc):
        payload = json.dumps(doc, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(payload)

    def _api(self, method):
        body = b''
        if method == 'POST':
            try:
                length = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                length = BODY_LIMIT + 1
            if length > BODY_LIMIT:
                # Read nothing and drop the connection: a half-read body would be parsed as
                # the next request on this keep-alive socket.
                self.close_connection = True
                return self._json(413, {'ok': False, 'error': 'body_too_large'})
            if length > 0:
                body = self.rfile.read(length)
        try:
            status, doc = api_response(method, self.path.split('?', 1)[0], self.headers, body, self.runner)
        except Exception as err:  # noqa: BLE001 - one bad request must not stop the server
            status, doc = 500, {'ok': False, 'error': 'internal', 'message': type(err).__name__}
        self._json(status, doc)

    def do_GET(self):
        if self.path.split('?', 1)[0].startswith('/api/'):
            return self._api('GET')
        return super().do_GET()

    def do_POST(self):
        if self.path.split('?', 1)[0].startswith('/api/'):
            return self._api('POST')
        self._json(404, {'ok': False, 'error': 'not_found'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1', choices=('127.0.0.1', 'localhost'))
    parser.add_argument('--port', default=8790, type=int)
    parser.add_argument('--directory', type=Path, default=ROOT / 'dist')
    parser.add_argument('--repo', default=os.environ.get('PPMA_DASHBOARD_REPO', 'Jianyu010/PPMA'))
    parser.add_argument('--ref', default='main', help='branch the two buttons dispatch on')
    args = parser.parse_args()
    if not (args.directory / 'index.html').is_file():
        parser.error('generate the site with python3 publish.py first')
    token = os.environ.get('GITHUB_TOKEN', '').strip()
    if token:
        DashboardHandler.runner = Runner(GitHubAPI(token), args.repo, args.ref)
    server = ThreadingHTTPServer((args.host, args.port), partial(DashboardHandler, directory=str(args.directory)))
    print('Static preview: http://%s:%d/ (dispatch %s on %s)'
          % (args.host, args.port, 'enabled' if token else 'disabled: no GITHUB_TOKEN', args.ref), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
