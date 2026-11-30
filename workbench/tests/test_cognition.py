"""认知复查：每 15 轮独立检查内心是否被用来交代信息，并可删掉复述型内心。"""
import json
import unittest

import engine
from helpers import EngineCase, actor, decision, project


def adopt_thought(action='dispatch', target='bob'):
    """采用台词、动作，并把本人内心落成 thought 事件。"""
    def make(run):
        candidate = run['pending_candidate']
        events = [{'kind': 'speech', 'text': candidate['speech'],
                   'visible_to': ['ana', 'bob'], 'fact_ids': []},
                  {'kind': 'action', 'text': candidate['attempt'],
                   'visible_to': ['ana', 'bob'], 'fact_ids': []},
                  {'kind': 'thought', 'text': candidate['private_thought'],
                   'visible_to': [], 'fact_ids': []}]
        return decision(action, target, {'candidate_id': candidate['id'], 'verdict': 'accept',
                                         'reason': '采用台词、动作与内心。', 'events': events})
    return make


def full_draft(turns=15):
    """正文必须逐字覆盖已采用的对白、动作和内心，否则机械落位会退回。"""
    lines = []
    for i in range(1, turns + 1):
        lines.append(f'“第{i}句。”')
        lines.append(f'动作{i}。')
        lines.append(f'他心想，内心{i}。')
    return '\n\n'.join(lines)


COG_PASS = {'verdict': 'pass', 'summary': '内心用途合适', 'findings': [], 'notes': '转折处使用'}


def steps_to_turn(turns, cognition=None):
    """跑 turns 个角色轮；第 turns 轮主控 write 后，先走认知复查再成文。

    调度顺序由引擎决定：主控裁定 → （满 15 轮）认知复查 → 主写。
    因此脚本必须把 cognition 放在最后那步 controller 之后、writer 之前。
    """
    steps = [('controller', decision('dispatch', 'ana'))]
    for i in range(turns):
        steps.append(('actor', actor(f'第{i + 1}句。', f'内心{i + 1}。', f'动作{i + 1}。')))
        last = i == turns - 1
        steps.append(('controller', adopt_thought('write' if last else 'dispatch',
                                                 '' if last else 'bob')))
    steps.append(('cognition', cognition or COG_PASS))
    return steps


class CognitionTests(EngineCase):
    def test_runs_every_fifteen_actor_turns_and_does_not_consume_budget(self):
        config = project()
        config['max_actor_turns'] = 20
        config['thought_share'] = 1
        config['para_max_len'] = 100
        steps = steps_to_turn(15)
        steps += [('writer', full_draft()), ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
                  ('segmenter', full_draft())]
        app, run, fake = self.make_engine(steps, config=config)
        final = self.execute(app, run['id'], continuous=True)
        kinds = [t['kind'] for t in final['tasks']]
        self.assertIn('cognition', kinds)
        self.assertEqual(kinds.count('cognition'), 1)
        # 认知复查不占角色预算
        self.assertEqual(final['actor_turns'], 15)
        self.assertEqual(final['status'], 'completed')
        report = final['cognition_reports'][0]
        self.assertEqual(report['verdict'], 'pass')
        self.assertEqual(report['task_id'], [t['id'] for t in final['tasks'] if t['kind'] == 'cognition'][0])

    def test_reports_the_actual_thought_events_to_the_new_agent(self):
        config = project()
        config['max_actor_turns'] = 20
        config['thought_share'] = 1
        config['para_max_len'] = 100
        steps = steps_to_turn(15) + [('writer', full_draft()),
                                     ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
                                     ('segmenter', full_draft())]
        app, run, fake = self.make_engine(steps, config=config)
        self.execute(app, run['id'], continuous=True)
        call = next(c for c in fake.calls if c['kind'] == 'cognition')
        payload = json.loads(call['payload']['messages'][0]['content'])
        thoughts = [e for e in payload['events'] if e['kind'] == 'thought']
        self.assertTrue(thoughts, '复查必须看到被采用的内心')
        self.assertTrue({'speech', 'action', 'thought'} <= {e['kind'] for e in payload['events']})
        self.assertNotIn('private_memory', call['payload']['messages'][0]['content'])

    def test_drop_removes_the_thought_before_any_draft_sees_it(self):
        config = project()
        config['max_actor_turns'] = 20
        config['thought_share'] = 1
        config['para_max_len'] = 100
        report = {'verdict': 'revise', 'summary': '有一处复述',
                  'findings': [{'event_id': 'E004', 'type': 'redundant',
                                'reason': '与刚说过的台词重复', 'suggestion': 'drop'}],
                  'notes': ''}
        steps = steps_to_turn(15, cognition=report)
        steps += [('writer', full_draft()), ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
                  ('segmenter', full_draft())]
        app, run, fake = self.make_engine(steps, config=config)
        final = self.execute(app, run['id'], continuous=True)
        dropped = [e for e in final.get('dropped_thoughts', [])]
        self.assertEqual([e['id'] for e in dropped], ['E004'])
        self.assertNotIn('E004', [e['id'] for e in final['events']])
        self.assertEqual(final['status'], 'completed')
        writer_call = next(c for c in fake.calls if c['kind'] == 'writer')
        self.assertNotIn('内心1。', json.loads(writer_call['payload']['messages'][0]['content'])['adopted_events'][0]['text'])

    def test_dropping_keeps_other_event_ids_stable_for_later_drafting(self):
        config = project()
        config['max_actor_turns'] = 20
        config['thought_share'] = 1
        config['para_max_len'] = 100
        report = {'verdict': 'revise', 'summary': '复述',
                  'findings': [{'event_id': 'E004', 'type': 'redundant',
                                'reason': '复述已知', 'suggestion': 'drop'}], 'notes': ''}
        steps = steps_to_turn(15, cognition=report)
        steps += [('writer', full_draft()), ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
                  ('segmenter', full_draft())]
        app, run, fake = self.make_engine(steps, config=config)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed', final.get('error'))
        remaining = {e['id']: e['text'] for e in final['events']}
        self.assertNotIn('E004', remaining)
        self.assertEqual(remaining['E002'], '第1句。')
        self.assertEqual(remaining['E003'], '动作1。')
        writer_input = json.loads(next(c for c in fake.calls if c['kind'] == 'writer')['payload']['messages'][0]['content'])
        self.assertNotIn('内心1。', [e['text'] for e in writer_input['adopted_events']])

    def test_rejects_findings_that_do_not_point_at_an_adopted_thought(self):
        config = project()
        config['max_actor_turns'] = 20
        config['thought_share'] = 1
        bad = {'verdict': 'revise', 'summary': 'x',
               'findings': [{'event_id': 'E001', 'type': 'redundant', 'reason': 'r', 'suggestion': 'drop'}],
               'notes': ''}
        app, run, fake = self.make_engine(steps_to_turn(15, cognition=bad), config=config)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'error')
        self.assertIn('只能指向已采用的内心事件', final['error'])

    def test_disabled_when_project_sets_zero(self):
        config = project()
        config['max_actor_turns'] = 20
        config['thought_share'] = 1
        config['cognition_every'] = 0
        config['para_max_len'] = 100
        steps = [('controller', decision('dispatch', 'ana'))]
        for i in range(15):
            steps.append(('actor', actor(f'第{i + 1}句。', '', '')))
            steps.append(('controller', adopt_thought('write' if i == 14 else 'dispatch', '' if i == 14 else 'bob')))
        steps += [('writer', full_draft()), ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
                  ('segmenter', full_draft())]
        app, run, fake = self.make_engine(steps, config=config)
        final = self.execute(app, run['id'], continuous=True)
        self.assertNotIn('cognition', [t['kind'] for t in final['tasks']])


class ProviderBudgetTests(unittest.TestCase):
    def test_every_kind_has_an_output_budget(self):
        """新增岗位若漏配预算，曾经只会被吞成「内部任务处理异常」。"""
        import engine
        class Reached(Exception):
            pass
        def transport(*a, **k):
            raise Reached()
        provider = engine.LiveProvider(transport=transport, protocol='openai',
                                       key_loader=lambda: '', endpoint='http://127.0.0.1:1', model='m')
        for kind in ('actor', 'controller', 'writer', 'reviewer', 'staff',
                     'segmenter', 'cognition', 'checkpoint'):
            with self.subTest(kind=kind):
                with self.assertRaises(Reached):
                    provider.complete(kind, {'system': 's', 'messages': []}, {})
