"""内心落位：角色 private_thought 可以成为正文里的「心想」句，但受三条边界约束。

边界一：逐字。主控不得改写内心，必须等于该角色 private_thought 原文。
边界二：不泄露。thought 事件的 visible_to 必须为空，任何角色都感知不到。
边界三：有许可。角色必须在项目 thought_allow 名单内。
"""
import json
import unittest

import engine
from helpers import EngineCase, actor, adopt, decision, project


THOUGHT = '她没有告诉过我。他是认出了我，还是听谁说过？'
DRAFT = '“ANA_LINE”\n\nAna 心想，' + THOUGHT


def thought_adopt(run, thought_text=None, visible=None, verdict='accept', action='write', target=''):
    """采用候选，并对 private_thought 额外发一条 thought 事件。"""
    candidate = run['pending_candidate']
    events = [{'kind': 'speech', 'text': candidate['speech'],
               'visible_to': ['ana', 'bob'], 'fact_ids': []}]
    if verdict == 'accept':
        events.append({'kind': 'thought',
                       'text': thought_text if thought_text is not None else candidate['private_thought'],
                       'visible_to': visible if visible is not None else [],
                       'fact_ids': []})
    return decision(action, target, {
        'candidate_id': candidate['id'], 'verdict': verdict,
        'reason': 'Adopt speech and inner voice.', 'events': events,
    })


def base_steps(adopter, draft=DRAFT):
    return [
        ('controller', decision('dispatch', 'ana')),
        ('actor', actor(speech='ANA_LINE', thought=THOUGHT)),
        ('controller', adopter),
        ('writer', draft),
        ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
        ('segmenter', draft),
    ]


class ThoughtTests(EngineCase):
    def test_thought_is_adopted_verbatim_and_lands_in_draft(self):
        steps = base_steps(thought_adopt)
        app, run, fake = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)

        self.assertEqual(final['status'], 'completed')
        thoughts = [e for e in final['events'] if e['kind'] == 'thought']
        self.assertEqual(len(thoughts), 1)
        self.assertEqual(thoughts[0]['text'], THOUGHT)
        self.assertEqual(thoughts[0]['speaker_id'], 'ana')
        self.assertIn(THOUGHT, final['draft'])

    def test_thought_is_not_perceived_by_any_actor(self):
        """核心不变量：别人的内心不能出现在任何角色的输入里。"""
        steps = [
            ('controller', decision('dispatch', 'ana')),
            ('actor', actor(speech='ANA_LINE', thought=THOUGHT)),
            ('controller', lambda run: thought_adopt(run, action='dispatch', target='bob')),
        ]
        app, run, fake = self.make_engine(steps)
        self.execute(app, run['id'], continuous=True)

        state = app.store.get(run['id'])
        self.assertEqual(state['events'][-1]['kind'], 'thought')
        # 下一位 bob 的装配输入里不得出现 ana 的内心
        bob_payload = engine.build_input(state, 'actor', 'bob')
        encoded = json.dumps(bob_payload, ensure_ascii=False)
        self.assertNotIn(THOUGHT, encoded, 'ana 的内心泄露到了 bob 的输入')
        # 主写可以看到（供落位）
        writer_payload = engine.build_input(state, 'writer')
        self.assertIn(THOUGHT, json.dumps(writer_payload, ensure_ascii=False))

    def test_controller_may_not_rewrite_the_thought(self):
        steps = base_steps(lambda run: thought_adopt(run, thought_text='主控改写的内心。'))
        app, run, fake = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'paused')
        self.assertIn('不得改写角色内心', final['error'])

    def test_thought_cannot_leak_visible_to(self):
        steps = base_steps(lambda run: thought_adopt(run, visible=['ana', 'bob']))
        app, run, fake = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'paused')
        self.assertIn('不进入任何角色感知', final['error'])

    def test_nonempty_allowlist_restricts_to_listed_actors(self):
        config = project()
        config['thought_allow'] = ['bob']   # 非空名单＝只有 bob 能写，ana 不在
        steps = base_steps(lambda run: thought_adopt(run))
        app, run, fake = self.make_engine(steps, config=config)
        self.execute(app, run['id'], continuous=True)
        final = app.store.get(run['id'])
        self.assertEqual(final['status'], 'paused')
        self.assertIn('不在 thought_allow 名单内', final['error'])

    def test_empty_allowlist_means_everyone_not_nobody(self):
        """空名单＝全体可写。长批次里逐个预判谁会写内心必然误伤，故留总开关。"""
        config = project()
        config['thought_allow'] = []
        steps = base_steps(thought_adopt)
        app, run, fake = self.make_engine(steps, config=config)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual([e['kind'] for e in final['events']].count('thought'), 1)

    def test_thought_enabled_false_closes_the_layer(self):
        config = project()
        config['thought_enabled'] = False
        steps = base_steps(lambda run: thought_adopt(run))
        app, run, fake = self.make_engine(steps, config=config)
        self.execute(app, run['id'], continuous=True)
        final = app.store.get(run['id'])
        self.assertEqual(final['status'], 'paused')
        self.assertIn('已关闭内心落位', final['error'])

    def test_empty_private_thought_cannot_be_adopted(self):
        steps = [
            ('controller', decision('dispatch', 'ana')),
            ('actor', actor(speech='ANA_LINE', thought='')),
            ('controller', lambda run: decision('write', '', {
                'candidate_id': run['pending_candidate']['id'], 'verdict': 'accept',
                'reason': 'try', 'events': [{'kind': 'thought', 'text': '凭空内心。',
                                             'visible_to': [], 'fact_ids': []}],
            })),
        ]
        app, run, fake = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'paused')
        self.assertIn('没有内心内容', final['error'])

    def test_defaults_enable_thought_for_everyone(self):
        p = engine.validate_project(project())
        self.assertTrue(p['thought_enabled'])
        self.assertEqual(p['thought_allow'], [], '空名单＝全体，不是关闭')
        raw = project()
        raw['thought_enabled'] = False
        self.assertFalse(engine.validate_project(raw)['thought_enabled'])
        named = project()
        named['thought_allow'] = ['ana']
        self.assertEqual(engine.validate_project(named)['thought_allow'], ['ana'])

    def test_pov_must_be_a_declared_actor(self):
        raw = project()
        raw['pov'] = 'ghost'
        with self.assertRaises(engine.ValidationError):
            engine.validate_project(raw)

    def test_initial_thought_event_must_be_private(self):
        raw = project()
        raw['initial_events'].append({
            'speaker_id': 'ana', 'kind': 'thought', 'text': '开场内心。',
            'visible_to': ['ana'], 'fact_ids': [],
        })
        with self.assertRaises(engine.ValidationError):
            engine.validate_project(raw)


if __name__ == '__main__':
    unittest.main()