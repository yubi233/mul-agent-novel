"""Behavior authorship: controller gives a beat, actor writes the behavior, writer only connects."""
import json
import unittest

import engine
from helpers import EngineCase, actor, adopt, decision, project


BEAT = 'Ana opens the gate and steps back, keeping the exit clear.'
ACTION = 'Ana pushes the gate open with one hand and steps back, eyes on the alley.'


def actor_with_action(action_text=ACTION, speech='ANA_LINE'):
    return {'speech': speech, 'action': action_text, 'private_thought': ''}


class BehaviorTests(EngineCase):
    def test_direction_reaches_actor_and_action_is_adopted_verbatim(self):
        draft = '“ANA_LINE”\n\n' + ACTION
        steps = [
            ('controller', decision('dispatch', 'ana')),
            ('actor', actor_with_action()),
            ('controller', adopt('write', '')),
            ('writer', draft),
            ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
            ('segmenter', draft),
        ]
        app, run, fake = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')

        actor_call = next(call for call in fake.calls if call['kind'] == 'actor')
        projection = json.loads(actor_call['payload']['messages'][0]['content'])
        # 主控的本拍意图要传给角色，否则角色不知道这一拍该做什么。
        self.assertEqual(projection['your_beat'], decision()['direction'])
        self.assertEqual(projection['your_intent'], 'respond')

        actor_task = next(task for task in final['tasks'] if task['kind'] == 'actor')
        self.assertEqual(actor_task['output']['attempt'], ACTION)

        adopted = next(event for event in final['events'] if event['kind'] == 'action')
        self.assertEqual(adopted['text'], ACTION)
        self.assertEqual(adopted['speaker_id'], 'ana')

        writer_call = next(call for call in fake.calls if call['kind'] == 'writer')
        writer_payload = json.loads(writer_call['payload']['messages'][0]['content'])
        self.assertIn(ACTION, [event['text'] for event in writer_payload['adopted_events']])
        self.assertIn('角色行为由角色本人写在 action 事件里', writer_call['payload']['system'])

    def test_controller_cannot_rewrite_actor_action(self):
        def rewrite(run):
            result = adopt('write', '')(run)
            result['adoption']['events'] = [{
                'kind': 'action', 'text': 'Ana kicks the gate open.',
                'visible_to': ['ana', 'bob'], 'fact_ids': [],
            }]
            return result

        steps = [
            ('controller', decision('dispatch', 'ana')),
            ('actor', actor_with_action()),
            ('controller', rewrite),
        ]
        app, run, _ = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'paused')
        self.assertIn('不得改写角色行为', final['error'])
        self.assertEqual(final['events'], run['events'])

    def test_actor_dispatch_requires_direction(self):
        def no_direction(run):
            value = decision('dispatch', 'ana')
            value.pop('direction')
            return value

        app, run, _ = self.make_engine([('controller', no_direction)])
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'paused')
        self.assertIn('direction', final['error'])

    def test_legacy_controller_behavior_author_still_allows_rewrite(self):
        config = project()
        config['behavior_author'] = 'controller'
        rewritten = 'Ana wrenches the gate open.'
        draft = '“ANA_LINE”\n\n' + rewritten

        def rewrite(run):
            result = adopt('write', '')(run)
            result['adoption']['events'] = [{
                'kind': 'action', 'text': rewritten,
                'visible_to': ['ana', 'bob'], 'fact_ids': [],
            }]
            return result

        steps = [
            ('controller', decision('dispatch', 'ana')),
            ('actor', actor_with_action()),
            ('controller', rewrite),
            ('writer', draft),
            ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
            ('segmenter', draft),
        ]
        app, run, _ = self.make_engine(steps, config=config)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        adopted = next(event for event in final['events'] if event['kind'] == 'action')
        self.assertEqual(adopted['text'], rewritten)

    def test_behavior_author_is_validated(self):
        config = project()
        config['behavior_author'] = 'writer'
        with self.assertRaisesRegex(engine.ValidationError, 'behavior_author'):
            self.make_engine(config=config)

    def test_old_runs_load_as_legacy_controller_mode(self):
        app, run, _ = self.make_engine([])
        path = app.store.directory / (run['id'] + '.json')
        saved = json.loads(path.read_text(encoding='utf-8'))
        saved['project'].pop('behavior_author', None)
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
        restored = engine.Engine(app.store.directory)
        self.assertEqual(restored.store.get(run['id'])['project']['behavior_author'], 'controller')

    def test_prompts_encode_the_behavior_division(self):
        self.assertIn('角色行为由角色本人写在 action 事件里', engine.WRITER_SYSTEM)
        self.assertIn('不允许的', engine.WRITER_SYSTEM)
        self.assertIn('action 事件必须逐字等于候选 attempt', engine.CONTROLLER_SYSTEM)
        self.assertIn('角色行为是否都来自已采用的 action 事件', engine.REVIEWER_SYSTEM)
        self.assertIn('your_beat', engine.ACTOR_SYSTEM)
        self.assertIn('可以接别人的戏', engine.ACTOR_SYSTEM)
        self.assertIn('接别人的戏', engine.REVIEWER_SYSTEM)
        self.assertIn('中文破折号', engine.ACTOR_SYSTEM)
        self.assertIn('第三人称', engine.ACTOR_SYSTEM)
        self.assertIn('fact_ids 只挂候选本人 known_by', engine.CONTROLLER_SYSTEM)
        self.assertIn('逐字保留（含标点）', engine.WRITER_SYSTEM)
        self.assertIn('逐字保留了 action 与 speech', engine.REVIEWER_SYSTEM)
