"""Full public audit replay is not the same thing as an approved delivery."""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import export_demos as replay
from tools.replay_credentials import CredentialFilter
from workbench.approval import approved_artifact, digest, event_digest, landing_evidence, remap_spans

ID, OTHER = 'a' * 32, 'b' * 32
SECRET = 'secret-canary-do-not-export'


def task(seq, kind, agent_id=None, **extra):
    return {'id': f'T{seq:03}', 'seq': seq, 'kind': kind, 'status': 'completed',
            'agent_id': agent_id or kind, 'agent_name': agent_id or kind, 'model': 'custom-model',
            'usage': {'input_tokens': 4, 'output_tokens': 2, 'detail': {'reasoning_tokens': 1}},
            'input': {'system': '系统指令正文', 'messages': [{'role': 'user', 'content': '<script>普通文本</script>'}]},
            'raw_output': '模型原始输出', 'stop_reason': 'stop', **extra}


def approved_run(segmenter=True):
    draft = '开头🪶\n\n“这是一整句。”\n最后。'
    final = draft.replace('最后。', '\n最后。').replace('\n\n“', '\n“') if segmenter else draft
    events = [{'id': 'E001', 'kind': 'speech', 'speaker_id': 'a', 'text': '这是一整句。',
               'source_task_id': 'T001', 'visible_to': ['a'], 'fact_ids': []}]
    project = {'para_max_len': 100 if segmenter else 0, 'scene_goal': '场景目标',
               'given_lines': [{'id': 'L2', 'actor_id': 'a', 'text': '这是一整句。'}]}
    spans, links, issues = landing_evidence(draft, events, project['given_lines'])
    assert not issues
    final_spans = remap_spans(draft, final, spans) if segmenter else spans
    _, final_links, issues = landing_evidence(final, events, project['given_lines'], final_spans)
    assert not issues
    review = {'verdict': 'pass', 'issues': [], 'notes': '保留复核原文'}
    tasks = [task(1, 'actor', 'a', output={'speech': '这是一整句。', 'private_thought': '未采用的内心候选'},
                  decision={'verdict': 'accept'}, attempt=2, retry_of='T000'),
             task(2, 'writer', output=draft),
             task(3, 'reviewer', output=review, reviewed_version='D002', reviewed_sha256=digest(draft))]
    if segmenter:
        tasks.append(task(4, 'segmenter', output=final))
    return {
        'id': ID, 'title': '样本标题', 'mode': 'live', 'status': 'completed', 'phase': 'done',
        'workflow_version': 2, 'created_at': '2026-10-12T00:00:00+08:00',
        'updated_at': '2026-10-12T00:10:00+08:00', 'model': 'custom-model', 'notice': '运行提示',
        'draft': draft, 'final_draft': final if segmenter else '', 'project': project, 'review': review,
        'actor_memories': {'a': ['角色的留档']}, 'agents': [{'id': a, 'name': a, 'role': a}
                                                         for a in ('a', 'writer', 'reviewer', 'segmenter')],
        'tasks': tasks, 'events': events, 'actor_turns': 1, 'staff_turns': 0,
        'draft_version': {'id': 'D002', 'sha256': digest(draft), 'writer_task_id': 'T002',
                          'event_ids': ['E001'], 'event_sha256': event_digest(events),
                          'project_sha256': event_digest(project), 'event_spans': spans, 'line_links': links,
                          'mechanical_issues': []},
        'approval': {'draft_id': 'D002', 'sha256': digest(final), 'writer_task_id': 'T002', 'reviewer_task_id': 'T003',
                     'segmenter_task_id': 'T004' if segmenter else None, 'event_ids': ['E001'],
                     'event_spans': final_spans, 'line_links': final_links},
    }


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src, self.archive, self.out = (self.root / part for part in ('runs', 'archive', 'public'))
        self.src.mkdir()
        self.archive.mkdir()

    def save(self, data, directory=None, name=None):
        raw = json.dumps(data, ensure_ascii=False).encode()
        (directory or self.src).joinpath(f"{name or data['id']}.json").write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def export(self, selections=None, **options):
        return replay.export([self.src, self.archive], self.out,
                             selections=selections or {ID: ('合成样本', 'approved', None)}, **options)

    def load(self, name):
        return json.loads((self.out / f'{name}.json').read_bytes())

    def test_additive_old_keys_and_actual_request_response_are_preserved(self):
        for segmenter in (False, True):
            with self.subTest(segmenter=segmenter):
                run = approved_run(segmenter)
                self.save(run)
                index = self.export()
                demo, systems = self.load(ID), self.load('systems')
                self.assertEqual(demo['draft'], approved_artifact(run)['text'])
                self.assertEqual(demo['source_draft'], run['draft'])
                self.assertEqual(demo['approval_status'], 'approved')
                self.assertEqual(demo['approval']['sha256'], digest(demo['draft']))
                line = demo['approval']['line_links'][0]
                self.assertEqual((line['line_id'], demo['draft'][line['start']:line['end']]), ('L2', '“这是一整句。”'))
                old_keys = {'title', 'scene_goal', 'dialogue_ratio', 'attribution_coverage', 'total_input_tokens',
                            'total_output_tokens', 'highlight', 'draft', 'review', 'notice', 'agents', 'events'}
                self.assertTrue(old_keys <= demo.keys())
                self.assertTrue({'title', 'dialogue_ratio', 'attribution_coverage', 'highlight'} <= index['demos'][0].keys())
                for actual, expected in zip(demo['tasks'], run['tasks'], strict=True):
                    self.assertEqual({k: v for k, v in actual.items() if k != 'input'},
                                     {k: v for k, v in expected.items() if k != 'input'})
                    self.assertEqual(actual['input']['messages'], expected['input']['messages'])
                    self.assertEqual(actual['input']['message_count'], 1)
                    self.assertEqual(systems[actual['input']['system_ref']], expected['input']['system'])
                self.assertEqual(len(systems), 1)
                for key in ('events', 'project', 'review', 'actor_memories'):
                    self.assertEqual(demo[key], run[key])

    def test_credentials_removed_without_discarding_audit_fields(self):
        run = approved_run()
        run['endpoint'] = f'https://user:{SECRET}@gateway.example/path?api_key=inline-placeholder&label=keep'
        run['tasks'][0]['raw_output'] = f'保留前文 Authorization: Bearer {SECRET} 保留后文'
        run['tasks'][0]['input']['messages'].append({'role': 'user', 'content': f'秘钥在路径 /{SECRET}/foo',
                                                  'headers': {'x-api-key': 'unknown-secret', 'model': 'keep'}})
        run['tasks'][0]['error'] = '原始错误 ' + 'ghp_' + 'x' * 32
        self.save(run)
        self.export(literals=[SECRET])
        demo = self.load(ID)
        self.assertIn('label=keep', demo['endpoint'])
        self.assertIn('保留后文', demo['tasks'][0]['raw_output'])
        self.assertEqual(demo['tasks'][0]['input']['messages'][1]['headers'], {'model': 'keep'})
        self.assertEqual(demo['tasks'][0]['error'], '原始错误 [REDACTED]')
        for f in self.out.iterdir():
            text = f.read_text()
            for secret in (SECRET, 'unknown-secret', 'inline-placeholder', 'ghp_'):
                self.assertNotIn(secret, text)

    def test_ambiguous_credential_stops_before_writing(self):
        run = approved_run()
        run['tasks'][0]['error'] = '-----BEGIN PRIVATE KEY----- incomplete'
        self.save(run)
        with self.assertRaisesRegex(ValueError, 'Possible credential'):
            self.export()
        self.assertFalse(self.out.exists())

    def test_redaction_cannot_invalidate_project_or_approval(self):
        run = approved_run()
        run['project']['scene_goal'] = SECRET
        run['draft_version']['project_sha256'] = event_digest(run['project'])
        self.assertIsNotNone(approved_artifact(run))
        self.save(run)
        with self.assertRaisesRegex(ValueError, 'approval chain'):
            self.export(literals=[SECRET])
        self.assertFalse(self.out.exists())

    def test_missing_tampered_or_projected_sources_fail_without_overwrite(self):
        run = approved_run()
        self.save(run)
        self.export()
        good = (self.out / 'index.json').read_bytes()
        for mode in ('no approval', 'version absent', 'public projection', 'different identity'):
            candidate = approved_run()
            if mode == 'no approval':
                candidate.pop('approval')
            elif mode == 'version absent':
                candidate.pop('workflow_version')
            elif mode == 'public projection':
                candidate = self.load(ID)
            else:
                candidate['id'] = OTHER
            with self.subTest(mode=mode):
                self.save(candidate, name=ID)
                with self.assertRaises(ValueError):
                    self.export()
                self.assertEqual((self.out / 'index.json').read_bytes(), good)
        self.src.joinpath(f'{ID}.json').unlink()
        with self.assertRaisesRegex(ValueError, 'missing original'):
            self.export()
        self.assertEqual((self.out / 'index.json').read_bytes(), good)

    def test_history_preserves_review_and_does_not_invent_approval(self):
        for verdict in ('pass', 'revise'):
            run = approved_run(segmenter=False)
            for key in ('workflow_version', 'approval', 'draft_version'):
                run.pop(key)
            run['review'] = {'verdict': verdict, 'issues': ['历史原文'] if verdict == 'revise' else []}
            with self.subTest(verdict=verdict):
                sha = self.save(run)
                self.export({ID: ('历史稿', f'legacy_{verdict}', sha)})
                demo = self.load(ID)
                self.assertEqual(demo['draft'], run['draft'])
                self.assertEqual(demo['review'], run['review'])
                self.assertEqual(demo['approval_status'], f'legacy_{verdict}')
                self.assertIsNone(demo['approval'])

    def test_failed_original_is_hash_pinned_in_each_directory(self):
        run = approved_run()
        failed = {**run, 'id': OTHER, 'status': 'error', 'draft': '', 'final_draft': '', 'approval': None, 'review': None}
        sha = self.save(failed, self.archive)
        self.save({**failed, 'draft': '后补文字'})
        selections = {OTHER: ('失败轨迹', 'failure', sha)}
        self.export(selections)
        demo = self.load(OTHER)
        self.assertIsNone(demo['draft'])
        self.assertEqual(demo['tasks'][0]['raw_output'], failed['tasks'][0]['raw_output'])
        self.assertEqual(demo['status'], 'error')
        self.save({**failed, 'draft': '另一份伪造稿'}, self.archive)
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.export(selections)

    def test_repeatable_export_and_confined_output(self):
        self.save(approved_run())
        self.export()
        first = {p.name: p.read_bytes() for p in self.out.iterdir()}
        self.out.joinpath('stale.json').write_text('{}')
        self.export()
        self.assertEqual(first, {p.name: p.read_bytes() for p in self.out.iterdir()})
        with self.assertRaisesRegex(ValueError, 'separate'):
            replay.export([self.src], self.root)
        cmd = [sys.executable, str(ROOT / 'tools/export_demos.py'), '--runs', str(self.src), '--out', str(self.out)]
        result = subprocess.run(cmd, cwd=self.root, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing original', result.stderr)


class ShippedReplayTests(unittest.TestCase):
    def test_selected_replays_keep_the_real_audit_and_delivery_states(self):
        root = ROOT / 'site/data/demos'

        def load(filename):
            raw = json.loads(root.joinpath(filename).read_bytes())
            CredentialFilter().verify(raw, filename)
            return raw

        index, systems = load('index.json'), load('systems.json')
        entries = index['demos']
        self.assertEqual({d['id'] for d in entries}, set(replay.PICK))
        self.assertEqual(Counter(d['approval_status'] for d in entries),
                         {'approved': 1, 'legacy_pass': 1, 'legacy_revise': 3, 'legacy_unverified': 1})
        self.assertEqual(entries[0]['approval_status'], 'approved')
        self.assertEqual(entries[-1]['id'], replay.FAILURE_ID)
        counts = Counter()
        for entry in entries:
            demo = load(f"{entry['id']}.json")
            self.assertEqual(entry, {key: demo[key] for key in entry})
            self.assertEqual(demo['event_count'], len(demo['events']))
            self.assertEqual(demo['task_count'], len(demo['tasks']))
            counts.update(tasks=len(demo['tasks']), events=len(demo['events']))
            for task in demo['tasks']:
                inp = task['input']
                self.assertEqual(systems[inp['system_ref']], inp['system'])
                self.assertEqual(inp['message_count'], len(inp['messages']))
                self.assertTrue(task['raw_output'])
            if demo['approval_status'] == 'approved':
                self.assertEqual(demo['approval']['sha256'], digest(demo['draft']))
                self.assertIsNotNone(approved_artifact({**demo, 'draft': demo['source_draft'], 'approval': demo['recorded_approval']}))
            elif demo['status'] == 'error':
                self.assertIsNone(demo['draft'])
                self.assertFalse(demo['source_draft'])
                self.assertFalse(demo['final_draft'])
                self.assertIsNone(demo['approval'])
                self.assertEqual(demo['tasks'][-1]['status'], 'error')
            else:
                self.assertTrue(demo['draft'])
                self.assertIsNone(demo['approval'])
        self.assertEqual(counts, {'tasks': 234, 'events': 229})
        self.assertEqual({p.name for p in root.iterdir()}, {'index.json', 'systems.json'} |
                         {f'{rid}.json' for rid in replay.PICK})

    def test_replay_reuses_workbench_reader(self):
        for name in ('provenance.js', 'draft-sources.js'):
            with self.subTest(name=name):
                self.assertEqual((ROOT / 'site' / name).read_bytes(),
                                 (ROOT / 'workbench/public' / name).read_bytes())
