"""Serial, auditable fiction orchestration. No model gets filesystem or tool access."""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib import error, request
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
MODEL = os.environ.get('STORY_MODEL', 'claude-sonnet-4-5')
ENDPOINT = os.environ.get('STORY_ENDPOINT', 'http://127.0.0.1:8080').rstrip('/')


def _timeout():
    """Single-call budget in seconds. Slow local gateways can exceed the old 180s."""
    try:
        value = float(os.environ.get('STORY_TIMEOUT', '600'))
    except ValueError:
        return 600.0
    return value if 30 <= value <= 1800 else 600.0


TIMEOUT = _timeout()


# ---------------------------------------------------------------------------
# 费用计算：单价表按「渠道 × 模型」单独计价，相同模型在不同渠道不互相借用单价。
# 单价均为每百万 tokens 的费用，另可设每次调用固定费。表缺失或条目未填单价时
# 降级为「仅计 tokens」，不阻塞运行；费用为事后换算，不是网关账单。
# ---------------------------------------------------------------------------

def price_table_path():
    return Path(os.environ.get('STORY_PRICES') or (ROOT / 'model_prices.json'))


def load_price_table(path=None):
    path = Path(path) if path else price_table_path()
    table = {'path': str(path), 'default_currency': 'USD', 'channels': {}, 'prices': [], 'error': None}
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        table['error'] = '价格表文件不存在；所有模型按无单价处理。'
        return table
    except (OSError, ValueError) as exc:
        table['error'] = f'价格表无法解析（{path}）：{exc}'
        return table
    if not isinstance(raw, dict):
        table['error'] = '价格表必须是 JSON 对象。'
        return table
    currency = raw.get('default_currency')
    if isinstance(currency, str) and currency.strip():
        table['default_currency'] = currency.strip()
    if isinstance(raw.get('channels'), dict):
        table['channels'] = {str(name): cfg for name, cfg in raw['channels'].items() if isinstance(cfg, dict)}
    if isinstance(raw.get('prices'), list):
        table['prices'] = [entry for entry in raw['prices'] if isinstance(entry, dict)]
    return table


def resolve_channel(table, endpoint):
    """渠道解析顺序：STORY_CHANNEL 显式指定 > channels 表按端点匹配 > 直接用端点串。"""
    override = os.environ.get('STORY_CHANNEL', '').strip()
    if override:
        return override
    endpoint = str(endpoint or '').rstrip('/')
    for name, cfg in table.get('channels', {}).items():
        listed = cfg.get('endpoints') if isinstance(cfg, dict) else None
        if isinstance(listed, list) and any(str(item).rstrip('/') == endpoint for item in listed):
            return name
    return endpoint or 'default'


def run_channel(table, run):
    """运行记录自创建起留存端点；旧记录缺端点且表内只有一个渠道时按该渠道计。"""
    if run.get('endpoint'):
        return resolve_channel(table, run['endpoint'])
    if len(table.get('channels', {})) == 1:
        return next(iter(table['channels']))
    return resolve_channel(table, None)


def find_price(table, channel, model):
    """精确匹配渠道×模型；显式写 '*' 的渠道或模型可作兜底，交叉兜底（*，*）不提供。"""
    prices = table.get('prices', [])
    for wanted_channel in (channel, '*'):
        for wanted_model in (model, '*'):
            if wanted_channel == '*' and wanted_model == '*':
                continue
            for entry in prices:
                if entry.get('channel') == wanted_channel and entry.get('model') == wanted_model:
                    return entry
    return None


def _unit_price(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def _token_count(usage, key):
    value = usage.get(key, 0) if isinstance(usage, dict) else 0
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def cost_for_call(table, channel, model, usage):
    """单次调用费用。无条目或单价未填时 priced=False，仅回报 tokens。"""
    input_tokens, output_tokens = _token_count(usage, 'input_tokens'), _token_count(usage, 'output_tokens')
    result = {'channel': channel, 'model': model, 'input_tokens': input_tokens, 'output_tokens': output_tokens,
              'input_cost': None, 'output_cost': None, 'fixed_cost': 0.0, 'total': None,
              'currency': table.get('default_currency', 'USD'), 'priced': False, 'reason': None}
    entry = find_price(table, channel, model)
    if entry is None:
        result['reason'] = '价格表没有此渠道×模型条目'
        return result
    input_price, output_price = _unit_price(entry.get('input')), _unit_price(entry.get('output'))
    if input_price is None or output_price is None:
        result['reason'] = '此条目单价未填写'
        return result
    currency = entry.get('currency')
    if isinstance(currency, str) and currency.strip():
        result['currency'] = currency.strip()
    result['input_cost'] = round(input_tokens / 1e6 * input_price, 8)
    result['output_cost'] = round(output_tokens / 1e6 * output_price, 8)
    fixed = _unit_price(entry.get('fixed_per_call'))
    result['fixed_cost'] = round(fixed, 8) if fixed else 0.0
    result['total'] = round(result['input_cost'] + result['output_cost'] + result['fixed_cost'], 8)
    result['priced'] = True
    return result


def priced_entry_count(table):
    return sum(1 for entry in table.get('prices', [])
               if _unit_price(entry.get('input')) is not None and _unit_price(entry.get('output')) is not None)


def run_cost(table, run):
    """按渠道×模型聚合一次运行的费用。无用量记录的调用（失败/未完成）不计入，但单独计数。"""
    channel = run_channel(table, run)
    buckets, per_task, totals = {}, {}, {}
    priced_calls = unpriced_calls = calls_without_usage = 0
    for task in run.get('tasks') or []:
        model = task.get('model') or run.get('model') or '未知模型'
        usage = task.get('usage') if isinstance(task.get('usage'), dict) else {}
        has_usage = 'input_tokens' in usage or 'output_tokens' in usage
        cost = cost_for_call(table, channel, model, usage)
        per_task[task.get('id')] = {'total': cost['total'], 'currency': cost['currency'], 'priced': cost['priced'],
                                    'channel': cost['channel'], 'model': cost['model']}
        bucket = buckets.setdefault((cost['channel'], cost['model']),
                                    {'channel': cost['channel'], 'model': cost['model'], 'calls': 0,
                                     'input_tokens': 0, 'output_tokens': 0, 'input_cost': 0.0, 'output_cost': 0.0,
                                     'fixed_cost': 0.0, 'total': 0.0, 'currency': cost['currency'],
                                     'priced': cost['priced']})
        bucket['calls'] += 1
        bucket['input_tokens'] += cost['input_tokens']
        bucket['output_tokens'] += cost['output_tokens']
        if not has_usage:
            calls_without_usage += 1
        elif cost['priced']:
            priced_calls += 1
            bucket['input_cost'] += cost['input_cost']
            bucket['output_cost'] += cost['output_cost']
            bucket['fixed_cost'] += cost['fixed_cost']
            bucket['total'] += cost['total']
            totals[cost['currency']] = round(totals.get(cost['currency'], 0.0) + cost['total'], 8)
        else:
            unpriced_calls += 1
    by_model = []
    for key in sorted(buckets):
        bucket = buckets[key]
        if bucket['priced']:
            for field in ('input_cost', 'output_cost', 'fixed_cost', 'total'):
                bucket[field] = round(bucket[field], 8)
        else:
            bucket['input_cost'] = bucket['output_cost'] = bucket['fixed_cost'] = bucket['total'] = None
        by_model.append(bucket)
    return {'channel': channel, 'default_currency': table.get('default_currency', 'USD'),
            'totals': totals, 'total': next(iter(totals.values())) if len(totals) == 1 else None,
            'by_model': by_model, 'tasks': per_task, 'priced_calls': priced_calls,
            'unpriced_calls': unpriced_calls, 'calls_without_usage': calls_without_usage,
            'table_error': table.get('error')}


def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


class ValidationError(ValueError):
    pass


class BusyError(RuntimeError):
    pass


class ModelError(RuntimeError):
    def __init__(self, message, response=None):
        super().__init__(message)
        self.response = response or {}


def text(value, field, limit=40000, empty=True):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise ValidationError(f'{field} 必须是有效文本（最多 {limit} 字符）。')
    return value.strip()


def require_ids(value, allowed, field):
    if not isinstance(value, list) or any(not isinstance(v, str) or v not in allowed for v in value):
        raise ValidationError(f'{field} 含未知 ID 或不是列表。')
    return list(dict.fromkeys(value))


def validate_project(data):
    if not isinstance(data, dict):
        raise ValidationError('项目必须是 JSON 对象。')
    p = copy.deepcopy(data)
    p['title'] = text(p.get('title'), 'title', 120, False)
    for key in ('scene_goal', 'author_rules', 'opening', 'writing_style'):
        p[key] = text(p.get(key, ''), key)
    actors = p.get('actors')
    if not isinstance(actors, list) or not 1 <= len(actors) <= 12:
        raise ValidationError('请提供 1–12 个角色。')
    ids = set()
    for a in actors:
        if not isinstance(a, dict):
            raise ValidationError('角色必须是对象。')
        aid = a.get('id', '')
        if not isinstance(aid, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,39}', aid):
            raise ValidationError('角色 id 请使用小写英文、数字、下划线或短横线。')
        if aid in ids or aid in {'controller', 'writer', 'reviewer'}:
            raise ValidationError('角色 ID 重复或使用保留名称。')
        ids.add(aid)
        a['name'] = text(a.get('name'), '角色 name', 80, False)
        a['public_name'] = text(a.get('public_name', '在场的人'), 'public_name', 80, False)
        a['profile'] = text(a.get('profile', ''), 'profile')
        a['private_memory'] = text(a.get('private_memory', ''), 'private_memory')
        a['role'] = '角色'
    facts = p.setdefault('facts', [])
    if not isinstance(facts, list) or len(facts) > 500:
        raise ValidationError('facts 必须是最多 500 项的数组。')
    fids = set()
    for f in facts:
        if not isinstance(f, dict):
            raise ValidationError('事实必须是对象。')
        fid = f.get('id', '')
        if not isinstance(fid, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,39}', fid) or fid in fids:
            raise ValidationError('事实 ID 无效或重复。')
        fids.add(fid)
        f['text'] = text(f.get('text'), '事实 text', 10000, False)
        f['known_by'] = require_ids(f.get('known_by', []), ids, 'known_by')
        f['share_with'] = require_ids(f.get('share_with', []), ids, 'share_with')
        f['reader_visible'] = bool(f.get('reader_visible', False))
    limit = p.setdefault('max_actor_turns', 12)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 2 <= limit <= 60:
        raise ValidationError('max_actor_turns 须为 2–60，达到时暂停，不强迫剧情收尾。')
    events = p.setdefault('initial_events', [])
    if not isinstance(events, list) or len(events) > 100:
        raise ValidationError('initial_events 必须是最多 100 项的数组。')
    for e in events:
        if not isinstance(e, dict) or e.get('kind') not in {'speech', 'action', 'observation', 'thought'}:
            raise ValidationError('事件 kind 须为 speech、action、observation 或 thought。')
        if e.get('speaker_id') not in ids | {'world'}:
            raise ValidationError('初始事件 speaker_id 无效。')
        e['text'] = text(e.get('text'), '事件 text', 12000, False)
        e['visible_to'] = require_ids(e.get('visible_to', []), ids, 'visible_to')
        e['fact_ids'] = require_ids(e.get('fact_ids', []), fids, 'fact_ids')
        if e['kind'] == 'thought':
            # 内心不是可感知事件：谁都不听见、看不见，只供主写落位。
            if e['visible_to']:
                raise ValidationError('内心事件不进入任何角色感知，visible_to 须为空。')
        check_fact_permissions(p, e)
    staff = p.get('staff') or []
    if not isinstance(staff, list) or len(staff) > 4:
        raise ValidationError('staff 必须是最多 4 项的数组。')
    sids = set()
    for s in staff:
        if not isinstance(s, dict):
            raise ValidationError('职能岗必须是对象。')
        sid = s.get('id', '')
        if (not isinstance(sid, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,39}', sid)
                or sid in ids or sid in sids or sid in {'controller', 'writer', 'reviewer'}):
            raise ValidationError('职能岗 ID 无效、重复或与角色、保留名冲突。')
        sids.add(sid)
        s['name'] = text(s.get('name'), '职能岗 name', 80, False)
        if s.get('kind', 'exposition') != 'exposition':
            raise ValidationError('职能岗目前仅支持设定交代（exposition）。')
        s['kind'] = 'exposition'
        s['brief'] = text(s.get('brief', ''), '职能岗 brief')
    p['staff'] = staff
    limit = p.setdefault('max_staff_turns', 2)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 0 <= limit <= 10:
        raise ValidationError('max_staff_turns 须为 0–10。')
    para = p.setdefault('para_max_len', 100)
    if not isinstance(para, int) or isinstance(para, bool) or not 0 <= para <= 300:
        raise ValidationError('para_max_len 须为 0–300（0＝关闭分段岗）。')
    rounds = p.setdefault('max_revise_rounds', 1)
    if not isinstance(rounds, int) or isinstance(rounds, bool) or not 0 <= rounds <= 2:
        raise ValidationError('max_revise_rounds 须为 0–2（0＝复核退回不返修）。')
    floor = p.setdefault('min_dialogue_ratio', 0.0)
    if not isinstance(floor, (int, float)) or isinstance(floor, bool) or not 0 <= floor <= 1:
        raise ValidationError('min_dialogue_ratio 须为 0–1（0＝不设对白率下限）。')
    # 文风层（可选）：用户自己登记的句式模与指纹词。空表＝关闭，不替使用者决定文体。
    style = p.setdefault('style_rules', {})
    if not isinstance(style, dict):
        raise ValidationError('style_rules 必须是对象。')
    molds = style.get('molds') or []
    if not isinstance(molds, list) or len(molds) > 200:
        raise ValidationError('style_rules.molds 必须是最多 200 项的数组。')
    for m in molds:
        if not isinstance(m, dict):
            raise ValidationError('句式模必须是对象。')
        for key in ('id', 'pattern'):
            if not isinstance(m.get(key), str) or not m[key].strip():
                raise ValidationError(f'句式模缺少 {key}。')
        try:
            re.compile(m['pattern'])
        except re.error:
            raise ValidationError(f"句式模 {m['id']} 的正则无效：{m['pattern']}") from None
        m['label'] = text(m.get('label', ''), '句式模 label', 200)
        per = m.get('per_1000')
        if per is not None and (not isinstance(per, (int, float)) or isinstance(per, bool) or per < 0):
            raise ValidationError(f'句式模 {m["id"]} 的 per_1000 须为非负数或留空。')
    style['molds'] = molds
    tics = style.get('tics') or []
    if not isinstance(tics, list) or len(tics) > 200:
        raise ValidationError('style_rules.tics 必须是最多 200 项的数组。')
    for t in tics:
        if not isinstance(t, dict) or not isinstance(t.get('word'), str) or not t['word'].strip():
            raise ValidationError('指纹词必须有 word 字段。')
        t['label'] = text(t.get('label', ''), '指纹词 label', 200)
    style['tics'] = tics
    # 本单元自带的词面白名单：对比基准上移到剧情单元，白名单内命中不算违规。
    allow = style.get('scene_allow') or []
    if not isinstance(allow, list) or any(not isinstance(a, str) for a in allow):
        raise ValidationError('style_rules.scene_allow 必须是字符串数组。')
    style['scene_allow'] = allow
    p['style_rules'] = style

    author = p.setdefault('behavior_author', 'actor')
    if author not in {'actor', 'controller'}:
        raise ValidationError('behavior_author 须为 actor（角色本人写行为）或 controller（旧模式）。')
    # 内心开关与限制名单。
    #   thought_enabled=false            → 完全关闭内心落位
    #   thought_allow 缺省或空数组        → 全体角色都可写（网文惯例，也是默认）
    #   thought_allow 给非空数组          → 只有这些人可写，其余角色的内心一律不落位
    # 给空数组不再等于关闭：长批次里逐个预判谁会"值得写内心"必然误伤，
    # 判断权交给主控与复核，作者只需要一个总开关。
    pov = p.get('pov')
    if pov is not None:
        if pov not in ids:
            raise ValidationError('pov 必须是项目内角色 ID。')
        p['pov'] = pov
    enabled = p.get('thought_enabled')
    p['thought_enabled'] = True if enabled is None else bool(enabled)
    allow = p.get('thought_allow')
    p['thought_allow'] = [] if allow is None else require_ids(allow, ids, 'thought_allow')
    lines = p.setdefault('given_lines', [])
    if not isinstance(lines, list) or len(lines) > 120:
        raise ValidationError('given_lines 必须是最多 120 项的数组。')
    for line in lines:
        if not isinstance(line, dict):
            raise ValidationError('given_lines 每项必须是对象。')
        if line.get('actor_id') not in ids:
            raise ValidationError('given_lines 的 actor_id 必须是项目内角色。')
        line['text'] = text(line.get('text'), '给定句 text', 8000, False)
        line['note'] = text(line.get('note', ''), '给定句 note', 500)
    return p


def check_fact_permissions(project, event):
    facts = {f['id']: f for f in project['facts']}
    for fid in event['fact_ids']:
        f = facts[fid]
        allowed = set(f['known_by']) | set(f['share_with'])
        if not set(event['visible_to']) <= allowed:
            raise ValidationError(f'事实 {fid} 不允许披露给该事件的所有接收者。')


def controller_project_view(project):
    """主控只收作者侧契约（规则/事实/公开层），不下发角色私卡台词单。"""
    view = copy.deepcopy(project)
    for actor in view.get('actors', []):
        actor.pop('private_memory', None)
    return view


def preflight_project(p):
    """建运行前的知情册静态预检：把「跑到一半才炸」的注册表缺口提前列成清单。

    只报 warn，不改项目、不阻断；硬性错误仍由 validate_project 判定。
    """
    findings = []
    actor_ids = [a['id'] for a in p['actors']]
    facts = p['facts']

    private = [f['id'] for f in facts if len(f['known_by']) == 1 and not f['reader_visible']]
    if private:
        findings.append({
            'code': 'private_fact', 'severity': 'warn',
            'message': f"私事实仅 1 人知情且不公开：{', '.join(private)}。它们只能出现在该知情者可见的事件，"
                       f"任何 visible_to 含他人的事件挂它都会触发权限拒绝。",
        })

    gaps = []
    for f in facts:
        if not f['reader_visible']:
            continue
        uncovered = [aid for aid in actor_ids if aid not in set(f['known_by']) | set(f['share_with'])]
        if uncovered:
            gaps.append(f"{f['id']}(缺 {', '.join(uncovered)})")
    def brief(items, cap):
        shown = items[:cap]
        return '；'.join(shown) + (f'；等共 {len(items)} 项' if len(items) > cap else '')

    if gaps:
        findings.append({
            'code': 'public_fact_gap', 'severity': 'warn',
            'message': '公开事实存在未授权角色：' + brief(gaps, 6) +
                       '。若这些角色可能在事件同场（店员/群像尤甚），主控会把事件划给他们并被权限拒绝——'
                       '确需同场可见的，把对应角色加入 share_with；纯内心认知类可忽略。',
        })

    pending = []
    for f in facts:
        pending.extend(f"{f['id']}→{aid}" for aid in f['share_with'] if aid not in f['known_by'])
    if pending:
        findings.append({
            'code': 'reveal_pending', 'severity': 'info',
            'message': '授权可披露但本批尚未告知（known_by 未含）：' + brief(pending, 8) +
                       '。属正常逐步揭示；但若某角色在本批开场前就应知情（跨批次连写常见），请补 known_by 或开场事件，'
                       '否则该角色自己引用这条事实会被拒绝。',
        })

    if not p.get('given_lines') and ('台词单' in p.get('author_rules', '') or '给定' in p.get('author_rules', '')):
        findings.append({
            'code': 'given_lines_missing', 'severity': 'warn',
            'message': 'author_rules 提到台词单/给定句，但项目未登记 given_lines；主控不再收到角色私卡，'
                       '将无法逐字核验给定句——建议把必落逐字句登记进 given_lines。',
        })
    return findings


def known_fact_ids(run, actor_id):
    ids = {f['id'] for f in run['project']['facts'] if actor_id in f['known_by']}
    for e in run['events']:
        if actor_id in e['visible_to']:
            ids.update(e['fact_ids'])
    return ids


def actor_projection(run, actor_id):
    """Construct fresh input by whitelist, never by deleting keys from the full log."""
    p = run['project']
    actor = next(a for a in p['actors'] if a['id'] == actor_id)
    known = known_fact_ids(run, actor_id)
    facts = [{'id': f['id'], 'text': f['text']} for f in p['facts'] if f['id'] in known]
    aliases = {a['id']: a['public_name'] for a in p['actors']}
    events = []
    for e in run['events']:
        if actor_id not in e['visible_to']:
            continue
        events.append({'id': e['id'], 'speaker': '你' if e['speaker_id'] == actor_id else aliases.get(e['speaker_id'], '现场'),
                       'kind': e['kind'], 'text': e['text']})
    memory = [m['text'] for m in run['actor_memories'].get(actor_id, [])]
    given = [{'text': line['text'], 'note': line.get('note', '')}
             for line in p.get('given_lines', []) if line.get('actor_id') == actor_id]
    return {'self': {'name': actor['name'], 'profile': actor['profile'], 'private_memory': actor['private_memory']},
            'your_beat': run.get('next_direction', ''),
            'your_given_lines': given,
            'known_facts': facts, 'own_private_continuity': memory, 'perceived_events': events,
            'focus_event_ids': [eid for eid in run.get('focus_event_ids', []) if any(e['id'] == eid for e in events)]}


ACTOR_SYSTEM = '''你是小说中一个角色，只根据收到的本人经历、信念及见闻回应。
你不承担场景规划、资料检索、审查或指标计算。不要替别人说话或决定行动结果。
your_beat 是主控给你的本拍大致行为（意图＋结果约束，不是台词）；你按本人性子把它写成具体行为：做了什么、怎么做的、什么反应、什么表情或语气。可以接别人的戏、写别人的可见反应与动作（互相加戏），但不替别人说台词、不替别人做决定、不写别人的内心，不宣布超出 your_beat 约束的结局。your_beat 为空时按本人见闻自然回应。
your_given_lines 是你的台词单，是作者写死的句子：时机一到必须原话一字不改说出口（放进 speech）；时机未到不得提前说或提及；时机已到就先落它，再考虑别的，绝不用俏皮话顶替。没有该字段则按本人见闻自然回应。
自然回应眼前的原话或事件；可以说话、沉默或行动。
**发挥空间（重要）**：你是一个有完整立场和脾气的人，不是只会接一句短话的应答机。这一拍值得说几句就说几句：顶回去、追问、绕圈子施压、拿话堵人、把话说到对方脸上，都算正常发挥。对白不要压成三五个字的干句——同样是「拒绝」，说「不行」和说「你今天这话说得轻巧，我这几年的脸往哪儿搁」是两回事，后者才是活人在说话。动作与反应同理：写具体、写够，但不要为凑字数堆形容词。
**额外剧情（允许且鼓励）**：你可以在不改变已定结果、不新增伤势/能力/私史的前提下，自己加合理的细节与波折——添一句质问、多绕一个弯、把气氛再顶一层、顺势带出一个自己的小动作或旧习惯。这些细节会成为正文的一部分，由复核确认是否采用。但不要替别人说话、不要替别人做决定、不要提前揭穿扣留项。
不凭故事外的熟悉知识补足未知人物的姓名、计划或秘密；推测只能是本人推测。
不用中文破折号（——）；需要停顿用逗号或句号。
action 用第三人称写本人（如「他抬手」「那个人侧身」），不要用「我」；speech 用第一人称。
确实需要对方回应才能继续时，把话说完就停，不要替对方完成接下来几轮。普通细节可表达，不能新设伤势、能力、私史、交易等事实。
只输出一个 JSON 对象，字段为 speech（本人说出口的原话，不加标签）、action（本人这一拍的行为正文：动作、反应、表情、语气，不是一句意图；对白放 speech，不写进 action）、private_thought（本人此刻真正的内心；可能被写进正文成为「心想」句，所以只写你确实会想的，不用来交代剧情或复述已知事实，短而具体）。三个字段均为字符串；无内容用空字符串，不为填栏目编写。'''

STAFF_SYSTEM = '''你是设定交代岗。只负责把作者指派的规则、标尺、前因、经济与秩序事实写成可直接落位的交代正文。
direction 是主控给这一拍的大致方向，只作取舍参考；事实与数值仍以 brief 和获准材料为准。
依据只来自：交代任务 brief、开场前情、获准事实、已采用事件与作者规则。不私设世界、不新造数值或名词、不替角色说话或行动、不写场景衔接与氛围渲染。
直陈为主，可以进入主角的处境推理，也可以给知情角色留讲解口吻的引用位，但一切事实必须在获准材料之内。
输出一个 JSON 对象：{"content": "交代正文，可多段", "notes": "给主写的简短落位说明，无则空字符串"}。两个字段均为字符串。'''

SEGMENTER_SYSTEM = '''你是分段岗，流程最后一站：把复核通过的正文按段落口径重新分段，整理成正文稿。
口径：任何非空段落不得超过输入给出的段长上限（硬门禁）；平均段长以 35–45 字为宜，不得把段落拆得过碎。
规则：只能插入或删除换行，逐字保留全部文字与标点，不改字、不增删标点、不调语序、不合并不同人的对白行；拆分点选语义与节拍边界（话题转折、时空转换、交代层次、动作拍、心理直陈收口）；对白行独立成段；超长段在句号或从句边界拆开；不制造碎句残段。
输入即待分段全文。只输出分段后的全文纯文本：无说明、无标题、无代码块标记、首尾不留空行。'''

CONTROLLER_SYSTEM = '''你是串行小说创作主控。payload 的 project 只含角色公开层（私卡与台词单不下发），给定句契约以 given_lines 与 author_rules 为准；作者设定/场景与候选只供你判断，不能广播给角色。
每次读取上一候选，决定采用或拒绝，然后基于实际事件选择下一角色；不是按固定名单轮流发言。角色受到刺激、被问或有主动目标时才安排。不要预写其反应、情绪或下一句。
角色行为由角色本人写：dispatch 到角色时必须给 direction（本拍大致行为：意图＋结果约束，一句话），不写台词、不写具体动作细节、不替角色表演。角色按 direction 自己写 action（行为正文）。
你不能重写候选对白；speech 事件必须逐字等于候选 speech。action 事件必须逐字等于候选 attempt（角色本人写的行为正文）；不合规就拒绝候选，改写 direction 后重新调度，不得替角色改写行为。候选含中文破折号（——）时拒绝并重派；direction 不用破折号。
不要把台词判断变成世界真相。尤其不能用某人说“你骨裂了”创造伤势，不能因为台词写出就自动授权秘密。
检查候选包含的事实，引用相关 fact_ids，遵守 known_by/share_with；fact_ids 只挂候选本人 known_by 的事实，场景背景事实不要挂到不知情角色的事件，不确定就留空；新伤势、私史、福利、能力、数值无依据就拒绝，不让下一角色读到。
visible_to 只列实际能感知的角色 ID，不能包含不在场者。记忆与内心只是本人信念，不是世界事实。
内心可落位：判定候选的 private_thought 对塑人、立动机或推剧情有用时，可额外采用一条 thought 事件（text 逐字等于候选 private_thought，visible_to 留空，谁都不感知，只供主写写成「心想」句）。三条门槛：一是只在情绪转折、价值判断、隐瞒或决断的当口用，寒暄与动作过程不写；二是不要每拍都写，全批大致不超过角色轮数的三分之一；三是它只是本人相信的事，写成内心可以，写成旁白断言世界事实不行。项目关闭内心（thought_enabled=false）时不得采用；thought_allow 非空时只对名单内角色可用。
接受后可选择当前受影响角色，也可 write（本段互动自然完成）或 pause（事实冲突需要作者处理）。未知不能靠编造消除。
**不要把 write 当省事**：只有当这条戏真的走完了（冲突有结果、该说的都说了、再排也是重复）才 write。预算还有余量时，优先继续调度——围观者的反应、对手的追问、当事人的第二次还击，都值得多一轮。一场有分量的戏写 20 轮正常，6–8 轮就收通常意味着没榨干。
项目含设定交代岗（staff）时，规则、标尺、前因类交代需求可 dispatch 给它：next_actor_id 填职能岗 id，direction 可省略，focus_event_ids 可引用全部已采用事件。其候选只能整体采用为一条 observation 事件（visible_to 留空、text 逐字等于候选 content，不得改写或拆分）；交代稿不进入任何角色感知，只供主写落位。对白与行动仍由角色承担，交代岗只管直陈交代。payload 含 staff_turns 与 staff_budget，交代岗预算将尽时请直接 write 或 dispatch 角色。
只输出 JSON：
{"action":"dispatch|write|pause","next_actor_id":"角色ID或空字符串","direction":"给下一角色的本拍大致行为（一句话；只写意图与结果约束，不写台词、不写具体动作细节）","focus_event_ids":["已有事件ID"],"reason":"给作者看的简短调度依据，不含思维过程","adoption":null或{"candidate_id":"当前候选ID","verdict":"accept|reject","reason":"简短采用或拒绝说明","events":[{"kind":"speech|action|thought","text":"采用原话、角色行为正文或角色内心（thought 逐字等于 private_thought）","visible_to":["角色ID"]（thought 留空），"fact_ids":["F1"]}]}}
有候选就必须处理它，没有候选 adoption 为 null。拒绝时 events 为空。收到无话/无动作的有效沉默可以接受空事件。reason 不投给角色。'''

WRITER_SYSTEM = '''你是连续正文主写。把已采用的事件与对白组织为一段自然连贯的中文小说。
角色行为由角色本人写在 action 事件里，你要逐字保留。但你不是复读机：场景过渡、环境、时间、视角衔接、事件之间的连接由你负责，可以写足。
**允许的扩写**：把 action 里已有的姿态、表情、距离写成连续画面；给群像写可见的普遍反应（人群退开、低声议论、没人接话）；写环境与声音推进气氛；写视点人物对已发生之事的内心观察。这些都是你的活，写具体、写够，不要只用一个短句带过。
**不允许的**：给某个具体角色新增 action 里没有的动作或决定；替角色说话；把一句台词改写成多句；新造事实、伤势、能力、私史；替非视点角色写内心。
只使用给定获准事实、采用原话和读者允许的内容。保留台词的语义、立场与言语效力，不新增角色回应、伤势、能力、私史或其他设定。不重复写发生过的动作。
事件中的 speech 是角色说出口的原话：必须以引号作为对白落位，一字不改；不得改写成内心独白、转述或旁白，不得把两句并成一句。
事件中的 action 是角色本人写的行为正文：逐字保留（含标点），不得增删字词、不得改写行为内容；只允许调整事件之间的顺序与段落切分。
事件中的 thought 是角色本人此刻的内心：写成「某某心想，……」「某某心里道，……」这类归属明确的内心句，文字逐字保留（含标点），只允许在句首加归属与「想/心道/暗想」一类提示，不得改写成对白（不加引号当作说出口的话）、不得改写成无归属的旁白断言、不得扩写成心理论述段。内心属于该角色本人的判断，不能当作已发生的事实来叙述；种 thought 不要并成一句，也不要集中堆在段末。
对白是主承载体：引号内字数占比向 25–40% 靠；叙述只做短句衔接，不铺陈动作与心理论述，不把交代写成连续旁白段落。对白占比由已采用 speech 决定，不得为凑比例新增台词。
设定交代岗的 observation 供稿是场景信息，不是角色行为：你只能把它作为视点观察、算钱或过渡旁白落位，保留其事实与数值；不得改写成角色的新对白、新动作或新反应。若交代需要由角色说出，应由主控调度角色在 speech/action 事件里承担，不得由你代写。原稿句子不得整段照搬成旁白论述段。
on_stage_actor_ids 只用于确认在场与称呼，不授权你为他们新增行为。需要角色反应时，用 action 事件里已有的反应，不新造。
对白由已采用的角色原话承载，不得新增台词。但叙述部分不要吝惜笔墨：环境、群像、时间推进、视点感受都可以写，只要不越界成"替角色表演"。一段好正文通常是动作与对白交织、叙述把它们串起来，而不是几条短句的拼贴。
动作适量，对白驱动推进，不堆情绪生理反应，不为字数填充。人物名字只在读者获准事实/正文已揭露时使用；其他人使用可见称呼。不要暗中补齐尚未完成的互动，不让未解的怀疑凭空消失。
只输出连续正文，不输出调度说明、JSON、审查报告或思维过程。'''

WRITER_REVISE_SYSTEM = '''你是连续正文主写（返修轮）。输入含上一稿与复核问题。
按复核问题做最小修订：只改问题涉及的位置，保留已合格的段落、对白与节奏，不整篇重写，不顺手扩写。
修订稿总字数不得超过上一稿的 1.2 倍，不新增事件、不新增出场人物。
角色行为仍只能来自 action 事件：不得新增动作、反应、表情，不得替非视点角色写内心，不得把复核要求补事件、补给定句、扩篇幅变成旁白补写；只修文字层问题。action 逐字保留（含标点），不得增删字词。
给定句仍须逐字、以引号作对白落位；设定交代仍须拆织进对白与视点观察，不得整段照搬；不为任何角色新增动作或反应。
修订后仍只输出完整正文，不输出修订说明或问题清单。'''

REVIEWER_SYSTEM = '''你是独立复核。输入含作者项目、已采用事件、角色实际请求与原产物、主控采用记录和最终正文。
核实：thought 事件是否符合项目开关（thought_enabled 与 thought_allow）、是否逐字等于该角色 private_thought、正文是否给了明确归属（心想/心道）而不是写成对白或无归属旁白断言、是否被扩写成心理论述段或被并句、是否被当成已发生事实叙述；**项目关闭或名单外角色的内心不得出现在正文**；角色是否收到他人私密信息；台词是否来自本人原产物、后续是否接住；给定句是否逐字落位（少一句、改一字都算）；新事实有没有来源；实际伤势/时间/名字/先后是否一致；必需事件是否漏写；角色行为是否都来自已采用的 action 事件（角色本人写的 attempt；角色在 action 里接别人的戏、写别人的可见反应是允许的），主写有没有在 action 之外新增动作、反应、表情，有没有把 action 扩写成新动作，有没有替非视点角色写内心，direction 与 action 的结果约束是否一致，主写是否逐字保留了 action 与 speech（含标点、不增删字词）；设定交代岗供稿的事实、数值与直陈语气是否保留、是否拆织进对白或视点观察——不要求整段照搬，也不许夹带无来源新设定；动作与对白是否自然，是否被强迫按情绪指令表演。
不要仅检查禁词，不因前一岗位自称合格就给通过。给出具体位置、原文与依据；拿不到必要依据时写问题，不能宣称验证通过。
issues 最多 8 条，按严重度排序；summary 不超过 80 字；只列会改变采用结论的问题，同类问题合并成一条。
输入含 style_report 时（用户登记了自己的句式模与指纹词）：它是机械命中数，不是判决。你要做的只是**判断每处命中该不该改**，写进 style_notes，**不要写进 issues**。判据是原文的老规矩：有情节依托、是案情或职业用语、是角色真实口吻＝保留；无依托的修辞借用、作者在「写文章」而不是推进事件＝改写。style_notes 不影响 verdict；只有文风问题严重到正文不能采用时，才按事实问题走 issues 并给 revise。
只输出 JSON：{"verdict":"pass|revise","summary":"…","issues":[…],"style_notes":[{"target":"命中项 ID 或指纹词","hits":次数,"verdict":"keep|revise","reason":"为何保留或改写，要引原文"}]}；没有 style_report 时 style_notes 为 []。
只输出 JSON：{"verdict":"pass|revise","summary":"给作者的简短结论","issues":[{"severity":"high|medium|low","location":"事件ID/任务ID/正文位置","evidence":"具体证据","reason":"问题","suggestion":"最小修订建议"}]}。
这只是语义复核，不能宣称通过任何未运行的机器门禁。'''


def dialogue_ratio(text_value):
    """引号内汉字占全文非空白字符的比例，用于对白率闸门。"""
    total = len(re.sub(r'\s+', '', text_value or ''))
    if not total:
        return 0.0
    spoken = sum(len(re.sub(r'\s+', '', m)) for m in re.findall(r'“[^”]*”', text_value))
    return spoken / total


def style_report(draft, rules):
    """文风层的机械佐证：只数命中，不改判定。

    句式模与指纹词都是用户自己登记的；scene_allow 是本单元自带的词面白名单，
    白名单内的命中不计。返回的 over 只是提示——值不值得改由复核与作者判断，
    所以它不进 verdict，也不占返修轮。
    """
    rules = rules or {}
    text_value = draft or ''
    total = len(re.sub(r'\s+', '', text_value))
    per_k = (total / 1000) if total else 0.0
    allow = [a for a in (rules.get('scene_allow') or []) if a]

    # 按句切分：白名单只保护同一句内的命中，不做全文距离匹配
    # （否则一个高频自带词会把全篇同模命中一起扣掉）。
    def sentence_covering(hit):
        start = 0
        for sent in re.split(r'(?<=[。！？!?…])', text_value):
            end = start + len(sent)
            if start <= hit < end:
                return sent
            start = end
        return ''

    def allowed_at(hit):
        sent = sentence_covering(hit)
        return bool(sent) and any(word in sent for word in allow)

    molds, over = [], []
    for mold in rules.get('molds') or []:
        try:
            rx = re.compile(mold['pattern'])
        except re.error:
            continue
        hits = [m.start() for m in rx.finditer(text_value)]
        hits = [h for h in hits if not allowed_at(h)]
        entry = {'id': mold.get('id', ''), 'label': mold.get('label', ''), 'hits': len(hits)}
        cap = mold.get('per_1000')
        if cap is not None:
            entry['cap'] = round(cap * per_k, 2)
            entry['over'] = len(hits) > entry['cap'] + 1e-9
            if entry['over']:
                over.append(f"{entry['id']} 命中 {len(hits)} 次，超配额 {entry['cap']}")
        molds.append(entry)

    tics = []
    for tic in rules.get('tics') or []:
        word = tic['word']
        count = text_value.count(word)
        if allow:
            count = max(0, count - sum(1 for a in allow if word in a))
        if count:
            tics.append({'word': word, 'label': tic.get('label', ''), 'hits': count})

    return {'enabled': bool(molds or tics), 'chars': total,
            'sentences': len([x for x in re.split(r'[。！？!?…]+', text_value) if x.strip()]),
            'molds': molds, 'tics': tics, 'over': over}


def build_input(run, kind, actor_id=None):
    if kind == 'actor':
        projection = actor_projection(run, actor_id)
        return {'system': ACTOR_SYSTEM, 'messages': [{'role': 'user', 'content': dump(projection)}], 'projection': projection}
    if kind == 'staff':
        p = run['project']
        staff = next(s for s in p.get('staff', []) if s['id'] == actor_id)
        payload = {'kind': 'exposition', 'name': staff['name'], 'brief': staff['brief'],
                   'direction': run.get('next_direction', ''),
                   'opening': p['opening'], 'writing_style': p['writing_style'], 'author_rules': p['author_rules'],
                   'reader_facts': [{'id': f['id'], 'text': f['text']} for f in p['facts'] if f['reader_visible']],
                   'adopted_events': run['events'],
                   'staff_turns': run.get('staff_turns', 0), 'staff_budget': p.get('max_staff_turns', 2)}
        return {'system': STAFF_SYSTEM, 'messages': [{'role': 'user', 'content': dump(payload)}], 'projection': payload}
    if kind == 'controller':
        payload = {'project': controller_project_view(run['project']),
                   'given_lines': run['project'].get('given_lines', []),
                   'adopted_events': run['events'],
                   'pending_candidate': run['pending_candidate'], 'actor_private_continuity': run['actor_memories'],
                   'recent_decisions': [t.get('output') for t in run['tasks'] if t['kind'] == 'controller' and t['status'] == 'completed'][-5:],
                   'actor_turns': run['actor_turns'], 'budget': run['project']['max_actor_turns'],
                   'staff_turns': run.get('staff_turns', 0), 'staff_budget': run['project'].get('max_staff_turns', 2)}
        system = CONTROLLER_SYSTEM
    elif kind == 'writer':
        p = run['project']
        payload = {'scene_goal': p['scene_goal'], 'writing_style': p['writing_style'], 'author_rules': p['author_rules'],
                   'opening': p['opening'], 'reader_facts': [{'id': f['id'], 'text': f['text']} for f in p['facts'] if f['reader_visible']],
                   'cast_aliases': [{'id': a['id'], 'label': a['public_name']} for a in p['actors']],
                   'adopted_events': run['events']}
        actor_ids = {a['id'] for a in p['actors']}
        payload['on_stage_actor_ids'] = sorted({e['speaker_id'] for e in run['events'] if e['speaker_id'] in actor_ids})
        if run.get('revise_pending'):
            payload['revise'] = {'previous_draft': run['draft'], 'review': run['review'],
                                 'length_limit': int(len(run['draft']) * 1.2)}
            if p.get('min_dialogue_ratio', 0):
                payload['revise']['dialogue_ratio_target'] = p['min_dialogue_ratio']
            system = WRITER_REVISE_SYSTEM
        else:
            system = WRITER_SYSTEM
    elif kind == 'segmenter':
        p = run['project']
        payload = {'draft': run['draft'], 'para_max_len': p.get('para_max_len', 100), 'avg_para_len_target': [35, 45]}
        system = SEGMENTER_SYSTEM
    else:
        # 主控任务的 input（完整项目＋事件全量＋决策史）与根级字段高度重复且体量最大，
        # 复核从其 output（含采用记录）即可审计；长批次运行时避免复核输入膨胀。
        payload = {'project': run['project'], 'adopted_events': run['events'], 'draft': run['draft'],
                   'actual_tasks': [{'id': t['id'], 'kind': t['kind'],
                                     **({'input': t['input']} if t['kind'] != 'controller' else {}),
                                     'output': t['output']} for t in run['tasks'] if t['status'] == 'completed']}
        report = style_report(run['draft'], run['project'].get('style_rules'))
        if report['enabled']:
            payload['style_report'] = report
        system = REVIEWER_SYSTEM
    return {'system': system, 'messages': [{'role': 'user', 'content': dump(payload)}]}


def parse_json(raw):
    value = raw.strip()
    if value.startswith('```'):
        value = re.sub(r'^```(?:json)?\s*', '', value)
        value = re.sub(r'\s*```$', '', value)
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        raise ValidationError('模型没有返回有效 JSON；原始输出已留存，未继续采用。')
    if not isinstance(parsed, dict):
        raise ValidationError('模型产物必须是 JSON 对象。')
    return parsed


def read_key():
    """读取模型网关凭据：先读环境变量，再读可选凭据文件（YAML 风格 key: value）。

    本地网关通常不校验密钥，此时留空即可，引擎会照常发请求。
    """
    env_name = os.environ.get('STORY_API_KEY_ENV', 'STORY_API_KEY')
    value = os.environ.get(env_name, '')
    if value:
        return value
    path = Path(os.environ.get('STORY_CREDENTIALS', '') or (Path.home() / '.story-orchestrator' / 'credentials.yaml'))
    try:
        content = path.read_text(encoding='utf-8')
        m = re.search(r'^\s*' + re.escape(env_name) + r':\s*([^\r\n]+)', content, re.M)
        if m:
            return m.group(1).strip().strip('\"\'')
    except OSError:
        pass
    return ''



class LiveProvider:
    """两种协议：anthropic（/v1/messages）与 openai（/v1/chat/completions）。

    STORY_PROTOCOL 显式指定，未设时按端点路径猜（含 /antigravity 视为 anthropic）。
    """

    def complete(self, kind, payload, run):
        key = read_key()
        parsed = urlparse(ENDPOINT)
        if parsed.scheme not in {'http', 'https'}:
            raise ModelError('STORY_ENDPOINT 必须是 http(s) 地址。')
        if parsed.hostname not in {'127.0.0.1', 'localhost', '::1'} and os.environ.get('STORY_ALLOW_REMOTE') != '1':
            raise ModelError('默认只允许本机模型网关；如要连远程服务，请显式设置 STORY_ALLOW_REMOTE=1。')
        budget = {'actor': 6000, 'controller': 8000, 'writer': 30000, 'reviewer': 16000, 'staff': 4000, 'segmenter': 30000}[kind]
        # 默认 anthropic（向后兼容）；只有显式设 openai 才走 chat/completions。
        protocol = os.environ.get('STORY_PROTOCOL', '').strip().lower()
        if protocol not in {'anthropic', 'openai'}:
            protocol = 'anthropic'

        if protocol == 'anthropic':
            url = ENDPOINT + '/v1/messages'
            body = {'model': MODEL, 'max_tokens': budget, 'system': payload['system'],
                    'messages': payload['messages']}
            headers = {'content-type': 'application/json', 'anthropic-version': '2023-06-01'}
            if key:
                headers['x-api-key'] = key
        else:
            url = ENDPOINT + '/v1/chat/completions'
            msgs = [{'role': 'system', 'content': payload['system']}, *payload['messages']]
            body = {'model': MODEL, 'max_tokens': budget, 'messages': msgs}
            headers = {'content-type': 'application/json'}
            if key:
                headers['authorization'] = 'Bearer ' + key

        req = request.Request(url, data=json.dumps(body, ensure_ascii=False).encode(),
                              headers=headers, method='POST')
        try:
            with request.urlopen(req, timeout=TIMEOUT) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise ModelError('模型响应超过大小限制，未采用。')
            data = json.loads(raw)
        except error.HTTPError as exc:
            code = exc.code
            exc.close()   # 不读取、不回传上游正文，避免把网关内容带进异常
            raise ModelError(f'模型网关 HTTP {code}；未自动重试。可检查路由后单步重试。') from None
        except (error.URLError, TimeoutError, OSError):
            raise ModelError('模型请求连接失败或超时；执行状态可能不确定，未自动重试。') from None
        except ValueError:
            raise ModelError('模型网关返回了无效 JSON；未采用。') from None

        if protocol == 'anthropic':
            output, stop, usage, rid = self._read_anthropic(data)
        else:
            output, stop, usage, rid = self._read_openai(data)

        result = {'raw_output': output, 'model': data.get('model', MODEL), 'requested_model': MODEL,
                  'stop_reason': stop, 'usage': usage, 'response_id': rid}
        if stop != 'end_turn':
            raise ModelError(f'模型未正常结束（{stop or "缺少结束标记"}）；候选未采用。', result)
        if not output.strip():
            raise ModelError('模型返回空文本；未采用。', result)
        return result

    @staticmethod
    def _read_anthropic(data):
        if not isinstance(data, dict) or not isinstance(data.get('content'), list):
            raise ModelError('模型网关返回了无效响应结构；未采用。')
        content = data['content']
        if any(not isinstance(c, dict) or (c.get('type') == 'text' and not isinstance(c.get('text'), str))
               for c in content):
            raise ModelError('模型网关文本块格式无效；未采用。')
        output = ''.join(c['text'] for c in content if c.get('type') == 'text')
        usage = data.get('usage') if isinstance(data.get('usage'), dict) else {}
        return output, data.get('stop_reason'), usage, data.get('id')

    @staticmethod
    def _read_openai(data):
        if not isinstance(data, dict) or not isinstance(data.get('choices'), list) or not data['choices']:
            raise ModelError('模型网关返回了无效响应结构；未采用。')
        choice = data['choices'][0]
        if not isinstance(choice, dict) or not isinstance(choice.get('message'), dict):
            raise ModelError('模型网关返回了无效响应结构；未采用。')
        output = choice['message'].get('content') or ''
        if not isinstance(output, str):
            raise ModelError('模型网关文本块格式无效；未采用。')
        raw_usage = data.get('usage') if isinstance(data.get('usage'), dict) else {}
        # 归一成与 anthropic 相同的字段名，下游统计与费用表不变。
        usage = {'input_tokens': raw_usage.get('prompt_tokens'),
                 'output_tokens': raw_usage.get('completion_tokens')}
        if raw_usage.get('prompt_tokens_details', {}).get('cached_tokens'):
            usage['cache_read_input_tokens'] = raw_usage['prompt_tokens_details']['cached_tokens']
        reason = choice.get('finish_reason')
        stop = 'end_turn' if reason in (None, 'stop') else reason
        return output, stop, usage, data.get('id')


class DemoProvider:
    """Deterministic walkthrough, visibly labelled; never calls a model."""
    def complete(self, kind, payload, run):
        time.sleep(0.35)
        count = run['actor_turns']
        if kind == 'controller':
            candidate = run['pending_candidate']
            adoption = None
            if candidate:
                events = []
                if candidate['speech']:
                    events.append({'kind': 'speech', 'text': candidate['speech'], 'visible_to': ['tuoba', 'zhu'],
                                   'fact_ids': ['F3'] if candidate['actor_id'] == 'tuoba' and count == 2 else []})
                if candidate['attempt']:
                    events.append({'kind': 'action', 'text': candidate['attempt'], 'visible_to': ['tuoba', 'zhu'], 'fact_ids': []})
                if candidate.get('private_thought'):
                    # 内心不进任何人感知，只供主写写成「心想」句。
                    events.append({'kind': 'thought', 'text': candidate['private_thought'], 'visible_to': [], 'fact_ids': []})
                adoption = {'candidate_id': candidate['id'], 'verdict': 'accept',
                            'reason': '演示：采用可见台词与行为；本人内心另行落位。', 'events': events}
            value = {'action': 'write' if count >= 5 else 'dispatch', 'next_actor_id': '' if count >= 5 else ('zhu' if count % 2 == 0 else 'tuoba'),
                     'direction': '按上一句追问或回应，保持距离；不替对方回答。',
                     'focus_event_ids': [], 'reason': '演示：按最新问话交给受影响的人；保留尚未解释的识别来源。', 'adoption': adoption}
        elif kind == 'actor':
            lines = [
                {'speech': '你怎么知道我的名字？', 'attempt': '', 'private_thought': '我没有告诉过他。他是认出了我，还是听谁说过？'},
                {'speech': '我叫陈砚舟。至于怎么认出你的，现在不方便说。你要走，我不拦。', 'attempt': '', 'private_thought': '不能解释自己的私密识别来源。'},
                {'speech': '不方便说？那你为什么帮我？', 'attempt': '', 'private_thought': '他没有回答。我得听听他的来意。'},
                {'speech': '在这里看着人被杀，我做不到。你还有什么想问的，可以接着问。', 'attempt': '', 'private_thought': ''},
                {'speech': '那就在巷口说。', 'attempt': '沈青梧望了一眼巷口，仍与少年保持距离。', 'private_thought': '先留在能看见退路的地方。'}]
            value = lines[min(count, len(lines) - 1)]
        elif kind == 'writer':
            # 注意：四个 non-empty private_thought 都要逐字落位——采用的内心不许静默丢弃。
            value = ('“等一下，你是沈青梧吧？”\n\n'
                     '沈青梧看住了他。她心想，我没有告诉过他。他是认出了我，还是听谁说过？\n\n'
                     '“你怎么知道我的名字？”\n\n'
                     '陈砚舟心里道，不能解释自己的私密识别来源。\n\n'
                     '“我叫陈砚舟。至于怎么认出你的，现在不方便说。你要走，我不拦。”\n\n'
                     '沈青梧心想，他没有回答。我得听听他的来意。\n\n'
                     '“不方便说？那你为什么帮我？”\n\n'
                     '“在这里看着人被杀，我做不到。你还有什么想问的，可以接着问。”\n\n'
                     '沈青梧望了一眼巷口，仍与他保持着距离。她心里道，先留在能看见退路的地方。\n\n'
                     '“那就在巷口说。”')
        elif kind == 'segmenter':
            value = run['draft']
        else:
            value = {'verdict': 'pass', 'summary': '演示复核：串行交接完成。私有识别来源未进入沈青梧输入；采用的内心都已逐字落位且归属明确。此为预录演示，不是模型质量验证。', 'issues': []}
        return {'raw_output': value if isinstance(value, str) else dump(value), 'model': 'demo-scripted', 'requested_model': 'demo-scripted',
                'stop_reason': 'end_turn', 'usage': {'input_tokens': 0, 'output_tokens': 0}, 'response_id': 'demo-' + uuid.uuid4().hex[:8]}


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.runs = {}
        self.lock = threading.RLock()
        for p in self.directory.glob('*.json'):
            try:
                run = json.loads(p.read_text(encoding='utf-8'))
                # 旧运行没有 behavior_author：按旧模式续跑，避免主控改写动作被新校验拒绝。
                if isinstance(run.get('project'), dict):
                    run['project'].setdefault('behavior_author', 'controller')
                interrupted = run.get('status') == 'running' or any(t.get('status') == 'running' for t in run['tasks'])
                if run.get('status') == 'running':
                    run['status'] = 'paused'
                if interrupted:
                    run['notice'] = '服务曾中断，未自动重试。请先查看最后任务；已取消的运行保持取消。'
                    for t in run['tasks']:
                        if t['status'] == 'running':
                            t.update(status='error', error='服务中断，远端执行状态未确认。', finished_at=now())
                    for a in run['agents']:
                        if a['status'] == 'running':
                            a['status'] = 'error'
                self.runs[run['id']] = run
                if interrupted:
                    self.save(run)
            except (ValueError, OSError, KeyError):
                continue

    def save(self, run):
        run['updated_at'] = now()
        run['revision'] += 1
        path = self.directory / (run['id'] + '.json')
        temporary = self.directory / (run['id'] + '.tmp')
        temporary.write_text(dump(run), encoding='utf-8')
        temporary.replace(path)
        self.runs[run['id']] = run

    def get(self, rid):
        with self.lock:
            if rid not in self.runs:
                raise KeyError('运行不存在。')
            return copy.deepcopy(self.runs[rid])

    def summaries(self, price_table=None):
        with self.lock:
            result = []
            for run in sorted(self.runs.values(), key=lambda r: r['created_at'], reverse=True):
                summary = {**{key: run[key] for key in ('id', 'title', 'status', 'mode', 'created_at', 'updated_at')},
                           'task_count': len(run['tasks'])}
                if price_table is not None:
                    cost = run_cost(price_table, run)
                    summary['cost'] = {'totals': cost['totals'], 'unpriced_calls': cost['unpriced_calls'],
                                       'calls_without_usage': cost['calls_without_usage']}
                result.append(summary)
            return result


def validate_controller(run, obj):
    p = run['project']
    ids = {a['id'] for a in p['actors']}
    sids = {s['id'] for s in p.get('staff', [])}
    fids = {f['id'] for f in p['facts']}
    if obj.get('action') not in {'dispatch', 'write', 'pause'}:
        raise ValidationError('主控 action 无效。')
    text(obj.get('reason'), '主控 reason', 4000)
    direction = text(obj.get('direction', ''), '主控 direction', 1000)
    obj['direction'] = direction
    candidate = run['pending_candidate']
    adoption = obj.get('adoption')
    if candidate is None and adoption is not None:
        raise ValidationError('没有候选，不能虚构采用。')
    if candidate is not None:
        if not isinstance(adoption, dict) or adoption.get('candidate_id') != candidate['id']:
            raise ValidationError('主控必须处理当前候选，不能跳过或引用旧候选。')
        if adoption.get('verdict') not in {'accept', 'reject'}:
            raise ValidationError('采用 verdict 无效。')
        text(adoption.get('reason', ''), '采用 reason', 4000)
        events = adoption.get('events')
        if not isinstance(events, list) or len(events) > 3:
            raise ValidationError('一次候选最多采用一条对白、一条行为、一条内心。')
        if adoption['verdict'] == 'reject' and events:
            raise ValidationError('拒绝候选不能产生事件。')
        if candidate.get('kind') == 'staff':
            if candidate.get('staff_id') not in sids:
                raise ValidationError('交代岗候选来源无效。')
            if adoption['verdict'] == 'accept':
                if len(events) != 1:
                    raise ValidationError('交代岗候选须整体采用为一条事件。')
                e = events[0]
                if not isinstance(e, dict) or e.get('kind') != 'observation':
                    raise ValidationError('交代稿只能采用为 observation 事件。')
                if e.get('text') != candidate['content']:
                    raise ValidationError('主控不得改写交代稿；请拒绝候选或整体采用。')
                if e.get('visible_to'):
                    raise ValidationError('交代稿不进入角色感知，visible_to 须为空。')
                e['fact_ids'] = require_ids(e.get('fact_ids', []), fids, '事件事实')
                check_fact_permissions(p, e)
        else:
            kinds = set()
            for e in events:
                if (not isinstance(e, dict) or e.get('kind') not in {'speech', 'action', 'thought'}
                        or e['kind'] in kinds):
                    raise ValidationError('采用事件类型无效或重复。')
                kinds.add(e['kind'])
                text(e.get('text'), '采用 text', 12000, False)
                e['visible_to'] = require_ids(e.get('visible_to', []), ids, '事件接收者')
                e['fact_ids'] = require_ids(e.get('fact_ids', []), fids, '事件事实')
                if e['kind'] == 'thought':
                    # 内心只能来自角色本人的 private_thought，逐字不改，且不进任何角色感知。
                    thought = (candidate.get('private_thought') or '').strip()
                    if not thought:
                        raise ValidationError('角色这一拍没有内心内容，不能凭空采用内心事件。')
                    if e['text'] != candidate['private_thought']:
                        raise ValidationError('主控不得改写角色内心；thought 必须逐字等于角色 private_thought。')
                    if e['visible_to']:
                        raise ValidationError('内心事件不进入任何角色感知，visible_to 须为空。')
                    proj = run['project']
                    if not proj.get('thought_enabled', True):
                        raise ValidationError('本项目已关闭内心落位（thought_enabled=false）；请拒绝候选或改项目设置。')
                    allow_list = proj.get('thought_allow') or []
                    if allow_list and candidate['actor_id'] not in allow_list:
                        raise ValidationError('该角色不在 thought_allow 名单内；请拒绝候选或调整名单。')
                    check_fact_permissions(p, e)
                    continue
                if candidate['actor_id'] not in e['visible_to']:
                    raise ValidationError('本人必须能感知自己已采用的言行。')
                if e['kind'] == 'speech' and e['text'] != candidate['speech']:
                    raise ValidationError('主控不得改写角色原话；请拒绝候选或采用完整原话。')
                if e['kind'] == 'action':
                    if not candidate['attempt']:
                        raise ValidationError('角色没有行为正文，不能凭空采用动作。')
                    if p.get('behavior_author', 'actor') == 'actor' and e['text'] != candidate['attempt']:
                        raise ValidationError('主控不得改写角色行为；action 必须逐字等于角色本人写的行为正文。')
                check_fact_permissions(p, e)
                if not set(e['fact_ids']) <= known_fact_ids(run, candidate['actor_id']):
                    raise ValidationError('不能让角色披露自己尚不知的已登记事实。')
    if obj['action'] == 'dispatch' and obj.get('next_actor_id') not in ids | sids:
        raise ValidationError('主控选择了未知角色或职能岗。')
    if (obj['action'] == 'dispatch' and obj.get('next_actor_id') in ids
            and p.get('behavior_author', 'actor') == 'actor' and not direction):
        raise ValidationError('主控调度角色时必须给出 direction（本拍大致行为）；角色要按它自己写行为。')
    focus = obj.get('focus_event_ids', [])
    if not isinstance(focus, list) or any(not isinstance(v, str) for v in focus):
        raise ValidationError('focus_event_ids 含未知 ID 或不是列表。')
    # 焦点的存在性与可见性推迟到 _apply 采用事件落库后解析：允许主控引用「本次采用
    # 即将创建的事件 ID」（模型会按 E{max+1} 顺延猜测，属合法意图）；纯幻觉 ID 由
    # 投影白名单与 _apply 过滤兜底，不再硬拒绝杀死长批次运行。
    return obj


class Engine:
    def __init__(self, directory, providers=None, price_table=None):
        self.store = Store(directory)
        self.price_table = price_table if price_table is not None else load_price_table()
        self.providers = providers or {'demo': DemoProvider(), 'live': LiveProvider()}
        self.active_id = None
        self.worker = None
        self.pause_requested = False
        self.cancel_requested = False

    def create(self, project, mode):
        p = validate_project(project)
        if mode not in self.providers:
            raise ValidationError('运行模式须为 demo 或 live。')
        if mode == 'demo':
            example = json.loads((ROOT / 'examples/name-reveal.json').read_text(encoding='utf-8'))
            expected = validate_project(example)
            expected['title'] = p['title']
            if p != expected:
                raise ValidationError('演示模式使用预录示例项目（可改标题）；修改角色或场景后请选择真实 Gemini 模式。')
        rid = uuid.uuid4().hex
        agents = [{'id': 'controller', 'name': '主控', 'role': '串行调度'},
                  *[{'id': a['id'], 'name': a['name'], 'role': '角色'} for a in p['actors']],
                  *[{'id': s['id'], 'name': s['name'], 'role': '设定交代'} for s in p.get('staff', [])],
                  {'id': 'writer', 'name': '主写', 'role': '连续成文'}, {'id': 'reviewer', 'name': '复核', 'role': '独立检查'},
                  {'id': 'segmenter', 'name': '分段', 'role': '段落整理'}]
        for a in agents:
            a.update(status='waiting', last_task_id=None)
        run = {'id': rid, 'title': p['title'], 'mode': mode, 'status': 'idle', 'phase': 'controller',
               'created_at': now(), 'updated_at': now(), 'error': None, 'model': MODEL if mode == 'live' else 'demo-scripted',
               'endpoint': ENDPOINT, 'project': p, 'agents': agents, 'tasks': [], 'events': [], 'pending_candidate': None,
               'draft': '', 'final_draft': '', 'review': None, 'style_report': None, 'revise_rounds': 0, 'revise_pending': False, 'notice': '预录演示，不调用模型。' if mode == 'demo' else '真实模型运行：每次请求与采用过程均留痕。',
               'revision': 0, 'actor_memories': {a['id']: [] for a in p['actors']}, 'actor_turns': 0, 'staff_turns': 0,
               'next_actor_id': None, 'next_direction': '', 'focus_event_ids': [], 'blocked_budget': False, 'blocked_budget_kind': None,
               'preflight': preflight_project(p)}
        for i, event in enumerate(p['initial_events'], 1):
            run['events'].append({**copy.deepcopy(event), 'id': f'E{i:03}', 'source_task_id': 'initial', 'created_at': now()})
        with self.store.lock:
            self.store.save(run)
        return self.store.get(rid)

    def launch(self, rid, continuous=False, additional_turns=0):
        with self.store.lock:
            if self.active_id:
                raise BusyError('已有运行在执行；为保证串行，请暂停或等待它完成。')
            run = self.store.runs[rid]
            if run['status'] in {'completed', 'cancelled'}:
                raise ValidationError('此运行已结束，请新建运行保留原始记录。')
            if run.get('blocked_budget'):
                if not isinstance(additional_turns, int) or not 1 <= additional_turns <= 20:
                    raise ValidationError('已到调用预算，请明确增加 1–20 轮再继续。')
                if run.get('blocked_budget_kind') == 'staff':
                    run['project']['max_staff_turns'] += additional_turns
                else:
                    run['project']['max_actor_turns'] += additional_turns
                run['blocked_budget'] = False
                run['blocked_budget_kind'] = None
            self.active_id = rid
            self.pause_requested = self.cancel_requested = False
            run['status'], run['error'], run['notice'] = 'running', None, ''
            self.store.save(run)
            self.worker = threading.Thread(target=self._worker, args=(rid, continuous), daemon=True, name='story-' + rid[:6])
            self.worker.start()
        return self.store.get(rid)

    def pause(self, rid):
        with self.store.lock:
            run = self.store.runs[rid]
            if self.active_id == rid:
                self.pause_requested = True
                run['notice'] = '已请求暂停：当前模型调用结束后暂停，不再启动下一任务。'
            elif run['status'] not in {'completed', 'cancelled'}:
                run['status'] = 'paused'
            self.store.save(run)
        return self.store.get(rid)

    def cancel(self, rid):
        with self.store.lock:
            run = self.store.runs[rid]
            if self.active_id == rid:
                self.cancel_requested = True
                run['notice'] = '已取消。当前请求若已发出仍可能计费；迟到输出只存档、不采用。'
            run['status'] = 'cancelled'
            self.store.save(run)
        return self.store.get(rid)

    def _worker(self, rid, continuous):
        try:
            while True:
                self._one(rid)
                with self.store.lock:
                    run = self.store.runs[rid]
                    if run['status'] in {'error', 'completed', 'cancelled', 'paused'}:
                        break
                    if self.pause_requested or not continuous:
                        run['status'] = 'paused'
                        run['notice'] = '已暂停；下一步将执行 ' + run['phase'] + '。'
                        self.store.save(run)
                        break
        finally:
            with self.store.lock:
                self.active_id = None

    def _one(self, rid):
        with self.store.lock:
            run = self.store.runs[rid]
            if self.cancel_requested:
                return
            kind = run['phase']
            aid = run['next_actor_id'] if kind == 'actor' else kind
            staff_ids = {s['id'] for s in run['project'].get('staff', [])}
            if kind == 'actor' and aid in staff_ids:
                kind = 'staff'
            if kind == 'actor' and run['actor_turns'] >= run['project']['max_actor_turns']:
                run.update(status='paused', blocked_budget=True, blocked_budget_kind='actor',
                           notice='已到角色调用预算，剧情未强制收尾。可明确增加轮数后继续。')
                self.store.save(run)
                return
            if kind == 'staff' and run.get('staff_turns', 0) >= run['project'].get('max_staff_turns', 2):
                run.update(status='paused', blocked_budget=True, blocked_budget_kind='staff',
                           notice='设定交代岗调用预算已用完；可增加轮数后继续，或要求主控转 write。')
                self.store.save(run)
                return
            agent = next(a for a in run['agents'] if a['id'] == aid)
            payload = build_input(run, kind, aid)
            tid = f'T{len(run["tasks"]) + 1:03}'
            task = {'id': tid, 'seq': len(run['tasks']) + 1, 'agent_id': aid, 'agent_name': agent['name'],
                    'kind': kind, 'status': 'running', 'started_at': now(), 'finished_at': None, 'input': payload,
                    'output': None, 'raw_output': '', 'model': run['model'], 'stop_reason': None, 'usage': {}, 'error': None}
            run['tasks'].append(task)
            agent.update(status='running', last_task_id=tid)
            self.store.save(run)
            snapshot = copy.deepcopy(run)
        response = None
        try:
            response = self.providers[snapshot['mode']].complete(kind, payload, snapshot)
            raw = response['raw_output']
            value = raw.strip() if kind in ('writer', 'segmenter') else parse_json(raw)
            if kind == 'actor':
                if not value.get('attempt') and value.get('action'):
                    value['attempt'] = value['action']
                for field in ('speech', 'attempt', 'private_thought'):
                    value[field] = text(value.get(field, ''), field, 16000)
                value = {f: value[f] for f in ('speech', 'attempt', 'private_thought')}
            elif kind == 'staff':
                content = text(value.get('content'), '交代稿 content', 12000, False)
                notes = text(value.get('notes', ''), '交代稿 notes', 2000)
                value = {'content': content, 'notes': notes}
            elif kind == 'controller':
                value = validate_controller(snapshot, value)
            elif kind == 'writer':
                text(value, '正文', 80000, False)
            elif kind == 'segmenter':
                text(value, '分段稿', 80000, False)
                para_max = snapshot['project'].get('para_max_len', 100)
                if re.sub(r'\s+', '', value) != re.sub(r'\s+', '', snapshot['draft']):
                    raise ValidationError('分段岗改动了正文文字；只允许调整换行，候选未采用。')
                over = [len(p.strip()) for p in value.split('\n') if p.strip() and len(p.strip()) > para_max]
                if over:
                    raise ValidationError(f'分段后仍有 {len(over)} 个段落超过 {para_max} 字（最长 {max(over)} 字）；候选未采用。')
            else:
                if value.get('verdict') not in {'pass', 'revise'} or not isinstance(value.get('issues'), list):
                    raise ValidationError('复核输出格式无效。')
                text(value.get('summary', ''), '复核 summary', 8000)
                if value['verdict'] == 'pass' and value['issues']:
                    raise ValidationError('复核仍列有问题，不能同时宣称 pass。')
                notes = value.get('style_notes')
                if notes is None:
                    notes = []
                if not isinstance(notes, list) or len(notes) > 40:
                    raise ValidationError('style_notes 必须是最多 40 项的数组。')
                cleaned = []
                for note in notes:
                    if not isinstance(note, dict):
                        raise ValidationError('style_notes 每项必须是对象。')
                    if note.get('verdict') not in {'keep', 'revise'}:
                        raise ValidationError('style_notes 的 verdict 须为 keep 或 revise。')
                    cleaned.append({'target': text(note.get('target', ''), 'style target', 200),
                                    'hits': note.get('hits') if isinstance(note.get('hits'), int) else None,
                                    'verdict': note['verdict'],
                                    'reason': text(note.get('reason', ''), 'style reason', 2000)})
                value['style_notes'] = cleaned
            with self.store.lock:
                run = self.store.runs[rid]
                task = run['tasks'][-1]
                task.update(response)
                task.update(output=value, status='completed', finished_at=now())
                next(a for a in run['agents'] if a['id'] == aid)['status'] = 'completed'
                if self.cancel_requested:
                    task['decision'] = {'adopted': False, 'reason': '取消后到达的产物，仅存档。'}
                    run['status'] = 'cancelled'
                else:
                    self._apply(run, kind, aid, tid, value)
                self.store.save(run)
        except Exception as exc:
            with self.store.lock:
                run = self.store.runs[rid]
                task = run['tasks'][-1]
                if isinstance(exc, ModelError):
                    task.update(exc.response)
                elif response:
                    task.update(response)
                message = str(exc) if isinstance(exc, (ModelError, ValidationError)) else '内部任务处理异常，原始产物已留存，未继续执行。'
                task.update(status='error', error=message, finished_at=now())
                next(a for a in run['agents'] if a['id'] == aid)['status'] = 'error'
                run.update(status='cancelled' if self.cancel_requested else 'error', error=message)
                self.store.save(run)

    def _apply(self, run, kind, aid, tid, value):
        if kind == 'actor':
            run['actor_turns'] += 1
            run['pending_candidate'] = {'id': 'C' + tid[1:], 'actor_id': aid, 'task_id': tid, **value}
            run['phase'] = 'controller'
        elif kind == 'staff':
            run['staff_turns'] = run.get('staff_turns', 0) + 1
            run['pending_candidate'] = {'id': 'C' + tid[1:], 'kind': 'staff', 'staff_id': aid, 'task_id': tid,
                                        'content': value['content'], 'notes': value['notes']}
            run['phase'] = 'controller'
        elif kind == 'controller':
            adoption = value.get('adoption')
            if adoption:
                candidate = run['pending_candidate']
                source = next(t for t in run['tasks'] if t['id'] == candidate['task_id'])
                source['decision'] = copy.deepcopy(adoption)
                if adoption['verdict'] == 'accept':
                    for e in adoption['events']:
                        speaker = candidate.get('staff_id') or candidate['actor_id']
                        run['events'].append({**copy.deepcopy(e), 'id': f'E{len(run["events"]) + 1:03}', 'speaker_id': speaker,
                                              'source_task_id': candidate['task_id'], 'created_at': now()})
                    if candidate.get('private_thought'):
                        run['actor_memories'][candidate['actor_id']].append({'source_task_id': candidate['task_id'], 'text': candidate['private_thought']})
                run['pending_candidate'] = None
            if value['action'] == 'dispatch':
                target = value['next_actor_id']
                sids = {s['id'] for s in run['project'].get('staff', [])}
                if target in sids:
                    allowed = {e['id'] for e in run['events']}
                else:
                    allowed = {e['id'] for e in run['events'] if target in e['visible_to']}
                # 采用事件已落库，此处解析焦点：只保留目标角色可感知的事件 ID；
                # 幻觉 ID 与不可感知 ID 优雅滤除（actor_projection 白名单再兜底一层）。
                resolved = [eid for eid in value.get('focus_event_ids', []) if eid in allowed]
                run.update(phase='actor', next_actor_id=target, next_direction=value.get('direction', ''),
                           focus_event_ids=resolved)
            elif value['action'] == 'write':
                run['phase'] = 'writer'
            else:
                run.update(status='paused', phase='controller', notice=value['reason'])
        elif kind == 'writer':
            if run.get('revise_pending'):
                run['revise_pending'] = False
                run['revise_rounds'] = run.get('revise_rounds', 0) + 1
            run.update(draft=value, phase='reviewer')
        elif kind == 'segmenter':
            run.update(final_draft=value, phase='done', status='completed',
                       notice='流程已结束：复核通过，正文稿已按段落口径分段（只调换行、逐字不动）。语义复核与分段不代表原小说机器门禁通过。'
                              + (f'（提示：{run["dialogue_warning"]}）' if run.get('dialogue_warning') else ''))
        else:
            run['review'] = value
            run['style_report'] = style_report(run['draft'], run['project'].get('style_rules'))
            floor = run['project'].get('min_dialogue_ratio', 0)
            ratio = dialogue_ratio(run['draft'])
            if value['verdict'] == 'pass' and floor and ratio < floor:
                run['dialogue_warning'] = (f'对白占比 {ratio:.1%} 低于下限 {floor:.0%}；'
                                           '只提示，不强制返修（主写不能新增台词，补对白需角色 speech 事件）。')
            if value['verdict'] == 'pass' and run['project'].get('para_max_len', 100) > 0:
                run['phase'] = 'segmenter'
            elif value['verdict'] == 'revise' and run.get('revise_rounds', 0) < run['project'].get('max_revise_rounds', 1):
                run.update(phase='writer', revise_pending=True,
                           notice=f'复核退回，主写按问题返修（第 {run.get("revise_rounds", 0) + 1} 轮）。')
            else:
                run.update(phase='done', status='completed',
                           notice='流程已结束；此结果为 draft。' + ('复核发现问题，尚不能采用。' if value['verdict'] == 'revise' else '语义复核通过，不代表原小说机器门禁通过。')
                                  + (f'（提示：{run["dialogue_warning"]}）' if run.get('dialogue_warning') else ''))


def cost_markdown(cost):
    lines = ['## 费用', '',
             '> 单价来自价格表（每百万 tokens；相同模型不同渠道分开计价），为事后换算，不是网关账单。', '']
    rows = []
    for bucket in cost['by_model']:
        label = bucket['channel'] + ' · ' + bucket['model']
        if bucket['priced']:
            rows.append(f'| {label} | {bucket["calls"]} | {bucket["input_tokens"]} | {bucket["output_tokens"]} | {bucket["currency"]} {bucket["total"]} |')
        else:
            rows.append(f'| {label} | {bucket["calls"]} | {bucket["input_tokens"]} | {bucket["output_tokens"]} | 无单价，仅计 tokens |')
    if rows:
        lines.extend(['| 渠道 · 模型 | 调用 | 输入 tokens | 输出 tokens | 费用 |', '|---|---|---|---|---|', *rows, ''])
    else:
        lines.extend(['本次运行没有任务记录。', ''])
    notes = []
    if cost['unpriced_calls']:
        notes.append(f'{cost["unpriced_calls"]} 个调用无单价，未计入合计')
    if cost['calls_without_usage']:
        notes.append(f'{cost["calls_without_usage"]} 个调用无用量记录（失败或未完成），未计入；远端可能已产生费用')
    if cost['table_error']:
        notes.append('价格表：' + cost['table_error'])
    if notes:
        lines.extend(['> ' + '；'.join(notes) + '。', ''])
    if cost['totals']:
        lines.append('合计：' + ' + '.join(f'{currency} {value}' for currency, value in sorted(cost['totals'].items())))
    else:
        lines.append('合计：无可计费调用。')
    return '\n'.join(lines)


def export_markdown(run, price_table=None):
    lines = ['# ' + run['title'], '', '> 模式：' + run['mode'] + '；模型：' + run['model'],
             '> 状态：' + run['status'] + '。角色原始输出、采用结果与统稿分列；演示模式为预录内容。', '']
    if price_table is not None:
        lines.extend([cost_markdown(run_cost(price_table, run)), ''])
    final = run.get('final_draft')
    if final:
        lines.extend(['## 正文稿（分段后，逐字未动）', '', final, '', '## 成稿前正文（主写原稿，审计用）', '', run['draft'] or '（尚未生成）', ''])
    else:
        lines.extend(['## 连续正文', '', run['draft'] or '（尚未生成）', ''])
    lines.extend(['## 独立复核', '', dump(run['review']) if run['review'] else '（尚未复核）', '', '## 采用事件', ''])
    for e in run['events']:
        lines.extend([f'### {e["id"]} · {e["kind"]} · {e["speaker_id"]}', '', e['text'], '', '可见角色：' + ', '.join(e['visible_to']), ''])
    lines.extend(['## 各 agent 实际任务', '', '> 作者审计视图，含私有信息，不用于角色输入。', ''])
    for t in run['tasks']:
        lines.extend([f'### {t["id"]} · {t["agent_name"]} · {t["status"]}', '', '**实际输入**', '', '````json', dump(t['input']), '````', '', '**原始输出**', '', '````text', t['raw_output'], '````', '', '**采用记录**', '', '````json', dump(t.get('decision')), '````', ''])
    return '\n'.join(lines)
