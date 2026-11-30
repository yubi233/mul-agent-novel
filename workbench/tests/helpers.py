# Test support: all app state is temporary, and all providers are fake.
import copy
import json
import tempfile
import threading
import unittest
from collections import deque
from pathlib import Path
from unittest import mock

import engine


def project():
    return {
        'title': 'Isolated conversation',
        'scene_goal': 'AUTHOR_SCENE_PLAN',
        'author_rules': 'AUTHOR_RULES_PRIVATE',
        'opening': 'AUTHOR_OPENING',
        'writing_style': 'AUTHOR_STYLE',
        'max_actor_turns': 8,
        'actors': [
            {'id': 'ana', 'name': 'ANA_REAL_NAME', 'public_name': 'red coat',
             'profile': 'ANA_PROFILE', 'private_memory': 'ANA_PRIVATE_MEMORY'},
            {'id': 'bob', 'name': 'BOB_REAL_NAME', 'public_name': 'blue hat',
             'profile': 'BOB_PROFILE', 'private_memory': 'BOB_PRIVATE_MEMORY'},
            {'id': 'cy', 'name': 'CY_REAL_NAME', 'public_name': 'guard',
             'profile': 'CY_PROFILE', 'private_memory': 'CY_PRIVATE_MEMORY'},
        ],
        'facts': [
            {'id': 'Public', 'text': 'The gate is open.',
             'known_by': ['ana', 'bob', 'cy'], 'share_with': [], 'reader_visible': True},
            {'id': 'Share', 'text': 'The parcel arrives at noon.',
             'known_by': ['ana'], 'share_with': ['bob'], 'reader_visible': True},
            {'id': 'Hidden', 'text': 'ANA_HIDDEN_FACT',
             'known_by': ['ana'], 'share_with': [], 'reader_visible': False},
        ],
        'initial_events': [
            {'speaker_id': 'world', 'kind': 'observation', 'text': 'The gate is open.',
             'visible_to': ['ana', 'bob', 'cy'], 'fact_ids': ['Public']},
        ],
    }


def response(value, **overrides):
    result = {
        'raw_output': value if isinstance(value, str) else json.dumps(value),
        'model': 'fake-model', 'requested_model': 'fake-model',
        'stop_reason': 'end_turn', 'usage': {'output_tokens': 3},
        'response_id': 'fake-response',
    }
    result.update(overrides)
    return result


def actor(speech='', thought='', attempt=''):
    return {'speech': speech, 'attempt': attempt, 'private_thought': thought}


def decision(action='dispatch', target='ana', adoption=None):
    return {'action': action, 'next_actor_id': target,
            'direction': 'Advance the current beat without speaking for anyone else.',
            'focus_event_ids': [], 'reason': 'Schedule from adopted events.', 'adoption': adoption}


def adopt(action='pause', target='', verdict='accept', visible=None, facts=None):
    def make(run):
        candidate = run['pending_candidate']
        events = []
        if verdict == 'accept' and candidate['speech']:
            events.append({'kind': 'speech', 'text': candidate['speech'],
                           'visible_to': visible or ['ana', 'bob'], 'fact_ids': facts or []})
        if verdict == 'accept' and candidate['attempt']:
            events.append({'kind': 'action', 'text': candidate['attempt'],
                           'visible_to': visible or ['ana', 'bob'], 'fact_ids': []})
        return decision(action, target, {
            'candidate_id': candidate['id'], 'verdict': verdict,
            'reason': 'Candidate checked.', 'events': events,
        })
    return make


class ScriptedProvider:
    # Strict serial script, recording the actual input for each provider call.
    def __init__(self, steps, block_at=None):
        self.steps = deque(steps)
        self.calls = []
        self.block_at = block_at
        self.entered = threading.Event()
        self.release = threading.Event()

    def complete(self, kind, payload, run):
        index = len(self.calls)
        self.calls.append({'kind': kind, 'payload': copy.deepcopy(payload),
                           'run': copy.deepcopy(run)})
        if index == self.block_at:
            self.entered.set()
            if not self.release.wait(5):
                raise AssertionError('Test did not release the fake provider.')
        if (kind == 'reviewer' and run['phase'] == 'checkpoint' and
                run['checkpoint']['cause'] == 'failure' and
                (not self.steps or self.steps[0][0] != 'reviewer')):
            return response({'decision': 'hold', 'reason': 'Keep committed state and retry.'})
        if not self.steps:
            raise AssertionError('Unexpected extra provider call: ' + kind)
        expected, value = self.steps.popleft()
        if kind != expected:
            raise AssertionError(f'Expected {expected}, received {kind}')
        if isinstance(value, Exception):
            raise value
        if callable(value):
            value = value(run)
        return response(value)


class EngineCase(unittest.TestCase):
    auto_retries = 0

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engines = []
        self.fakes = []
        self.key_guard = mock.patch.object(engine, 'read_key',
                                           side_effect=AssertionError('Credential read in fake test'))
        self.network_guard = mock.patch.object(engine.request, 'urlopen',
                                               side_effect=AssertionError('Network call in fake test'))
        self.key_guard.start()
        self.network_guard.start()
        self.addCleanup(self.key_guard.stop)
        self.addCleanup(self.network_guard.stop)
        self.addCleanup(self.finish_workers)

    def finish_workers(self):
        for fake in self.fakes:
            fake.release.set()
        for app in self.engines:
            if app.worker:
                app.worker.join(6)
                self.assertFalse(app.worker.is_alive(), 'Worker leaked from test')

    def make_engine(self, steps=(), *, block_at=None, config=None, mode='live', directory=None):
        fake = ScriptedProvider(steps, block_at)
        self.fakes.append(fake)
        directory = directory or Path(self.tmp.name) / str(len(self.engines))
        # 测试脚本严格按步数走；自动重试默认关闭，需要它的用例单独打开。
        app = engine.Engine(directory, providers={'live': fake, 'demo': engine.DemoProvider()},
                            auto_retries=self.auto_retries)
        self.engines.append(app)
        run = app.create(config or project(), mode)
        return app, run, fake

    def wait(self, app, rid):
        app.worker.join(6)
        self.assertFalse(app.worker.is_alive(), 'Worker failed to finish')
        self.assertIsNone(app.active_id)
        return app.store.get(rid)

    def execute(self, app, rid, continuous=False):
        app.launch(rid, continuous=continuous)
        return self.wait(app, rid)

    def on_disk(self, app, rid):
        return json.loads((app.store.directory / (rid + '.json')).read_text(encoding='utf-8'))
