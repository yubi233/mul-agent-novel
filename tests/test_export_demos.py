"""Public replay: verify the real shared gate and the serialized allowlist."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import export_demos as replay  # noqa: E402
from workbench.approval import (  # noqa: E402
    WORKFLOW_VERSION, approved_artifact, digest, event_digest, landing_evidence, remap_spans,
)

SITE = ROOT / 'site/data/demos'
ID = '313f57f578a3403d954039557e6175c3'
OTHER = '345551600b544001b1535ae08aca723f'
PASS = '8779c7aca02c40398d7771a3647a4311'
SECRET = 'never-publish-secret-canary'
# 测试自己的白名单：与生产 PICK 解耦，避免生产选样变化时连带改测试。
LABELS = {ID: '测试样本 · 已批准', OTHER: '测试样本 · 另一份',
          PASS: '接口联调 · 串行交接', replay.FAILURE_ID: '鹅城 · 一碗凉粉（失败记录）'}


def task(seq, kind, agent_id=None, **extra):
    return {'id': f'T{seq:03}', 'seq': seq, 'kind': kind, 'status': 'completed',
            'agent_id': agent_id or kind, 'agent_name': SECRET, 'model': SECRET,
            'usage': {'input_tokens': 4, 'output_tokens': SECRET, 'detail': SECRET},
            'input': {'system': SECRET, 'messages': [SECRET]}, 'raw_output': SECRET,
            'decision': {'free_text': SECRET}, 'error': SECRET, 'stop_reason': SECRET, **extra}


def approved_run(segmenter=True):
    draft = '开头🪶\n\n“这是一整句。”\n最后。'
    final = draft.replace('最后。', '\n最后。').replace('\n\n“', '\n“') if segmenter else draft
    events = [
        {'id': 'E001', 'kind': 'speech', 'speaker_id': 'a', 'text': '这是一整句。', 'source_task_id': 'T001'},
        {'id': 'E002', 'kind': 'thought', 'speaker_id': 'a', 'text': SECRET, 'reader_visible': False,
         'fact_ids': [SECRET], 'visible_to': [SECRET]},
    ]
    project = {'para_max_len': 100 if segmenter else 0, 'scene_goal': SECRET,
               'given_lines': [{'id': 'L001', 'actor_id': 'a', 'text': '这是一整句。', 'note': SECRET}]}
    spans, links, issues = landing_evidence(draft, events, project['given_lines'])
    assert not issues
    final_spans = remap_spans(draft, final, spans) if segmenter else spans
    _, final_links, issues = landing_evidence(final, events, project['given_lines'], final_spans)
    assert not issues
    review = {'verdict': 'pass', 'issues': [], 'other_free_text': SECRET}
    tasks = [task(1, 'actor', 'a', output={'speech': '这是一整句。', 'private_thought': SECRET}),
             task(2, 'writer', output=draft),
             task(3, 'reviewer', output=review, reviewed_version='D002', reviewed_sha256=digest(draft))]
    if segmenter:
        tasks.append(task(4, 'segmenter', output=final))
    return {
        'id': ID, 'title': SECRET, 'mode': 'live', 'status': 'completed', 'phase': 'done',
        'workflow_version': WORKFLOW_VERSION, 'created_at': '2026-10-12T00:00:00+08:00',
        'updated_at': '2026-10-12T00:10:00+08:00', 'model': SECRET, 'endpoint': SECRET, 'notice': SECRET,
        'draft': draft, 'final_draft': final if segmenter else SECRET, 'project': project, 'review': review,
        'actor_memories': {'a': [SECRET]}, 'pending_candidate': {'private_thought': SECRET},
        'agents': [{'id': aid, 'name': SECRET, 'role': SECRET} for aid in
                   ('a', 'writer', 'reviewer', 'segmenter', SECRET)],
        'tasks': tasks, 'events': events, 'actor_turns': 1,
        'draft_version': {'id': 'D002', 'sha256': digest(draft), 'writer_task_id': 'T002',
                          'event_ids': ['E001', 'E002'], 'event_sha256': event_digest(events),
                          'project_sha256': event_digest(project), 'event_spans': spans, 'line_links': links,
                          'mechanical_issues': []},
        'approval': {'draft_id': 'D002', 'sha256': digest(final), 'writer_task_id': 'T002', 'reviewer_task_id': 'T003',
                     'segmenter_task_id': 'T004' if segmenter else None, 'event_ids': ['E001', 'E002'],
                     'event_spans': final_spans, 'line_links': final_links, 'arbitrary_blob': SECRET},
    }


def write_record(directory, name, data):
    (directory / f'{name}.json').write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')


def read_record(directory, name):
    return json.loads((directory / f'{name}.json').read_text(encoding='utf-8'))


class PublicReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runs, self.out, self.legacy = (self.root / p for p in ('runs', 'out', 'legacy'))
        for path in (self.runs, self.out, self.legacy):
            path.mkdir()

    def assert_redacted(self, data):
        text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(SECRET, text)
        for key in ('raw_output', 'output', 'input', 'system', 'system_ref', 'project', 'scene_goal', 'notice',
                    'private_thought', 'fact_ids', 'visible_to', 'issues', 'error', 'event_spans', 'endpoint'):
            # 'error' is a valid enum value; forbid it as a field, not as a status.
            self.assertNotIn(f'"{key}":', text)

    def test_export_approved_text_and_positive_evidence_only(self):
        for segmented in (False, True):
            with self.subTest(segmented=segmented):
                run = approved_run(segmenter=segmented)
                artifact = approved_artifact(run)
                self.assertIsNotNone(artifact)
                write_record(self.runs, ID, run)
                summary = replay.export(self.runs, self.out, self.legacy, LABELS)['demos'][0]
                demo = read_record(self.out, ID)
                self.assertEqual(summary['approval_status'], 'approved')
                self.assertNotIn('draft', summary)
                self.assertEqual(demo['draft'], artifact['text'])
                self.assertEqual(demo['draft_chars'], len(artifact['text']))
                self.assertEqual(demo['approval'], {
                    'draft_id': 'D002', 'sha256': artifact['sha256'], 'writer_task_id': 'T002',
                    'reviewer_task_id': 'T003', 'segmenter_task_id': artifact['segmenter_task_id'],
                    'event_ids': ['E001', 'E002'],
                    'line_links': [{**artifact['line_links'][0], 'source_task_id': 'T001'}],
                })
                link = demo['approval']['line_links'][0]
                self.assertEqual(demo['draft'][link['start']:link['end']], '“这是一整句。”')
                self.assertEqual(demo['tasks'][0]['usage'], {'input_tokens': 4})
                self.assertIsNone(demo['model'])
                self.assert_redacted(demo)

    def test_tampered_or_incomplete_runs_never_fall_back_to_draft(self):
        def change(run, key, value):
            run[key] = value

        for label, mutate in (
            ('bare pass', lambda run: run.pop('approval')),
            ('no final', lambda run: change(run, 'final_draft', SECRET)),
            ('original prose changed', lambda run: change(run, 'draft', SECRET)),
            ('failed', lambda run: change(run, 'status', 'error')),
            ('cancelled', lambda run: change(run, 'status', 'cancelled')),
            ('rejected', lambda run: change(run, 'status', 'rejected')),
            ('review stale', lambda run: run['tasks'][2].update(reviewed_sha256='0' * 64)),
            ('project changed', lambda run: run['project'].update(scene_goal='tampered')),
            ('events changed', lambda run: run['events'][0].update(text='tampered')),
        ):
            with self.subTest(label=label):
                run = approved_run()
                mutate(run)
                self.assertIsNone(approved_artifact(run))
                demo = replay.build(run, label=LABELS[run['id']])
                self.assertIsNone(demo['draft'])
                self.assertIsNone(demo['approval'])
                self.assertIsNone(demo['draft_chars'])
                self.assertEqual(demo['status'], run['status'])
                self.assertEqual(demo['approval_status'], 'unapproved')
                self.assert_redacted(demo)

    def test_pre_gate_run_keeps_text_but_is_never_approved(self):
        """门禁之前的记录（无 workflow_version）可带正文，但只能按当时结论标注。"""
        run = approved_run()
        run.pop('workflow_version')
        self.assertIsNone(approved_artifact(run))
        demo = replay.build(run, label=LABELS[run['id']])
        self.assertEqual(demo['draft'], run['draft'])
        self.assertIsNone(demo['approval'])
        self.assertEqual(demo['approval_status'], 'legacy_pass')  # 这份样例的结论是 pass
        self.assert_redacted(demo)

    def test_historical_record_keeps_its_verdict_and_never_becomes_approved(self):
        """历史档案可以带正文，但只能按当时的结论标注，不能冒充已批准。"""
        run = approved_run()
        run.pop('workflow_version')  # 门禁之前的记录
        write_record(self.legacy, ID, run)
        for stale in ('systems', 'stale_unpicked'):
            write_record(self.out, stale, {'payload': SECRET})
        replay.export(self.runs, self.out, self.legacy, LABELS)
        demo = read_record(self.out, ID)
        self.assertEqual(demo['review_verdict'], 'pass')
        # 有正文、有当时结论，但没有版本批准链。
        self.assertEqual(demo['approval_status'], 'legacy_pass')
        self.assertEqual(demo['draft'], run['draft'])
        self.assertIsNone(demo['approval'])
        self.assert_redacted(demo)
        self.assertEqual({p.name for p in self.out.iterdir()}, {f'{ID}.json', 'index.json'})

    def test_historical_revise_is_labelled_separately_from_pass(self):
        run = approved_run()
        run.pop('workflow_version')  # 门禁之前的记录
        run['review'] = {'verdict': 'revise', 'issues': [{'reason': SECRET}]}
        write_record(self.legacy, ID, run)
        replay.export(self.runs, self.out, self.legacy, LABELS)
        demo = read_record(self.out, ID)
        self.assertEqual((demo['approval_status'], demo['review_verdict']), ('legacy_revise', 'revise'))
        self.assertEqual(demo['draft'], run['draft'])
        self.assert_redacted(demo)

    def test_historical_without_draft_stays_unverified(self):
        run = approved_run()
        run.pop('workflow_version')  # 门禁之前的记录
        run['draft'] = None
        write_record(self.legacy, ID, run)
        replay.export(self.runs, self.out, self.legacy, LABELS)
        demo = read_record(self.out, ID)
        self.assertEqual(demo['approval_status'], 'legacy_unverified')
        self.assertIsNone(demo['draft'])

    def test_full_id_allowlist_mode_and_identity_binding(self):
        run = approved_run()
        same_prefix = ID[:8] + 'f' * 24
        write_record(self.runs, same_prefix, {**run, 'id': same_prefix})
        write_record(self.runs, ID, {**run, 'id': OTHER})
        write_record(self.runs, OTHER, {**run, 'id': OTHER, 'mode': 'demo'})
        self.assertEqual(replay.export(self.runs, self.out, None, LABELS)['demos'], [])
        self.assertNotEqual(ID, same_prefix)

    def test_shipped_records_redacted_and_failure_cannot_be_overwritten(self):
        failure_id = replay.FAILURE_ID
        write_record(self.runs, failure_id, {**approved_run(), 'id': failure_id})
        shipped = read_record(SITE, 'index')
        self.assertEqual({d['id'] for d in shipped['demos']}, set(replay.PICK))
        # 已批准档案排最前，失败记录排最后；没有批准链的历史档案居中。
        approved = [d for d in shipped['demos'] if d['approval_status'] == 'approved']
        self.assertEqual([d['id'] for d in shipped['demos'][:len(approved)]], [d['id'] for d in approved])
        self.assertEqual(shipped['demos'][-1]['id'], failure_id)
        # 归档里至少有一份带通过的样本，且所有历史档案都必须带结论标注。
        self.assertTrue(any(d['review_verdict'] == 'pass' for d in shipped['demos']))
        for item in shipped['demos']:
            demo = read_record(SITE, item['id'])
            self.assert_redacted(demo)
            if demo['approval_status'] == 'approved':
                # 有批准链的样本才发布正文，且正文长度必须与证据一致。
                self.assertTrue(demo['draft'])
                self.assertEqual(demo['draft_chars'], len(demo['draft']))
                self.assertIsNotNone(demo['approval']['sha256'])
            elif demo['approval_status'] in ('legacy_pass', 'legacy_revise'):
                # 历史正文：有稿、有当时结论，但没有版本批准链。
                self.assertTrue(demo['draft'])
                self.assertEqual(demo['draft_chars'], len(demo['draft']))
                self.assertIsNone(demo['approval'])
                self.assertIn(demo['review_verdict'], ('pass', 'revise'))
            else:
                self.assertEqual(demo['approval_status'], 'legacy_unverified')
                self.assertIsNone(demo['draft'])
                self.assertIsNone(demo['approval'])
        self.assertFalse((SITE / 'systems.json').exists())
        failure = read_record(SITE, failure_id)
        self.assertEqual((failure['status'], failure['task_count'], failure['actor_turns'], failure['event_count']),
                         ('error', 69, 34, 95))
        self.assertEqual((failure['tasks'][-1]['kind'], failure['tasks'][-1]['status']), ('controller', 'error'))
        self.assertIsNone(failure['review_verdict'])
        self.assertNotIn('标准演示', failure['label'])
        replay.export(self.runs, self.out, SITE, LABELS)
        self.assertEqual(read_record(self.out, failure_id), failure)
        # 用同一份历史元数据重导，字段结构必须与归档一致（标签取测试自己的，
        # 所以只比结构，不比逐字节内容）。
        raw_runs = {path.stem for path in self.runs.glob('*.json')}
        for path in self.out.glob('*.json'):
            if path.stem in raw_runs or path.name == 'index.json':
                continue
            if read_record(SITE, path.stem)['approval_status'] == 'approved':
                continue
            self.assertEqual(sorted(read_record(self.out, path.stem)),
                             sorted(read_record(SITE, path.stem)), path.name)

    def test_approved_first_and_equal_time_order_is_stable(self):
        run = approved_run()
        write_record(self.runs, ID, run)
        failed = {**copy.deepcopy(run), 'id': OTHER, 'status': 'error', 'created_at': '2026-11-30T00:00:00+08:00'}
        write_record(self.runs, OTHER, failed)
        index = replay.export(self.runs, self.out, SITE, LABELS)
        self.assertEqual(index['demos'][0]['id'], ID)
        self.assertIn(OTHER, [d['id'] for d in index['demos'][-2:]])
        self.assertEqual(replay.ordered([
            {'id': 'b', 'approval_status': 'unapproved', 'status': 'completed', 'created_at': '2026-11-11T09:00:00+08:00'},
            {'id': 'a', 'approval_status': 'unapproved', 'status': 'completed', 'created_at': '2026-11-11T01:00:00Z'},
        ])[0]['id'], 'a')

    def test_cli_works_outside_repo_and_rejects_publishing_input_directory(self):
        # CLI 只认生产 PICK，所以这里必须挑一个在白名单里的 ID（且不是受哈希
        # 锁定的失败记录，那份的字节不可能被测试伪造）。
        picked = next(rid for rid in replay.PICK if rid != replay.FAILURE_ID)
        command = [sys.executable, str(replay.ROOT / 'tools/export_demos.py'),
                   '--runs', str(self.runs), '--out', str(self.out), '--legacy', str(self.legacy)]
        write_record(self.runs, picked, {**approved_run(), 'id': picked})
        subprocess.run(command, cwd=self.root, check=True, capture_output=True, text=True)
        self.assertEqual(read_record(self.out, picked)['approval_status'], 'approved')
        with self.assertRaises(ValueError):
            replay.export(self.runs, self.root, None, LABELS)
        self.assertIn(SECRET, (self.runs / f'{picked}.json').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
