"""HTTP boundary tests use a loopback port-zero server and an in-memory fake engine."""
import copy
import http.client
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

import engine
import server
from approval import digest, event_digest
from tools import run_project


class FakeStore:
    def __init__(self):
        self.lookups = []
        self.run = {
            'id': 'run12345', 'title': 'Temporary test run', 'status': 'paused',
            'mode': 'live', 'model': 'fake-model', 'created_at': 'test-created',
            'updated_at': 'test-updated', 'draft': 'A draft for audit.',
            'review': {'verdict': 'pass', 'summary': 'Test only', 'issues': []},
            'events': [], 'tasks': [],
        }

    def get(self, rid):
        self.lookups.append(rid)
        if rid != self.run['id']:
            raise KeyError(rid)
        return copy.deepcopy(self.run)

    def summaries(self, price_table=None):
        return [{'id': self.run['id'], 'status': self.run['status'], 'task_count': 0}]


class FakeEngine:
    def __init__(self):
        self.store = FakeStore()
        self.calls = []
        self.failure = None
        self.price_table = {'path': 'fake-prices.json', 'default_currency': 'USD',
                            'channels': {}, 'prices': [], 'error': None}

    def call(self, action, *args, **kwargs):
        self.calls.append((action, args, kwargs))
        if self.failure:
            raise self.failure
        return {'id': 'run12345', 'status': 'idle' if action == 'create' else 'running'}

    def create(self, project, mode, dry=None):
        return self.call('create', project, mode, **({'dry': dry} if dry is not None else {}))

    def retry(self, rid, task_id):
        return self.call('retry', rid, task_id)

    def launch(self, rid, **kwargs):
        return self.call('launch', rid, **kwargs)

    def pause(self, rid):
        return self.call('pause', rid)

    def cancel(self, rid):
        return self.call('cancel', rid)


class WorkbenchHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / 'public').mkdir()
        (root / 'examples').mkdir()
        (root / 'public/index.html').write_text('<h1>Temporary page</h1>', encoding='utf-8')
        (root / 'public/app.js').write_text('/* temporary app */', encoding='utf-8')
        (root / 'public/styles.css').write_text('/* temporary style */', encoding='utf-8')
        (root / 'examples/name-reveal.json').write_text('{"title":"test example"}', encoding='utf-8')
        (root / 'outside.txt').write_text('PRIVATE_FILE_MUST_NOT_LEAK', encoding='utf-8')
        (root / 'public/private.txt').write_text('PRIVATE_STATIC_FILE', encoding='utf-8')
        (root / 'data').mkdir()
        (root / 'data/run.json').write_text('PRIVATE_PERSISTED_RUN', encoding='utf-8')
        self.key = 'not-a-credential-http-test-only'
        self.key_patch = mock.patch.object(server, 'read_key', return_value=self.key)
        self.key_reader = self.key_patch.start()
        self.addCleanup(self.key_patch.stop)
        self.root_patch = mock.patch.object(server, 'ROOT', root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.log_patch = mock.patch.object(server.Handler, 'log_message')
        self.log_patch.start()
        self.addCleanup(self.log_patch.stop)
        self.fake = FakeEngine()
        self.httpd = server.WorkbenchServer(('127.0.0.1', 0), self.fake)
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={'poll_interval': 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.port = self.httpd.server_port
        self.origin = f'http://127.0.0.1:{self.port}'

    def stop_server(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(2)
        self.assertFalse(self.thread.is_alive())

    def request(self, method, path, body=None, headers=None):
        headers = dict(headers or {})
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        if method == 'POST':
            headers.setdefault('Content-Type', 'application/json')
            if body is None:
                body = b'{}'
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        try:
            conn.request(method, path, body=body, headers=headers)
            result = conn.getresponse()
            return result.status, dict(result.getheaders()), result.read()
        finally:
            conn.close()

    def test_offline_server_never_checks_credentials_and_blocks_live_launches(self):
        self.httpd.offline_only = True
        status, _, body = self.request('GET', '/api/config')
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)['live_available'])
        self.assertFalse(json.loads(body)['credential_configured'])
        for path, payload in (
            ('/api/runs', {'mode': 'live', 'project': {}}),
            ('/api/runs/run12345/start', {}),
            ('/api/runs/run12345/retry', {'task_id': 'T001'}),
        ):
            self.assertEqual(self.request('POST', path, payload)[0], 400)
        self.assertEqual(self.fake.calls, [])
        self.key_reader.assert_not_called()
        self.assertEqual(self.request('POST', '/api/runs', {'mode': 'dry', 'scenario': 'rehearsal'})[0], 201)

    def test_cross_origin_posts_are_rejected_before_engine_or_credential_access(self):
        origins = ('https://attacker.invalid', 'null', 'http://localhost:1',
                   f'https://127.0.0.1:{self.port}',
                   f'http://127.0.0.1:{self.port}.attacker.invalid')
        paths = ('/api/runs', '/api/runs/run12345/start',
                 '/api/runs/run12345/pause', '/api/runs/run12345/cancel', '/api/runs/run12345/retry')
        for origin in origins:
            for path in paths:
                with self.subTest(origin=origin, path=path):
                    status, headers, body = self.request('POST', path, {'project': {}},
                                                         {'Origin': origin})
                    self.assertEqual(status, 403)
                    self.assertIn('error', json.loads(body))
                    self.assertNotIn('Access-Control-Allow-Origin', headers)
        self.assertEqual(self.fake.calls, [])
        self.key_reader.assert_not_called()

    def test_cross_site_fetch_and_untrusted_hosts_are_blocked(self):
        for headers in (
                {'Sec-Fetch-Site': 'cross-site'},
                {'Origin': self.origin, 'Sec-Fetch-Site': 'cross-site'},
                {'Host': f'attacker.invalid:{self.port}'},
                {'Host': f'127.0.0.1.attacker.invalid:{self.port}'},
                {'Host': '127.0.0.1'},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.request('POST', '/api/runs', {}, headers)[0], 403)
                self.assertEqual(self.request('GET', '/api/config', headers=headers)[0], 403)
        self.assertEqual(self.fake.calls, [])
        self.key_reader.assert_not_called()

    def test_same_origin_creation_and_actions_forward_only_expected_arguments(self):
        submitted = {'title': 'Caller project'}
        status, _, body = self.request('POST', '/api/runs', {'project': submitted, 'mode': 'live'},
                                       {'Origin': self.origin})
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)['id'], 'run12345')
        self.assertEqual(self.fake.calls[-1], ('create', (submitted, 'live'), {}))
        for action, method in (('start', 'launch'), ('step', 'launch'),
                               ('pause', 'pause'), ('cancel', 'cancel')):
            with self.subTest(action=action):
                status, _, _ = self.request('POST', '/api/runs/run12345/' + action,
                                            {'additional_turns': 3}, {'Origin': self.origin})
                self.assertEqual(status, 202)
                expected = {'continuous': action == 'start', 'additional_turns': 3} if method == 'launch' else {}
                self.assertEqual(self.fake.calls[-1], (method, ('run12345',), expected))
        status, _, _ = self.request('POST', '/api/runs', {'project': submitted},
                                    {'Host': f'localhost:{self.port}',
                                     'Origin': f'http://localhost:{self.port}'})
        self.assertEqual(status, 201)
        self.assertEqual(self.fake.calls[-1], ('create', (submitted, 'demo'), {}))

    def test_invalid_json_encoding_or_shape_never_reaches_engine(self):
        for body in (b'{', b'not-json', b'[]', b'null', b'"text"', b'\xff'):
            with self.subTest(body=body):
                status, _, data = self.request('POST', '/api/runs', body)
                self.assertEqual(status, 400)
                self.assertIn('error', json.loads(data))
        self.assertEqual(self.fake.calls, [])

    def test_request_media_and_size_limits_reject_before_engine(self):
        cases = [
            ({'Content-Type': 'text/plain'}, b'{}', 415),
            ({'Content-Length': '0'}, b'', 400),
            ({'Content-Length': '-1'}, b'', 400),
            ({'Content-Length': str(1024 * 1024 + 1)}, b'{}', 400),
            ({'Content-Length': 'not-an-integer'}, b'{}', 400),
        ]
        for headers, body, expected in cases:
            with self.subTest(headers=headers):
                self.assertEqual(self.request('POST', '/api/runs', body, headers)[0], expected)
        self.assertEqual(self.fake.calls, [])

    def test_engine_errors_have_stable_status_and_internal_details_are_redacted(self):
        failures = [
            (engine.ValidationError('Invalid project.'), 400),
            (engine.BusyError('A task is already active.'), 409),
            (KeyError('missing run'), 404),
            (RuntimeError('PRIVATE_EXCEPTION_DETAIL'), 500),
        ]
        for failure, expected in failures:
            with self.subTest(failure=type(failure).__name__):
                self.fake.failure = failure
                status, _, body = self.request('POST', '/api/runs/run12345/start')
                self.assertEqual(status, expected)
                self.assertIn('error', json.loads(body))
                self.assertNotIn('PRIVATE_EXCEPTION_DETAIL', body.decode())
                self.assertNotIn(self.key, body.decode())

    def test_static_routes_do_not_allow_traversal_or_arbitrary_files(self):
        paths = [
            '/../outside.txt', '/public/../outside.txt', '/%2e%2e/outside.txt',
            '/%2e%2e%2foutside.txt', '/..%5coutside.txt', '/public/private.txt',
            '/private.txt', '/data/run.json', '/engine.py', '/server.py',
            '/app.js/../../outside.txt', '/%252e%252e/outside.txt',
            '/api/runs/../../outside.txt',
        ]
        for path in paths:
            with self.subTest(path=path):
                status, _, body = self.request('GET', path)
                self.assertEqual(status, 404)
                for secret in ('PRIVATE_FILE_MUST_NOT_LEAK', 'PRIVATE_STATIC_FILE', 'PRIVATE_PERSISTED_RUN'):
                    self.assertNotIn(secret, body.decode())
        self.assertEqual(self.fake.calls, [])
        for path, expected_type in (('/', 'text/html'), ('/app.js', 'text/javascript'),
                                    ('/styles.css', 'text/css')):
            with self.subTest(path=path):
                status, headers, _ = self.request('GET', path)
                self.assertEqual(status, 200)
                self.assertTrue(headers['Content-Type'].startswith(expected_type))

    def test_config_reports_only_presence_and_all_responses_have_security_headers(self):
        status, headers, body = self.request('GET', '/api/config')
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertIs(payload['credential_configured'], True)
        self.assertNotIn(self.key, body.decode())
        prices = payload['prices']
        self.assertEqual(prices['file'], 'fake-prices.json')
        self.assertIs(prices['loaded'], True)
        # 未配置端点时渠道回落到 'default'，不再是端点串本身。
        self.assertEqual(prices['channel'], engine.ENDPOINT or 'default')
        self.assertEqual(prices['priced_entries'], 0)
        self.assertEqual(prices['default_currency'], 'USD')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(headers['Referrer-Policy'], 'no-referrer')
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
        self.assertNotIn('Access-Control-Allow-Origin', headers)
        self.assertEqual(int(headers['Content-Length']), len(body))

    def test_run_detail_and_exports_preserve_audit_and_attachment_type(self):
        detail_expected = {**self.fake.store.run,
                           'cost': engine.run_cost(self.fake.price_table, self.fake.store.run),
                           'delivery': {'approved': False}}
        for path, expected in (('/api/runs/run12345', detail_expected),
                               ('/api/runs/run12345/export.json', self.fake.store.run)):
            with self.subTest(path=path):
                status, headers, body = self.request('GET', path)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), expected)
                if path.endswith('export.json'):
                    self.assertEqual(headers['Content-Disposition'],
                                     'attachment; filename="story-audit-run12345.json"')
        status, headers, body = self.request('GET', '/api/runs/run12345/export.md')
        self.assertEqual(status, 200)
        self.assertIn('text/markdown', headers['Content-Type'])
        self.assertIn('attachment;', headers['Content-Disposition'])
        self.assertIn('A draft for audit.', body.decode())
        self.assertIn('作者审计视图', body.decode())
        self.assertIn('## 费用', body.decode())
        self.assertIn('本次运行没有任务记录', body.decode())
        self.assertNotIn(self.key, body.decode())

    def test_retry_requires_explicit_attempt_and_records_conflicts(self):
        path = '/api/runs/run12345/retry'
        for body in ({}, {'task_id': 2}, {'task_id': ' T008 '}, {'task_id': []}):
            self.assertEqual(self.request('POST', path, body)[0], 400)
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.request('POST', path, {'task_id': 'T008', 'additional_turns': 7})[0], 202)
        self.assertEqual(self.fake.calls, [('retry', ('run12345', 'T008'), {})])
        self.fake.failure = engine.BusyError('已有尝试执行中。')
        self.assertEqual(self.request('POST', path, {'task_id': 'T008'})[0], 409)
        self.fake.failure = engine.ValidationError('旧的失败尝试已处理。')
        self.assertEqual(self.request('POST', path, {'task_id': 'T008'})[0], 400)

    def test_dry_catalog_and_creation_use_fixed_fixture_without_reading_credential(self):
        status, _, data = self.request('GET', '/api/dry/scenarios')
        self.assertEqual(status, 200)
        self.assertIn('rehearsal', [item['name'] for item in json.loads(data)['scenarios']])
        for body in ({'mode': 'dry'}, {'mode': 'dry', 'scenario': 'no-such-scenario'},
                     {'mode': 'dry', 'scenario': 'rehearsal', 'project': {}},
                     {'mode': 'dry', 'scenario': 'rehearsal', 'protocol': 'arbitrary'},
                     {'mode': 'live', 'scenario': 'rehearsal'}):
            self.assertEqual(self.request('POST', '/api/runs', body)[0], 400)
        self.assertEqual(self.fake.calls, [])
        params = {'scenario': 'rehearsal', 'protocol': 'openai'}
        self.assertEqual(self.request('POST', '/api/runs', {'mode': 'dry', **params})[0], 201)
        self.assertEqual(self.fake.calls[-1], ('create', (server.scenario_project('rehearsal'), 'dry'), {'dry': params}))
        self.key_reader.assert_not_called()

    def use_approved_run(self, mode='live'):
        run = self.fake.store.run
        draft = '已核验的终稿。\n只保留正文。'
        review = {'verdict': 'pass', 'summary': 'approved', 'issues': []}
        sha = digest(draft)
        run.update(workflow_version=2, status='completed', phase='done', mode=mode,
                   project={'para_max_len': 0, 'max_actor_turns': 2, 'max_staff_turns': 1},
                   draft=draft, review=review,
                   draft_version={'id': 'D001', 'writer_task_id': 'T001', 'sha256': sha,
                                  'event_ids': [], 'event_sha256': event_digest([]),
                                  'mechanical_issues': [], 'event_spans': []},
                   approval={'draft_id': 'D001', 'sha256': sha, 'event_ids': [], 'event_spans': [],
                             'line_links': [], 'writer_task_id': 'T001', 'reviewer_task_id': 'T002',
                             'segmenter_task_id': None},
                   tasks=[{'id': 'T001', 'seq': 1, 'kind': 'writer', 'status': 'completed', 'output': draft},
                          {'id': 'T002', 'seq': 2, 'kind': 'reviewer', 'status': 'completed', 'output': review,
                           'reviewed_version': 'D001', 'reviewed_sha256': sha}])
        run['draft_version']['project_sha256'] = event_digest(run['project'])
        return run, draft

    def test_final_gates_current_approval_and_preserves_exact_body(self):
        path = '/api/runs/run12345'
        self.assertEqual(self.request('GET', path + '/final.md')[0], 409)
        run, draft = self.use_approved_run(mode='dry')
        status, headers, body = self.request('GET', path + '/final.md')
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Type'], 'text/markdown; charset=utf-8')
        self.assertEqual(headers['Content-Disposition'], 'attachment; filename="story-dry-test-final-run12345.md"')
        self.assertEqual(headers['X-Story-Mode'], 'dry')
        self.assertEqual(body, draft.encode('utf-8'))
        run['budget_extensions'] = [{'target': 'staff', 'turns': 2, 'reason': '交代前因'}]
        detail = json.loads(self.request('GET', path)[2])
        self.assertEqual(detail['delivery'], {'approved': True})
        self.assertEqual(detail['budget_remaining']['staff_limit'], 3)
        self.assertEqual(detail['budget_remaining']['total_extension'], engine.MAX_EXTRA_TURNS - 2)
        for status in ('paused', 'error', 'rejected', 'cancelled'):
            run['status'] = status
            code, _, body = self.request('GET', path + '/final.md')
            self.assertEqual(code, 409)
            self.assertNotIn(draft, body.decode())
        run['status'] = 'completed'
        run['draft_version']['id'] = 'D003'
        self.assertEqual(self.request('GET', path + '/final.md')[0], 409)
        self.assertEqual(json.loads(self.request('GET', path)[2])['delivery'], {'approved': False})
        self.assertEqual(self.request('GET', path + '/final.md', headers={'Origin': 'https://attacker.invalid'})[0], 403)

    def test_cli_no_file_on_failure_explicit_retry_and_exact_approved_out(self):
        out = Path(self.tmp.name) / 'new-target' / 'test.md'
        args = ['--run', 'run12345', '--base', self.origin, '--quiet', '--no-autostart', '--out', str(out)]
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(run_project.main(args), 1)
            self.assertFalse(out.parent.exists())
            self.assertEqual(self.fake.calls, [])
            run, draft = self.use_approved_run(mode='dry')
            self.assertEqual(run_project.main(args), 0)
            self.assertEqual(out.read_bytes(), draft.encode('utf-8'))
            run.update(status='rejected', retry_task_id=None)
            self.assertEqual(run_project.main(args), 1)
            self.assertEqual(out.read_bytes(), draft.encode('utf-8'))
            run.update(status='paused', phase='hold', retry_task_id='T003')
            self.assertEqual(run_project.main(args + ['--retry-task', 'T003']), 1)
            self.assertEqual(self.fake.calls, [('retry', ('run12345', 'T003'), {})])

    def test_unknown_runs_and_actions_return_404_without_dispatch(self):
        for path in ('/api/runs/missing', '/api/runs/run12345/unknown',
                     '/api/runs/run12345/export.json/extra'):
            with self.subTest(method='GET', path=path):
                self.assertEqual(self.request('GET', path)[0], 404)
        for path in ('/api/runs/run12345/unknown', '/api/runs/run12345/start/extra', '/outside'):
            with self.subTest(method='POST', path=path):
                self.assertEqual(self.request('POST', path)[0], 404)
        self.assertEqual(self.fake.calls, [])
