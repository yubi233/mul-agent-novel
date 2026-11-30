"""A single flaky call must not void a long serial run."""
from helpers import EngineCase, actor, adopt, decision, project

import engine


class AutoRetryTests(EngineCase):
    auto_retries = 2

    def test_failed_attempt_is_retried_in_place_with_the_same_input(self):
        app, run, fake = self.make_engine([
            ('controller', engine.ModelError('模拟上游抖动')),
            ('controller', decision()),
            ('actor', actor('甲。')),
        ])
        stopped = self.execute(app, run['id'], continuous=False)
        first, second = stopped['tasks'][:2]
        self.assertEqual((first['status'], first['attempt']), ('superseded', 1))
        self.assertEqual((second['status'], second['attempt']), ('completed', 2))
        self.assertEqual(first['logical_task_id'], second['logical_task_id'])
        self.assertEqual(second['retry_of'], first['id'])
        self.assertEqual(first['superseded_by'], second['id'])
        self.assertEqual(first['input'], second['input'])
        self.assertEqual(first['error'], '模拟上游抖动')
        self.assertIsNone(first['output'])
        self.assertEqual(second['output']['action'], 'dispatch')
        self.assertEqual([call['kind'] for call in fake.calls], ['controller', 'controller'])
        self.assertEqual(stopped['status'], 'paused')

    def test_retries_are_bounded_then_fall_back_to_the_checkpoint(self):
        app, run, fake = self.make_engine([
            ('controller', engine.ModelError('一')),
            ('controller', engine.ModelError('二')),
            ('controller', engine.ModelError('三')),
            ('reviewer', {'decision': 'hold', 'reason': '等待作者'}),
        ])
        stopped = self.execute(app, run['id'], continuous=True)
        controller_tasks = [t for t in stopped['tasks'] if t['kind'] == 'controller']
        self.assertEqual([t['attempt'] for t in controller_tasks], [1, 2, 3])
        self.assertEqual([t['status'] for t in controller_tasks], ['superseded', 'superseded', 'error'])
        self.assertEqual(stopped['status'], 'paused')
        self.assertEqual(stopped['checkpoint']['cause'], 'failure')
        self.assertEqual(len(stopped['checkpoints']), 1)
        self.assertIsNone(engine.approved_artifact(stopped))
        self.assertEqual(stopped['actor_turns'], 0)

    def test_zero_retries_restores_a_single_attempt(self):
        p = project()
        p['auto_retries'] = 0
        app, run, fake = self.make_engine([('controller', engine.ModelError('不重试'))], config=p)
        stopped = self.execute(app, run['id'], continuous=False)
        controller = [t for t in stopped['tasks'] if t['kind'] == 'controller']
        self.assertEqual([(t['status'], t['attempt']) for t in controller], [('error', 1)])
        self.assertEqual(len(fake.calls), 1)

    def test_retry_success_keeps_one_completed_delivery(self):
        app, run, _ = self.make_engine([
            ('controller', decision('write', '')), ('writer', engine.ModelError('断流')),
            ('writer', '正文。'), ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
            ('segmenter', '正文。'),
        ], config={**project(), 'para_max_len': 100})
        end = self.execute(app, run['id'], continuous=True)
        self.assertEqual(end['status'], 'completed')
        artifact = engine.approved_artifact(end)
        self.assertIsNotNone(artifact)
        self.assertEqual(artifact['text'], '正文。')
        failed = [t for t in end['tasks'] if t['status'] == 'superseded']
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]['kind'], 'writer')
