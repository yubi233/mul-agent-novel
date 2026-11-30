#!/usr/bin/env python3
"""Export an allowlisted public replay, not a copy of the private run log.

    python3 tools/export_demos.py --runs workbench/data/runs --out site/data/demos

Use --legacy to reuse sanitized historical metadata when the original runs are
not available. This input can never authorize publication of manuscript text.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Running `python3 tools/export_demos.py` otherwise starts with tools/ on sys.path.
if __package__ in (None, ''):
    sys.path.insert(0, str(ROOT))
from workbench.approval import approved_artifact

SCHEMA_VERSION = 2
# Full run IDs and reviewed display labels. Add a record here deliberately;
# a successful review makes a draft deliverable, not automatically public.
PICK = {
    # 当前门禁工作流产出的真实批准稿（有版本链、哈希与逐句证据）。
    'bb3d6279b5504f5a9b0adf0add77705a': '火影试验场 · N03-B1（桥成之后）',
    # 斗罗样本（gemini-3.8-flash，版本门禁之前）：留当时的正文与复核结论，
    # 按结论如实标注，不参与「已批准」。
    '345551600b544001b1535ae08aca723f': '斗罗奶龙 · B1（历史样本 · 通过）',
    '9dfb77d950f04cc2989d30dd98a04f58': '斗罗奶龙 · B1 v2（历史样本 · 退回）',
    '5aa5d39df0f144b5a01b4e8eae36986d': '斗罗奶龙 · B2–B4 连写（历史样本 · 退回）',
    # 一碗凉粉首跑：有完整主写与复核链，结论是退回（主写替角色加了剖腹动作、
    # 改了标点并句）。作为未通过样本展示，不是交付稿。
    '68998d41e0d9474eb2cdfee52f32febd': '鹅城 · 一碗凉粉（首跑 · 复核退回）',
    # 失败轨迹：原始失败状态保留，不补造正文。
    '9244fb15176c453c963192d46aa8c0fd': '鹅城 · 一碗凉粉（失败记录）',
}
FAILURE_ID = '9244fb15176c453c963192d46aa8c0fd'
# Pin to the original failed record, never to a subsequently hand-edited copy.
FAILURE_SHA256 = '5a327c0c48ed4d703c585ffa779305a6c7d25734deba2f9991e4425adfeca3cd'
FANFIC_NOTE = {
    '鹅城': '《让子弹飞》同人演示，非商业用途。',
    '火影试验场': '火影忍者同人演示，非商业用途。',
    '斗罗奶龙': '斗罗大陆同人演示，非商业用途。',
    '接口联调': '合成测试用例，不涉及原作。',
}
AGENT_NAMES = {
    'controller': '主控', 'writer': '主写', 'reviewer': '复核', 'segmenter': '分段', 'expo': '设定交代',
    'a': '甲', 'b': '乙', 'dazna': '达兹纳', 'haku': '白', 'huwan': '胡万', 'kakashi': '旗木卡卡西',
    'killer': '灰短褂', 'liuzi': '小六子', 'naruto': '漩涡鸣人', 'oni': '鬼兄弟', 'sakura': '春野樱',
    'sasuke': '宇智波佐助', 'sun': '孙守义', 'thugs': '卡多的打手', 'tuoba': '拓跋坤', 'wu': '武智冲',
    'xiaoli': '小李', 'xiaozhou': '小周', 'zabuza': '桃地再不斩', 'zhang': '张麻子', 'zhu': '朱竹清',
}
MODELS = ('gemini-3.8-flash', 'deepseek/deepseek-v4.1-flash', 'deepseek-v4.1-flash')
RUN_STATES = ('idle', 'running', 'paused', 'cancelled', 'error', 'rejected', 'completed')
TASK_STATES = ('running', 'completed', 'cancelled', 'error', 'superseded')
TASK_KINDS = ('controller', 'actor', 'staff', 'writer', 'reviewer', 'segmenter')
STOP_REASONS = ('end_turn', 'stop', 'max_tokens', 'length', 'stop_sequence', 'tool_use', 'tool_calls')
ROLES = ('串行调度', '角色', '设定交代', '连续成文', '独立检查', '段落整理')
TIME_RE = r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})'
ID_RE = {'task': r'T[0-9]{3,9}', 'event': r'E[0-9]{3,9}', 'draft': r'D[0-9]{1,9}',
         # 给定句 ID 由作者定义（L2、L001 都合法）；只要求它是个短而干净的标识。
         'line': r'[A-Za-z][A-Za-z0-9_-]{0,15}'}


def one_of(value, values):
    return value if isinstance(value, str) and value in values else None


def matched(value, pattern):
    return value if isinstance(value, str) and re.fullmatch(pattern, value, flags=re.ASCII) else None


def number(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def rows(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def timestamp(value):
    if matched(value, TIME_RE):
        try:
            return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)
        except (OverflowError, ValueError):
            pass
    return datetime.min.replace(tzinfo=timezone.utc)


def public_time(value):
    return value if timestamp(value).year > 1 else None


def public_agents(agents):
    """Use reviewed names only; unseen roles/actors never publish arbitrary labels."""
    roster, alias = [], {}
    for agent in agents:
        aid = agent.get('id')
        if not isinstance(aid, str) or aid in alias:
            continue
        key = aid if aid in AGENT_NAMES else f'agent-{len(roster) + 1}'
        alias[aid] = key
        roster.append({'id': key, 'name': AGENT_NAMES.get(key, f'岗位 {len(roster) + 1}'),
                       'role': one_of(agent.get('role'), ROLES)})
    return roster, alias


def public_task(task, alias):
    aid = task.get('agent_id')
    usage = task.get('usage') if isinstance(task.get('usage'), dict) else {}
    return {
        'id': matched(task.get('id'), ID_RE['task']),
        'seq': number(task.get('seq')),
        'agent_id': alias.get(aid) if isinstance(aid, str) else None,
        'kind': one_of(task.get('kind'), TASK_KINDS),
        'status': one_of(task.get('status'), TASK_STATES),
        'started_at': public_time(task.get('started_at')),
        'finished_at': public_time(task.get('finished_at')),
        'model': one_of(task.get('model'), MODELS),
        'usage': {key: usage[key] for key in ('input_tokens', 'output_tokens', 'cache_read_input_tokens')
                  if number(usage.get(key)) is not None},
        'stop_reason': one_of(task.get('stop_reason'), STOP_REASONS),
    }


def public_evidence(item, tasks, events, aliases):
    """Project the shared gate result; never serialize the artifact dictionary wholesale."""
    text = item['text']
    writer = matched(item.get('writer_task_id'), ID_RE['task'])
    reviewer = matched(item.get('reviewer_task_id'), ID_RE['task'])
    segmenter = matched(item.get('segmenter_task_id'), ID_RE['task'])
    draft_id = matched(item.get('draft_id'), ID_RE['draft'])
    sha = matched(item.get('sha256'), r'[0-9a-f]{64}')
    task_counts = Counter(task['id'] for task in tasks)
    task_by_id = {task['id']: task for task in tasks if task['id']}
    if (not (writer and reviewer and draft_id and sha) or
            any(task_counts[tid] != 1 for tid in (writer, reviewer)) or
            (item.get('segmenter_task_id') is not None and (not segmenter or task_counts[segmenter] != 1))):
        return None

    event_ids = item['event_ids']
    if any(not matched(eid, ID_RE['event']) for eid in event_ids) or len(set(event_ids)) != len(event_ids):
        return None
    by_event = {event['id']: event for event in events if matched(event.get('id'), ID_RE['event'])}
    line_links = []
    for link in sorted(item['line_links'], key=lambda link: link['start']):
        actor = aliases.get(link['actor_id'])
        eid, start, end = link['event_id'], link['start'], link['end']
        if not (actor and eid in event_ids and 0 <= start < end <= len(text)):
            return None
        source = by_event[eid].get('source_task_id')
        source = 'initial' if source == 'initial' else matched(source, ID_RE['task'])
        if source and source != 'initial' and (
                task_counts[source] != 1 or task_by_id[source]['status'] != 'completed' or
                task_by_id[source]['agent_id'] != actor):
            source = None
        # A project can use arbitrary line labels. Keep the canonical ones only.
        line_links.append({'line_id': matched(link['line_id'], ID_RE['line']), 'event_id': eid,
                           'actor_id': actor, 'start': start, 'end': end, 'source_task_id': source})
    return {'draft_id': draft_id, 'sha256': sha, 'writer_task_id': writer, 'reviewer_task_id': reviewer,
            'segmenter_task_id': segmenter, 'event_ids': event_ids, 'line_links': line_links}


def build(run, *, legacy=False, label=None):
    """Return only public fields. `label` is for tests; production always uses PICK."""
    rid = run['id']
    label = label or PICK[rid]
    agents, aliases = public_agents(rows(run.get('agents')))
    tasks = [public_task(task, aliases) for task in rows(run.get('tasks'))]
    tasks.sort(key=lambda task: (task['seq'] is None, task['seq'] or 0))
    events = rows(run.get('events'))
    item = None if legacy or rid == FAILURE_ID or run.get('mode') != 'live' else approved_artifact(run)
    evidence = public_evidence(item, tasks, events, aliases) if item is not None else None
    verdict = run.get('review_verdict') if legacy else None
    review = run.get('review')
    if isinstance(review, dict):
        verdict = review.get('verdict')
    # 门禁之前的记录（workflow_version 为空）可以带正文，但只能按它当时的复核
    # 结论如实标注：pass 记 legacy_pass、revise 记 legacy_revise。两者都没有可核验
    # 的版本批准链，正文属历史展示，不等于当前门禁意义上的终稿。
    #
    # 门禁之后（有 workflow_version）却没拿到批准链的记录一律不发布正文：那是
    # 当前工作流判过不合格的稿，不能靠「它存在」就当成可读样本。
    pre_gate = run.get('workflow_version') is None
    historical_draft = None
    if pre_gate and item is None and isinstance(run.get('draft'), str) and run['draft']:
        historical_draft = run['draft']
    draft = item['text'] if evidence is not None else historical_draft
    if evidence is not None:
        approval_status = 'approved'
    elif historical_draft is not None and one_of(verdict, ('pass', 'revise')):
        approval_status = 'legacy_pass' if verdict == 'pass' else 'legacy_revise'
    elif pre_gate or legacy:
        approval_status = 'legacy_unverified'
    else:
        approval_status = 'unapproved'
    return {
        'schema_version': SCHEMA_VERSION,
        'id': rid,
        'label': label,
        'mode': 'live',
        'status': one_of(run.get('status'), RUN_STATES),
        'approval_status': approval_status,
        'model': one_of(run.get('model'), MODELS),
        'created_at': public_time(run.get('created_at')),
        'updated_at': public_time(run.get('updated_at')),
        'agent_count': len(agents),
        'actor_turns': number(run.get('actor_turns')),
        'staff_turns': number(run.get('staff_turns')),
        'task_count': len(tasks),
        'event_count': len(events) if not legacy or 'events' in run else number(run.get('event_count')),
        'review_verdict': one_of(verdict, ('pass', 'revise')),
        'fanfic_note': FANFIC_NOTE.get(label.split(' · ')[0], ''),
        'draft_chars': len(draft) if draft is not None else None,
        'draft': draft,
        'approval': evidence,
        'agents': agents,
        'tasks': tasks,
    }


def read_record(directory, rid, *, legacy=False):
    path = directory / f'{rid}.json'
    if not path.is_file():
        return None
    raw = path.read_bytes()
    if rid == FAILURE_ID and not legacy and hashlib.sha256(raw).hexdigest() != FAILURE_SHA256:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get('id') != rid or data.get('mode') != 'live':
        return None
    if rid == FAILURE_ID and data.get('status') != 'error':
        return None
    return data


# 展示顺序的分组：当前门禁的批准稿 > 历史复核通过 > 其余（未核验/退回）> 失败记录。
GROUP = {'approved': 0, 'legacy_pass': 1, 'legacy_revise': 2, 'unapproved': 2, 'legacy_unverified': 2}


def ordered(demos):
    # Stable sort: state group, newest first by actual instant, then full ID.
    demos = sorted(demos, key=lambda demo: demo['id'])
    demos.sort(key=lambda demo: timestamp(demo['created_at']), reverse=True)
    demos.sort(key=lambda demo: 3 if demo['status'] == 'error' else GROUP.get(demo['approval_status'], 2))
    return demos


def export(src, out, legacy, labels=None):
    labels = PICK if labels is None else labels
    if src.resolve().is_relative_to(out.resolve()):
        raise ValueError('The private input directory cannot be inside the public output directory.')
    demos = []
    # `labels` lets tests exercise the pipeline with their own fixtures; the CLI
    # and every real export use the reviewed PICK allowlist.
    for rid in sorted(labels):
        run = read_record(src, rid)
        if run is not None:
            demos.append(build(run, label=labels[rid]))
        elif legacy is not None:
            run = read_record(legacy, rid, legacy=True)
            if run is not None:
                demos.append(build(run, legacy=True, label=labels[rid]))
    demos = ordered(demos)
    summary = ('id', 'label', 'status', 'approval_status', 'model', 'created_at', 'agent_count', 'task_count',
               'event_count', 'draft_chars', 'review_verdict', 'fanfic_note')
    index = {
        'schema_version': SCHEMA_VERSION,
        'generated_at': max((demo['updated_at'] for demo in demos if demo['updated_at']), key=timestamp, default=None),
        'demos': [{key: demo[key] for key in summary} for demo in demos],
    }
    payloads = {f"{demo['id']}.json": demo for demo in demos}
    payloads['index.json'] = index
    out.mkdir(parents=True, exist_ok=True)
    # The output directory is dedicated to generated replay JSON. Remove stale
    # assets (including the old systems.json) instead of leaving reachable leaks.
    for path in out.glob('*.json'):
        if path.is_symlink() or path.name not in payloads:
            path.unlink()
    for filename, payload in payloads.items():
        indent = 2 if filename == 'index.json' else None
        (out / filename).write_text(json.dumps(payload, ensure_ascii=False, indent=indent,
                                              separators=None if indent else (',', ':')) + '\n', encoding='utf-8')
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs', required=True, type=Path, help='Private directory of live run records')
    parser.add_argument('--out', required=True, type=Path, help='Dedicated directory for generated public JSON')
    parser.add_argument('--legacy', type=Path, default=ROOT / 'site/data/demos',
                        help='Directory of historical replays, used only for metadata fallback')
    args = parser.parse_args()
    if not args.runs.is_dir():
        parser.error('--runs must be an existing directory')
    try:
        index = export(args.runs, args.out, args.legacy)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"导出 {len(index['demos'])} 个回放 → {args.out}")


if __name__ == '__main__':
    main()
