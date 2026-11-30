"""Scripted, socket-free rehearsals for the real orchestration and provider parser.

Fixtures are keyed by logical task order and explicit attempt, not by an in-memory
cursor or by physical T-numbers (which change after a retry). They are not a
model substitute for arbitrary projects.
"""
from __future__ import annotations

import io
import json
from dataclasses import dataclass, replace
from http.client import IncompleteRead
from urllib.error import HTTPError

if __package__:
    from .engine import LiveProvider, ModelError, ValidationError
else:
    from engine import LiveProvider, ModelError, ValidationError


DEFAULT_SCENARIO = 'rehearsal'
DEFAULT_PROTOCOL = 'anthropic'
PROTOCOLS = ('anthropic', 'openai')
MODEL = 'dry-fixture'
ENDPOINT = 'http://127.0.0.1:1/dry-fixture'

COURIER = 'courier'
KEEPER = 'keeper'
SHARED_FACT = 'NorthBell'
HIDDEN_FACT = '封蜡底下压着一张空白路引。'
COURIER_MEMORY = '送信人的私记：这封信是拿错的。'
KEEPER_MEMORY = '守门人的私记：今晚想提前换岗。'
ASK = '北门几时落闩？'
DISCLOSE = '北门在二更钟响后落闩。'
ACKNOWLEDGE = '那就从北门走，还赶得上。'
THOUGHT = '说时辰就够了。'


@dataclass(frozen=True)
class Step:
    phase: str
    kind: str
    reply: str
    first_attempt_fault: str | None = None


@dataclass(frozen=True)
class Scenario:
    description: str
    steps: tuple[Step, ...]
    actor_budget: int = 4
    staff: bool = False


# The order is logical: an explicit retry stays in the same slot. Reviewers in
# the checkpoint and final review phases are deliberately distinct slots.
_START = (
    Step('controller', 'controller', 'dispatch-courier'),
    Step('actor', 'actor', 'ask'),
    Step('controller', 'controller', 'adopt-and-dispatch-keeper'),
    Step('actor', 'actor', 'disclose'),
)
_ACK = Step('actor', 'actor', 'acknowledge')
_FAILURE_HOLD = Step('checkpoint', 'reviewer', 'checkpoint-hold')
_WRITE_REVIEW_SEGMENT = (
    Step('writer', 'writer', 'draft'),
    Step('reviewer', 'reviewer', 'review-pass'),
    Step('segmenter', 'segmenter', 'segment'),
)
_STRAIGHT = _START + (
    Step('controller', 'controller', 'adopt-and-dispatch-courier'),
    _ACK,
    Step('controller', 'controller', 'adopt-and-write'),
) + _WRITE_REVIEW_SEGMENT


def _fault(description, fault, index=0):
    steps = list(_STRAIGHT)
    steps[index] = replace(steps[index], first_attempt_fault=fault)
    return Scenario(description, tuple(steps))


_STAFF_FLOW = (Step('controller', 'controller', 'dispatch-expo'),
               Step('actor', 'staff', 'exposition', 'staff-type'),
               Step('controller', 'controller', 'adopt-and-dispatch-courier')) + _STRAIGHT[1:]

_SCENARIOS = {
    DEFAULT_SCENARIO: Scenario(
        '主排练：采用失败后单步重试、检查点暂缓、角色预算暂停、加一轮、复核与分段。',
        _START[:2] + (replace(_START[2], first_attempt_fault='adoption-rewrite'),) + _START[3:] + (
            Step('controller', 'controller', 'adopt-and-dispatch-courier'),
            Step('checkpoint', 'reviewer', 'checkpoint-extend'),
            Step('controller', 'controller', 'dispatch-courier'),
            _ACK,
            Step('controller', 'controller', 'adopt-and-write'),
        ) + _WRITE_REVIEW_SEGMENT,
        actor_budget=2,
    ),
    'http-429': _fault('首次调用返回 HTTP 429。', 'http-429'),
    'http-503': _fault('首次调用返回 HTTP 503。', 'http-503'),
    'timeout': _fault('首次调用超时，执行状态不确定。', 'timeout'),
    'connection-reset': _fault('首次调用连接被重置，执行状态不确定。', 'connection-reset'),
    'incomplete-read': _fault('首次调用响应读取中断，执行状态不确定。', 'incomplete-read'),
    'gateway-json': _fault('首次调用返回非 JSON 网关正文。', 'gateway-json'),
    'oversized-response': _fault('首次调用响应超过响应大小上限。', 'oversized-response'),
    'malformed-envelope': _fault('首次调用的协议响应结构无效。', 'malformed-envelope'),
    'missing-stop': _fault('首次调用缺少明确的正常结束标记。', 'missing-stop'),
    'refusal': _fault('首次调用遭到明确拒答。', 'refusal'),
    'truncated': _fault('首次调用因长度上限被截断。', 'truncated'),
    'empty-response': _fault('首次调用正常结束但返回空白文本。', 'empty-response'),
    'invalid-json': _fault('首次调用正常结束，但模型产物不是 JSON。', 'invalid-json'),
    'invalid-role': _fault('最终复核收到错误岗位的产物形状。', 'invalid-role', 8),
    'invalid-type': _fault('角色正常结束，但对白类型不合法。', 'invalid-type', 1),
    'invalid-id': _fault('主控正常结束，但采用引用了错误的候选 ID。', 'invalid-id', 2),
    'review-contradiction': _fault('最终复核同时宣称通过并列出问题。', 'review-contradiction', 8),
    'writer-blank': _fault('主写正常结束但正文为空，必须重试主写。', 'empty-response', 7),
    'segmenter-edit': _fault('分段岗误改已复核正文，必须重试分段。', 'segmenter-edit', 9),
    'staff-type': Scenario('设定交代岗字段类型异常，复核检查点后重试该岗位。', _STAFF_FLOW, staff=True),
    'compatible-output': Scenario(
        '成功路径：可选 usage 缺失、JSON 围栏、角色 action 别名。',
        (replace(_STRAIGHT[0], reply='fenced-dispatch'),
         replace(_STRAIGHT[1], reply='ask-action-alias')) + _STRAIGHT[2:],
    ),
}


def list_scenarios():
    """Return JSON-ready display metadata, in CLI order."""
    return [{'name': name, 'description': scenario.description} for name, scenario in _SCENARIOS.items()]


def validate_dry_config(dry=None):
    """Validate and normalize the only configuration persisted for a dry run."""
    if dry is None:
        dry = {}
    if not isinstance(dry, dict) or dry.keys() - {'scenario', 'protocol'}:
        raise ValidationError('dry 只接受 scenario 和 protocol。')
    name = dry.get('scenario', DEFAULT_SCENARIO)
    protocol = dry.get('protocol', DEFAULT_PROTOCOL)
    if not isinstance(name, str) or name not in _SCENARIOS:
        raise ValidationError('未知 dry scenario；请查看 dry_run.py --list。')
    if not isinstance(protocol, str) or protocol not in PROTOCOLS:
        raise ValidationError('dry protocol 须为 anthropic 或 openai。')
    return {'scenario': name, 'protocol': protocol}


def scenario_project(name=DEFAULT_SCENARIO):
    """Build a fresh, fixed project compatible with the selected fixture."""
    scenario = _SCENARIOS[validate_dry_config({'scenario': name})['scenario']]
    return {
        'title': '城门问路（离线排练）',
        'scene_goal': '送信人询问出口；守门人只回答获准透露的落闩时辰，送信人最后作出选择。',
        'author_rules': '给定句逐字落位，守门人的秘密不向任何角色或读者披露。',
        'opening': '入夜，城门尚开。',
        'writing_style': '简短动作与原话交替。',
        'actors': [
            {'id': COURIER, 'name': '送信人', 'public_name': '送信人',
             'profile': '刚到城门，想先确定出城时辰。', 'private_memory': COURIER_MEMORY},
            {'id': KEEPER, 'name': '守门人', 'public_name': '守门人',
             'profile': '只说办理通行所必需的话。', 'private_memory': KEEPER_MEMORY},
        ],
        'given_lines': [
            {'actor_id': COURIER, 'text': ASK, 'note': '初次问路'},
            {'actor_id': KEEPER, 'text': DISCLOSE, 'note': '答复问话后方可披露'},
            {'actor_id': COURIER, 'text': ACKNOWLEDGE, 'note': '知晓时辰后决定路线'},
        ],
        'facts': [
            {'id': 'GateOpen', 'text': '东门尚未关闭。', 'known_by': [COURIER, KEEPER],
             'share_with': [], 'reader_visible': True},
            {'id': SHARED_FACT, 'text': DISCLOSE, 'known_by': [KEEPER],
             'share_with': [COURIER], 'reader_visible': True},
            {'id': 'SealedPass', 'text': HIDDEN_FACT, 'known_by': [KEEPER],
             'share_with': [], 'reader_visible': False},
        ],
        'initial_events': [
            {'kind': 'observation', 'speaker_id': 'world', 'text': '东门尚未关闭。',
             'visible_to': [COURIER, KEEPER], 'fact_ids': ['GateOpen']},
        ],
        'max_actor_turns': scenario.actor_budget,
        'staff': [{'id': 'expo', 'name': '城门交代', 'brief': '只交代城门开放情况。'}] if scenario.staff else [],
        'max_staff_turns': int(scenario.staff),
        'pov': KEEPER,
        'thought_enabled': True,
        'thought_allow': [KEEPER],
        'behavior_author': 'actor',
        'para_max_len': 32,
    }


def _step_for(scenario, kind, run):
    tasks = run.get('tasks') or []
    if not tasks:
        raise ModelError('离线排练缺少当前任务记录。')
    task = tasks[-1]
    logical_id = task.get('logical_task_id')
    attempt = task.get('attempt')
    if (not isinstance(logical_id, str) or not logical_id
            or type(attempt) is not int or attempt < 1
            or task.get('kind') != kind):
        raise ModelError('离线排练缺少有效的任务标识或尝试编号。')
    # An interaction failure invokes the reviewer before the failed logical
    # task is explicitly retried. That checkpoint is outside the main script
    # order; it never consumes an actor/controller slot.
    checkpoint_holds = {
        t['logical_task_id'] for t in tasks[:-1]
        if t.get('kind') == 'reviewer' and (t.get('output') or {}).get('decision') == 'hold'
    }
    if run.get('phase') == 'checkpoint' and (run.get('checkpoint') or {}).get('cause') == 'failure':
        if attempt != 1:
            raise ModelError('离线排练未定义该检查点的此次尝试。')
        return _FAILURE_HOLD, task, None
    logical_ids = list(dict.fromkeys(t['logical_task_id'] for t in tasks
                                    if t.get('logical_task_id') not in checkpoint_holds))
    index = logical_ids.index(logical_id)
    if index >= len(scenario.steps):
        raise ModelError('离线排练已没有下一条脚本产物。')
    step = scenario.steps[index]
    # Staff tasks would also run in phase=actor. The tuple covers both fields.
    if (step.phase, step.kind) != (run.get('phase'), kind):
        raise ModelError(f'离线排练第 {index + 1} 个任务应为 {step.phase}/{step.kind}，实际为 {run.get("phase")}/{kind}。')
    if attempt > (2 if step.first_attempt_fault else 1):
        raise ModelError('离线排练未定义该任务的此次尝试。')
    return step, task, step.first_attempt_fault if attempt == 1 else None


_ACTOR_REPLIES = {
    'ask': {'speech': ASK, 'attempt': '送信人在城门边停住。', 'private_thought': ''},
    'disclose': {'speech': DISCLOSE, 'attempt': '守门人扶住半掩的门扇。', 'private_thought': THOUGHT},
    'acknowledge': {'speech': ACKNOWLEDGE, 'attempt': '送信人拢了拢信袋。', 'private_thought': ''},
}


def _adopt(candidate):
    if candidate.get('kind') == 'staff':
        return {'candidate_id': candidate['id'], 'verdict': 'accept', 'reason': '排练：采用交代。',
                'events': [{'kind': 'observation', 'text': candidate['content'], 'visible_to': [], 'fact_ids': ['GateOpen']}]}
    events = []
    for field, kind in (('attempt', 'action'), ('private_thought', 'thought'), ('speech', 'speech')):
        if candidate[field]:
            events.append({'kind': kind, 'text': candidate[field],
                           'visible_to': [] if kind == 'thought' else [COURIER, KEEPER],
                           'fact_ids': [SHARED_FACT] if kind == 'speech' and candidate['actor_id'] == KEEPER else []})
    return {'candidate_id': candidate['id'], 'verdict': 'accept', 'reason': '排练：采用角色原产物。', 'events': events}


def _controller(reply, run):
    target = ('expo' if reply.endswith('expo') else KEEPER if reply.endswith('keeper') else COURIER if reply.endswith('courier')
              or reply == 'fenced-dispatch' else '')
    adoption = _adopt(run['pending_candidate']) if reply.startswith('adopt-') else None
    return {
        'action': 'dispatch' if target else 'write',
        'next_actor_id': target,
        'direction': '回应眼前的通行问题，只决定本人这一拍。' if target else '',
        'focus_event_ids': [],
        'reason': '排练：按当前事件安排下一拍。',
        'adoption': adoption,
    }


def _draft(run):
    lines = []
    for event in run['events']:
        text = event['text']
        if event['kind'] == 'speech':
            text = '“' + text + '”'
        elif event['kind'] == 'thought':
            speaker = '守门人' if event['speaker_id'] == KEEPER else '送信人'
            text = speaker + '心想，' + text
        lines.append(text)
    return '\n'.join(lines)


def _review_pass():
    return {'verdict': 'pass', 'summary': '排练：给定句、动作和内心逐字保留；获准事实已披露。', 'issues': []}


def _reply(step, run):
    reply = step.reply
    if step.kind == 'controller':
        value = _controller(reply, run)
        if reply == 'fenced-dispatch':
            return '```json\n' + _json(value) + '\n```'
        return value
    if step.kind == 'actor':
        if reply == 'ask-action-alias':
            fields = dict(_ACTOR_REPLIES['ask'])
            fields['action'] = fields.pop('attempt')
            return fields
        return dict(_ACTOR_REPLIES[reply])
    if step.kind == 'staff':
        return {'content': '城门通行时可穿过东门。', 'notes': ''}
    if step.phase == 'checkpoint':
        decision = reply.removeprefix('checkpoint-')
        reasons = {'hold': '尚未收到送信人决定，先暂停，不写正文。',
                   'extend': '预算已用尽；只追加一轮，等送信人确认路线。',
                   'write': '问话、告知与选择均已完成，可以写正文。'}
        return {'decision': decision, 'reason': reasons[decision], 'target': 'actor',
                'turns': 1 if decision == 'extend' else 0}
    if step.kind == 'writer':
        return _draft(run)
    if step.kind == 'reviewer':
        return _review_pass()
    if step.kind == 'segmenter':
        return '\n\n'.join(run['draft'].splitlines())
    raise ModelError('离线排练未定义该岗位的产物。')


def _json(value):
    return json.dumps(value, ensure_ascii=False)


def _wire_reply(protocol, step, run, task, fault):
    if fault == 'gateway-json':
        return b'<not-a-json-gateway-response>'
    if fault == 'oversized-response':
        return b'x' * (4 * 1024 * 1024 + 1)
    if fault == 'malformed-envelope':
        return b'[]'
    value = _reply(step, run)
    if fault == 'adoption-rewrite':
        speech = next(e for e in value['adoption']['events'] if e['kind'] == 'speech')
        speech['text'] += '再说一遍。'
    elif fault == 'invalid-role':
        value = {'decision': 'hold', 'target': 'actor', 'turns': 0, 'reason': '这是检查点格式，不是最终复核格式。'}
    elif fault == 'invalid-type':
        value['speech'] = [value['speech']]
    elif fault == 'invalid-id':
        value['adoption']['candidate_id'] = 'C-unknown'
    elif fault == 'review-contradiction':
        value['issues'] = [{'severity': 'high', 'location': '正文', 'reason': '例示：通过结论与问题冲突。'}]
    elif fault == 'invalid-json':
        value = '{not a model object'
    elif fault == 'empty-response':
        value = ' \n '
    elif fault == 'staff-type':
        value['content'] = [value['content']]
    elif fault == 'segmenter-edit':
        value += '未复核的新字。'
    # The truncated fixture intentionally keeps a syntactically valid payload.
    elif fault == 'refusal':
        value = '排练：拒绝响应。'
    output = value if isinstance(value, str) else _json(value)
    envelope = {'id': f'dry-{protocol}-{task["logical_task_id"]}-{task["attempt"]}', 'model': MODEL}
    if protocol == 'anthropic':
        envelope['content'] = ([{'type': 'text', 'text': output[:8]}, {'type': 'text', 'text': output[8:]}]
                               if step.reply == 'fenced-dispatch' else [{'type': 'text', 'text': output}])
        if fault != 'missing-stop':
            envelope['stop_reason'] = {'truncated': 'max_tokens', 'refusal': 'refusal'}.get(fault, 'end_turn')
        if step.reply != 'fenced-dispatch':
            envelope['usage'] = {'input_tokens': 0, 'output_tokens': 0}
    else:
        message = {'role': 'assistant', 'content': output}
        choice = {'index': 0, 'message': message}
        if fault != 'missing-stop':
            choice['finish_reason'] = {'truncated': 'length'}.get(fault, 'stop')
        if fault == 'refusal':
            message['refusal'] = '排练：拒绝响应。'
        envelope['choices'] = [choice]
        if step.reply != 'fenced-dispatch':
            envelope['usage'] = {'prompt_tokens': 0, 'completion_tokens': 0, 'prompt_tokens_details': None}
    return _json(envelope).encode('utf-8')


class DryProvider:
    """Feed fixture bytes through LiveProvider's actual protocol handling."""

    def complete(self, kind, payload, run):
        if 'dry' not in run:
            raise ModelError('离线排练缺少持久化的 dry 配置。')
        config = validate_dry_config(run['dry'])
        protocol = config['protocol']
        step, task, fault = _step_for(_SCENARIOS[config['scenario']], kind, run)
        sent = False

        def transport(req, *, timeout):
            nonlocal sent
            if sent:
                raise ModelError('离线排练检测到未经授权的自动重试。')
            sent = True
            path = '/v1/messages' if protocol == 'anthropic' else '/v1/chat/completions'
            if req.full_url != ENDPOINT + path or req.get_method() != 'POST' or not timeout > 0:
                raise ModelError('离线排练请求没有使用固定的模拟协议端点。')
            body = json.loads(req.data)
            messages = payload['messages']
            if protocol == 'openai':
                messages = [{'role': 'system', 'content': payload['system']}, *messages]
            if (body.get('messages') != messages or body.get('model') != MODEL
                    or 'projection' in body or 'tools' in body
                    or (protocol == 'anthropic' and body.get('system') != payload['system'])
                    or (protocol == 'openai' and 'system' in body)
                    or any(name.lower() in {'authorization', 'x-api-key'} for name, _ in req.header_items())):
                raise ModelError('离线排练请求封装不符合协议。')
            if fault in {'http-429', 'http-503'}:
                raise HTTPError(req.full_url, int(fault[5:]), 'Fixture HTTP error', {},
                                io.BytesIO(b'private fixture upstream diagnostic'))
            if fault == 'timeout':
                raise TimeoutError('private fixture timeout diagnostic')
            if fault == 'connection-reset':
                raise ConnectionResetError('private fixture reset diagnostic')
            if fault == 'incomplete-read':
                class InterruptedResponse(io.BytesIO):
                    def read(self, size=-1):
                        raise IncompleteRead(b'private fixture partial body', 10)

                return InterruptedResponse()
            return io.BytesIO(_wire_reply(protocol, step, run, task, fault))

        return LiveProvider(transport=transport, protocol=protocol, key_loader=lambda: '',
                            endpoint=ENDPOINT, model=MODEL).complete(kind, payload, run)
