#!/usr/bin/env python3
"""Export the six selected live replays from their original run records."""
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
if __package__ in (None, ''):
    sys.path.insert(0, str(ROOT))
from tools.replay_credentials import CredentialFilter
from workbench.approval import approved_artifact

# Additive to the previous v2 contract, and includes all v1 public replay keys.
SCHEMA_VERSION = 2
PICK = {
    'bb3d6279b5504f5a9b0adf0add77705a': '火影试验场 · N03-B1（桥成之后）',
    '345551600b544001b1535ae08aca723f': '斗罗奶龙 · B1（历史样本 · 通过）',
    '9dfb77d950f04cc2989d30dd98a04f58': '斗罗奶龙 · B1 v2（历史样本 · 退回）',
    '5aa5d39df0f144b5a01b4e8eae36986d': '斗罗奶龙 · B2–B4 连写（历史样本 · 退回）',
    '68998d41e0d9474eb2cdfee52f32febd': '鹅城 · 一碗凉粉（首跑 · 复核退回）',
    '9244fb15176c453c963192d46aa8c0fd': '鹅城 · 一碗凉粉（失败记录）',
}
FAILURE_ID = '9244fb15176c453c963192d46aa8c0fd'
# These are hashes of the archived source bytes, not of the public projections.
SOURCES = {
    'bb3d6279b5504f5a9b0adf0add77705a': ('approved', '46328aaa77b5e3ad54d9e83cd3c471d0a4aad373b03ab0ec4ee4461ecccbb18e'),
    '345551600b544001b1535ae08aca723f': ('legacy_pass', '7256496204a5288eb2d4be4a4481419195526bab1979d9d8a60cee62b96d084c'),
    '9dfb77d950f04cc2989d30dd98a04f58': ('legacy_revise', '88d3c6d4efa36fbd466bbd1d9efee8c76b014780a92676d1f22326d29bde1f65'),
    '5aa5d39df0f144b5a01b4e8eae36986d': ('legacy_revise', '106108d606fbaa3ef413014125ddcea3f180620df7e8fc29b30dcaaad8fb42ac'),
    '68998d41e0d9474eb2cdfee52f32febd': ('legacy_revise', '7a058a8c8fcb6a3c1f1cf425848912ff7b3cd95a897134bb1dcd9a1b5f4b2183'),
    FAILURE_ID: ('failure', '5a327c0c48ed4d703c585ffa779305a6c7d25734deba2f9991e4425adfeca3cd'),
}
HIGHLIGHTS = {
    'bb3d6279b5504f5a9b0adf0add77705a': '火影样板：主写、同版复核、分段与最终哈希可核验。',
    '345551600b544001b1535ae08aca723f': '设定交代岗与预置给定句；当时复核通过。',
    '9dfb77d950f04cc2989d30dd98a04f58': '给定句作为初始事件；5 项任务，当时复核退回。',
    '5aa5d39df0f144b5a01b4e8eae36986d': '三批连写；85 项任务、40 角色轮，当时复核退回。',
    '68998d41e0d9474eb2cdfee52f32febd': '首跑：15 角色轮、1830 字，保留当时的退回复核。',
    FAILURE_ID: '69 项任务、95 条事件；最后一次调度失败，未进入主写与复核。',
}
FANFIC_NOTE = {
    '鹅城': '《让子弹飞》同人演示，非商业用途。',
    '火影试验场': '火影忍者同人演示，非商业用途。',
    '斗罗奶龙': '斗罗大陆同人演示，非商业用途。',
}
GROUP = {'approved': 0, 'legacy_pass': 1, 'legacy_revise': 2, 'unapproved': 2, 'legacy_unverified': 2}


def mapping(value):
    return value if isinstance(value, dict) else {}


def timestamp(value):
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.tzinfo is not None:
            return stamp.astimezone(timezone.utc)
    except (AttributeError, OverflowError, ValueError):
        pass
    return datetime.min.replace(tzinfo=timezone.utc)


def ordered(demos):
    demos = sorted(demos, key=lambda demo: demo['id'])
    demos.sort(key=lambda demo: timestamp(demo.get('created_at')), reverse=True)
    demos.sort(key=lambda demo: 3 if demo['status'] == 'error' else GROUP.get(demo['approval_status'], 2))
    return demos


def public_evidence(item, tasks, events):
    """Keep the gate's spans, plus v2's actor-to-task links for given lines."""
    task_counts = Counter(task['id'] for task in tasks)
    by_task = {task['id']: task for task in tasks}
    by_event = {event['id']: event for event in events}
    lines = []
    for link in sorted(item['line_links'], key=lambda value: value['start']):
        source = by_event.get(link['event_id'], {}).get('source_task_id')
        if source != 'initial' and (task_counts[source] != 1 or
                                   by_task[source].get('status') != 'completed' or
                                   by_task[source].get('agent_id') != link['actor_id']):
            source = None
        lines.append({**link, 'source_task_id': source})
    return {key: item[key] for key in ('draft_id', 'sha256', 'writer_task_id', 'reviewer_task_id',
                                       'segmenter_task_id', 'event_ids', 'event_spans')} | {'line_links': lines}


def attribution(draft, events):
    """Coverage of matching event text, not proof of authorship. Count overlap once."""
    text = re.sub(r'[\r\n]+', '', draft)
    if not text:
        return 0.0
    covered = bytearray(len(text))
    for event in events:
        needle = re.sub(r'[\r\n]+', '', event.get('text') or '')
        if not needle or event.get('reader_visible') is False:
            continue
        start = text.find(needle)
        while start != -1:
            covered[start:start + len(needle)] = b'\x01' * len(needle)
            start = text.find(needle, start + len(needle))
    return round(sum(covered) / len(text), 4)


def build(run, *, label, source_kind, credentials, systems, refs):
    """The source category is explicit; missing workflow_version is not authorization."""
    rid = run['id']
    item = approved_artifact(run) if source_kind == 'approved' else None
    if source_kind == 'approved' and item is None:
        raise ValueError(f'{rid}: original approved artifact failed the current gate.')
    if source_kind == 'failure' and (run['status'] != 'error' or any(run.get(key) for key in ('draft', 'final_draft', 'review', 'approval'))):
        raise ValueError(f'{rid}: expected the original failed run, without a manuscript.')
    if run.get('schema_version') is not None or 'approval_status' in run:
        raise ValueError(f'{rid}: expected an original run, not a public replay projection.')

    clean = credentials.clean(run)
    tasks, events, agents = clean['tasks'], clean['events'], clean['agents']
    tasks.sort(key=lambda t: (type(t.get('seq')) is not int, t.get('seq') if type(t.get('seq')) is int else 0))
    for task in tasks:
        inp = task.get('input')
        if not isinstance(inp, dict):
            continue
        system = inp.get('system')
        ref = None
        if isinstance(system, str) and system:
            if system not in refs:
                refs[system] = f'sys{len(refs) + 1}'
                systems[refs[system]] = system
            ref = refs[system]
        inp['system_ref'] = ref
        inp['message_count'] = len(inp['messages']) if isinstance(inp.get('messages'), list) else None

    verdict = mapping(clean.get('review')).get('verdict')
    draft, evidence, approval_status = None, None, 'unapproved'
    if item is not None:
        if any(clean.get(key) != run.get(key) for key in ('draft', 'final_draft')):
            raise ValueError(f'{rid}: redaction would invalidate the approved text or offsets.')
        # Evidence is computed before redaction, but must still verify on the
        # public inputs (project and event snapshots are hash-bound too).
        if approved_artifact(clean) != item:
            raise ValueError(f'{rid}: redaction would invalidate the public approval chain.')
        draft, evidence, approval_status = item['text'], public_evidence(item, tasks, events), 'approved'
    elif source_kind in ('legacy_pass', 'legacy_revise'):
        expected = source_kind.removeprefix('legacy_')
        draft = clean.get('final_draft') or clean.get('draft')
        if (run.get('workflow_version') is not None or run.get('approval') or run.get('draft_version') or
                run.get('status') != 'completed' or verdict != expected or not isinstance(draft, str) or not draft):
            raise ValueError(f'{rid}: history source does not match its selected review status.')
        approval_status = source_kind
    elif source_kind == 'failure':
        approval_status = 'legacy_unverified'

    quoted = sum(len(next(part for part in m.groups() if part is not None))
                 for m in re.finditer(r'“([^”]*)”|「([^」]*)」|"([^"\n]*)"', draft or ''))

    def token_sum(key):
        values = (mapping(t.get('usage')).get(key) for t in tasks)
        return sum(v for v in values if type(v) is int and v >= 0)

    # The old draft field remains the displayed manuscript. The source draft and
    # recorded approval are available separately for audit, not as delivery claims.
    clean['source_draft'] = clean.get('draft')
    if 'approval' in clean:
        clean['recorded_approval'] = clean['approval']
    clean.update(schema_version=SCHEMA_VERSION, label=label, highlight=HIGHLIGHTS.get(rid, ''),
                 phase=clean.get('phase'), staff_turns=clean.get('staff_turns'), notice=clean.get('notice'),
                 review=clean.get('review'), scene_goal=mapping(clean.get('project')).get('scene_goal', ''),
                 fanfic_note=FANFIC_NOTE.get(label.split(' · ')[0], ''), agent_count=len(agents),
                 task_count=len(tasks), event_count=len(events), draft=draft,
                 draft_chars=len(draft) if draft is not None else None, approval=evidence,
                 approval_status=approval_status, review_verdict=verdict,
                 dialogue_ratio=round(quoted / len(draft), 4) if draft else 0.0,
                 attribution_coverage=attribution(draft or '', events),
                 total_input_tokens=token_sum('input_tokens'), total_output_tokens=token_sum('output_tokens'))
    return clean


def read_record(directories, rid, expected_hash):
    for directory in directories:
        path = directory / f'{rid}.json'
        if not path.is_file():
            continue
        raw = path.read_bytes()
        if expected_hash and hashlib.sha256(raw).hexdigest() != expected_hash:
            continue
        run = json.loads(raw)
        if isinstance(run, dict) and run.get('id') == rid and run.get('mode') == 'live':
            return run
    raise ValueError(f'{rid}: missing original live run or source hash mismatch; no files written.')


def export(directories, out, *, literals=(), selections=None):
    if not directories or any(not directory.is_dir() for directory in directories):
        raise ValueError('Each --runs directory must exist.')
    target = out.resolve()
    for directory in directories:
        source = directory.resolve()
        if source.is_relative_to(target) or target.is_relative_to(source):
            raise ValueError('Input directories and the public output directory must be separate.')
    if selections is None:
        selections = {rid: (label, *SOURCES[rid]) for rid, label in PICK.items()}
    if any(not re.fullmatch(r'[0-9a-f]{32}', rid) for rid in selections):
        raise ValueError('Each selection must use a full run ID.')

    credentials, systems, refs = CredentialFilter(literals), {}, {}
    demos = []
    for rid, (label, source_kind, expected_hash) in sorted(selections.items()):
        run = read_record(directories, rid, expected_hash)
        demos.append(build(run, label=label, source_kind=source_kind, credentials=credentials, systems=systems, refs=refs))
    demos = ordered(demos)
    summary = ('id', 'label', 'title', 'status', 'approval_status', 'model', 'created_at', 'agent_count',
               'task_count', 'event_count', 'draft_chars', 'dialogue_ratio', 'attribution_coverage',
               'highlight', 'review_verdict', 'fanfic_note', 'total_input_tokens', 'total_output_tokens')
    index = {'schema_version': SCHEMA_VERSION,
             'generated_at': max((d['updated_at'] for d in demos if d.get('updated_at')), key=timestamp, default=None),
             'note': '精选真实 live 运行记录；同人内容仅作非商业技术演示。',
             'demos': [{key: demo.get(key) for key in summary} for demo in demos]}
    payloads = {f"{demo['id']}.json": demo for demo in demos} | {'index.json': index, 'systems.json': systems}
    serialized = {}
    for filename, payload in payloads.items():
        compact = filename not in ('index.json', 'systems.json')
        text = json.dumps(payload, ensure_ascii=False, indent=None if compact else 2,
                          separators=(',', ':') if compact else None, allow_nan=False) + '\n'
        credentials.verify(json.loads(text), filename)
        serialized[filename] = text

    # Validation is complete before the dedicated output directory changes.
    out.mkdir(parents=True, exist_ok=True)
    for path in out.glob('*.json'):
        if path.is_symlink() or path.name not in serialized:
            path.unlink()
    for filename, text in serialized.items():
        (out / filename).write_text(text, encoding='utf-8')
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs', required=True, action='append', type=Path,
                        help='Original live run directory; repeat for additional archives')
    parser.add_argument('--out', required=True, type=Path, help='Dedicated directory for generated public JSON')
    parser.add_argument('--credential-list', type=Path, help='Optional private file with known credential values, one per line')
    args = parser.parse_args()
    try:
        literals = args.credential_list.read_text(encoding='utf-8').splitlines() if args.credential_list else ()
        index = export(args.runs, args.out, literals=literals)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"导出 {len(index['demos'])} 个回放 → {args.out}")


if __name__ == '__main__':
    main()
