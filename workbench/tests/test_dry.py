"""Deterministic dry fixtures exercised through the real provider and engine."""
import copy
import io
import json
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest import mock

import dry
import engine
from tools import dry_run


# Each failure's location and distinctive diagnostics; the catalog must not
# silently fall back to a success script or classify an uncertain call as known.
FAULTS = {
    'http-429': ('controller', 'HTTP 429'),
    'http-503': ('controller', 'HTTP 503'),
    'timeout': ('controller', '状态可能不确定'),
    'connection-reset': ('controller', '状态可能不确定'),
    'incomplete-read': ('controller', '状态可能不确定'),
    'gateway-json': ('controller', '无效 JSON'),
    'oversized-response': ('controller', '大小限制'),
    'malformed-envelope': ('controller', '无效响应结构'),
    'missing-stop': ('controller', '缺少结束标记'),
    'refusal': ('controller', 'refusal'),
    'truncated': ('controller', '未正常结束'),
    'empty-response': ('controller', '空文本'),
    'invalid-json': ('controller', '有效 JSON'),
    'invalid-role': ('reviewer', '复核输出格式'),
    'invalid-type': ('actor', 'speech'),
    'invalid-id': ('controller', '当前候选'),
    'review-contradiction': ('reviewer', '不能同时宣称 pass'),
    'writer-blank': ('writer', '空文本'),
    'segmenter-edit': ('segmenter', '改动了正文文字'),
    'staff-type': ('staff', 'content'),
}


class DryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        for module, method in ((engine, 'read_key'), (engine.request, 'urlopen'),
                               (socket, 'socket'), (socket, 'create_connection')):
            patcher = mock.patch.object(module, method, side_effect=AssertionError(f'dry used {method}'))
            guard = patcher.start()
            self.addCleanup(patcher.stop)
            # The engine catches exceptions, so assert these methods were never
            # called even when the scenario itself expects an error.
            self.addCleanup(guard.assert_not_called)

    def new(self, scenario=dry.DEFAULT_SCENARIO, protocol=dry.DEFAULT_PROTOCOL):
        directory = self.path / f'{scenario}-{protocol}'
        # dry 场景按脚本逐次注入故障，自动重试会吞掉脚本里的“首次失败”。
        app = engine.Engine(directory, auto_retries=0)
        self.assertNotIn('dry', app.providers)
        run = app.create(dry.scenario_project(scenario), 'dry', dry={'scenario': scenario, 'protocol': protocol})
        return app, run

    def wait(self, app, rid):
        app.worker.join(5)
        self.assertFalse(app.worker.is_alive())
        self.assertIsNone(app.active_id)
        return app.store.get(rid)

    def launch(self, app, rid, *, continuous=True):
        app.launch(rid, continuous=continuous)
        return self.wait(app, rid)

    def retry(self, app, rid, task_id):
        app.retry(rid, task_id)
        return self.wait(app, rid)

    def assert_deliverable(self, run):
        self.assertEqual((run['status'], run['phase']), ('completed', 'done'), run.get('error'))
        self.assertEqual(run['review']['issues'], [])
        artifact = engine.approved_artifact(run)
        self.assertIsNotNone(artifact)
        self.assertEqual(artifact['text'], run['final_draft'])
        self.assertEqual(len(artifact['line_links']), 3)
        self.assertEqual(''.join(run['draft'].splitlines()), ''.join(artifact['text'].splitlines()))
        self.assertNotEqual(run['draft'], artifact['text'])
        self.assertNotIn(dry.HIDDEN_FACT, artifact['text'])
        for event in run['events']:
            phrase = event['text']
            if event['kind'] == 'speech':
                phrase = f'“{phrase}”'
            elif event['kind'] == 'thought':
                phrase = f'守门人心想，{phrase}'
                self.assertEqual(event['visible_to'], [])
            self.assertIn(phrase, artifact['text'])
        self.assertEqual(run['tasks'][-1]['kind'], 'segmenter')

    def test_catalog_and_config_are_fresh_and_strict(self):
        names = [entry['name'] for entry in dry.list_scenarios()]
        self.assertEqual(set(names), {'rehearsal', 'compatible-output', *FAULTS})
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(dry.validate_dry_config(), {'scenario': 'rehearsal', 'protocol': 'anthropic'})
        for invalid in ([], {'scenario': 'missing'}, {'scenario': []}, {'protocol': {}},
                        {'protocol': 'other'}, {'protocol': 'openai', 'endpoint': 'other'}):
            with self.subTest(config=invalid), self.assertRaises(engine.ValidationError):
                dry.validate_dry_config(invalid)
        first = dry.scenario_project()
        first['actors'][0]['profile'] = 'changed'
        self.assertNotEqual(first, dry.scenario_project())
        for name in names:
            engine.validate_project(dry.scenario_project(name))

    def test_rehearsal_adoption_hold_restart_extend_and_exact_delivery(self):
        for protocol in dry.PROTOCOLS:
            with self.subTest(protocol=protocol):
                app, run = self.new(protocol=protocol)
                rid = run['id']
                hold = self.launch(app, rid)
                self.assertEqual((hold['status'], hold['phase']), ('paused', 'hold'))
                self.assertEqual(hold['checkpoint']['cause'], 'failure')
                self.assertEqual(hold['checkpoint_review']['decision'], 'hold')
                failed = next(t for t in hold['tasks'] if t['id'] == hold['retry_task_id'])
                self.assertEqual((failed['kind'], failed['attempt'], failed['status']), ('controller', 1, 'error'))
                self.assertEqual(failed['stop_reason'], 'end_turn')
                self.assertIn('不得改写角色原话', failed['error'])
                self.assertEqual(hold['events'], run['events'])
                self.assertEqual(hold['pending_candidate']['speech'], dry.ASK)
                self.assertIsNone(engine.approved_artifact(hold))
                with self.assertRaises(engine.ValidationError):
                    app.launch(rid, continuous=True)

                app = engine.Engine(app.store.directory, auto_retries=0)
                self.assertEqual(app.store.get(rid), hold)
                retried = self.retry(app, rid, failed['id'])
                attempt = retried['tasks'][-1]
                superseded = next(t for t in retried['tasks'] if t['id'] == failed['id'])
                self.assertEqual((attempt['logical_task_id'], attempt['retry_of'], attempt['attempt']),
                                 (failed['logical_task_id'], failed['id'], 2))
                self.assertEqual(attempt['input'], failed['input'])
                self.assertEqual(superseded['raw_output'], failed['raw_output'])
                self.assertEqual(superseded['status'], 'superseded')
                self.assertIsNone(retried['pending_candidate'])
                self.assertEqual(sum(e['text'] == dry.ASK for e in retried['events']), 1)
                # Two one-task advances consume and adopt the keeper's turn.
                self.launch(app, rid, continuous=False)
                dispatch = self.launch(app, rid, continuous=False)
                self.assertEqual(dispatch['actor_turns'], 2)
                self.assertEqual(dispatch['phase'], 'actor')
                self.assertIsNone(engine.approved_artifact(dispatch))
                extended = self.launch(app, rid, continuous=False)
                self.assertEqual(extended['actor_turns'], 2, 'budget check must run before another actor')
                self.assertEqual([c['cause'] for c in extended['checkpoints']], ['failure', 'budget'])
                self.assertEqual(extended['checkpoint']['target'], 'actor')
                self.assertEqual(extended['checkpoint_review']['decision'], 'extend')
                self.assertEqual([(b['target'], b['turns'], b['source']) for b in extended['budget_extensions']],
                                 [('actor', 1, 'reviewer')])
                self.assertEqual(engine.turn_limit(extended, 'actor'), 3)
                self.assertEqual(extended['draft'], '')

                app = engine.Engine(app.store.directory, auto_retries=0)
                final = self.launch(app, rid)
                self.assert_deliverable(final)
                self.assertEqual(final['actor_turns'], 3)
                couriers = [t for t in final['tasks'] if t['kind'] == 'actor' and t['agent_id'] == dry.COURIER]
                before, after = [t['input']['projection'] for t in couriers]
                self.assertNotIn(dry.SHARED_FACT, {f['id'] for f in before['known_facts']})
                self.assertIn(dry.SHARED_FACT, {f['id'] for f in after['known_facts']})
                self.assertIn(dry.DISCLOSE, [e['text'] for e in after['perceived_events']])
                self.assertNotIn(dry.DISCLOSE, [line['text'] for line in after['your_given_lines']])
                self.assertEqual(before['your_beat'], final['tasks'][0]['output']['direction'])
                self.assertIn(before['your_intent'], engine.INTENTS)
                for actor_call in couriers:
                    messages = json.dumps(actor_call['input']['messages'], ensure_ascii=False)
                    for secret in (dry.HIDDEN_FACT, dry.KEEPER_MEMORY, dry.THOUGHT):
                        self.assertNotIn(secret, messages)

    def test_fault_catalog_stops_then_recovers_on_one_explicit_attempt(self):
        for protocol in dry.PROTOCOLS:
            for name, (kind, marker) in FAULTS.items():
                with self.subTest(protocol=protocol, scenario=name):
                    app, run = self.new(name, protocol)
                    rid = run['id']
                    stopped = self.launch(app, rid)
                    failures = [task for task in stopped['tasks'] if task['status'] == 'error']
                    self.assertEqual(len(failures), 1, stopped.get('error'))
                    failed = failures[0]
                    self.assertEqual((failed['kind'], failed['attempt']), (kind, 1))
                    self.assertEqual(stopped['retry_task_id'], failed['id'])
                    self.assertIn(marker, failed['error'])
                    self.assertEqual(stopped['status'], 'error' if kind in ('writer', 'reviewer', 'segmenter') else 'paused')
                    self.assertIsNone(failed['output'])
                    self.assertIsNone(engine.approved_artifact(stopped))
                    self.assertNotIn('private fixture', json.dumps(stopped))
                    self.assertFalse(stopped['final_draft'])
                    if name == 'truncated':
                        self.assertEqual(failed['stop_reason'], 'max_tokens' if protocol == 'anthropic' else 'length')
                        self.assertEqual(json.loads(failed['raw_output'])['action'], 'dispatch')
                    if name in {'invalid-role', 'invalid-id', 'invalid-type', 'invalid-json', 'review-contradiction'}:
                        self.assertEqual(failed['stop_reason'], 'end_turn')
                        self.assertTrue(failed['raw_output'])
                    if kind == 'reviewer':
                        self.assertEqual(stopped['phase'], 'reviewer')
                        self.assertNotIn('segmenter', [t['kind'] for t in stopped['tasks']])
                    elif kind in ('controller', 'actor', 'staff'):
                        self.assertEqual(stopped['checkpoint_review']['decision'], 'hold')
                        self.assertFalse(stopped['draft'])
                    self.assertTrue(all(t['attempt'] == 1 for t in stopped['tasks']))
                    retried = self.retry(app, rid, failed['id'])
                    attempt = retried['tasks'][-1]
                    self.assertEqual((attempt['logical_task_id'], attempt['attempt'], attempt['status']),
                                     (failed['logical_task_id'], 2, 'completed'))
                    self.assert_deliverable(retried if retried['status'] == 'completed' else self.launch(app, rid))

    def test_compatible_fences_alias_and_missing_usage(self):
        for protocol in dry.PROTOCOLS:
            with self.subTest(protocol=protocol):
                app, run = self.new('compatible-output', protocol)
                final = self.launch(app, run['id'])
                self.assert_deliverable(final)
                controller, actor = final['tasks'][:2]
                self.assertIn('```json', controller['raw_output'])
                self.assertEqual(controller['stop_reason'], 'end_turn')
                self.assertIsNone(controller['usage'].get('input_tokens'))
                self.assertIsNone(controller['usage'].get('output_tokens'))
                raw_actor = json.loads(actor['raw_output'])
                self.assertEqual(raw_actor['action'], actor['output']['attempt'])
                self.assertNotIn('attempt', raw_actor)

    def test_provider_uses_persisted_attempt_and_no_mutable_cursor(self):
        payload = {'system': 'system', 'messages': [{'role': 'user', 'content': 'test'}],
                   'projection': {'only_in_audit': 'never sent'}}
        initial = {'kind': 'controller', 'id': 'T001', 'logical_task_id': 'T001', 'attempt': 1}
        run = {'dry': {'scenario': 'truncated', 'protocol': 'openai'}, 'tasks': [initial], 'phase': 'controller'}
        before = copy.deepcopy(run)
        for _ in range(2):
            with self.assertRaises(engine.ModelError) as caught:
                dry.DryProvider().complete('controller', payload, run)
            self.assertEqual(caught.exception.response['stop_reason'], 'length')
        self.assertEqual(run, before)
        run['tasks'].append({**initial, 'id': 'T002', 'retry_of': 'T001', 'attempt': 2})
        first = dry.DryProvider().complete('controller', payload, run)
        second = dry.DryProvider().complete('controller', payload, json.loads(json.dumps(run)))
        self.assertEqual(first, second)
        self.assertEqual(json.loads(first['raw_output'])['action'], 'dispatch')
        run['tasks'][-1]['attempt'] = 3
        with self.assertRaisesRegex(engine.ModelError, '未定义'):
            dry.DryProvider().complete('controller', payload, run)

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = dry_run.main(args)
        return status, stdout.getvalue(), stderr.getvalue()

    def test_cli_list_step_resume_retry_and_export(self):
        self.assertEqual(self.cli('--list', '--json'),
                         (0, json.dumps(dry.list_scenarios(), ensure_ascii=False, indent=2) + '\n', ''))
        directory, out = self.path / 'persisted', self.path / 'approved.txt'
        args = ('--run-dir', str(directory), '--json', '--out', str(out))
        status, stdout, stderr = self.cli(*args, '--step', '--protocol', 'openai')
        self.assertEqual((status, stderr), (3, ''))
        run = json.loads(stdout)
        self.assertEqual(len(run['tasks']), 1)
        self.assertFalse(out.exists())

        resume = args + ('--resume', run['id'])
        status, stdout, stderr = self.cli(*resume)
        self.assertEqual((status, stderr), (1, ''))
        self.assertEqual(json.loads(stdout)['phase'], 'hold')
        self.assertFalse(out.exists())
        status, stdout, stderr = self.cli(*resume, '--retry')
        self.assertEqual((status, stderr), (0, ''))
        final = json.loads(stdout)
        self.assertEqual(final['dry']['protocol'], 'openai')
        self.assertEqual(final['id'], run['id'])
        self.assert_deliverable(final)
        self.assertEqual(out.read_bytes(), final['final_draft'].encode('utf-8'))
        self.assertEqual(json.loads((directory / (run['id'] + '.json')).read_text(encoding='utf-8')), final)

    def test_standalone_cli_help_from_an_unrelated_directory(self):
        script = Path(dry_run.__file__).resolve()
        result = subprocess.run([sys.executable, '-B', str(script), '--help'], cwd=self.path,
                                capture_output=True, text=True, timeout=10, check=True)
        self.assertIn('--protocol', result.stdout)
        self.assertIn('--resume', result.stdout)
        self.assertIn('--retry', result.stdout)
        self.assertIn('不连网关', result.stdout)
        self.assertEqual(list(self.path.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
