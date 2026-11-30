"""没有网关和模型名时，不该假装能跑 live：静默默认值只会在别人机器上失败。"""
import json
from pathlib import Path
from unittest import mock

import engine
import dry
from helpers import EngineCase, project


class MissingModelConfigTests(EngineCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.multiple(engine, MODEL='', ENDPOINT='')
        patcher.start()
        self.addCleanup(patcher.stop)

    def engine_at(self, name):
        return engine.Engine(Path(self.tmp.name) / name)

    def test_live_run_is_refused_before_any_request(self):
        app = self.engine_at('plain')
        with self.assertRaises(engine.ValidationError) as caught:
            app.create(project(), 'live')
        self.assertIn('STORY_ENDPOINT', str(caught.exception))
        self.assertIn('STORY_MODEL', str(caught.exception))
        self.assertEqual(app.store.runs, {})

    def test_provider_defends_itself_when_create_is_bypassed(self):
        with self.assertRaisesRegex(engine.ModelError, 'STORY_ENDPOINT'):
            engine.LiveProvider().complete(
                'actor', {'system': 's', 'messages': [{'role': 'user', 'content': 'u'}]}, {})

    def test_demo_and_dry_still_work_without_model_settings(self):
        demo = self.engine_at('demo')
        example = json.loads((engine.ROOT / 'examples/name-reveal.json').read_text(encoding='utf-8'))
        self.assertTrue(demo.create(example, 'demo')['id'])
        rehearsal = self.engine_at('dry')
        created = rehearsal.create(dry.scenario_project('rehearsal'), 'dry',
                                   dry={'scenario': 'rehearsal', 'protocol': 'anthropic'})
        self.assertEqual(created['mode'], 'dry')

    def test_explicit_settings_still_allow_live(self):
        with mock.patch.multiple(engine, MODEL='some-model', ENDPOINT='http://127.0.0.1:9'):
            app = self.engine_at('explicit')
            self.assertEqual(app.create(project(), 'live')['model'], 'some-model')
