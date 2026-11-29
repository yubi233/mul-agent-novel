#!/usr/bin/env python3
"""把工作台的真实运行记录导出成静态回放数据（供 GitHub Pages 使用）。

只导出可公开的机制层：agent 名册、任务时序、采用事件、正文与复核结论。
不导出凭据、端点密钥、私有内心候选（`private_thought` 只保留是否非空）。

用法：
    python3 tools/export_demos.py --runs <原 data/runs 目录> --out site/data/demos
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

# 人工挑选：完成态、有正文、覆盖不同配置（行为分工 / 设定交代岗 / 连写 / 分段岗）
PICK = {
    '9244fb15': ('鹅城 · 一碗凉粉（标准演示）', 'deepseek-v4.1-flash：5 角色 + 街面交代岗，34 角色轮 95 事件；放开发挥空间后对白涨 12 倍，成稿 1 万余字'),
    '68998d41': ('鹅城 · 一碗凉粉（首跑·收紧版）', '早期收紧口径的对照：15 角色轮，1830 字，对白仅 173 字'),
    '8779c7ac': ('火影试验场 · N02-B2', '行为分工＋互相加戏；66 任务；6536 字；对白 13.9%'),
    'ae7005ed': ('火影试验场 · N02-B1 (v11)', '质量优先不压缩；34 任务；对白 22.4%'),
    'b33c3bd6': ('火影试验场 · N02-B1 (v10)', '行为分工首测；主控 direction→角色 action 逐字采用'),
    'ec385c62': ('火影试验场 · N02-B1 (v9)', '对白率闸门；fail-safe 分段；1956 字'),
    '739312df': ('火影试验场 · N02-B1 (v8)', '主动触发词；7/7 给定句逐字；final 1822 字'),
    'daaaeb84': ('火影试验场 · N02-B1 (v3)', '设定交代岗首次 live；1619 字'),
    '9386222e': ('火影试验场 · N02-B1 (v6)', '给定句投影＋返修轮；1848→5349 字'),
    'fb3fa1bf': ('火影试验场 · N02-B1 (v4)', '机灵额度首测；字数 +77%'),
    'bc086c6c': ('火影试验场 · N02-B1 (v2)', '复返修；主写代写问题暴露'),
    '5aa5d39d': ('斗罗奶龙 · B2–B4 连写', '三批连写一次跑通；85 任务 40 角色轮；3666 字'),
    '34555160': ('斗罗奶龙 · B1', '设定交代岗＋给定句预置；1176 字'),
    '9dfb77d9': ('斗罗奶龙 · B1 (v2)', '给定句预置为 initial_events；5 任务'),
    '313f57f5': ('接口联调 · 串行交接', '最小可运行链路；7 任务验证网关'),
}

FANFIC_NOTE = {
    '鹅城': '同人二创（《让子弹飞》同人），仅作技术演示，非商业用途。',
    '火影试验场': '同人二创（火影忍者同人），仅作技术演示，非商业用途。',
    '斗罗奶龙': '同人二创（斗罗大陆同人），仅作技术演示，非商业用途。',
    '接口联调': '合成测试用例，不涉及任何原作。',
}


SYSTEMS = {}   # text -> ref
SYSTEM_REFS = {}  # ref -> text


def system_ref(text):
    """系统指令按内容去重：几十个任务共用同一岗位指令，只存一份。"""
    if not text:
        return None
    if text not in SYSTEMS:
        ref = f'sys{len(SYSTEMS) + 1}'
        SYSTEMS[text] = ref
        SYSTEM_REFS[ref] = text
    return SYSTEMS[text]


def public_input(task):
    """只保留可见的装配结构：系统指令引用 + 消息条数，不透出私卡全文。"""
    inp = task.get('input')
    if isinstance(inp, dict):
        return {
            'system_ref': system_ref(inp.get('system', '')),
            'message_count': len(inp.get('messages') or []),
        }
    return None


def slim_task(task):
    out = {
        'id': task.get('id'),
        'seq': task.get('seq'),
        'agent_id': task.get('agent_id'),
        'agent_name': task.get('agent_name'),
        'kind': task.get('kind'),
        'status': task.get('status'),
        'started_at': task.get('started_at'),
        'finished_at': task.get('finished_at'),
        'model': task.get('model'),
        'usage': task.get('usage') or {},
        'stop_reason': task.get('stop_reason'),
    }
    raw = task.get('raw_output')
    if isinstance(raw, str):
        out['raw_output'] = raw
    elif raw is not None:
        out['raw_output'] = json.dumps(raw, ensure_ascii=False)
    inp = public_input(task)
    if inp:
        out['input'] = inp
    if task.get('error'):
        out['error'] = task['error']
    return out


def slim_event(event):
    return {
        'id': event.get('id'),
        'speaker_id': event.get('speaker_id'),
        'kind': event.get('kind'),
        'text': event.get('text'),
        'visible_to': event.get('visible_to') or [],
        'fact_ids': event.get('fact_ids') or [],
        'source_task_id': event.get('source_task_id'),
    }


def build(run):
    title = run.get('title', '')
    prefix = title.split('·')[0].strip() if '·' in title else title
    tasks = [slim_task(t) for t in (run.get('tasks') or [])]
    events = [slim_event(e) for e in (run.get('events') or [])]
    draft = run.get('final_draft') or run.get('draft') or ''
    sample = next((t for t in tasks if t['kind'] == 'actor'), {})
    return {
        'id': run.get('id'),
        'title': title,
        'scene_goal': (run.get('project') or {}).get('scene_goal', ''),
        'mode': run.get('mode'),
        'status': run.get('status'),
        'model': run.get('model'),
        'created_at': run.get('created_at'),
        'updated_at': run.get('updated_at'),
        'agent_count': len(run.get('agents') or []),
        'actor_turns': run.get('actor_turns'),
        'staff_turns': run.get('staff_turns'),
        'review': run.get('review'),
        'notice': run.get('notice'),
        'draft_chars': len(draft),
        'draft': draft,
        'dialogue_ratio': round(dialogue_ratio(draft), 4),
        'agents': [
            {'id': a.get('id'), 'name': a.get('name'), 'role': a.get('role')}
            for a in (run.get('agents') or [])
        ],
        'tasks': tasks,
        'events': events,
        'attribution_coverage': round(attribution(draft, events), 4),
        'fanfic_note': next((v for k, v in FANFIC_NOTE.items() if k in title), ''),
        'total_input_tokens': sum((t.get('usage') or {}).get('input_tokens', 0) or 0 for t in tasks),
        'total_output_tokens': sum((t.get('usage') or {}).get('output_tokens', 0) or 0 for t in tasks),
    }


def dialogue_ratio(text):
    if not text:
        return 0.0
    quoted = sum(len(m) for m in re.findall(r'[“"]([^”"]*)[”"]', text))
    return quoted / max(1, len(text))


def attribution(draft, events):
    """正文中能逐字追到已采用事件的字数占比。"""
    if not draft:
        return 0.0
    covered = 0
    for e in events:
        text = e.get('text') or ''
        if text and text in draft:
            covered += len(text)
    return min(1.0, covered / max(1, len(draft)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--runs', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()

    src, out = Path(args.runs), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    demos, skipped = [], []
    SYSTEMS.clear()
    SYSTEM_REFS.clear()
    for path in sorted(src.glob('*.json')):
        rid = path.stem
        short = rid[:8]
        if short not in PICK:
            skipped.append(rid)
            continue
        run = json.loads(path.read_text(encoding='utf-8'))
        if run.get('mode') != 'live':
            skipped.append(rid)
            continue
        label, highlight = PICK[short]
        demo = build(run)
        demo['label'] = label
        demo['highlight'] = highlight
        demos.append(demo)

    # 展示顺序：几个「逐步点亮」效果最好的样本在前，其余按时间。
    FIRST = ['9244fb15', '68998d41', 'ae7005ed', '8779c7ac', '5aa5d39d', 'b33c3bd6', '739312df', 'ec385c62',
             'daaaeb84', '34555160', '9386222e', 'fb3fa1bf', 'bc086c6c', '9dfb77d9', '313f57f5']
    order = {rid[:8]: i for i, rid in enumerate(FIRST)}
    demos.sort(key=lambda d: (order.get(d['id'][:8], 99), d['created_at'] or ''))
    for demo in demos:
        (out / f"{demo['id']}.json").write_text(
            json.dumps(demo, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')

    index = {
        'generated_at': max((d['updated_at'] or '') for d in demos) if demos else '',
        'note': '全部为工作台真实 live 运行记录，非摆拍。文案为同人二创，仅作技术演示。',
        'demos': [
            {
                'id': d['id'],
                'label': d['label'],
                'title': d['title'],
                'status': d['status'],
                'model': d['model'],
                'created_at': d['created_at'],
                'agent_count': d['agent_count'],
                'task_count': len(d['tasks']),
                'event_count': len(d['events']),
                'draft_chars': d['draft_chars'],
                'dialogue_ratio': d['dialogue_ratio'],
                'attribution_coverage': d['attribution_coverage'],
                'highlight': d['highlight'],
                'fanfic_note': d['fanfic_note'],
                'review_verdict': (d['review'] or {}).get('verdict') if isinstance(d['review'], dict) else None,
            }
            for d in demos
        ],
    }
    (out / 'index.json').write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding='utf-8')
    (out / 'systems.json').write_text(json.dumps(SYSTEM_REFS, ensure_ascii=False, indent=1), encoding='utf-8')

    print(f'导出 {len(demos)} 个 demo → {out}')
    for d in index['demos']:
        print(f"  {d['id'][:8]}  {d['status']:9} {d['task_count']:>3} 任务 "
              f"{d['draft_chars']:>5} 字  归因 {d['attribution_coverage']:.0%}  {d['label']}")
    print(f'跳过 {len(skipped)} 份未挑选 / 非 live 运行')


if __name__ == '__main__':
    main()
