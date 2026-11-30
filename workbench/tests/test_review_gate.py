"""The reviewer only promotes the exact manuscript it actually inspected."""
import copy
import json

import engine
from helpers import EngineCase, actor, adopt, decision, project


PASS = {'verdict': 'pass', 'summary': 'OK', 'issues': []}


class LongSpeechSegmentationTests(EngineCase):
    """A long line of dialogue must fit the paragraph cap without losing a word."""

    def test_long_speech_may_run_across_paragraphs_without_edits(self):
        import approval
        said = '第一条船靠过来了，船头站着一个披油布斗篷的矮个子。' * 3
        draft = f'海面上起了雾。\n\n“{said}”\n\n船影慢慢近了。'
        spans, links, issues = approval.landing_evidence(draft, [
            {'id': 'E001', 'kind': 'speech', 'text': said, 'speaker_id': 'ana',
             'visible_to': ['ana'], 'fact_ids': []}], [])
        self.assertEqual(issues, [])
        self.assertEqual(len(spans), 1)
        # 分段岗把这一句台词拆成三个短段，一个字都没改。
        parts = [said[i:i + 20] for i in range(0, len(said), 20)]
        segmented = '海面上起了雾。\n\n“' + parts[0] + '\n\n' + '\n\n'.join(parts[1:]) + '”\n\n船影慢慢近了。'
        self.assertFalse(approval.splits_quote(draft, segmented))
        moved = approval.remap_spans(draft, segmented, spans)
        self.assertEqual(approval.strip_breaks(segmented[moved[0]['start']:moved[0]['end']]),
                         approval.strip_breaks(draft[spans[0]['start']:spans[0]['end']]))
        self.assertEqual(approval.overlong_paragraphs(segmented, 32), [])
        self.assertTrue(approval.overlong_paragraphs(draft, 32))

    def test_segmented_long_speech_still_delivers_approved_text(self):
        said = '第一条船靠过来了，船头站着一个披油布斗篷的矮个子。' * 2
        draft = f'“{said}”'
        segmented = '“' + said[:20] + '\n\n' + said[20:40] + '\n\n' + said[40:] + '”'
        app, run, _ = self.make_engine([
            ('controller', decision('write', '')), ('writer', draft),
            ('reviewer', PASS), ('segmenter', segmented),
        ], config={**project(), 'para_max_len': 30})
        end = self.execute(app, run['id'], continuous=True)
        artifact = engine.approved_artifact(end)
        self.assertIsNotNone(artifact, end.get('error'))
        self.assertEqual(artifact['text'], segmented)
        self.assertEqual(artifact['text'].replace('\n', ''), draft)


class ReviewGateTests(EngineCase):
    def test_stale_review_is_not_attached_to_revised_draft(self):
        steps = [('controller', decision('write', '')), ('writer', '初稿尚有瑕疵。'),
                 ('reviewer', {'verdict': 'revise', 'issues': [{'reason': '开头有歧义'}]}),
                 ('writer', '修订后的稿。'), ('reviewer', engine.ModelError('模拟断流')),
                 ('reviewer', PASS), ('segmenter', '修订后的稿。')]
        app, started, _ = self.make_engine(steps)
        rid = started['id']
        stopped = self.execute(app, rid, continuous=True)
        self.assertEqual((stopped['status'], stopped['draft']), ('error', '修订后的稿。'))
        self.assertIsNone(stopped['review'])
        self.assertIsNone(engine.approved_artifact(stopped))
        old_review = stopped['tasks'][2]
        self.assertEqual(old_review['output']['verdict'], 'revise')
        self.assertNotEqual(old_review['reviewed_version'], stopped['draft_version']['id'])
        app.retry(rid, stopped['retry_task_id'])
        paused = self.wait(app, rid)
        self.assertIsNone(engine.approved_artifact(paused))
        approved = self.execute(app, rid, continuous=True)
        self.assertEqual(engine.approved_artifact(approved)['text'], '修订后的稿。')
        edited = copy.deepcopy(approved)
        edited['draft'] += '未审内容。'
        self.assertIsNone(engine.approved_artifact(edited))

    def test_quoted_line_cannot_pass_with_wrong_speaker_or_narration(self):
        for speaker, draft in [('bob', '“走。”'), ('ana', '她想起一个字：走。')]:
            with self.subTest(speaker=speaker):
                p = project()
                p.update(given_lines=[{'id': 'L_GO', 'actor_id': 'ana', 'text': '走。'}], max_revise_rounds=0)
                app, run, _ = self.make_engine([
                    ('controller', decision('dispatch', speaker)), ('actor', actor('走。')),
                    ('controller', adopt('write', '')), ('writer', draft), ('reviewer', PASS),
                ], config=p)
                stopped = self.execute(app, run['id'], continuous=True)
                self.assertEqual(stopped['status'], 'rejected')
                self.assertIn('L_GO', str(stopped['review']['issues']))
                self.assertIsNone(engine.approved_artifact(stopped))

    def test_revision_receives_safe_directives_not_private_review_evidence(self):
        p = project()
        p['para_max_len'] = 0
        rev = {'verdict': 'revise', 'issues': [{'location': 'draft', 'edit': 'remove_unsupported',
                   'reason': 'ANA_HIDDEN_FACT', 'suggestion': 'ANA_PRIVATE_MEMORY'}]}
        app, run, fake = self.make_engine([
            ('controller', decision('write', '')), ('writer', '原样的正文。'), ('reviewer', rev),
            ('writer', '修正的正文。'), ('reviewer', PASS),
        ], config=p)
        finish = self.execute(app, run['id'], continuous=True)
        prompt = fake.calls[3]['payload']['messages'][0]['content']
        self.assertIn(engine.REPAIR_ACTIONS['remove_unsupported'], prompt)
        self.assertNotIn('ANA_HIDDEN_FACT', prompt)
        self.assertNotIn('ANA_PRIVATE_MEMORY', prompt)
        self.assertIsNotNone(engine.approved_artifact(finish))


    def test_segmenter_may_break_paragraphs_including_inside_a_long_quote(self):
        import approval
        draft = '“等灯。”这就是暗号。潮起再见。'
        paragraph = '“等灯。”\n\n这就是暗号。潮起再见。'
        spans = approval.landing_evidence(draft, [
            {'id': 'E001', 'kind': 'speech', 'text': '等灯。', 'speaker_id': 'ana',
             'visible_to': ['ana'], 'fact_ids': []},
            {'id': 'E002', 'kind': 'action', 'text': '这就是暗号。潮起再见。', 'speaker_id': 'ana',
             'visible_to': ['ana'], 'fact_ids': []},
        ], [])[0]
        moved = approval.remap_spans(draft, paragraph, spans)
        self.assertEqual(len(moved), 2)
        self.assertFalse(approval.splits_quote(draft, paragraph))
        # 断行落在引号外是正常分段，偏移照样可用。
        outside = '“等灯。”这就是暗号。潮起\n\n再见。'
        self.assertFalse(approval.splits_quote(draft, outside))
        moved_outside = approval.remap_spans(draft, outside, spans)[1]
        self.assertEqual(outside[moved_outside['start']:moved_outside['end']], '这就是暗号。潮起\n\n再见。')
        # 长台词按句末拆段：引号保持打开、文字一字不改，允许。
        long_line = '“第一句。第二句。\n\n第三句。”'
        self.assertFalse(approval.splits_quote('“第一句。第二句。第三句。”', long_line))
        self.assertEqual(approval.remap_spans('“第一句。第二句。第三句。”', long_line,
                                              [{'event_id': 'E001', 'start': 0, 'end': 14}])[0]['start'], 0)
        # 补一对引号把一句拆成两句（“…”\n\n“…”）会增字，仍然禁止。
        with self.assertRaises(ValueError):
            approval.remap_spans(draft, '“等灯。”\n\n“这就是暗号。潮起再见。”', spans)
        # 改字或删字依旧禁止。
        with self.assertRaises(ValueError):
            approval.remap_spans(draft, '“等灯。”这就是暗号。潮起再会。', spans)

    def test_segmenter_cannot_change_spaces(self):
        app, run, _ = self.make_engine([
            ('controller', decision('write', '')), ('writer', 'Two  spaces.'),
            ('reviewer', PASS), ('segmenter', 'Two spaces.'), ('segmenter', 'Two  spaces.'),
        ])
        stopped = self.execute(app, run['id'], continuous=True)
        self.assertEqual(stopped['status'], 'error')
        self.assertIsNone(engine.approved_artifact(stopped))
        app.retry(run['id'], stopped['retry_task_id'])
        self.assertEqual(engine.approved_artifact(self.wait(app, run['id']))['text'], 'Two  spaces.')

    def test_review_adds_no_rounds_when_same_checkpoint_has_no_new_events(self):
        p = project()
        p.update(max_actor_turns=2)
        steps = [('controller', decision()), ('actor', actor('甲。')), ('controller', adopt('dispatch', 'bob')),
                 ('actor', actor('乙。')), ('controller', adopt('dispatch', 'ana')),
                 ('reviewer', {'decision': 'extend', 'target': 'actor', 'turns': 1, 'reason': '补决定'}),
                 ('controller', decision()), ('actor', actor()), ('controller', adopt('dispatch', 'ana')),
                 ('reviewer', {'decision': 'extend', 'target': 'actor', 'turns': 1, 'reason': '继续试'})]
        app, run, fake = self.make_engine(steps, config=p)
        stopped = self.execute(app, run['id'], continuous=True)
        self.assertEqual(stopped['phase'], 'checkpoint')
        self.assertEqual(len(stopped['budget_extensions']), 1)
        self.assertIn('没有新剧情证据', stopped['error'])
        self.assertEqual(stopped['retry_task_id'], stopped['tasks'][-1]['id'])
        resumed_controller = json.loads(fake.calls[6]['payload']['messages'][0]['content'])
        self.assertEqual(resumed_controller['feedback']['reason'], '补决定')

    def test_null_repair_and_target_on_pass_are_accepted(self):
        app, run, _ = self.make_engine([
            ('controller', decision('write', '')), ('writer', '正文。'),
            ('reviewer', {'verdict': 'pass', 'summary': 'OK', 'repair': None, 'target': None,
                          'issues': [], 'style_notes': []}),
            ('segmenter', '正文。'),
        ])
        end = self.execute(app, run['id'], continuous=True)
        self.assertEqual(end['status'], 'completed')
        self.assertIsNotNone(engine.approved_artifact(end))

    def test_interaction_repair_can_use_unused_budget_then_must_review_new_draft(self):
        app, run, _ = self.make_engine([
            ('controller', decision('write', '')), ('writer', '对方还没来。'),
            ('reviewer', {'verdict': 'revise', 'repair': 'interaction', 'target': 'actor',
                          'issues': [{'reason': '需要角色明确答复'}]}),
            ('reviewer', {'decision': 'extend', 'target': 'actor', 'turns': 0, 'reason': '接角色答复'}),
            ('controller', decision()), ('actor', actor('我来了。')), ('controller', adopt('write', '')),
            ('writer', '“我来了。”'), ('reviewer', PASS), ('segmenter', '“我来了。”'),
        ])
        end = self.execute(app, run['id'], continuous=True)
        self.assertEqual(end['budget_extensions'], [])
        self.assertEqual(end['checkpoints'][0]['cause'], 'plot')
        artifact = engine.approved_artifact(end)
        self.assertEqual(artifact['text'], '“我来了。”')
        self.assertEqual(artifact['reviewer_task_id'], 'T009')
