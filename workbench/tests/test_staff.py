"""Staff-agent (设定交代岗) behavior: dispatch, adoption, isolation, budget."""
import copy
import unittest

import engine
from helpers import EngineCase, ScriptedProvider, actor, decision, project, response


def staff_project(**overrides):
    config = project()
    config['staff'] = [{'id': 'expo', 'name': '设定交代', 'kind': 'exposition',
                        'brief': '交代作者指定的规则与前因。'}]
    config['max_staff_turns'] = 2
    config['para_max_len'] = 0  # 本组测试聚焦 staff 流转，分段岗关闭
    config.update(overrides)
    return config


class ValidationTests(EngineCase):
    def make_engine(self, steps=(), **kwargs):
        return super().make_engine(steps, **kwargs)

    def test_staff_defaults_and_id_conflicts(self):
        config = project()
        engine.validate_project(config)  # 无 staff 时补默认值，不报错
        config['staff'] = [{'id': 'writer', 'name': 'X', 'brief': 'B'}]
        with self.assertRaises(engine.ValidationError):
            engine.validate_project(config)
        config['staff'] = [{'id': 'ana', 'name': 'X', 'brief': 'B'}]
        with self.assertRaises(engine.ValidationError):
            engine.validate_project(config)
        config['staff'] = [{'id': 'expo', 'name': 'X', 'kind': 'narration', 'brief': 'B'}]
        with self.assertRaises(engine.ValidationError):
            engine.validate_project(config)
        config['staff'] = [{'id': 'expo', 'name': 'X', 'brief': 'B'}]
        result = engine.validate_project(config)
        self.assertEqual(result['max_staff_turns'], 2)
        self.assertEqual(result['staff'][0]['kind'], 'exposition')

    def test_demo_mode_rejects_staff(self):
        import pathlib
        app = engine.Engine(pathlib.Path(self.tmp.name) / 'demo', providers={'demo': engine.DemoProvider(), 'live': None})
        with self.assertRaises(engine.ValidationError):
            app.create(staff_project(), 'demo')


class StaffFlowTests(EngineCase):
    def test_full_flow_dispatch_adopt_and_isolation(self):
        adopt_staff = lambda run: decision('write', '', {
            'candidate_id': run['pending_candidate']['id'], 'verdict': 'accept',
            'reason': '交代稿符合获准事实。',
            'events': [{'kind': 'observation', 'text': 'EXPO_TEXT', 'visible_to': [], 'fact_ids': ['Public']}],
        })
        steps = [
            ('controller', decision('dispatch', 'expo')),
            ('staff', {'content': 'EXPO_TEXT', 'notes': '落位在 S1 中段'}),
            ('controller', adopt_staff),
            ('writer', '正文用了交代稿。'),
            ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
        ]
        app, run, fake = self.make_engine(steps, config=staff_project())
        final = self.execute(app, run['id'], continuous=True)

        self.assertEqual(final['status'], 'completed')
        self.assertEqual(final['staff_turns'], 1)
        self.assertEqual(final['actor_turns'], 0)
        expo_event = final['events'][1]
        self.assertEqual(expo_event['kind'], 'observation')
        self.assertEqual(expo_event['speaker_id'], 'expo')
        self.assertEqual(expo_event['text'], 'EXPO_TEXT')
        self.assertEqual(expo_event['visible_to'], [])
        # 交代稿不进入任何角色感知，也不改变角色知情
        for aid in ('ana', 'bob', 'cy'):
            projection = engine.build_input(final, 'actor', aid)['projection']
            self.assertNotIn('EXPO_TEXT', json_of(projection))
        writer_payload = engine.build_input(final, 'writer')['messages'][0]['content']
        self.assertIn('EXPO_TEXT', writer_payload)
        # 任务与代理留痕
        kinds = [t['kind'] for t in final['tasks']]
        self.assertEqual(kinds, ['controller', 'staff', 'controller', 'writer', 'reviewer'])
        self.assertIn('设定交代', [a['role'] for a in final['agents']])

    def test_controller_cannot_rewrite_staff_content(self):
        bad_adopt = lambda run: decision('write', '', {
            'candidate_id': run['pending_candidate']['id'], 'verdict': 'accept',
            'reason': '试图改写。',
            'events': [{'kind': 'observation', 'text': '被改写的交代', 'visible_to': [], 'fact_ids': []}],
        })
        steps = [
            ('controller', decision('dispatch', 'expo')),
            ('staff', {'content': 'EXPO_TEXT', 'notes': ''}),
            ('controller', bad_adopt),
        ]
        app, run, fake = self.make_engine(steps, config=staff_project())
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'paused')
        self.assertIn('不得改写交代稿', final['error'])

    def test_staff_cannot_be_perceived_even_with_hidden_facts(self):
        # 交代稿引用 Hidden 事实：visible_to 为空所以权限合法，但任何角色都不得因此获知
        adopt_staff = lambda run: decision('dispatch', 'ana', {
            'candidate_id': run['pending_candidate']['id'], 'verdict': 'accept',
            'reason': '交代稿合规。',
            'events': [{'kind': 'observation', 'text': 'EXPO_HIDDEN', 'visible_to': [], 'fact_ids': ['Hidden']}],
        })
        steps = [
            ('controller', decision('dispatch', 'expo')),
            ('staff', {'content': 'EXPO_HIDDEN', 'notes': ''}),
            ('controller', adopt_staff),
            ('actor', actor(speech='ANA_LINE', thought='')),
            ('controller', lambda run: decision('write', '', {
                'candidate_id': run['pending_candidate']['id'], 'verdict': 'accept', 'reason': 'OK',
                'events': [{'kind': 'speech', 'text': 'ANA_LINE', 'visible_to': ['ana'], 'fact_ids': []}]})),
            ('writer', '“ANA_LINE”'),
            ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
        ]
        app, run, fake = self.make_engine(steps, config=staff_project())
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        bob_projection = engine.build_input(final, 'actor', 'bob')['projection']
        self.assertNotIn('Hidden', {f['id'] for f in bob_projection['known_facts']})
        self.assertNotIn('EXPO_HIDDEN', json_of(bob_projection))
        self.assertNotIn('EXPO_HIDDEN', engine.build_input(final, 'writer')['messages'][0]['content'])

    def test_staff_budget_pause_and_resume(self):
        adopt_staff = lambda run: decision('write', '', {
            'candidate_id': run['pending_candidate']['id'], 'verdict': 'accept', 'reason': 'OK',
            'events': [{'kind': 'observation', 'text': 'EXPO_TEXT', 'visible_to': [], 'fact_ids': []}],
        })
        steps = [
            ('controller', decision('dispatch', 'expo')),
            ('staff', {'content': 'EXPO_TEXT', 'notes': ''}),
            ('controller', adopt_staff),
            ('writer', '正文。'),
            ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
        ]
        steps.insert(1, ('reviewer', {'decision': 'hold', 'reason': '还需要交代'}))
        config = staff_project(max_staff_turns=0)
        app, run, fake = self.make_engine(steps, config=config)
        app.launch(run['id'], continuous=True)
        app.worker.join(6)
        paused = app.store.get(run['id'])
        self.assertEqual(paused['status'], 'paused')
        self.assertTrue(paused['blocked_budget'])
        self.assertEqual(paused['blocked_budget_kind'], 'staff')
        # 追加一轮后继续走完
        app.launch(run['id'], continuous=True, additional_turns=1)
        final = self.wait(app, run['id'])
        self.assertEqual(final['status'], 'completed')
        self.assertEqual(engine.turn_limit(final, 'staff'), 1)
        self.assertEqual(final['staff_turns'], 1)


def json_of(value):
    import json
    return json.dumps(value, ensure_ascii=False)


if __name__ == '__main__':
    unittest.main()
