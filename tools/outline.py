#!/usr/bin/env python3
"""剧情大纲：建立、回填、继续推演。

一套大纲由三层组成，回填是「下游真实产出」回流到「上游计划」的唯一通道：

    outline.json          计划层：主线 / 支线 / 超凡体系 / 单元序列
    backfill/*.json       回填层：每个单元实际写了什么（来自工作台运行记录）
    outline.next.json     推演层：按计划+回填的差异，推出后续单元

关键纪律：**回填只记录,不改写计划**。计划里的「预定」与回填里的「实际」
分列保存。两者不一致时不是错误,而是下一次推演必须处理的输入——
这是续写不跑偏的唯一机制。

用法：
    python3 tools/outline.py init   --workflow W --title "书名" --out outline.json
    python3 tools/outline.py add    --outline outline.json --unit U1 --scenes 4
    python3 tools/outline.py check  --outline outline.json
    python3 tools/outline.py fill   --outline outline.json --run <run.json> --unit U1
    python3 tools/outline.py diff   --outline outline.json
    python3 tools/outline.py next   --outline outline.json --units 3
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SCHEMA = 'outline.v1'

# 回填时从运行记录里取什么、不进什么
BACKFILL_FIELDS = ('unit_id', 'run_id', 'model', 'status', 'draft_chars',
                   'dialogue_ratio', 'event_count', 'actor_turns',
                   'given_lines_landed', 'review_verdict', 'state_changes',
                   'open_threads')

# 判定「给定句是否落位」用的最小长度：太短的字串会到处误命中
MIN_GIVEN_LEN = 4


def now():
    from datetime import datetime, timezone, timedelta
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds')


def blank(workflow, title):
    return {
        'schema': SCHEMA,
        'workflow_id': workflow,
        'title': title,
        'created_at': now(),
        'updated_at': now(),
        'premise': {
            'mainline': '',            # 主线概括：起点/动机/赌注/阻力/转折/终点
            'subplots': [],            # 支线：目标/人物/矛盾/粗发展/与主线连接/扣留
            'system': '',              # 超凡体系：标尺与成长台阶
            'open_questions': [],      # 未定义设定，不私设
        },
        'units': [],                   # 计划层：单元序列
        'backfill': [],                # 回填层
        'next': [],                    # 推演层：待确认的后续单元
    }


def load(path):
    d = json.loads(Path(path).read_text(encoding='utf-8'))
    if d.get('schema') != SCHEMA:
        raise SystemExit(f'不是 {SCHEMA} 大纲：{path}')
    return d


def save(path, d):
    d['updated_at'] = now()
    Path(path).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding='utf-8')


# ---------------------------------------------------------------- 校验

def check(d):
    """返回 (errors, warnings)。错误阻断,警告只提示。"""
    errors, warnings = [], []

    if not d.get('workflow_id'):
        errors.append('缺少 workflow_id')
    p = d.get('premise') or {}
    if not (p.get('mainline') or '').strip():
        errors.append('premise.mainline 为空：主线概括是后续所有推演的锚点')
    if not (p.get('system') or '').strip():
        warnings.append('premise.system 为空：超凡体系未定,成长台阶无法校验')

    units = d.get('units') or []
    seq = []
    for u in units:
        uid = u.get('unit_id') or ''
        if not uid:
            errors.append('单元缺少 unit_id')
            continue
        if uid in seq:
            errors.append(f'单元 ID 重复：{uid}')
        seq.append(uid)
        n = u.get('scene_count')
        if not isinstance(n, int) or n < 1:
            errors.append(f'{uid} 的 scene_count 必须是正整数')
        for key in ('goal', 'conflict', 'stake'):
            if not (u.get(key) or '').strip():
                warnings.append(f'{uid} 缺 {key}：推演后续时容易失去因果链')

    # 单元顺序号必须连续，否则分批/推演都会错位
    nums = []
    for u in units:
        m = re.search(r'(\d+)$', u.get('unit_id', ''))
        if m:
            nums.append(int(m.group(1)))
    if nums and sorted(nums) != list(range(min(nums), min(nums) + len(nums))):
        errors.append(f'单元序号不连续：{sorted(nums)}')

    # 回填必须指向存在的单元
    for b in d.get('backfill') or []:
        if b.get('unit_id') not in seq:
            errors.append(f"回填指向不存在的单元：{b.get('unit_id')}")

    # 同一单元多次回填时，后一次覆盖前一次（重跑），不报错但要提示
    filled = [b.get('unit_id') for b in d.get('backfill') or []]
    dup = {x for x in filled if filled.count(x) > 1}
    for x in dup:
        warnings.append(f'{x} 有多条回填记录，diff 取最新一条')

    return errors, warnings


# ---------------------------------------------------------------- 回填

def ratio_quoted(text):
    total = len(re.sub(r'\s+', '', text or ''))
    if not total:
        return 0.0
    spoken = sum(len(re.sub(r'\s+', '', m)) for m in re.findall(r'“[^”]*”', text or ''))
    return round(spoken / total, 4)


def collect_state_changes(run):
    """从运行记录里提取「实际改变了什么」：只取已采用事件里的事实引用与在场者。"""
    events = run.get('events') or []
    speakers, facts = [], []
    for e in events:
        sid = e.get('speaker_id')
        if sid and sid not in speakers:
            speakers.append(sid)
        for fid in e.get('fact_ids') or []:
            if fid not in facts:
                facts.append(fid)
    return {'speakers_seen': speakers, 'facts_touched': facts}


def collect_threads(run, project):
    """未被兑现的扣留项：项目里声明了但正文没出现的给定句。"""
    draft = run.get('final_draft') or run.get('draft') or ''
    missing = []
    for line in project.get('given_lines') or []:
        text = (line.get('text') or '').strip()
        if len(text) < MIN_GIVEN_LEN:
            continue
        if text not in draft:
            missing.append({'actor_id': line.get('actor_id'), 'text': text,
                            'note': line.get('note', '')})
    return missing


def given_landed(run, project):
    draft = run.get('final_draft') or run.get('draft') or ''
    lines = [l for l in (project.get('given_lines') or [])
             if len((l.get('text') or '').strip()) >= MIN_GIVEN_LEN]
    if not lines:
        return {'total': 0, 'landed': 0, 'missing': []}
    missing = [l['text'] for l in lines if l['text'].strip() not in draft]
    return {'total': len(lines), 'landed': len(lines) - len(missing), 'missing': missing}


def backfill_from_run(run, unit_id):
    """把一次工作台运行压成一条回填记录。只记录,不评判。"""
    project = run.get('project') or {}
    draft = run.get('final_draft') or run.get('draft') or ''
    review = run.get('review') or {}
    landed = given_landed(run, project)
    return {
        'unit_id': unit_id,
        'run_id': run.get('id'),
        'model': run.get('model'),
        'status': run.get('status'),
        'recorded_at': now(),
        'draft_chars': len(draft),
        'dialogue_ratio': ratio_quoted(draft),
        'event_count': len(run.get('events') or []),
        'actor_turns': run.get('actor_turns'),
        'given_lines_landed': landed,
        'review_verdict': review.get('verdict') if isinstance(review, dict) else None,
        'review_issues': [i.get('reason') for i in (review.get('issues') or [])
                          if isinstance(i, dict) and i.get('reason')][:8],
        'state_changes': collect_state_changes(run),
        'open_threads': collect_threads(run, project),
    }


# ---------------------------------------------------------------- 差异

def diff(d):
    """计划 vs 实际。差异不是错误,是下一次推演必须处理的输入。"""
    backfill = {}
    for b in d.get('backfill') or []:
        backfill[b['unit_id']] = b        # 后写覆盖先写（重跑取最新）

    rows = []
    for u in d.get('units') or []:
        b = backfill.get(u['unit_id'])
        planned = {'scenes': u.get('scene_count'), 'goal': u.get('goal', ''),
                   'given_lines': u.get('given_lines', [])}
        if not b:
            rows.append({'unit_id': u['unit_id'], 'state': 'missing',
                         'planned': planned, 'actual': None, 'gaps': ['尚未回填']})
            continue

        gaps = []
        if u.get('scene_count') and b.get('actor_turns'):
            # 场景数只作粗参照：实际角色轮远少于场景数×2 时提示可能没推进到
            expect = u['scene_count'] * 2
            if b['actor_turns'] < expect * 0.5:
                gaps.append(f"角色轮 {b['actor_turns']} 明显少于场景数推算的 {expect}")
        landed = b.get('given_lines_landed') or {}
        if landed.get('missing'):
            gaps.append('给定句未落位：' + '、'.join(x[:20] for x in landed['missing'][:3]))
        if b.get('open_threads'):
            gaps.append(f"扣留项未兑现 {len(b['open_threads'])} 条")
        if b.get('review_verdict') == 'revise':
            gaps.append('复核退回，正文尚不可用')
        elif b.get('review_verdict') is None and b.get('draft_chars'):
            gaps.append('有正文但未复核——回流前须补一次独立复核')

        rows.append({
            'unit_id': u['unit_id'],
            'state': 'done' if not gaps else 'drift',
            'planned': planned,
            'actual': {k: b.get(k) for k in ('draft_chars', 'dialogue_ratio',
                                             'actor_turns', 'event_count',
                                             'given_lines_landed', 'review_verdict')},
            'gaps': gaps,
        })

    # 已回填但计划里没有的单元
    planned_ids = {u['unit_id'] for u in d.get('units') or []}
    for uid in backfill:
        if uid not in planned_ids:
            rows.append({'unit_id': uid, 'state': 'unplanned', 'planned': None,
                         'actual': {'draft_chars': backfill[uid].get('draft_chars')},
                         'gaps': ['回填了计划外单元，需并回计划']})
    return rows


# ---------------------------------------------------------------- 推演

def plan_next(d, count):
    """按「最后已回填单元之后」推出 count 个候选单元。

    只给结构与问题,不给成品正文。每条都要能被下一次推演继续推进,
    因此必须带上一单元的未兑现扣留项。
    """
    rows = diff(d)
    done = [r for r in rows if r['state'] in ('done', 'drift')]
    pending = [r for r in rows if r['state'] == 'missing']

    carried = []
    backfill = {b['unit_id']: b for b in d.get('backfill') or []}
    for r in done:
        b = backfill.get(r['unit_id']) or {}
        for t in b.get('open_threads') or []:
            carried.append({'from': r['unit_id'], 'type': 'given_line',
                            'text': t.get('text'), 'actor_id': t.get('actor_id')})

    last = done[-1]['unit_id'] if done else None
    last_b = backfill.get(last) if last else None

    out = []
    for i in range(1, count + 1):
        out.append({
            'unit_id': f'NEXT-{i}',
            'status': 'proposed',
            'after': last,
            'goal': '',           # 待推演：这一单元要达成什么
            'conflict': '',
            'stake': '',
            'carried': carried if i == 1 else [],
            'open_questions': [],
            'note': '按 diff 里的 gaps 与 carried 填入;不得私设世界观,未定的列 open_questions',
        })
    return {'after': last, 'carried_from_last': last_b.get('open_threads') if last_b else [],
            'unplanned_pending': [r['unit_id'] for r in pending], 'proposed': out}


# ---------------------------------------------------------------- CLI

def cmd_init(a):
    if Path(a.out).exists() and not a.force:
        raise SystemExit(f'{a.out} 已存在；加 --force 覆盖')
    save(a.out, blank(a.workflow, a.title))
    print(f'已建立 {a.out}')


def cmd_add(a):
    d = load(a.outline)
    nums = [int(m.group(1)) for u in d['units']
            if (m := re.search(r'(\d+)$', u['unit_id']))]
    nxt = (max(nums) + 1) if nums else 1
    d['units'].append({'unit_id': f'U{nxt}', 'scene_count': a.scenes,
                       'goal': a.goal or '', 'conflict': '', 'stake': '',
                       'given_lines': [], 'status': 'planned'})
    save(a.outline, d)
    print(f'已添加 U{nxt}（{a.scenes} 场景）')


def cmd_check(a):
    d = load(a.outline)
    errors, warnings = check(d)
    for w in warnings:
        print(f'警告 {w}')
    for e in errors:
        print(f'错误 {e}')
    if errors:
        print(f'\n{len(errors)} 项错误'); return 1
    print(f'通过（{len(warnings)} 项警告）'); return 0


def cmd_fill(a):
    d = load(a.outline)
    run = json.loads(Path(a.run).read_text(encoding='utf-8'))
    record = backfill_from_run(run, a.unit)
    d['backfill'] = [b for b in d['backfill'] if b['unit_id'] != a.unit]
    d['backfill'].append(record)
    save(a.outline, d)
    landed = record['given_lines_landed']
    print(f"{a.unit} 已回填：{record['draft_chars']} 字，对白 {record['dialogue_ratio']:.1%}，"
          f"给定句 {landed['landed']}/{landed['total']}，复核 {record['review_verdict']}")
    if record['open_threads']:
        print(f"  未兑现扣留 {len(record['open_threads'])} 条")
    return 0


def cmd_diff(a):
    d = load(a.outline)
    rows = diff(d)
    for r in rows:
        mark = {'done': '✓', 'drift': '≠', 'missing': '·', 'unplanned': '?'}[r['state']]
        print(f"{mark} {r['unit_id']}", end='')
        if r['actual'] and r['actual'].get('draft_chars'):
            print(f"  {r['actual']['draft_chars']} 字", end='')
        if r['gaps']:
            print('  ' + '；'.join(r['gaps'][:2]), end='')
        print()
    drift = [r for r in rows if r['state'] == 'drift']
    if drift:
        print(f"\n{len(drift)} 个单元与计划有偏差——这些是下一次推演的输入")
    return 0


def cmd_next(a):
    d = load(a.outline)
    plan = plan_next(d, a.units)
    d['next'] = plan['proposed']
    save(a.outline, d)
    print(f"已完成单元：{plan['after'] or '无'}")
    if plan['unplanned_pending']:
        print(f"待回填：{'、'.join(plan['unplanned_pending'])}")
    if plan['carried_from_last']:
        print(f"须带入下一单元：{len(plan['carried_from_last'])} 条未兑现扣留")
        for t in plan['carried_from_last'][:3]:
            print(f"  - {t.get('text', '')[:40]}")
    print(f"\n已提出 {len(plan['proposed'])} 个后续单元草案，待确认：")
    for p in plan['proposed']:
        print(f"  {p['unit_id']}" + (f"（承接 {p['after']}）" if p['after'] else ''))
    print('\n草案只含结构位；填完后用 check 校验，再进场景卡。')
    return 0


def main():
    ap = argparse.ArgumentParser(description='剧情大纲：建立／回填／继续推演')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('init', help='建立空大纲')
    p.add_argument('--workflow', required=True)
    p.add_argument('--title', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--force', action='store_true')
    p.set_defaults(func=cmd_init)

    p = sub.add_parser('add', help='追加一个计划单元')
    p.add_argument('--outline', required=True)
    p.add_argument('--scenes', type=int, default=2)
    p.add_argument('--goal', default='')
    p.set_defaults(func=cmd_add)

    p = sub.add_parser('check', help='校验大纲')
    p.add_argument('--outline', required=True)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser('fill', help='用运行记录回填一个单元')
    p.add_argument('--outline', required=True)
    p.add_argument('--run', required=True, help='工作台运行 JSON')
    p.add_argument('--unit', required=True)
    p.set_defaults(func=cmd_fill)

    p = sub.add_parser('diff', help='计划与实际对比')
    p.add_argument('--outline', required=True)
    p.set_defaults(func=cmd_diff)

    p = sub.add_parser('next', help='推演后续单元草案')
    p.add_argument('--outline', required=True)
    p.add_argument('--units', type=int, default=1)
    p.set_defaults(func=cmd_next)

    a = ap.parse_args()
    sys.exit(a.func(a))


if __name__ == '__main__':
    main()
