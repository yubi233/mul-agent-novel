"""Live transport contract tested against an ephemeral, local fake HTTP gateway."""
import io
import json
import tempfile
import threading
import unittest
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib import error

import engine
from helpers import project


class GatewayHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers['Content-Length']))
        self.server.requests.append({
            'path': self.path, 'body': json.loads(body),
            'key': self.headers.get('x-api-key'),
        })
        status, data = self.server.responses.popleft()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class LiveProviderTests(unittest.TestCase):
    def setUp(self):
        # Neither process environment nor the user's credential file is inspected.
        self.fake_key = 'not-a-credential-unit-test-only'
        self.key_patch = mock.patch.object(engine, 'read_key', return_value=self.fake_key)
        self.key_patch.start()
        self.addCleanup(self.key_patch.stop)
        self.gateway = ThreadingHTTPServer(('127.0.0.1', 0), GatewayHandler)
        self.gateway.responses = deque()
        self.gateway.requests = []
        self.thread = threading.Thread(target=self.gateway.serve_forever,
                                       kwargs={'poll_interval': 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_gateway)
        endpoint = f'http://127.0.0.1:{self.gateway.server_port}/fake-gateway'
        self.endpoint_patch = mock.patch.object(engine, 'ENDPOINT', endpoint)
        self.model_patch = mock.patch.object(engine, 'MODEL', 'requested-test-model')
        self.endpoint_patch.start()
        self.model_patch.start()
        self.addCleanup(self.endpoint_patch.stop)
        self.addCleanup(self.model_patch.stop)
        self.payload = {'system': 'Test system prompt.',
                        'messages': [{'role': 'user', 'content': 'Test input.'}],
                        'projection': {'self': 'Do not send this internal audit field.'}}
        self.provider = engine.LiveProvider()

    def stop_gateway(self):
        self.gateway.shutdown()
        self.gateway.server_close()
        self.thread.join(2)
        self.assertFalse(self.thread.is_alive())

    def enqueue(self, value, *, status=200):
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.gateway.responses.append((status, data))

    def completion(self, text='model text', stop_reason='end_turn'):
        return {'id': 'fake-completion', 'model': 'actual-test-model',
                'content': [{'type': 'text', 'text': text}],
                'stop_reason': stop_reason, 'usage': {'input_tokens': 4, 'output_tokens': 2}}

    def test_normal_completion_sends_no_tools_or_internal_projection(self):
        value = self.completion()
        value['content'] = [{'type': 'thinking', 'thinking': 'PRIVATE_MODEL_REASONING'},
                            {'type': 'text', 'text': 'first '},
                            {'type': 'text', 'text': 'second'}]
        self.enqueue(value)
        result = self.provider.complete('actor', self.payload, {})
        sent = self.gateway.requests[0]
        self.assertEqual(sent['path'], '/fake-gateway/v1/messages')
        self.assertEqual(sent['key'], self.fake_key)
        self.assertEqual(sent['body'], {
            'model': 'requested-test-model', 'max_tokens': 12000,
            'system': self.payload['system'], 'messages': self.payload['messages'],
        })
        self.assertEqual(result['raw_output'], 'first second')
        self.assertEqual(result['model'], 'actual-test-model')
        self.assertEqual(result['requested_model'], 'requested-test-model')
        self.assertEqual(result['stop_reason'], 'end_turn')
        self.assertEqual(result['response_id'], 'fake-completion')
        self.assertNotIn(self.fake_key, json.dumps(result))
        self.assertNotIn('PRIVATE_MODEL_REASONING', json.dumps(result))

    def test_truncation_missing_stop_and_tool_completion_are_not_success(self):
        for reason in ('max_tokens', 'tool_use', 'stop_sequence', None):
            with self.subTest(reason=reason):
                value = self.completion('PARTIAL_OUTPUT', reason)
                if reason is None:
                    del value['stop_reason']
                self.enqueue(value)
                with self.assertRaises(engine.ModelError) as caught:
                    self.provider.complete('controller', self.payload, {})
                self.assertEqual(caught.exception.response['raw_output'], 'PARTIAL_OUTPUT')
                self.assertEqual(caught.exception.response['stop_reason'], reason)
                self.assertIn('未正常结束', str(caught.exception))
                self.assertNotIn(self.fake_key, str(caught.exception))
        self.assertEqual(len(self.gateway.requests), 4)

    def test_empty_and_nontext_completions_are_rejected(self):
        values = [self.completion(' \n\t '), self.completion('')]
        tool = self.completion()
        tool['content'] = [{'type': 'tool_use', 'name': 'must_not_execute', 'input': {}}]
        values.append(tool)
        for value in values:
            with self.subTest(value=value):
                self.enqueue(value)
                with self.assertRaisesRegex(engine.ModelError, '空文本'):
                    self.provider.complete('writer', self.payload, {})

    def test_invalid_gateway_json_and_http_error_fail_without_retry(self):
        for status, body, expected in (
                (200, b'{not JSON', '无效 JSON'),
                (503, b'upstream detail must not appear in an exception', 'HTTP 503')):
            with self.subTest(status=status):
                before = len(self.gateway.requests)
                self.enqueue(body, status=status)
                with self.assertRaisesRegex(engine.ModelError, expected) as caught:
                    self.provider.complete('reviewer', self.payload, {})
                self.assertEqual(len(self.gateway.requests), before + 1)
                self.assertNotIn('upstream detail', str(caught.exception))
                self.assertNotIn(self.fake_key, str(caught.exception))

    def test_malformed_completion_envelopes_raise_model_error_without_retry(self):
        invalid_values = [
            None, [], 'a JSON string',
            {'content': None, 'stop_reason': 'end_turn'},
            {'content': [None], 'stop_reason': 'end_turn'},
            {'content': [{'type': 'text', 'text': None}], 'stop_reason': 'end_turn'},
            {'content': [{'type': 'text', 'text': 12}], 'stop_reason': 'end_turn'},
        ]
        for value in invalid_values:
            with self.subTest(value=value):
                before = len(self.gateway.requests)
                self.enqueue(value)
                with self.assertRaises(engine.ModelError) as caught:
                    self.provider.complete('controller', self.payload, {})
                self.assertEqual(len(self.gateway.requests), before + 1)
                self.assertNotIn(self.fake_key, str(caught.exception))

    def test_http_error_closes_response_before_returning_sanitized_failure(self):
        stream = io.BytesIO(b'PRIVATE_GATEWAY_BODY')
        self.addCleanup(stream.close)
        failure = error.HTTPError('http://127.0.0.1/fake', 503, 'Unavailable', {}, stream)
        with mock.patch.object(engine.request, 'urlopen', side_effect=failure) as opening:
            with self.assertRaisesRegex(engine.ModelError, 'HTTP 503') as caught:
                self.provider.complete('actor', self.payload, {})
        self.assertTrue(stream.closed, 'HTTP error response must not leak its connection')
        opening.assert_called_once()
        self.assertNotIn('PRIVATE_GATEWAY_BODY', str(caught.exception))

    def test_timeout_is_reported_as_uncertain_without_retry_or_sensitive_details(self):
        for failure in (TimeoutError('PRIVATE_TRANSPORT_DETAIL'),
                        error.URLError('PRIVATE_TRANSPORT_DETAIL')):
            with self.subTest(failure=type(failure).__name__):
                with mock.patch.object(engine.request, 'urlopen', side_effect=failure) as opening:
                    with self.assertRaisesRegex(engine.ModelError, '状态可能不确定') as caught:
                        self.provider.complete('actor', self.payload, {})
                opening.assert_called_once()
                self.assertEqual(opening.call_args.kwargs['timeout'], engine.TIMEOUT)
                self.assertNotIn('PRIVATE_TRANSPORT_DETAIL', str(caught.exception))
                self.assertNotIn(self.fake_key, str(caught.exception))
        self.assertEqual(self.gateway.requests, [])

    def test_remote_endpoint_is_rejected_before_any_connection(self):
        with mock.patch.object(engine, 'ENDPOINT', 'https://example.invalid/api'):
            with mock.patch.object(engine.request, 'urlopen') as opening:
                with self.assertRaisesRegex(engine.ModelError, '本机模型网关'):
                    self.provider.complete('actor', self.payload, {})
                opening.assert_not_called()

    def test_oversized_response_is_rejected_at_read_limit(self):
        # An in-memory HTTP response avoids transmitting megabytes merely to test the cap.
        stream = io.BytesIO(b'x' * (4 * 1024 * 1024 + 1))
        with mock.patch.object(engine.request, 'urlopen', return_value=stream):
            with self.assertRaisesRegex(engine.ModelError, '大小限制'):
                self.provider.complete('writer', self.payload, {})

    def test_truncated_response_remains_auditable_and_cannot_enter_next_phase(self):
        self.enqueue(self.completion('{"action":"dispatch"', 'max_tokens'))
        with tempfile.TemporaryDirectory() as directory:
            app = engine.Engine(directory, providers={'live': self.provider, 'demo': engine.DemoProvider()}, auto_retries=0)
            run = app.create(project(), 'live')
            app.launch(run['id'], continuous=False)
            app.worker.join(3)
            self.assertFalse(app.worker.is_alive())
            final = app.store.get(run['id'])
            self.assertEqual(final['status'], 'paused')
            self.assertEqual(final['phase'], 'checkpoint')
            self.assertEqual(len(final['tasks']), 1)
            self.assertIsNone(final['pending_candidate'])
            self.assertEqual(final['events'], run['events'])
            task = final['tasks'][0]
            self.assertEqual(task['status'], 'error')
            self.assertEqual(task['raw_output'], '{"action":"dispatch"')
            self.assertEqual(task['stop_reason'], 'max_tokens')
            self.assertIsNone(task['output'])
            self.assertIsNone(app.active_id)
            persisted = (Path(directory) / (run['id'] + '.json')).read_text(encoding='utf-8')
            self.assertEqual(json.loads(persisted), final)
            self.assertNotIn(self.fake_key, persisted)
            self.assertNotIn(self.fake_key, engine.export_markdown(final))
        self.assertEqual(len(self.gateway.requests), 1)


class TimeoutConfigTests(unittest.TestCase):
    """Slow local gateways need a longer budget; bad input must never crash import."""

    def env(self, value):
        return mock.patch.dict('os.environ', {} if value is None else {'STORY_TIMEOUT': value})

    def test_default_is_six_hundred_seconds(self):
        with self.env(None):
            self.assertEqual(engine._timeout(), 600.0)

    def test_explicit_value_within_range_is_used(self):
        with self.env('420'):
            self.assertEqual(engine._timeout(), 420.0)
        with self.env('30'):
            self.assertEqual(engine._timeout(), 30.0)
        with self.env('3600'):
            self.assertEqual(engine._timeout(), 3600.0)

    def test_invalid_or_out_of_range_falls_back_without_raising(self):
        for value in ('abc', '', '29', '3601', '-5', 'NaN', 'inf'):
            with self.subTest(value=value), self.env(value):
                self.assertEqual(engine._timeout(), 600.0)

    def test_request_uses_configured_timeout(self):
        with self.env('900'):
            with mock.patch.object(engine, 'TIMEOUT', engine._timeout()), \
                 mock.patch.object(engine.request, 'urlopen', side_effect=TimeoutError('x')) as opening, \
                 mock.patch.object(engine, 'read_key', return_value='k'):
                with self.assertRaises(engine.ModelError):
                    # 模型与端点是必填项，测试显式给出，只考察超时。
                    engine.LiveProvider(endpoint='http://127.0.0.1:9', model='m').complete(
                        'actor', {'system': 's', 'messages': [{'role': 'user', 'content': 'u'}]}, {})
            self.assertEqual(opening.call_args.kwargs['timeout'], 900.0)


class OpenAIProtocolTests(unittest.TestCase):
    """openai 协议：system 合进 messages、Bearer 鉴权、usage 归一。"""

    def setUp(self):
        self.key_patch = mock.patch.object(engine, 'read_key', return_value='test-key')
        self.key_patch.start()
        self.addCleanup(self.key_patch.stop)
        self.gateway = ThreadingHTTPServer(('127.0.0.1', 0), GatewayHandler)
        self.gateway.responses = deque()
        self.gateway.requests = []
        self.thread = threading.Thread(target=self.gateway.serve_forever,
                                       kwargs={'poll_interval': 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.env = mock.patch.dict('os.environ', {'STORY_PROTOCOL': 'openai'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.endpoint_patch = mock.patch.object(
            engine, 'ENDPOINT', f'http://127.0.0.1:{self.gateway.server_port}/fake')
        self.endpoint_patch.start()
        self.addCleanup(self.endpoint_patch.stop)
        p = mock.patch.object(engine, 'MODEL', 'deepseek/deepseek-v4.1-flash')
        p.start()
        self.addCleanup(p.stop)
        self.payload = {'system': 'SYS', 'messages': [{'role': 'user', 'content': 'IN'}]}
        self.provider = engine.LiveProvider()

    def _stop(self):
        self.gateway.shutdown()
        self.gateway.server_close()
        self.thread.join(2)

    def chat(self, text='模型正文', finish='stop', usage=None):
        return {'id': 'chatcmpl-1', 'model': 'deepseek-v4.1-flash',
                'choices': [{'index': 0, 'finish_reason': finish,
                             'message': {'role': 'assistant', 'content': text}}],
                'usage': usage or {'prompt_tokens': 11, 'completion_tokens': 7}}

    def enqueue(self, value, status=200):
        self.gateway.responses.append((status, json.dumps(value).encode()))

    def test_hits_chat_completions_with_system_message_and_bearer(self):
        self.enqueue(self.chat())
        result = self.provider.complete('actor', self.payload, {})
        sent = self.gateway.requests[-1]
        self.assertTrue(sent['path'].endswith('/v1/chat/completions'))
        self.assertEqual(sent['body']['messages'][0], {'role': 'system', 'content': 'SYS'})
        self.assertEqual(sent['body']['messages'][1], {'role': 'user', 'content': 'IN'})
        self.assertEqual(sent['body']['model'], 'deepseek/deepseek-v4.1-flash')
        self.assertEqual(result['raw_output'], '模型正文')

    def test_usage_is_normalized_to_anthropic_field_names(self):
        self.enqueue(self.chat(usage={'prompt_tokens': 100, 'completion_tokens': 42,
                                      'prompt_tokens_details': {'cached_tokens': 60}}))
        result = self.provider.complete('actor', self.payload, {})
        self.assertEqual(result['usage']['input_tokens'], 100)
        self.assertEqual(result['usage']['output_tokens'], 42)
        self.assertEqual(result['usage']['cache_read_input_tokens'], 60)

    def test_finish_reason_length_is_rejected(self):
        self.enqueue(self.chat(finish='length'))
        with self.assertRaises(engine.ModelError) as caught:
            self.provider.complete('actor', self.payload, {})
        self.assertIn('未正常结束', str(caught.exception))
        self.assertEqual(caught.exception.response['raw_output'], '模型正文')

    def test_empty_and_missing_choices_are_rejected(self):
        for value in ({'choices': []},
                      {'choices': [{'message': {'content': ' \n '}, 'finish_reason': 'stop'}]},
                      {'choices': [{'message': {'content': None}, 'finish_reason': 'stop'}]}):
            with self.subTest(value=value):
                self.enqueue(value)
                with self.assertRaises(engine.ModelError):
                    self.provider.complete('actor', self.payload, {})
