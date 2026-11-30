"""Behavioral tests for privacy boundaries and serial task ownership."""
import copy
import json
from pathlib import Path
from unittest import mock

import engine
from helpers import EngineCase, ScriptedProvider, actor, adopt, decision, project


class ProjectionTests(EngineCase):
    def test_actor_input_whitelists_own_state_and_visible_events(self):
        app, run, _ = self.make_engine()
        run['actor_memories']['ana'] = [{'text': 'ANA_UNSPOKEN_THOUGHT'}]
        run['actor_memories']['bob'] = [{'text': 'BOB_OWN_CONTINUITY'}]
        run['pending_candidate'] = {'private_thought': 'PENDING_PRIVATE_THOUGHT',
                                    'speech': 'UNADOPTED_SPEECH'}
        run['tasks'] = [{'raw_output': 'FULL_RAW_LOG', 'input': 'FULL_ACTOR_LOG'}]
        run['events'].extend([
            {'id': 'E002', 'speaker_id': 'ana', 'kind': 'speech',
             'text': 'Only Bob hears this.', 'visible_to': ['ana', 'bob'], 'fact_ids': [],
             'private_thought': 'EXTRA_EVENT_PRIVATE_FIELD'},
            {'id': 'E003', 'speaker_id': 'ana', 'kind': 'action',
             'text': 'ANA_UNSEEN_ACTION', 'visible_to': ['ana'], 'fact_ids': ['Hidden']},
            {'id': 'E004', 'speaker_id': 'bob', 'kind': 'speech',
             'text': 'My own words.', 'visible_to': ['bob'], 'fact_ids': []},
        ])
        run['focus_event_ids'] = ['E002', 'E003']
        before = copy.deepcopy(run)
        payload = engine.build_input(run, 'actor', 'bob')
        projection = json.loads(payload['messages'][0]['content'])
        self.assertEqual(projection, payload['projection'])
        self.assertEqual(projection['self'], {
            'name': 'BOB_REAL_NAME', 'profile': 'BOB_PROFILE',
            'private_memory': 'BOB_PRIVATE_MEMORY',
        })
        self.assertEqual(projection['own_private_continuity'], ['BOB_OWN_CONTINUITY'])
        self.assertEqual(projection['focus_event_ids'], ['E002'])
        self.assertEqual([(e['id'], e['speaker']) for e in projection['perceived_events']],
                         [('E001', '现场'), ('E002', 'red coat'), ('E004', '你')])
        self.assertEqual(projection['known_facts'], [{'id': 'Public', 'text': 'The gate is open.'}])
        encoded = json.dumps(payload)
        for forbidden in ('ANA_REAL_NAME', 'ANA_PROFILE', 'ANA_PRIVATE_MEMORY',
                          'CY_REAL_NAME', 'CY_PROFILE', 'CY_PRIVATE_MEMORY',
                          'ANA_UNSPOKEN_THOUGHT', 'PENDING_PRIVATE_THOUGHT',
                          'UNADOPTED_SPEECH', 'FULL_RAW_LOG', 'FULL_ACTOR_LOG',
                          'EXTRA_EVENT_PRIVATE_FIELD', 'ANA_UNSEEN_ACTION',
                          'ANA_HIDDEN_FACT', 'AUTHOR_RULES_PRIVATE', 'AUTHOR_SCENE_PLAN',
                          'AUTHOR_OPENING', 'AUTHOR_STYLE', 'The parcel arrives at noon.'):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, encoded)
        self.assertNotIn('tools', payload)
        projection['self']['profile'] = 'MUTATED BY CALLER'
        self.assertEqual(run, before, 'Building or editing a projection mutated the run')

    def test_share_permission_does_not_deliver_fact_until_adopted_visible_event(self):
        app, run, fake = self.make_engine([
            ('controller', decision()),
            ('actor', actor('The parcel arrives at noon.', 'ANA_UNSPOKEN_THOUGHT')),
            ('controller', adopt('dispatch', 'bob', facts=['Share'])),
            ('actor', actor('I will meet it.')),
        ])
        rid = run['id']
        self.assertNotIn('Share', engine.known_fact_ids(run, 'bob'))
        self.execute(app, rid)
        pending = self.execute(app, rid)
        self.assertNotIn('Share', engine.known_fact_ids(pending, 'bob'))
        adopted = self.execute(app, rid)
        self.assertIn('Share', engine.known_fact_ids(adopted, 'bob'))
        self.assertNotIn('Share', engine.known_fact_ids(adopted, 'cy'))
        final = self.execute(app, rid)
        bob_input = fake.calls[-1]['payload']['projection']
        self.assertEqual({f['id'] for f in bob_input['known_facts']}, {'Public', 'Share'})
        self.assertEqual(bob_input['perceived_events'][-1]['speaker'], 'red coat')
        self.assertNotIn('ANA_UNSPOKEN_THOUGHT', json.dumps(bob_input))
        self.assertNotIn('ANA_HIDDEN_FACT', json.dumps(bob_input))
        self.assertEqual(final['actor_memories']['ana'][0]['text'], 'ANA_UNSPOKEN_THOUGHT')
        self.assertEqual(self.on_disk(app, rid)['events'], final['events'])

    def test_rejected_candidate_is_audited_but_never_propagated(self):
        app, run, fake = self.make_engine([
            ('controller', decision()),
            ('actor', actor('REJECTED_UNFOUNDED_CLAIM', 'REJECTED_PRIVATE_THOUGHT',
                            'REJECTED_ACTION')),
            ('controller', adopt('dispatch', 'bob', verdict='reject')),
            ('actor', actor('I see only the open gate.')),
        ])
        rid = run['id']
        for _ in range(4):
            final = self.execute(app, rid)
        source = final['tasks'][1]
        self.assertEqual(source['decision']['verdict'], 'reject')
        self.assertIn('REJECTED_UNFOUNDED_CLAIM', source['raw_output'])
        self.assertEqual(final['events'], run['events'])
        self.assertEqual(final['actor_memories']['ana'], [])
        downstream = json.dumps(fake.calls[-1]['payload'])
        downstream += json.dumps(engine.build_input(final, 'writer'))
        for marker in ('REJECTED_UNFOUNDED_CLAIM', 'REJECTED_PRIVATE_THOUGHT', 'REJECTED_ACTION'):
            self.assertNotIn(marker, downstream)
        self.assertEqual(self.on_disk(app, rid)['tasks'][1]['decision']['verdict'], 'reject')


class AdoptionTests(EngineCase):
    def test_controller_cannot_rewrite_even_punctuation_of_spoken_words(self):
        def rewritten(run):
            result = adopt()(run)
            result['adoption']['events'][0]['text'] = 'Wait!'
            return result
        app, run, fake = self.make_engine([
            ('controller', decision()), ('actor', actor('Wait.')),
            ('controller', rewritten),
        ])
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'paused')
        self.assertIn('不得改写', final['error'])
        self.assertEqual(final['events'], run['events'])
        self.assertEqual(final['pending_candidate']['speech'], 'Wait.')
        self.assertNotIn('decision', final['tasks'][1])
        self.assertEqual(len(fake.calls), 4)
        self.assertIn('Wait!', final['tasks'][-2]['raw_output'])

    def test_declared_facts_require_both_speaker_knowledge_and_recipient_permission(self):
        scenarios = [
            ('secret to unauthorized recipient', 'ana', 'Hidden', ['ana', 'bob'], '不允许披露'),
            ('known fact to third actor', 'ana', 'Share', ['ana', 'bob', 'cy'], '不允许披露'),
            ('authorized recipient cannot disclose before learning', 'bob', 'Share', ['bob'], '尚不知'),
        ]
        for label, speaker, fact, recipients, message in scenarios:
            with self.subTest(label=label):
                app, run, fake = self.make_engine([
                    ('controller', decision(target=speaker)),
                    ('actor', actor('A declared factual claim.')),
                    ('controller', adopt(visible=recipients, facts=[fact])),
                ])
                final = self.execute(app, run['id'], continuous=True)
                self.assertEqual(final['status'], 'paused')
                self.assertIn(message, final['error'])
                self.assertEqual(final['events'], run['events'])
                self.assertIsNotNone(final['pending_candidate'])
                self.assertEqual(len(fake.calls), 4)

    def test_initial_events_cannot_bypass_declared_fact_permissions(self):
        config = project()
        config['initial_events'].append({
            'speaker_id': 'ana', 'kind': 'speech', 'text': 'ANA_HIDDEN_FACT',
            'visible_to': ['ana', 'bob'], 'fact_ids': ['Hidden'],
        })
        with self.assertRaisesRegex(engine.ValidationError, '不允许披露'):
            self.make_engine(config=config)
        self.assertEqual(list(Path(self.tmp.name).rglob('*.json')), [])

    def test_invalid_adoption_does_not_partially_commit_earlier_valid_event(self):
        def mixed_events(run):
            result = adopt()(run)
            result['adoption']['events'] = [{
                'kind': 'action', 'text': 'Attempt something.',
                'visible_to': ['ana', 'bob'], 'fact_ids': ['Hidden'],
            }]
            return result
        app, run, _ = self.make_engine([
            ('controller', decision()),
            ('actor', actor('Valid words.', 'PRIVATE_CONTINUITY', 'Attempt something.')),
            ('controller', mixed_events),
        ])
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'paused')
        self.assertEqual(final['events'], run['events'])
        self.assertEqual(final['actor_memories']['ana'], [])
        self.assertIsNotNone(final['pending_candidate'])

    def test_focus_resolved_after_adoption_and_filtered_by_perception(self):
        config = project()
        config['initial_events'].append({
            'speaker_id': 'ana', 'kind': 'observation', 'text': 'ANA_HIDDEN_FACT',
            'visible_to': ['ana'], 'fact_ids': ['Hidden'],
        })
        value = decision(target='bob')
        value['focus_event_ids'] = ['E002']
        app, run, fake = self.make_engine([('controller', value)], config=config)
        final = self.execute(app, run['id'], continuous=False)
        # 焦点解析推迟到采用落库后：不可感知的焦点被滤除（bob 感知不到 E002），运行不中止；
        # 输出留痕保留原引用，投影白名单自过滤兜底，不产生任何信息泄漏。
        self.assertEqual(final['status'], 'paused')
        self.assertEqual(final['phase'], 'actor')
        self.assertEqual(final['next_actor_id'], 'bob')
        self.assertEqual(final['focus_event_ids'], [])
        self.assertEqual(final['tasks'][-1]['output']['focus_event_ids'], ['E002'])
        self.assertEqual(len(fake.calls), 1)
        projection = engine.build_input(final, 'actor', 'bob')['projection']
        self.assertEqual(projection['focus_event_ids'], [])
        self.assertNotIn('ANA_HIDDEN_FACT', json.dumps(projection, ensure_ascii=False))


class LifecycleTests(EngineCase):
    def test_full_demo_is_serial_and_ends_with_persisted_draft_and_review(self):
        example = json.loads((engine.ROOT / 'examples/name-reveal.json').read_text(encoding='utf-8'))
        app, run, fake = self.make_engine(config=example, mode='demo')
        with mock.patch.object(engine.time, 'sleep'):
            final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual(final['phase'], 'done')
        self.assertEqual(final['actor_turns'], 5)
        self.assertEqual(final['tasks'][0]['kind'], 'controller')
        self.assertEqual([t['kind'] for t in final['tasks']],
                         ['controller'] + ['actor', 'controller'] * 5 + ['writer', 'reviewer', 'segmenter'])
        self.assertTrue(all(t['status'] == 'completed' for t in final['tasks']))
        self.assertEqual([t['id'] for t in final['tasks']],
                         [f'T{i:03}' for i in range(1, 15)])
        self.assertEqual(final['review']['verdict'], 'pass')
        self.assertIn('预录演示', final['review']['summary'])
        self.assertIn('分段', final['notice'])
        self.assertTrue(final['draft'])
        self.assertEqual(final['final_draft'], final['draft'])
        self.assertIsNone(final['pending_candidate'])
        # 演示现在还会把角色内心采用为 thought：5 轮里凡是本人有内心就多一条事件。
        thoughts = [e for e in final['events'] if e['kind'] == 'thought']
        self.assertEqual(len(final['events']), 7 + len(thoughts))
        self.assertTrue(thoughts, '演示应展示内心落位')
        self.assertEqual(fake.calls, [])
        for event in final['events']:
            if event['kind'] == 'speech':
                self.assertIn(event['text'], final['draft'])
            if event['source_task_id'] != 'initial':
                source = next(t for t in final['tasks'] if t['id'] == event['source_task_id'])
                self.assertEqual(source['decision']['verdict'], 'accept')
                if event['kind'] == 'speech':
                    self.assertEqual(event['text'], source['output']['speech'])
                if event['kind'] == 'thought':
                    # 内心逐字等于本人 private_thought，且不进任何人感知
                    self.assertEqual(event['text'], source['output']['private_thought'])
                    self.assertEqual(event['visible_to'], [])
                    self.assertIn(event['text'], final['draft'])
        girl_tasks = [t for t in final['tasks'] if t['agent_id'] == 'zhu']
        self.assertNotIn('F3', {f['id'] for f in girl_tasks[0]['input']['projection']['known_facts']})
        self.assertIn('F3', {f['id'] for f in girl_tasks[1]['input']['projection']['known_facts']})
        for task in girl_tasks:
            self.assertNotIn('F4', {f['id'] for f in task['input']['projection']['known_facts']})
            self.assertNotIn('私有的穿越经历', json.dumps(task['input'], ensure_ascii=False))
        self.assertEqual(self.on_disk(app, run['id']), final)
        with self.assertRaises(engine.ValidationError):
            app.launch(run['id'])

    def test_demo_rejects_modified_project_before_creating_a_run(self):
        example = json.loads((engine.ROOT / 'examples/name-reveal.json').read_text(encoding='utf-8'))
        example['scene_goal'] = 'Custom scene must use fake live provider'
        with self.assertRaisesRegex(engine.ValidationError, '预录示例'):
            self.make_engine(config=example, mode='demo')
        self.assertEqual(list(Path(self.tmp.name).rglob('*.json')), [])

    def test_only_one_job_globally_and_lock_survives_pending_cancel(self):
        app, first, fake = self.make_engine([
            ('controller', decision()), ('controller', decision(action='pause', target='')),
        ], block_at=0)
        second = app.create(project(), 'live')
        app.launch(first['id'], continuous=True)
        self.assertTrue(fake.entered.wait(2))
        for rid in (first['id'], second['id']):
            with self.subTest(rid=rid), self.assertRaises(engine.BusyError):
                app.launch(rid, continuous=True)
        app.cancel(first['id'])
        with self.assertRaises(engine.BusyError):
            app.launch(second['id'])
        self.assertEqual(app.store.get(second['id'])['tasks'], [])
        fake.release.set()
        cancelled = self.wait(app, first['id'])
        self.assertEqual(cancelled['status'], 'cancelled')
        resumed = self.execute(app, second['id'])
        self.assertEqual(resumed['status'], 'paused')
        self.assertEqual(len(fake.calls), 2)

    def test_pause_applies_inflight_result_but_starts_no_next_task(self):
        app, run, fake = self.make_engine([('controller', decision())], block_at=0)
        app.launch(run['id'], continuous=True)
        self.assertTrue(fake.entered.wait(2))
        paused = app.pause(run['id'])
        self.assertEqual(paused['status'], 'running')
        self.assertEqual(paused['tasks'][0]['status'], 'running')
        fake.release.set()
        final = self.wait(app, run['id'])
        self.assertEqual(final['status'], 'paused')
        self.assertEqual(final['phase'], 'actor')
        self.assertEqual(final['next_actor_id'], 'ana')
        self.assertEqual(len(final['tasks']), 1)
        self.assertEqual(final['tasks'][0]['status'], 'completed')
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(self.on_disk(app, run['id']), final)

    def test_cancel_late_controller_response_archives_without_adopting(self):
        app, run, fake = self.make_engine([
            ('controller', decision()),
            ('actor', actor('LATE_SPEECH', 'LATE_PRIVATE_THOUGHT')),
            ('controller', adopt('write')),
        ], block_at=2)
        self.execute(app, run['id'])
        pending = self.execute(app, run['id'])
        app.launch(run['id'], continuous=True)
        self.assertTrue(fake.entered.wait(2))
        self.assertEqual(app.cancel(run['id'])['status'], 'cancelled')
        fake.release.set()
        final = self.wait(app, run['id'])
        self.assertEqual(final['status'], 'cancelled')
        self.assertEqual(final['events'], run['events'])
        self.assertEqual(final['pending_candidate'], pending['pending_candidate'])
        self.assertEqual(final['actor_memories']['ana'], [])
        self.assertEqual(final['draft'], '')
        self.assertEqual(final['phase'], 'controller')
        self.assertEqual(len(fake.calls), 3)
        late = final['tasks'][-1]
        self.assertEqual(late['status'], 'cancelled')
        self.assertFalse(late['decision']['adopted'])
        self.assertIn('LATE_SPEECH', late['raw_output'])
        self.assertEqual(late['output']['action'], 'write')
        self.assertNotIn('decision', final['tasks'][1])
        self.assertEqual(self.on_disk(app, run['id']), final)
        with self.assertRaises(engine.ValidationError):
            app.launch(run['id'])

    def test_cancel_late_actor_output_does_not_create_candidate_or_memory(self):
        app, run, fake = self.make_engine([
            ('controller', decision()),
            ('actor', actor('LATE_ACTOR_SPEECH', 'LATE_ACTOR_THOUGHT')),
        ], block_at=1)
        self.execute(app, run['id'])
        app.launch(run['id'], continuous=True)
        self.assertTrue(fake.entered.wait(2))
        app.cancel(run['id'])
        fake.release.set()
        final = self.wait(app, run['id'])
        self.assertEqual(final['status'], 'cancelled')
        self.assertEqual(final['actor_turns'], 0)
        self.assertIsNone(final['pending_candidate'])
        self.assertEqual(final['actor_memories']['ana'], [])
        self.assertEqual(final['events'], run['events'])
        self.assertEqual(final['tasks'][-1]['output']['speech'], 'LATE_ACTOR_SPEECH')
        self.assertFalse(final['tasks'][-1]['decision']['adopted'])
        self.assertEqual(len(fake.calls), 2)

    def test_cancel_late_writer_output_does_not_overwrite_draft_or_start_review(self):
        app, run, fake = self.make_engine([
            ('controller', decision(action='write', target='')),
            ('writer', 'LATE_WRITER_DRAFT'),
        ], block_at=1)
        self.execute(app, run['id'])
        app.launch(run['id'], continuous=True)
        self.assertTrue(fake.entered.wait(2))
        app.cancel(run['id'])
        fake.release.set()
        final = self.wait(app, run['id'])
        self.assertEqual(final['status'], 'cancelled')
        self.assertEqual(final['draft'], '')
        self.assertIsNone(final['review'])
        self.assertEqual(final['phase'], 'writer')
        self.assertEqual(final['tasks'][-1]['raw_output'], 'LATE_WRITER_DRAFT')
        self.assertFalse(final['tasks'][-1]['decision']['adopted'])
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(self.on_disk(app, run['id']), final)

    def test_pause_inflight_actor_saves_candidate_without_running_controller(self):
        app, run, fake = self.make_engine([
            ('controller', decision()), ('actor', actor('Consider these words.')),
            ('controller', adopt()),
        ], block_at=1)
        self.execute(app, run['id'])
        app.launch(run['id'], continuous=True)
        self.assertTrue(fake.entered.wait(2))
        app.pause(run['id'])
        fake.release.set()
        paused = self.wait(app, run['id'])
        self.assertEqual(paused['status'], 'paused')
        self.assertEqual(paused['phase'], 'controller')
        self.assertEqual(paused['pending_candidate']['speech'], 'Consider these words.')
        self.assertEqual(paused['events'], run['events'])
        self.assertEqual(len(fake.calls), 2)
        resumed = self.execute(app, run['id'])
        self.assertEqual(len(fake.calls), 3)
        self.assertIsNone(resumed['pending_candidate'])
        self.assertEqual(resumed['events'][-1]['text'], 'Consider these words.')
        self.assertEqual(resumed['actor_turns'], 1)

    def test_empty_writer_output_never_starts_review(self):
        app, run, fake = self.make_engine([
            ('controller', decision(action='write', target='')), ('writer', '  \n  '),
        ])
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'error')
        self.assertEqual(final['draft'], '')
        self.assertIsNone(final['review'])
        self.assertEqual(final['phase'], 'writer')
        self.assertEqual(len(fake.calls), 2)

    def test_review_cannot_claim_pass_while_listing_issues(self):
        review = {'verdict': 'pass', 'summary': 'Contradictory result',
                  'issues': [{'severity': 'high', 'location': 'draft',
                              'evidence': 'Unsupported claim', 'reason': 'Missing source',
                              'suggestion': 'Remove it'}]}
        app, run, fake = self.make_engine([
            ('controller', decision(action='write', target='')),
            ('writer', 'Draft remains available for author inspection.'),
            ('reviewer', review),
        ])
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'error')
        self.assertIn('不能同时宣称 pass', final['error'])
        self.assertEqual(final['draft'], 'Draft remains available for author inspection.')
        self.assertIsNone(final['review'])
        self.assertEqual(json.loads(final['tasks'][-1]['raw_output']), review)
        self.assertEqual(len(fake.calls), 3)

    def test_restart_recovers_inflight_task_without_automatic_retry(self):
        app, run, fake = self.make_engine([('controller', decision())], block_at=0)
        app.launch(run['id'], continuous=True)
        self.assertTrue(fake.entered.wait(2))
        checkpoint = self.on_disk(app, run['id'])
        recovery_dir = Path(self.tmp.name) / 'restart'
        recovery_dir.mkdir()
        (recovery_dir / (run['id'] + '.json')).write_text(json.dumps(checkpoint), encoding='utf-8')
        (recovery_dir / 'damaged.json').write_text('{broken checkpoint', encoding='utf-8')
        (recovery_dir / 'uncommitted.tmp').write_text('{partial write', encoding='utf-8')
        recovered_fake = ScriptedProvider([('controller', decision(action='pause', target=''))])
        self.fakes.append(recovered_fake)
        recovered = engine.Engine(recovery_dir, providers={'live': recovered_fake, 'demo': engine.DemoProvider()})
        self.engines.append(recovered)
        restored = recovered.store.get(run['id'])
        self.assertEqual(restored['status'], 'paused')
        self.assertIn('中断', restored['notice'])
        self.assertEqual(restored['tasks'][0]['status'], 'error')
        self.assertIn('未确认', restored['tasks'][0]['error'])
        self.assertTrue(restored['tasks'][0]['finished_at'])
        self.assertEqual(restored['events'], checkpoint['events'])
        self.assertEqual(next(a for a in restored['agents'] if a['id'] == 'controller')['status'], 'error')
        self.assertIsNone(recovered.active_id)
        self.assertIsNone(recovered.worker)
        self.assertEqual(recovered_fake.calls, [])
        self.assertEqual(len(recovered.store.summaries()), 1)
        recovered.retry(run['id'], restored['retry_task_id'])
        final = self.wait(recovered, run['id'])
        self.assertEqual([t['status'] for t in final['tasks']], ['superseded', 'completed'])
        self.assertEqual(final['tasks'][0]['input'], checkpoint['tasks'][0]['input'])
        self.assertEqual(len(recovered_fake.calls), 1)
        app.cancel(run['id'])
        fake.release.set()
        self.wait(app, run['id'])

    def test_restart_of_cancelled_inflight_run_preserves_cancel_and_settles_task(self):
        app, run, fake = self.make_engine([('controller', decision())], block_at=0)
        app.launch(run['id'], continuous=True)
        self.assertTrue(fake.entered.wait(2))
        app.cancel(run['id'])
        checkpoint = self.on_disk(app, run['id'])
        recovery_dir = Path(self.tmp.name) / 'cancelled-restart'
        recovery_dir.mkdir()
        (recovery_dir / (run['id'] + '.json')).write_text(json.dumps(checkpoint), encoding='utf-8')
        recovered_fake = ScriptedProvider([])
        self.fakes.append(recovered_fake)
        recovered = engine.Engine(recovery_dir, providers={'live': recovered_fake, 'demo': engine.DemoProvider()})
        self.engines.append(recovered)
        restored = recovered.store.get(run['id'])
        self.assertEqual(restored['status'], 'cancelled')
        self.assertEqual(restored['events'], run['events'])
        self.assertEqual(restored['tasks'][0]['status'], 'error',
                         'A dead in-flight task must not appear to be still running after restart')
        self.assertTrue(restored['tasks'][0]['finished_at'])
        self.assertNotIn('running', [a['status'] for a in restored['agents']])
        self.assertEqual(recovered_fake.calls, [])
        with self.assertRaises(engine.ValidationError):
            recovered.launch(run['id'])
        fake.release.set()
        self.wait(app, run['id'])

    def test_restart_preserves_adopted_events_memory_and_unadopted_candidate(self):
        app, run, fake = self.make_engine([
            ('controller', decision()),
            ('actor', actor('The parcel arrives at noon.', 'ANA_PRIVATE_CONTINUITY')),
            ('controller', adopt('dispatch', 'bob', facts=['Share'])),
            ('actor', actor('I will meet it.', 'BOB_PENDING_THOUGHT')),
        ])
        for _ in range(4):
            checkpoint = self.execute(app, run['id'])
        recovered_fake = ScriptedProvider([('controller', adopt(action='pause'))])
        self.fakes.append(recovered_fake)
        recovered = engine.Engine(app.store.directory,
                                  providers={'live': recovered_fake, 'demo': engine.DemoProvider()})
        self.engines.append(recovered)
        self.assertEqual(recovered.store.get(run['id']), checkpoint)
        self.assertEqual(recovered_fake.calls, [])
        final = self.execute(recovered, run['id'])
        self.assertEqual(final['actor_turns'], 2)
        self.assertEqual(len(final['events']), len(checkpoint['events']) + 1)
        self.assertEqual(final['events'][-1]['text'], 'I will meet it.')
        self.assertEqual(final['actor_memories']['ana'], checkpoint['actor_memories']['ana'])
        self.assertEqual(final['actor_memories']['bob'][0]['text'], 'BOB_PENDING_THOUGHT')
        self.assertEqual(len(recovered_fake.calls), 1)
        self.assertEqual(self.on_disk(recovered, run['id']), final)

    def test_invalid_actor_json_is_archived_and_never_adopted(self):
        for raw in ('not JSON', '[]', '{"speech":'):
            with self.subTest(raw=raw):
                app, run, fake = self.make_engine([('controller', decision()), ('actor', raw)])
                final = self.execute(app, run['id'], continuous=True)
                failed = final['tasks'][-2]
                self.assertEqual(final['status'], 'paused')
                self.assertEqual(final['retry_task_id'], failed['id'])
                self.assertEqual(failed['status'], 'error')
                self.assertEqual(failed['raw_output'], raw)
                self.assertIsNone(failed['output'])
                self.assertEqual(final['actor_turns'], 0)
                self.assertIsNone(final['pending_candidate'])
                self.assertEqual(final['events'], run['events'])
                self.assertEqual(len(fake.calls), 3)
                self.assertEqual(self.on_disk(app, run['id'])['tasks'][-2]['raw_output'], raw)

    def test_timeout_checkpoints_without_retry_and_explicit_retry_keeps_history(self):
        app, run, fake = self.make_engine([
            ('controller', engine.ModelError('Fake connection timeout; not retried.')),
            ('reviewer', {'decision': 'hold', 'reason': 'Wait'}),
            ('controller', decision(action='pause', target='')),
        ])
        failed = self.execute(app, run['id'], continuous=True)
        self.assertEqual(failed['status'], 'paused')
        self.assertIn('timeout', failed['tasks'][0]['error'])
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(failed['events'], run['events'])
        with self.assertRaises(engine.ValidationError):
            app.launch(run['id'])
        app.retry(run['id'], failed['retry_task_id'])
        retried = self.wait(app, run['id'])
        self.assertEqual([t['status'] for t in retried['tasks']], ['superseded', 'completed', 'completed'])
        self.assertEqual(retried['tasks'][-1]['retry_of'], 'T001')
        self.assertEqual(retried['tasks'][-1]['input'], failed['tasks'][0]['input'])
        self.assertEqual(len(fake.calls), 3)

    def test_budget_pause_follows_review_without_forcing_writer(self):
        config = project()
        config['max_actor_turns'] = 2
        app, run, fake = self.make_engine([
            ('controller', decision()), ('actor', actor('First.')),
            ('controller', adopt('dispatch', 'bob')), ('actor', actor('Second.')),
            ('controller', adopt('dispatch', 'ana')),
            ('reviewer', {'decision': 'hold', 'reason': 'Need the third beat.'}),
            ('actor', actor('Third.')),
        ], config=config)
        final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['status'], 'paused')
        self.assertTrue(final['blocked_budget'])
        self.assertEqual(final['phase'], 'hold')
        self.assertEqual(final['checkpoint_review']['decision'], 'hold')
        self.assertEqual(final['draft'], '')
        self.assertEqual(len(fake.calls), 6)
        with self.assertRaises(engine.ValidationError):
            app.launch(run['id'])
        app.launch(run['id'], additional_turns=1)
        extended = self.wait(app, run['id'])
        self.assertFalse(extended['blocked_budget'])
        self.assertEqual(extended['actor_turns'], 3)
        self.assertEqual(engine.turn_limit(extended, 'actor'), 3)


class CostTests(EngineCase):
    """费用按「渠道 × 模型」单独计价；无单价只计 tokens，失败调用不计入但单独计数。"""

    def write_table(self, data):
        path = Path(self.tmp.name) / f'prices-{len(self.engines)}.json'
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return engine.load_price_table(path)

    def run(self, endpoint='http://127.0.0.1:8080/gw'):
        return {'id': 'r1', 'model': 'gemini-3.8-flash', 'endpoint': endpoint,
                'tasks': [{'id': 'T001', 'model': 'gemini-3.8-flash',
                           'usage': {'input_tokens': 1000000, 'output_tokens': 500000}}]}

    def test_same_model_in_different_channels_is_priced_separately(self):
        table = self.write_table({
            'default_currency': 'USD',
            'channels': {'local': {'endpoints': ['http://127.0.0.1:8080/gw']},
                         'fusheng': {'endpoints': ['http://127.0.0.1:9000/fusheng']}},
            'prices': [{'channel': 'local', 'model': 'gemini-3.8-flash', 'input': 1, 'output': 2},
                       {'channel': 'fusheng', 'model': 'gemini-3.8-flash', 'input': 3, 'output': 4}]})
        local = engine.run_cost(table, self.run())
        self.assertEqual(local['channel'], 'local')
        self.assertEqual(local['totals'], {'USD': 2.0})
        self.assertEqual(local['total'], 2.0)
        self.assertEqual(local['by_model'][0]['total'], 2.0)
        fusheng = engine.run_cost(table, self.run(endpoint='http://127.0.0.1:9000/fusheng'))
        self.assertEqual(fusheng['channel'], 'fusheng')
        self.assertEqual(fusheng['totals'], {'USD': 5.0})
        self.assertEqual(fusheng['by_model'][0]['total'], 5.0)

    def test_unpriced_entries_report_tokens_without_totals(self):
        table = self.write_table({'prices': [
            {'channel': 'local', 'model': 'gemini-3.8-flash', 'input': None, 'output': None},
            {'channel': 'local', 'model': 'unknown-model', 'input': 1, 'output': 1}]})
        missing = engine.run_cost(table, self.run())
        self.assertFalse(missing['by_model'][0]['priced'])
        self.assertIsNone(missing['by_model'][0]['total'])
        self.assertEqual(missing['totals'], {})
        self.assertEqual(missing['unpriced_calls'], 1)
        self.assertEqual(missing['by_model'][0]['input_tokens'], 1000000)
        self.assertEqual(missing['tasks']['T001']['reason'], '价格表没有此渠道×模型条目')

    def test_calls_without_usage_are_counted_but_not_billed(self):
        table = self.write_table({'prices': [
            {'channel': 'local', 'model': 'gemini-3.8-flash', 'input': 1, 'output': 2}]})
        run = self.run()
        run['tasks'].append({'id': 'T002', 'model': 'gemini-3.8-flash', 'usage': {}})
        cost = engine.run_cost(table, run)
        self.assertEqual(cost['totals'], {'USD': 2.0})
        self.assertEqual(cost['calls_without_usage'], 1)
        self.assertEqual(cost['priced_calls'], 1)
        self.assertEqual(cost['by_model'][0]['calls'], 2)
        self.assertEqual(cost['tasks']['T002']['total'], 0.0)
        self.assertTrue(cost['tasks']['T002']['priced'])

    def test_fixed_per_call_and_entry_currency_override(self):
        table = self.write_table({'default_currency': 'USD', 'prices': [
            {'channel': 'local', 'model': 'gemini-3.8-flash', 'input': 1, 'output': 2,
             'fixed_per_call': 0.01, 'currency': 'CNY'}]})
        run = self.run()
        run['tasks'][0]['usage'] = {'input_tokens': 0, 'output_tokens': 0}
        cost = engine.run_cost(table, run)
        self.assertEqual(cost['totals'], {'CNY': 0.01})
        self.assertEqual(cost['tasks']['T001']['currency'], 'CNY')

    def test_wildcard_entries_fall_back_without_cross_channel_borrowing(self):
        table = self.write_table({'prices': [
            {'channel': 'local', 'model': '*', 'input': 1, 'output': 1},
            {'channel': '*', 'model': 'gemini-3.8-flash', 'input': 2, 'output': 2}]})
        channel_fallback = engine.run_cost(table, self.run(endpoint='http://127.0.0.1:9999/other'))
        self.assertEqual(channel_fallback['totals'], {'USD': 4.0})
        known = engine.run_cost(table, self.run())
        self.assertEqual(known['totals'], {'USD': 1.5})

    def test_channel_resolution_prefers_override_then_endpoint_then_single_channel(self):
        table = self.write_table({'channels': {'local': {'endpoints': ['http://127.0.0.1:8080/gw']}}})
        self.assertEqual(engine.resolve_channel(table, 'http://127.0.0.1:8080/gw'), 'local')
        self.assertEqual(engine.resolve_channel(table, 'http://127.0.0.1:8080/gw/'), 'local')
        self.assertEqual(engine.resolve_channel(table, 'http://127.0.0.1:7000/other'), 'http://127.0.0.1:7000/other')
        with mock.patch.dict(engine.os.environ, {'STORY_CHANNEL': 'fusheng'}):
            self.assertEqual(engine.resolve_channel(table, 'http://127.0.0.1:8080/gw'), 'fusheng')
        legacy = self.run()
        del legacy['endpoint']
        self.assertEqual(engine.run_channel(table, legacy), 'local')

    def test_price_table_degrades_gracefully_when_missing_or_invalid(self):
        missing = engine.load_price_table(Path(self.tmp.name) / 'absent.json')
        self.assertIn('不存在', missing['error'])
        self.assertEqual(missing['prices'], [])
        broken = Path(self.tmp.name) / 'broken.json'
        broken.write_text('{oops', encoding='utf-8')
        self.assertIn('无法解析', engine.load_price_table(broken)['error'])

    def test_shipped_price_table_loads_with_all_models_unpriced(self):
        table = engine.load_price_table()
        self.assertIsNone(table['error'])
        self.assertEqual(table['default_currency'], 'USD')
        self.assertEqual(engine.resolve_channel(table, engine.ENDPOINT), 'local')
        self.assertEqual(len(table['prices']), 39)
        self.assertEqual(engine.priced_entry_count(table), 0)

    def test_runs_record_endpoint_and_summaries_carry_cost(self):
        with mock.patch.object(engine.time, 'sleep'):
            app, run, _ = self.make_engine(mode='demo')
            final = self.execute(app, run['id'], continuous=True)
        self.assertEqual(final['endpoint'], engine.ENDPOINT)
        self.assertEqual(app.price_table['path'], str(engine.price_table_path()))
        cost = engine.run_cost(app.price_table, final)
        self.assertEqual(cost['channel'], 'local')
        self.assertEqual(cost['unpriced_calls'], len(final['tasks']))
        listed = app.store.summaries(price_table=app.price_table)
        self.assertEqual(listed[0]['cost']['totals'], {})
        self.assertEqual(listed[0]['cost']['unpriced_calls'], len(final['tasks']))
        self.assertNotIn('cost', app.store.summaries()[0])

    def test_export_markdown_includes_cost_section_only_with_table(self):
        table = self.write_table({'prices': [
            {'channel': 'local', 'model': 'gemini-3.8-flash', 'input': 1, 'output': 2}]})
        run = self.run()
        with_cost = engine.export_markdown(run, table)
        self.assertIn('## 费用', with_cost)
        self.assertIn('| local · gemini-3.8-flash | 1 | 1000000 | 500000 | USD 2.0 |', with_cost)
        self.assertIn('合计：USD 2.0', with_cost)
        self.assertNotIn('## 费用', engine.export_markdown(run))
