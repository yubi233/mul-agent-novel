"""文风层：程序数命中，复核判去留。

三条边界：
1. 机械统计不阻断。超配额只进 over，不影响 verdict、不占返修轮。
2. style_notes 与 issues 分离。文风建议不能把正文逼成 revise。
3. 对比基准是剧情单元。scene_allow 里的自带词面命中不计。
"""
import json
import unittest

import engine
from helpers import EngineCase, actor, adopt, decision, project


# 三处「要知道」，判定应当分三种：
#   句1 含自带词面（凉粉/记账）→ 豁免
#   句2 含自带词面（过秤）→ 豁免
#   句3 不含任何自带词面 → 计命中
DRAFT = ('“ANA_LINE”\n\n要知道，这碗凉粉是本钱，记账的人得认账。要知道，过秤的规矩不能破。'
         '要知道，天底下的道理大抵如此。')


def styled_project():
    p = project()
    p['style_rules'] = {
        'molds': [{'id': 'W-01', 'label': '解释冗余', 'pattern': '要知道，', 'per_1000': 0.5}],
        'tics': [{'word': '这笔账', 'label': '账本隐喻'}],
        'scene_allow': ['凉粉', '过秤', '记账'],
    }
    return p


class StyleReportTests(unittest.TestCase):
    def rules(self):
        return styled_project()['style_rules']

    def test_counts_mold_hits_and_flags_over_quota(self):
        """三处「要知道」里两句被自带词面豁免，只计一句；0.5/千字配额仍判超。"""
        report = engine.style_report(DRAFT, self.rules())
        mold = report['molds'][0]
        self.assertEqual(mold['id'], 'W-01')
        self.assertEqual(mold['hits'], 1, '前两句含自带词面，应只计第三句')
        self.assertTrue(mold['over'])
        self.assertTrue(report['over'])

    def test_scene_allow_suppresses_local_wording(self):
        """同一句里出现自带词面就豁免——基准是剧情单元本身。"""
        own = '要知道，这碗凉粉是本钱。'
        self.assertEqual(engine.style_report(own, self.rules())['molds'][0]['hits'], 0)
        # 换成没有自带词面的同一句式，就该计上
        alien = '要知道，天底下的道理大抵如此。'
        self.assertEqual(engine.style_report(alien, self.rules())['molds'][0]['hits'], 1)

    def test_tic_hits_are_listed(self):
        report = engine.style_report('这笔账记在我头上。这笔账不能不算。', self.rules())
        tic = next(t for t in report['tics'] if t['word'] == '这笔账')
        self.assertEqual(tic['hits'], 2)

    def test_empty_rules_disable_the_layer(self):
        report = engine.style_report(DRAFT, {})
        self.assertFalse(report['enabled'])
        self.assertEqual(report['over'], [])

    def test_invalid_regex_in_project_is_rejected(self):
        p = styled_project()
        p['style_rules']['molds'] = [{'id': 'W-99', 'pattern': '([unclosed'}]
        with self.assertRaises(engine.ValidationError):
            engine.validate_project(p)

    def test_per_1000_must_be_non_negative(self):
        p = styled_project()
        p['style_rules']['molds'][0]['per_1000'] = -1
        with self.assertRaises(engine.ValidationError):
            engine.validate_project(p)


def style_review(notes, verdict='pass', issues=None):
    return {'verdict': verdict, 'summary': 'OK', 'issues': issues or [], 'style_notes': notes}


def base_steps(reviewer_value, draft=DRAFT):
    return [
        ('controller', decision('dispatch', 'ana')),
        ('actor', actor(speech='ANA_LINE')),
        ('controller', adopt('write', '')),
        ('writer', draft),
        ('reviewer', reviewer_value),
        ('segmenter', draft),
    ]


class StyleNotesTests(EngineCase):
    def test_style_notes_do_not_force_revise(self):
        """核心分工：文风建议进 style_notes，verdict 仍是 pass。"""
        notes = [{'target': 'W-01', 'hits': 3, 'verdict': 'revise', 'reason': '三处解释冗余，疑为写文章'}]
        steps = base_steps(style_review(notes))
        app, run, fake = self.make_engine(steps, config=styled_project())
        final = self.execute(app, run['id'], continuous=True)

        self.assertEqual(final['status'], 'completed')
        self.assertEqual(final['review']['verdict'], 'pass')
        self.assertEqual(final['review']['issues'], [])
        self.assertEqual(len(final['review']['style_notes']), 1)
        self.assertEqual(final['review']['style_notes'][0]['verdict'], 'revise')

    def test_report_reaches_reviewer_and_is_persisted(self):
        steps = base_steps(style_review([]))
        app, run, fake = self.make_engine(steps, config=styled_project())
        self.execute(app, run['id'], continuous=True)

        reviewer_call = next(c for c in fake.calls if c['kind'] == 'reviewer')
        self.assertIn('style_report', reviewer_call['payload']['messages'][0]['content'])

        # 复核输入里的机械佐证与落库结果一致
        saved = app.store.get(run['id'])
        self.assertIsNotNone(saved['style_report'])
        self.assertTrue(saved['style_report']['enabled'])
        self.assertTrue(saved['style_report']['over'])

    def test_style_note_verdict_must_be_keep_or_revise(self):
        steps = base_steps(style_review([{'target': 'W-01', 'verdict': 'maybe'}]))
        app, run, fake = self.make_engine(steps, config=styled_project())
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'error')
        self.assertIn('keep 或 revise', final['error'])

    def test_no_report_injected_when_layer_is_off(self):
        steps = base_steps(style_review([]))
        app, run, fake = self.make_engine(steps)   # 默认无 style_rules
        self.execute(app, run['id'], continuous=True)
        reviewer_call = next(c for c in fake.calls if c['kind'] == 'reviewer')
        self.assertNotIn('style_report', reviewer_call['payload']['messages'][0]['content'])


if __name__ == '__main__':
    unittest.main()