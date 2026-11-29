"""剧情大纲：回填只记录不改计划，偏差是下一轮推演的输入。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import outline  # noqa: E402


def run_record(draft_text='“一碗。就一碗。”\n\n他把粉举起来。', given=('一碗。就一碗。', '谁让他认的。')):
    return {
        'id': 'run-abc', 'model': 'deepseek/deepseek-v4.1-flash', 'status': 'completed',
        'draft': draft_text, 'final_draft': draft_text,
        'actor_turns': 8, 'review': {'verdict': 'pass', 'issues': []},
        'project': {'given_lines': [{'actor_id': 'liuzi', 'text': t, 'note': ''} for t in given]},
        'events': [
            {'id': 'E1', 'speaker_id': 'liuzi', 'kind': 'speech', 'text': '一碗。就一碗。',
             'visible_to': [], 'fact_ids': ['F1']},
            {'id': 'E2', 'speaker_id': 'huwan', 'kind': 'action', 'text': '他退了一步。',
             'visible_to': [], 'fact_ids': []},
        ],
    }


class OutlineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'outline.json'
        d = outline.blank('W', '测试书')
        d['premise']['mainline'] = '一条主线'
        d['premise']['system'] = '一套体系'
        d['units'] = [{'unit_id': 'U1', 'scene_count': 2, 'goal': 'g',
                       'conflict': 'c', 'stake': 's', 'given_lines': []}]
        outline.save(self.path, d)

    def test_blank_outline_fails_check_without_mainline(self):
        d = outline.blank('W', 't')
        errors, _ = outline.check(d)
        self.assertTrue(any('mainline' in e for e in errors))

    def test_unit_numbering_must_be_continuous(self):
        d = outline.load(self.path)
        d['units'].append({'unit_id': 'U3', 'scene_count': 2})
        errors, _ = outline.check(d)
        self.assertTrue(any('不连续' in e for e in errors))

    def test_backfill_only_records_and_does_not_touch_plan(self):
        d = outline.load(self.path)
        before = json.dumps(d['units'], ensure_ascii=False)
        record = outline.backfill_from_run(run_record(), 'U1')
        d['backfill'].append(record)
        self.assertEqual(json.dumps(d['units'], ensure_ascii=False), before,
                         '回填不得改写计划层')

    def test_backfill_extracts_given_line_landing(self):
        record = outline.backfill_from_run(run_record(), 'U1')
        landed = record['given_lines_landed']
        self.assertEqual(landed['total'], 2)
        self.assertEqual(landed['landed'], 1)
        self.assertEqual(landed['missing'], ['谁让他认的。'])

    def test_backfill_reports_open_threads_from_unlanded_lines(self):
        record = outline.backfill_from_run(run_record(), 'U1')
        self.assertEqual([t['text'] for t in record['open_threads']], ['谁让他认的。'])

    def test_backfill_counts_state_changes_from_events(self):
        record = outline.backfill_from_run(run_record(), 'U1')
        self.assertEqual(record['state_changes']['speakers_seen'], ['liuzi', 'huwan'])
        self.assertEqual(record['state_changes']['facts_touched'], ['F1'])

    def test_short_given_lines_are_ignored_to_avoid_false_hits(self):
        record = outline.backfill_from_run(run_record(given=('行。', '一碗。就一碗。')), 'U1')
        self.assertEqual(record['given_lines_landed']['total'], 1, '少于 4 字的给定句不参与核验')

    def test_drift_is_reported_not_blocked(self):
        d = outline.load(self.path)
        d['backfill'].append(outline.backfill_from_run(run_record(), 'U1'))
        rows = outline.diff(d)
        self.assertEqual(rows[0]['state'], 'drift')
        self.assertTrue(any('给定句未落位' in g for g in rows[0]['gaps']))

    def test_done_when_all_lines_landed(self):
        d = outline.load(self.path)
        rec = outline.backfill_from_run(run_record(given=('一碗。就一碗。',)), 'U1')
        rec['actor_turns'] = 20
        d['backfill'].append(rec)
        rows = outline.diff(d)
        self.assertEqual(rows[0]['state'], 'done')

    def test_unreviewed_draft_is_flagged(self):
        d = outline.load(self.path)
        rec = outline.backfill_from_run(run_record(given=('一碗。就一碗。',)), 'U1')
        rec['review_verdict'] = None
        rec['actor_turns'] = 20
        d['backfill'].append(rec)
        rows = outline.diff(d)
        self.assertTrue(any('未复核' in g for g in rows[0]['gaps']))

    def test_next_carries_unresolved_threads_forward(self):
        d = outline.load(self.path)
        d['backfill'].append(outline.backfill_from_run(run_record(), 'U1'))
        plan = outline.plan_next(d, 2)
        self.assertEqual(plan['after'], 'U1')
        self.assertEqual(len(plan['carried_from_last']), 1)
        self.assertEqual(len(plan['proposed']), 2)
        # 只有紧接的那个单元带 carried，后续继承上一单元的产出
        self.assertTrue(plan['proposed'][0]['carried'])
        self.assertFalse(plan['proposed'][1]['carried'])

    def test_backfill_targeting_unknown_unit_fails_check(self):
        d = outline.load(self.path)
        d['backfill'].append(outline.backfill_from_run(run_record(), 'U9'))
        errors, _ = outline.check(d)
        self.assertTrue(any('不存在的单元' in e for e in errors))

    def test_rerun_backfill_replaces_previous_record(self):
        d = outline.load(self.path)
        d['backfill'].append(outline.backfill_from_run(run_record(), 'U1'))
        d['backfill'] = [b for b in d['backfill'] if b['unit_id'] != 'U1']
        second = outline.backfill_from_run(run_record(draft_text='第二稿。'), 'U1')
        d['backfill'].append(second)
        rows = outline.diff(d)
        self.assertEqual(len([r for r in rows if r['unit_id'] == 'U1']), 1)


class CliTests(unittest.TestCase):
    def test_full_lifecycle_via_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'o.json'
            run = Path(tmp) / 'run.json'
            run.write_text(json.dumps(run_record(), ensure_ascii=False), encoding='utf-8')
            cli = [sys.executable, str(Path(__file__).resolve().parent.parent / 'tools' / 'outline.py')]

            def call(*args):
                return subprocess.run(cli + list(args), capture_output=True, text=True)

            self.assertEqual(call('init', '--workflow', 'W', '--title', 'T', '--out', str(out)).returncode, 0)
            self.assertEqual(call('add', '--outline', str(out), '--scenes', '2').returncode, 0)
            # 未填 mainline，check 应报错
            self.assertEqual(call('check', '--outline', str(out)).returncode, 1)

            d = json.loads(out.read_text(encoding='utf-8'))
            d['premise']['mainline'] = '主线'
            out.write_text(json.dumps(d, ensure_ascii=False), encoding='utf-8')
            self.assertEqual(call('check', '--outline', str(out)).returncode, 0)

            r = call('fill', '--outline', str(out), '--run', str(run), '--unit', 'U1')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('给定句 1/2', r.stdout)

            r = call('next', '--outline', str(out), '--units', '1')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('NEXT-1', r.stdout)


if __name__ == '__main__':
    unittest.main()