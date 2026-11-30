"""Outline integration tests: genuine engine approval, fake providers, no network."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
import outline  # noqa: E402
from workbench import engine  # noqa: E402
from workbench.approval import approved_artifact, digest  # noqa: E402
from workbench.dry import scenario_project  # noqa: E402

SCRIPT = ROOT / 'tools' / 'outline.py'
QUOTE = '等灯。'  # Short, but counted by exact writer/reviewer/event evidence.
DEFERRED = '潮起再见。'
FACT = '北岸灯灭后才开门。'
HIDDEN = 'FACT_TEXT_SECRET'
UNTAGGED = '南门的锁坏了。'


class Provider:
    def __init__(self, steps):
        self.steps = deque(steps)

    def complete(self, kind, payload, run):
        expected, value = self.steps.popleft()
        if expected != kind:
            raise AssertionError(f'Expected {expected}, got {kind}')
        return {'raw_output': value if isinstance(value, str) else json.dumps(value),
                'model': 'offline-test', 'stop_reason': 'end_turn'}


def template():
    return {
        'title': '城北', 'scene_goal': '询问开门时机', 'opening': '灯未灭。',
        'actors': [{'id': 'ana', 'name': '阿娜'}, {'id': 'bo', 'name': '小博'},
                   {'id': 'cy', 'name': '阿池'}],
        'facts': [{'id': 'Gate', 'text': FACT, 'known_by': ['ana'], 'share_with': ['bo', 'cy'],
                   'reader_visible': True},
                  {'id': 'Hidden', 'text': HIDDEN, 'known_by': ['ana'], 'share_with': [],
                   'reader_visible': False},
                  {'id': 'Untagged', 'text': UNTAGGED, 'known_by': ['ana'], 'share_with': ['bo'],
                   'reader_visible': True}],
        'given_lines': [{'id': 'Wait', 'actor_id': 'ana', 'text': QUOTE},
                        {'id': 'Tide', 'actor_id': 'bo', 'text': DEFERRED, 'deferred': True,
                         'note': 'GIVEN_LINE_NOTE_SECRET'}],
        'initial_events': [{'kind': 'speech', 'speaker_id': 'ana', 'text': QUOTE,
                            'visible_to': ['ana', 'bo'], 'fact_ids': ['Gate'], 'line_ids': ['Wait']},
                           {'kind': 'thought', 'speaker_id': 'ana', 'text': '这就是暗号。',
                            'visible_to': [], 'fact_ids': ['Gate']},
                           {'kind': 'observation', 'speaker_id': 'world', 'text': '井边有人。',
                            'visible_to': ['cy'], 'fact_ids': []}],
        'max_revise_rounds': 0, 'para_max_len': 0,
    }


def unit(uid, scenes):
    return {'unit_id': uid, 'scene_count': scenes, 'goal': 'g', 'conflict': 'c', 'stake': 's',
            'status': 'planned', 'given_lines': []}


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


class OutlineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.path = self.directory / 'outline.json'
        self.d = outline.blank('W', '测试书')
        self.d['premise'].update(mainline='一条主线', system='一套体系')
        self.d['units'] = [unit('U1', 3), unit('U2', 1)]
        guard = mock.patch.object(engine.request, 'urlopen', side_effect=AssertionError('Network attempted'))
        guard.start()
        self.addCleanup(guard.stop)
        guard = mock.patch.object(engine, 'read_key', side_effect=AssertionError('Credential attempted'))
        guard.start()
        self.addCleanup(guard.stop)

    def create_run(self, project, *, rejected=False, text=None, segment=None, steps=None):
        controller = {'action': 'write', 'reason': '场景已齐', 'adoption': None}
        review = {'verdict': 'revise' if rejected else 'pass', 'issues': (
            [{'severity': 'high', 'reason': 'REVIEW_REASON_SECRET'}] if rejected else [])}
        if text is None:
            text = f'“{QUOTE}”\n\n这就是暗号。{UNTAGGED}'
        if steps is None:
            steps = [('controller', controller), ('writer', text), ('reviewer', review)]
        if segment is not None:
            steps = [*steps, ('segmenter', segment)]
        provider = Provider(steps)
        worker = engine.Engine(self.directory / 'runs', providers={'live': provider})
        run = worker.create(project, 'live')
        worker.launch(run['id'], continuous=True)
        worker.worker.join(5)
        self.assertFalse(worker.worker.is_alive())
        return worker.store.get(run['id'])

    def new_run(self, *, template_data=None, **args):
        project = outline.project_from_template(self.d, template_data or template())
        return self.create_run(project, **args)

    def test_plan_validation_checks_missing_mainline_order_and_scene_count(self):
        self.assertTrue(any('mainline' in e for e in outline.check(outline.blank('W', 'T'))[0]))
        self.d['units'] = [unit('U2', 2), unit('U1', True)]
        errors, _ = outline.check(self.d)
        self.assertTrue(any('不连续' in e for e in errors))
        self.assertTrue(any('scene_count' in e for e in errors))

    def test_rejected_draft_and_legacy_do_not_advance_or_supply_actuals(self):
        rejected = self.new_run(rejected=True)
        self.assertEqual(rejected['status'], 'rejected')
        draft = copy.deepcopy(rejected)
        draft.update(status='paused', phase='reviewer', review=None, id='draft-only')
        legacy = {'id': 'old', 'mode': 'live', 'status': 'completed', 'final_draft': 'LEGACY_SECRET',
                  'review': {'verdict': 'pass'}}
        for run, reason in [(rejected, 'rejected'), (draft, 'unapproved'), (legacy, 'legacy')]:
            record, changed = outline.fill(self.d, run, 'U1')
            self.assertTrue(changed)
            self.assertEqual(record['reason'], reason)
        self.assertIsNone(self.d['approved_head'])
        self.assertNotIn('SECRET', json.dumps(self.d['backfill']))
        row = outline.diff(self.d)[0]
        self.assertEqual((row['state'], row['diagnostic_attempts'], row['actual']), ('missing', 3, None))
        with self.assertRaisesRegex(outline.OutlineError, 'U1/B1'):
            outline.plan_next(self.d, 1)

    def test_attempts_are_append_only_and_approved_head_is_immutable(self):
        before = copy.deepcopy(self.d['units'])
        first = self.new_run(rejected=True)
        approved = self.new_run()
        redo = self.new_run()
        self.assertIsNotNone(approved_artifact(approved))
        outline.fill(self.d, first, 'U1')
        record, _ = outline.fill(self.d, approved, 'U1')
        head_before = copy.deepcopy(self.d['approved_head'])
        self.assertEqual(head_before, {'unit_id': 'U1', 'batch_id': 'B1', 'run_id': approved['id'],
                                       'draft_id': record['draft_id'], 'sha256': record['sha256']})
        self.assertFalse(outline.fill(self.d, approved, 'U1')[1])  # exact replay is idempotent
        self.assertEqual(outline.fill(self.d, redo, 'U1')[0]['reason'], 'batch_already_approved')
        self.assertEqual(self.d['approved_head'], head_before)
        self.assertEqual([r['disposition'] for r in self.d['backfill']], ['diagnostic', 'approved', 'diagnostic'])
        self.assertEqual(self.d['units'], before)
        self.assertEqual(outline.diff(self.d)[0]['state'], 'partial')
        self.d['units'][0]['scene_count'] = 2  # cannot silently skip the approved unit's B2
        self.assertTrue(any('场景总数' in error for error in outline.check(self.d)[0]))

    def test_no_skip_or_parent_mismatch_within_or_between_units(self):
        with self.assertRaisesRegex(outline.OutlineError, 'U1/B1'):
            outline.project_from_template(self.d, template(), unit='U1', batch='B2')
        with self.assertRaisesRegex(outline.OutlineError, 'U1/B1'):
            outline.project_from_template(self.d, template(), unit='U2', batch='B1')
        p = outline.project_from_template(self.d, template())
        p['continuity']['batch_id'] = 'B2'
        premature = self.create_run(p)
        self.assertEqual(outline.fill(self.d, premature, 'U1')[0]['reason'], 'out_of_sequence')
        p['continuity'].update(batch_id='B1', workflow_id='OTHER')
        self.assertEqual(outline.fill(self.d, self.create_run(p), 'U1')[0]['reason'], 'continuity_mismatch')
        first, _ = outline.fill(self.d, self.new_run(), 'U1')
        self.assertEqual(outline.fill(self.d, premature, 'U1')[0]['reason'], 'parent_mismatch')
        p = outline.project_from_template(self.d, template())
        self.assertEqual(p['continuity'], {'workflow_id': 'W', 'unit_id': 'U1', 'batch_id': 'B2',
                                           'parent': outline.parent_ref(first)})
        p['continuity']['parent']['sha256'] = '1' * 64
        self.assertEqual(outline.fill(self.d, self.create_run(p), 'U1')[0]['reason'], 'parent_mismatch')
        second, _ = outline.fill(self.d, self.new_run(), 'U1')
        p = outline.project_from_template(self.d, template())
        self.assertEqual(p['continuity'], {'workflow_id': 'W', 'unit_id': 'U2', 'batch_id': 'B1',
                                           'parent': outline.parent_ref(second)})
        self.assertEqual(outline.fill(self.d, self.create_run(p), 'U2', batch='B2')[0]['reason'], 'continuity_mismatch')
        outline.fill(self.d, self.create_run(p), 'U2', batch='B1')
        self.assertIsNone(outline.next_slot(self.d))
        self.assertFalse(outline.check(self.d)[0])

    def test_approved_exact_line_links_and_not_merely_a_substring(self):
        t = template()
        t['para_max_len'] = 40
        # Deferred line is physically present in the draft, but has no approved
        # link from the assigned speaker under its stable author line ID.
        body = f'“{QUOTE}”这就是暗号。{DEFERRED}'
        segment = f'“{QUOTE}”\n\n这就是暗号。{DEFERRED}'
        run = self.new_run(template_data=t, text=body, segment=segment)
        evidence = approved_artifact(run)
        self.assertIsNotNone(evidence, run.get('error'))
        record, _ = outline.fill(self.d, run, 'U1')
        self.assertEqual(record['sha256'], digest(segment))
        self.assertEqual(record['draft_chars'], len(segment))
        self.assertEqual(record['given_lines_landed']['landed'], 1)
        link, = record['given_lines_landed']['links']
        self.assertEqual((link['line_id'], link['actor_id'], link['event_id']), ('Wait', 'ana', 'E001'))
        self.assertEqual(segment[link['start']:link['end']], f'“{QUOTE}”')
        self.assertEqual([line['line_id'] for line in record['open_threads']], ['Tide'])
        self.assertEqual(record['writer_task_id'], evidence['writer_task_id'])
        self.assertEqual(record['reviewer_task_id'], evidence['reviewer_task_id'])
        self.assertEqual(record['segmenter_task_id'], evidence['segmenter_task_id'])
        self.assertNotIn('GIVEN_LINE_NOTE_SECRET', json.dumps(record))

    def test_approved_registry_deltas_are_scoped_and_do_not_import_run_data(self):
        old = template()
        old['actors'][0]['private_memory'] = 'ORIGINAL_CARD_SECRET'
        run = self.new_run(template_data=old)
        run['actor_memories']['ana'] = [{'text': 'RUNTIME_MEMORY_SECRET'}]
        record, _ = outline.fill(self.d, run, 'U1')
        changes = record['state_changes']
        gate = next(f for f in changes['fact_registry'] if f['fact_id'] == 'Gate')
        self.assertEqual(gate['known_by'], ['ana', 'bo'])
        self.assertEqual(gate['disclosures'], [{'actor_id': 'bo', 'event_id': 'E001'}])
        self.assertEqual(changes['facts_touched'], ['Gate'])
        new = template()
        new['facts'].pop(1)  # An omitted fact must remain omitted.
        new['initial_events'] = []
        new['given_lines'] = []
        new['continuity'] = {'workflow_id': 'FORGED'}
        new['api_key'] = 'TOP_LEVEL_KEY_SECRET'
        new['actors'][0]['api_key'] = 'NESTED_KEY_SECRET'
        new['actors'][0]['private_memory'] = 'Template author explicitly set this.'
        p = outline.project_from_template(self.d, new)
        self.assertEqual(p['facts'][0]['known_by'], ['ana', 'bo'])
        self.assertEqual(p['facts'][0]['share_with'], ['bo', 'cy'])
        self.assertEqual(p['facts'][1]['known_by'], ['ana'])  # free prose was not canonized
        self.assertEqual([f['id'] for f in p['facts']], ['Gate', 'Untagged'])
        self.assertEqual(p['initial_events'], [])
        self.assertEqual(p['given_lines'], [])  # author selects the future lines
        self.assertEqual(p['actors'][0]['private_memory'], new['actors'][0]['private_memory'])
        self.assertNotIn('SECRET', json.dumps([p, record]))
        self.assertEqual(new['facts'][0]['known_by'], ['ana'])
        self.assertEqual(p['continuity']['parent'], outline.parent_ref(record))
        for change in [{'share_with': ['cy']}, {'text': '新版开门条件。'}]:
            fresh = copy.deepcopy(new)
            fresh['facts'][0].update(change)
            next_project = outline.project_from_template(self.d, fresh)
            self.assertEqual(next_project['facts'][0]['known_by'], ['ana'])

    def test_draft_event_or_project_tamper_does_not_advance(self):
        run = self.new_run()
        bad = copy.deepcopy(run)
        bad['draft'] += '篡改稿。'
        self.assertEqual(outline.fill(self.d, bad, 'U1')[0]['reason'], 'unapproved')
        bad = copy.deepcopy(run)
        bad['events'][0]['visible_to'].append('cy')
        self.assertEqual(outline.fill(self.d, bad, 'U1')[0]['reason'], 'unapproved')
        bad = copy.deepcopy(run)
        bad['project']['facts'][0]['known_by'].append('cy')
        self.assertEqual(outline.fill(self.d, bad, 'U1')[0]['reason'], 'unapproved')
        bad = copy.deepcopy(run)
        bad['project']['continuity']['batch_id'] = 'B2'
        self.assertEqual(outline.fill(self.d, bad, 'U1')[0]['reason'], 'unapproved')
        self.assertIsNone(self.d['approved_head'])

    def test_next_check_and_explicit_partial_promotion_preserve_edits(self):
        self.d['units'] = [unit('U1', 2)]
        outline.fill(self.d, self.new_run(), 'U1')
        plan = outline.plan_next(self.d, 2)
        self.assertEqual(plan['after'], 'U1')
        self.assertEqual([line['line_id'] for line in plan['carried_from_last']], ['Tide'])
        self.d['next'] = plan['proposed']
        self.assertEqual([(p['unit_id'], p['after']) for p in self.d['next']], [('U2', 'U1'), ('U3', 'U2')])
        with self.assertRaisesRegex(outline.OutlineError, '不会覆盖'):
            outline.plan_next(self.d, 1)
        self.assertTrue(outline.check(self.d)[0])
        old_plan = copy.deepcopy(self.d['units'])
        with self.assertRaises(outline.OutlineError):
            outline.promote(self.d)
        self.assertEqual(self.d['units'], old_plan)
        for p in self.d['next']:
            p.update(goal='次日离城', conflict='围堵', stake='去路', detail='保留作者补充')
        self.assertFalse(outline.check(self.d)[0])
        second = copy.deepcopy(self.d['next'][1])
        outline.promote(self.d, 1)
        self.assertEqual(self.d['units'][:1], old_plan)
        self.assertEqual(self.d['next'], [second])
        self.assertEqual(self.d['units'][1]['detail'], '保留作者补充')
        self.assertFalse(outline.check(self.d)[0])
        outline.promote(self.d)
        self.assertEqual(self.d['next'], [])
        self.assertEqual(self.d['units'][2]['detail'], '保留作者补充')
        self.assertEqual(outline.project_from_template(self.d, template())['continuity']['unit_id'], 'U2')

    def test_closed_deferred_line_does_not_resurface_in_next_plan(self):
        self.d['units'] = [unit('U1', 3)]
        outline.fill(self.d, self.new_run(), 'U1')
        t = template()
        t['given_lines'] = [{'id': 'Tide', 'actor_id': 'bo', 'text': DEFERRED}]
        t['initial_events'] = [{'kind': 'speech', 'speaker_id': 'bo', 'text': DEFERRED,
                                'visible_to': ['bo'], 'fact_ids': [], 'line_ids': ['Tide']}]
        second = self.new_run(template_data=t, text=f'“{DEFERRED}”')
        self.assertEqual(outline.fill(self.d, second, 'U1')[0]['disposition'], 'approved')
        self.assertEqual(outline.plan_next(self.d, 1)['carried_from_last'], [])

    def test_sandbox_requires_outline_and_run_markers_plus_explicit_allow(self):
        formal = self.d
        sandbox = copy.deepcopy(formal)
        sandbox['sandbox'] = True
        p = outline.project_from_template(sandbox, scenario_project('compatible-output'))
        self.assertIs(p['continuity']['sandbox'], True)
        worker = engine.Engine(self.directory / 'dry-runs')
        run = worker.create(p, 'dry', dry={'scenario': 'compatible-output', 'protocol': 'openai'})
        worker.launch(run['id'], continuous=True)
        worker.worker.join(5)
        self.assertFalse(worker.worker.is_alive())
        run = worker.store.get(run['id'])
        self.assertIsNotNone(approved_artifact(run), run.get('error'))
        self.assertEqual(outline.fill(formal, run, 'U1', allow_dry=True)[0]['reason'], 'mode_not_allowed')
        self.assertEqual(outline.fill(formal, {**run, 'mode': 'live'}, 'U1')[0]['reason'], 'mode_not_allowed')
        self.assertEqual(outline.fill(sandbox, run, 'U1')[0]['reason'], 'mode_not_allowed')
        approved, _ = outline.fill(sandbox, run, 'U1', allow_dry=True)
        self.assertEqual(approved['disposition'], 'approved')
        self.assertIs(approved['sandbox'], True)
        p = outline.project_from_template(sandbox, template())
        self.assertEqual(p['continuity']['parent'], outline.parent_ref(approved))
        live = self.create_run(p)
        self.assertEqual(outline.fill(formal, live, 'U1', allow_dry=True)[0]['reason'], 'continuity_mismatch')
        self.assertIsNone(formal['approved_head'])
        sandbox['sandbox'] = False
        self.assertTrue(outline.check(sandbox)[0])

    def test_full_dry_rehearsal_can_seed_a_sandbox_successor_with_fact_permissions(self):
        sandbox = copy.deepcopy(self.d)
        sandbox['sandbox'] = True
        template_data = scenario_project('rehearsal')
        # dry 脚本按尝试次数注入故障，自动重试会绕过脚本自身的首次失败。
        worker = engine.Engine(self.directory / 'rehearsal', auto_retries=0)
        run = worker.create(outline.project_from_template(sandbox, template_data), 'dry',
                            dry={'scenario': 'rehearsal', 'protocol': 'openai'})
        rid = run['id']

        def wait():
            worker.worker.join(5)
            self.assertFalse(worker.worker.is_alive())
            return worker.store.get(rid)

        worker.launch(rid, continuous=True)
        held = wait()
        self.assertEqual(held['checkpoint_review']['decision'], 'hold')
        worker.retry(rid, held['retry_task_id'])
        wait()
        worker.launch(rid, continuous=True)
        final = wait()
        self.assertEqual([c['cause'] for c in final['checkpoints']], ['failure', 'budget'])
        self.assertEqual(final['budget_extensions'][0]['source'], 'reviewer')
        self.assertIsNotNone(approved_artifact(final))
        entry, _ = outline.fill(sandbox, final, 'U1', allow_dry=True)
        self.assertEqual(entry['disposition'], 'approved')
        successor = outline.project_from_template(sandbox, template_data)
        facts = {fact['id']: set(fact['known_by']) for fact in successor['facts']}
        self.assertEqual(facts['NorthBell'], {'keeper', 'courier'})
        self.assertEqual(facts['SealedPass'], {'keeper'})
        self.assertEqual(successor['continuity']['parent'], outline.parent_ref(entry))

    def test_v1_outline_preserves_historical_record_as_diagnostic(self):
        legacy = {'unit_id': 'U1', 'run_id': 'old', 'draft_chars': 123, 'review_verdict': 'pass'}
        d = {**self.d, 'schema': 'outline.v1', 'backfill': [legacy]}
        write(self.path, d)
        migrated = outline.load(self.path)
        self.assertEqual(migrated['backfill'], [{**legacy, 'disposition': 'legacy'}])
        self.assertIsNone(migrated['approved_head'])
        self.assertEqual(outline.diff(migrated)[0]['state'], 'missing')

    def test_cli_round_trip_never_overwrites_project_or_existing_proposals(self):
        path, output = self.directory / 'template.json', self.directory / 'next-project.json'
        write(path, template())

        def call(*args, ok=True):
            p = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0 if ok else 1, p.stdout + p.stderr)
            return p

        call('init', '--out', self.path, '--title', 'T', '--workflow', 'W')
        call('add', '--outline', self.path, '--scenes', 2)
        call('check', '--outline', self.path, ok=False)
        d = outline.load(self.path)
        d['premise']['mainline'] = '主线'
        outline.save(self.path, d)
        call('check', '--outline', self.path)
        call('project', '--outline', self.path, '--template', path, '--out', output)
        p = outline.read_json(output)
        call('project', '--outline', self.path, '--template', path, '--out', output, ok=False)
        self.assertEqual(outline.read_json(output), p)
        run_path = self.directory / 'run.json'
        write(run_path, self.create_run(p))
        self.assertIn('U1/B1', call('fill', '--outline', self.path, '--run', run_path, '--unit', 'U1').stdout)
        self.assertIn('U2', call('next', '--outline', self.path).stdout)
        staged = self.path.read_bytes()
        call('next', '--outline', self.path, ok=False)
        call('promote', '--outline', self.path, ok=False)
        self.assertEqual(self.path.read_bytes(), staged)
        d = outline.load(self.path)
        d['next'][0].update(goal='g', conflict='c', stake='s')
        outline.save(self.path, d)
        call('check', '--outline', self.path)
        call('promote', '--outline', self.path)
        self.assertEqual([u['unit_id'] for u in outline.load(self.path)['units']], ['U1', 'U2'])


if __name__ == '__main__':
    unittest.main()
