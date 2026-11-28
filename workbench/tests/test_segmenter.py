"""Segmenter-stage behavior: post-review paragraphing, verbatim invariant, budget off."""
import json
import unittest

import engine
from helpers import EngineCase, actor, decision, project


LONG_PARA = ('临港城的水路在入夜后收得更紧。所有船只在戌时之前必须靠岸登记，船头挂一盏白灯，'
             '没有灯的船不许离港。这条规矩立了三十七年，据说是因为从前有人在夜里运兵，一夜之间换了城主。'
             '她在岸边站了一会儿，数了数灯。白灯十八盏，比昨天少了两盏。少的都是小舢板，那种船装不了兵，'
             '只能装一个人和一只箱子。她转身走进码头后面的窄巷。那里有一间只在夜里开门的铺子，'
             '收的东西不问来路，出的价钱也从不还价。')

SPLIT_PARA = (
    '临港城的水路在入夜后收得更紧。所有船只在戌时之前必须靠岸登记，船头挂一盏白灯，没有灯的船不许离港。\n'
    '这条规矩立了三十七年，据说是因为从前有人在夜里运兵，一夜之间换了城主。\n'
    '她在岸边站了一会儿，数了数灯。白灯十八盏，比昨天少了两盏。少的都是小舢板，那种船装不了兵，只能装一个人和一只箱子。\n'
    '她转身走进码头后面的窄巷。那里有一间只在夜里开门的铺子，收的东西不问来路，出的价钱也从不还价。'
)


def writer_flow(draft_text):
    """Steps: controller → actor → controller(write) → writer → reviewer(pass) → segmenter."""
    return [
        ('controller', decision('dispatch', 'ana')),
        ('actor', actor(speech='ANA_LINE')),
        ('controller', lambda run: decision('write', '', {
            'candidate_id': run['pending_candidate']['id'], 'verdict': 'accept', 'reason': 'OK',
            'events': [{'kind': 'speech', 'text': 'ANA_LINE', 'visible_to': ['ana'], 'fact_ids': []}]})),
        ('writer', draft_text),
        ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'issues': []}),
    ]


class SegmenterTests(EngineCase):
    def test_pass_flows_into_segmenter_and_sets_final_draft(self):
        draft = '她的目光落在那扇门上。\n\n' + LONG_PARA
        steps = writer_flow(draft) + [('segmenter', '她的目光落在那扇门上。\n\n' + SPLIT_PARA)]
        app, run, fake = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual(final['phase'], 'done')
        self.assertEqual(final['final_draft'], '她的目光落在那扇门上。\n\n' + SPLIT_PARA)
        self.assertEqual(final['draft'], draft)  # 原稿留存审计
        self.assertIn('分段', final['notice'])
        self.assertEqual(final['tasks'][-1]['kind'], 'segmenter')
        self.assertEqual(final['tasks'][-1]['agent_name'], '分段')
        # 分段只动换行：去空白逐字一致
        self.assertEqual(
            ''.join(final['final_draft'].split()),
            ''.join(final['draft'].split()),
        )

    def test_segmenter_may_not_alter_text(self):
        draft = '她的目光落在那扇门上。' + LONG_PARA
        tampered = draft.replace('出的价钱也从不还价。', '出的价钱也从不讲价。')
        steps = writer_flow(draft) + [('segmenter', tampered)]
        app, run, fake = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'error')
        self.assertIn('改动了正文文字', final['error'])
        self.assertEqual(final['final_draft'], '')

    def test_segmenter_must_enforce_para_limit(self):
        draft = '她的目光落在那扇门上。' + LONG_PARA
        steps = writer_flow(draft) + [('segmenter', draft)]  # 原样退回，仍有超限段
        app, run, fake = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'error')
        self.assertIn('超过 100 字', final['error'])

    def test_para_max_len_zero_skips_segmenter(self):
        config = project()
        config['para_max_len'] = 0
        draft = LONG_PARA  # 超限也直接完成：分段岗已关
        steps = writer_flow(draft)
        app, run, fake = self.make_engine(steps, config=config)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual([t['kind'] for t in final['tasks']][-1], 'reviewer')
        self.assertEqual(final.get('final_draft'), '')
        self.assertEqual(final['draft'], draft)

    def test_short_draft_still_segmented_and_passthrough(self):
        draft = '“那就在巷口说。”\n\n沈青梧望了一眼巷口。'
        steps = writer_flow(draft) + [('segmenter', draft)]
        app, run, fake = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual(final['final_draft'], draft)

    def test_revise_verdict_never_reaches_segmenter(self):
        config = project()
        config['max_revise_rounds'] = 0
        steps = writer_flow(LONG_PARA)
        steps[4] = ('reviewer', {'verdict': 'revise', 'summary': '有问题',
                                 'issues': [{'severity': 'high', 'location': 'x', 'evidence': 'y', 'reason': 'z', 'suggestion': 'w'}]})
        app, run, fake = self.make_engine(steps, config=config)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual([t['kind'] for t in final['tasks']][-1], 'reviewer')
        self.assertEqual(final.get('final_draft'), '')
        self.assertIn('尚不能采用', final['notice'])

    def test_revise_auto_repairs_once_then_segments(self):
        revised = '她的目光落在那扇门上。'
        steps = writer_flow(LONG_PARA)
        steps[4] = ('reviewer', {'verdict': 'revise', 'summary': '有问题',
                                 'issues': [{'severity': 'high', 'location': 'x', 'evidence': 'y', 'reason': 'z', 'suggestion': 'w'}]})
        steps += [('writer', revised),
                  ('reviewer', {'verdict': 'pass', 'summary': '修订后合格', 'issues': []}),
                  ('segmenter', revised)]
        app, run, fake = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual([t['kind'] for t in final['tasks']][-3:], ['writer', 'reviewer', 'segmenter'])
        self.assertEqual(final['revise_rounds'], 1)
        self.assertEqual(final['draft'], revised)
        self.assertEqual(final['final_draft'], revised)
        writer_calls = [c for c in fake.calls if c['kind'] == 'writer']
        self.assertEqual(len(writer_calls), 2)
        first = json.loads(writer_calls[0]['payload']['messages'][0]['content'])
        revise_payload = json.loads(writer_calls[1]['payload']['messages'][0]['content'])
        self.assertEqual(revise_payload['revise']['previous_draft'], LONG_PARA)
        self.assertEqual(revise_payload['revise']['length_limit'], int(len(LONG_PARA) * 1.2))
        self.assertEqual(revise_payload['on_stage_actor_ids'], ['ana'])
        self.assertEqual(first['on_stage_actor_ids'], ['ana'])
        self.assertNotIn('revise', first)

    def test_revise_rounds_capped_leaves_draft(self):
        steps = writer_flow(LONG_PARA)
        revise = {'verdict': 'revise', 'summary': '有问题',
                  'issues': [{'severity': 'high', 'location': 'x', 'evidence': 'y', 'reason': 'z', 'suggestion': 'w'}]}
        steps[4] = ('reviewer', revise)
        steps += [('writer', '修订稿'), ('reviewer', revise)]
        app, run, fake = self.make_engine(steps)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual(final['revise_rounds'], 1)
        self.assertEqual(final.get('final_draft'), '')
        self.assertEqual(final['draft'], '修订稿')
        self.assertIn('尚不能采用', final['notice'])

    def test_dialogue_floor_only_warns_and_segments(self):
        low = '她走进巷口，四下里安静得很。风从檐下穿过，卷起一层薄灰，她抬手按了按斗篷，脚步没有停。'
        config = project()
        config['min_dialogue_ratio'] = 0.2
        steps = writer_flow(low) + [('segmenter', low)]
        app, run, fake = self.make_engine(steps, config=config)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual(final['revise_rounds'], 0)
        self.assertEqual(final['final_draft'], low)
        self.assertIn('低于下限', final['notice'])
        self.assertIn('只提示', final['notice'])
        writer_calls = [c for c in fake.calls if c['kind'] == 'writer']
        self.assertEqual(len(writer_calls), 1)

    def test_dialogue_floor_disabled_has_no_warning(self):
        low = '她走进巷口，四下里安静得很。风从檐下穿过，卷起一层薄灰，她抬手按了按斗篷，脚步没有停。'
        config = project()
        config['min_dialogue_ratio'] = 0
        steps = writer_flow(low) + [('segmenter', low)]
        app, run, fake = self.make_engine(steps, config=config)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual(final['revise_rounds'], 0)
        self.assertEqual(final['final_draft'], low)
        self.assertFalse(final.get('dialogue_warning'))

    def test_dialogue_ratio_counts_quoted_chars(self):
        self.assertEqual(engine.dialogue_ratio('“你好。”她说。'), 5 / 8)
        self.assertEqual(engine.dialogue_ratio(''), 0.0)


if __name__ == '__main__':
    unittest.main()
