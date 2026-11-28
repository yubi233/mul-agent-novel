"""Preflight linter and controller-view slimming."""
import copy
import json
import unittest

import engine
from helpers import EngineCase, actor, decision, project


def with_lines(config):
    config['given_lines'] = [
        {'actor_id': 'ana', 'text': 'ANA_GIVEN_LINE', 'note': '开场'},
        {'actor_id': 'bob', 'text': 'BOB_GIVEN_LINE'},
    ]
    config['author_rules'] = 'AUTHOR_RULES_PRIVATE（含给定句照用）'
    return config


class ControllerViewTests(EngineCase):
    def test_controller_input_excludes_private_cards_but_has_given_lines(self):
        config = with_lines(project())
        app, run, fake = self.make_engine([('controller', decision('dispatch', 'ana'))], config=config)
        app.launch(run['id'], continuous=False)
        app.worker.join(6)
        payload = fake.calls[0]['payload']
        content = json.loads(payload['messages'][0]['content'])
        self.assertEqual([a['id'] for a in content['project']['actors']], ['ana', 'bob', 'cy'])
        for a in content['project']['actors']:
            self.assertNotIn('private_memory', a)
        self.assertIn('ANA_GIVEN_LINE', json.dumps(content['given_lines'], ensure_ascii=False))
        # actor 自己的投影仍然完整携带私卡
        projection = engine.build_input(app.store.get(run['id']), 'actor', 'ana')['projection']
        self.assertEqual(projection['self']['private_memory'], 'ANA_PRIVATE_MEMORY')

    def test_actor_projection_exposes_only_own_given_lines(self):
        config = with_lines(project())
        app, run, fake = self.make_engine([], config=config)
        ana = engine.build_input(app.store.get(run['id']), 'actor', 'ana')['projection']
        self.assertEqual([l['text'] for l in ana['your_given_lines']], ['ANA_GIVEN_LINE'])
        self.assertEqual(ana['your_given_lines'][0]['note'], '开场')
        bob = engine.build_input(app.store.get(run['id']), 'actor', 'bob')['projection']
        self.assertEqual([l['text'] for l in bob['your_given_lines']], ['BOB_GIVEN_LINE'])
        cy = engine.build_input(app.store.get(run['id']), 'actor', 'cy')['projection']
        self.assertEqual(cy['your_given_lines'], [])


class GivenLinesValidationTests(EngineCase):
    def test_given_lines_reject_unknown_actor_and_missing_text(self):
        config = project()
        config['given_lines'] = [{'actor_id': 'nobody', 'text': 'X'}]
        with self.assertRaises(engine.ValidationError):
            engine.validate_project(config)
        config['given_lines'] = [{'actor_id': 'ana', 'text': '   '}]
        with self.assertRaises(engine.ValidationError):
            engine.validate_project(config)

    def test_given_lines_defaults_to_empty(self):
        result = engine.validate_project(project())
        self.assertEqual(result['given_lines'], [])


class PreflightTests(EngineCase):
    def codes(self, config):
        return {f['code'] for f in engine.preflight_project(engine.validate_project(config))}

    def test_private_fact_and_public_gap_and_reveal_pending(self):
        config = project()
        # Hidden：仅 ana 知情、不公开 → private_fact
        # Public：三人全知 → 无不覆盖
        # 新增公开事实：仅 ana 知情 → public_fact_gap（bob/cy 缺口）
        config['facts'].append({'id': 'OpenButNarrow', 'text': 'X', 'known_by': ['ana'],
                                'share_with': [], 'reader_visible': True})
        # 新增：ana 授权披露给 bob 但未告知 → reveal_pending
        config['facts'].append({'id': 'RevealLater', 'text': 'Y', 'known_by': ['ana'],
                                'share_with': ['bob'], 'reader_visible': True})
        codes = self.codes(config)
        self.assertIn('private_fact', codes)
        self.assertIn('public_fact_gap', codes)
        self.assertIn('reveal_pending', codes)

    def test_given_lines_missing_hint(self):
        config = project()
        config['author_rules'] = '必落逐字句见台词单。'
        codes = self.codes(config)
        self.assertIn('given_lines_missing', codes)
        with_lines(config)
        self.assertNotIn('given_lines_missing', self.codes(config))

    def test_preflight_attached_to_run_and_non_blocking(self):
        config = project()
        config['facts'].append({'id': 'Lonely', 'text': 'Z', 'known_by': ['ana'],
                                'share_with': [], 'reader_visible': False})
        app, run, fake = self.make_engine([], config=config)
        self.assertEqual(run['status'], 'idle')  # 预检不阻断建运行
        codes = {f['code'] for f in run['preflight']}
        self.assertIn('private_fact', codes)
        fetched = app.store.get(run['id'])
        self.assertTrue(fetched['preflight'])


if __name__ == '__main__':
    unittest.main()
