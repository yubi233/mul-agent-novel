#!/usr/bin/env python3
"""剧情大纲：计划、审批链回填、候选单元、下一批工作台项目。

`units` 是计划；`backfill` 追加保留历次导入；只有 `approved_head`
及其连续的已批准批次能成为后续正文、知情或悬念的回流依据。
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from workbench.approval import WORKFLOW_VERSION, approved_artifact, digest, unquote  # noqa: E402

SCHEMA = 'outline.v2'
LEGACY_SCHEMA = 'outline.v1'
HASH = re.compile(r'[0-9a-f]{64}')
WORKFLOW_ID = re.compile(r'[A-Za-z0-9_-]{1,120}')
SCENES_PER_BATCH = 2


class OutlineError(ValueError):
    pass


def now():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds')


def blank(workflow, title, *, sandbox=False):
    return {
        'schema': SCHEMA, 'workflow_id': workflow, 'title': title, 'sandbox': sandbox,
        'created_at': now(), 'updated_at': now(),
        'premise': {'mainline': '', 'subplots': [], 'system': '', 'open_questions': []},
        'units': [], 'backfill': [], 'approved_head': None, 'next': [],
    }


def read_json(path):
    value = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise OutlineError(f'{path} 必须是 JSON 对象')
    return value


def load(path):
    d = read_json(path)
    if d.get('schema') == LEGACY_SCHEMA:
        # v1 had no evidence; retain the original diagnostics, never adopt them.
        d.update(schema=SCHEMA, sandbox=False, approved_head=None)
        for record in items(d.get('backfill')):
            if isinstance(record, dict):
                record['disposition'] = 'legacy'
        if d.get('next'):
            # Old suggestions may have been seeded by rejected text. Archive them
            # verbatim for manual inspection, not as eligible proposals.
            d['legacy_next'] = d['next']
        d['next'] = []
        return d
    if d.get('schema') != SCHEMA:
        raise OutlineError(f'不是 {SCHEMA} 大纲：{path}')
    return d


def write_json(path, value, *, overwrite=False):
    path = Path(path)
    # Publish only complete JSON. A new project may not overwrite an existing file.
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            json.dump(value, tmp, ensure_ascii=False, indent=2)
            tmp.write('\n')
            tmp.close()
            if overwrite:
                tmp_path.replace(path)
            else:
                path.hardlink_to(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)


def save(path, d):
    d['updated_at'] = now()
    write_json(path, d, overwrite=True)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def valid_workflow(value):
    return isinstance(value, str) and WORKFLOW_ID.fullmatch(value) is not None


def items(value):
    return value if isinstance(value, list) else []


def obj(value):
    return value if isinstance(value, dict) else {}


def batch_ids(unit):
    scenes = unit['scene_count']
    return [f'B{i}' for i in range(1, (scenes + SCENES_PER_BATCH - 1) // SCENES_PER_BATCH + 1)]


def slots(d):
    return [(u['unit_id'], b) for u in d['units'] for b in batch_ids(u)]


def parent_ref(record):
    return {k: record[k] for k in ('run_id', 'draft_id', 'sha256')}


def slot_ref(record):
    return {'unit_id': record['unit_id'], 'batch_id': record['batch_id'], **parent_ref(record)}


def adopted(d):
    return [b for b in d['backfill'] if b.get('disposition') == 'approved']


def next_slot(d):
    planned = slots(d)
    i = len(adopted(d))
    return planned[i] if i < len(planned) else None


def next_unit_id(units):
    return 'U1' if not units else f"U{int(units[-1]['unit_id'][1:]) + 1}"


def unit_errors(units, *, offset=0, preceding=None, proposals=False):
    errors, warnings = [], []
    if not isinstance(units, list):
        return ['next 或 units 必须是数组'], warnings
    for i, u in enumerate(units, offset + 1):
        uid = f'U{i}'
        if not isinstance(u, dict):
            errors.append(f'{uid} 必须是对象')
            continue
        if u.get('unit_id') != uid:
            errors.append(f'单元序号不连续：第 {i} 个单元应为 {uid}')
        n = u.get('scene_count')
        if type(n) is not int or n < 1:
            errors.append(f'{uid} 的 scene_count 必须是正整数')
        if proposals and (u.get('status') != 'proposed' or u.get('after') != preceding):
            errors.append(f'{uid} 草案状态或承接单元不符：应承接 {preceding or "首个单元"}')
        for key in ('goal', 'conflict', 'stake'):
            if not nonempty(u.get(key)):
                (errors if proposals else warnings).append(f'{uid} 缺 {key}')
        for key in ('given_lines', 'open_questions', 'carried'):
            if key in u and not isinstance(u[key], list):
                errors.append(f'{uid} 的 {key} 必须是数组')
        preceding = uid
    return errors, warnings


def ledger_errors(d):
    errors = []
    if not isinstance(d.get('backfill'), list):
        return ['backfill 必须是数组']
    legal = slots(d)
    approved = []
    units = {u['unit_id']: u['scene_count'] for u in d['units']}
    seen_runs = set()
    sandbox = d.get('sandbox') is True
    parent = None
    for record in d['backfill']:
        if not isinstance(record, dict):
            errors.append('回填记录必须是对象')
            continue
        if record.get('disposition') != 'approved':
            continue
        record_slot = (record.get('unit_id'), record.get('batch_id'))
        if len(approved) >= len(legal) or record_slot != legal[len(approved)]:
            errors.append('已批准批次必须从首批连续回填，不得跳批或重复')
        elif record.get('scene_count') != units[record_slot[0]]:
            errors.append(f'{record_slot[0]} 已有批准批次，不得改动场景总数')
        allowed_mode = 'dry' if sandbox else 'live'
        if record.get('mode') != allowed_mode or record.get('sandbox') is not sandbox:
            errors.append('已批准批次与正式／沙盒模式不符')
        if record.get('workflow_id') != d.get('workflow_id') or record.get('parent') != parent:
            errors.append('已批准批次工作流或前序批准指针不符')
        if (not all(nonempty(record.get(k)) for k in ('run_id', 'draft_id', 'sha256',
                                                      'writer_task_id', 'reviewer_task_id'))
                or not HASH.fullmatch(record['sha256'])):
            errors.append('已批准批次缺少可追溯的稿件或任务证据')
        else:
            if record['run_id'] in seen_runs:
                errors.append('同一运行不得用于多个批准批次')
            seen_runs.add(record['run_id'])
            parent = parent_ref(record)
        approved.append(record)
    if parent and approved:
        expected = {**parent, 'unit_id': approved[-1].get('unit_id'),
                    'batch_id': approved[-1].get('batch_id')}
    else:
        expected = None
    if d.get('approved_head') != expected:
        errors.append('approved_head 必须指向最后一个连续批准批次')
    return errors


def structural_errors(d):
    errors, _ = unit_errors(d.get('units'))
    if not valid_workflow(d.get('workflow_id')):
        errors.append('workflow_id 须为 1–120 个字母、数字、下划线或短横线')
    if type(d.get('sandbox')) is not bool:
        errors.append('sandbox 必须是布尔值')
    if not isinstance(d.get('next'), list):
        errors.append('next 必须是数组')
    if not errors:
        errors.extend(ledger_errors(d))
    return errors


def check(d):
    """校验计划和已批准链；可编辑草案未填完也会报错，但不阻塞 fill/diff。"""
    errors = structural_errors(d)
    warnings = []
    premise = obj(d.get('premise'))
    if not nonempty(premise.get('mainline')):
        errors.append('premise.mainline 为空：主线概括是后续所有推演的锚点')
    if not nonempty(premise.get('system')):
        warnings.append('premise.system 为空：超凡体系未定')
    units = items(d.get('units'))
    _, unit_warnings = unit_errors(units)
    warnings.extend(unit_warnings)
    pending = items(d.get('next'))
    if pending:
        proposal_errors, _ = unit_errors(pending, offset=len(units),
                                         preceding=obj(units[-1]).get('unit_id') if units else None,
                                         proposals=True)
        errors.extend(proposal_errors)
    legacy_count = sum(obj(b).get('disposition', 'legacy') == 'legacy' for b in items(d.get('backfill')))
    if legacy_count:
        warnings.append(f'{legacy_count} 条旧版回填仅供诊断，不参与批准链')
    return errors, warnings


def require_structure(d):
    errors = structural_errors(d)
    if errors:
        raise OutlineError('；'.join(errors))


def ratio_quoted(text):
    total = len(re.sub(r'\s+', '', text))
    spoken = sum(len(re.sub(r'\s+', '', m)) for m in re.findall(r'“[^”]*”', text))
    return round(spoken / total, 4) if total else 0.0


def state_changes(project, events):
    """IDs and checked visibility only: never snapshot fact text or actor memory."""
    actors = {a['id'] for a in items(project.get('actors')) if nonempty(obj(a).get('id'))}
    facts = {}
    for f in items(project.get('facts')):
        f = obj(f)
        fid, value = f.get('id'), f.get('text')
        if not nonempty(fid) or not nonempty(value):
            continue
        known = list(dict.fromkeys(a for a in items(f.get('known_by')) if isinstance(a, str) and a in actors))
        allowed = {a for a in items(f.get('share_with')) if isinstance(a, str) and a in actors} | set(known)
        facts[fid] = ({'fact_id': fid, 'text_sha256': digest(value.strip()),
                       'known_by': known, 'disclosures': []}, allowed)
    touched = []
    for e in events:
        if e.get('kind') not in {'speech', 'action', 'observation'}:
            continue
        for fid in items(e.get('fact_ids')):
            if not isinstance(fid, str) or fid not in facts:
                continue
            if fid not in touched:
                touched.append(fid)
            state, allowed = facts[fid]
            for aid in items(e.get('visible_to')):
                if isinstance(aid, str) and aid in allowed and aid not in state['known_by']:
                    state['known_by'].append(aid)
                    state['disclosures'].append({'actor_id': aid, 'event_id': e['id']})
    return {
        'speakers_seen': list(dict.fromkeys(e['speaker_id'] for e in events if nonempty(e.get('speaker_id')))),
        'facts_touched': touched,
        'fact_registry': [state for state, _ in facts.values()],
    }


def line_progress(project, artifact):
    links = {(link['line_id'], link['actor_id']): link for link in artifact['line_links']
             if link['event_id'] in artifact['event_ids']}
    landed, missing = [], []
    for pos, line in enumerate(items(project.get('given_lines')), 1):
        lid, aid = line.get('id', f'L{pos:03}'), line['actor_id']
        text = unquote(line['text'].strip())
        link = links.get((lid, aid))
        # Stable identity across batches, without treating note/prose as canon.
        entry = {'line_id': lid, 'actor_id': aid, 'text_sha256': digest(text)}
        if link:
            landed.append({**entry, 'event_id': link['event_id'], 'start': link['start'], 'end': link['end']})
        else:
            missing.append(entry)
    return {'total': len(landed) + len(missing), 'landed': len(landed),
            'missing': [e['line_id'] for e in missing], 'links': landed}, missing


def attempt_from_run(d, run, unit_id, *, expected_batch=None, allow_dry=False):
    """Build one audited record without carrying unapproved content across the boundary."""
    project = obj(run.get('project'))
    c = obj(project.get('continuity'))
    run_id = run.get('id')
    batch_id, mode = c.get('batch_id'), run.get('mode')
    record = {
        'unit_id': unit_id, 'batch_id': batch_id if nonempty(batch_id) else None,
        'run_id': run_id if nonempty(run_id) else None,
        'mode': mode if mode in ('live', 'dry', 'demo') else None,
        'status': run.get('status') if run.get('status') in (
            'idle', 'running', 'paused', 'completed', 'cancelled', 'failed', 'error', 'rejected') else None,
        'recorded_at': now(), 'source_sha256': digest(json.dumps(run, ensure_ascii=False, sort_keys=True)),
        'disposition': 'diagnostic',
    }
    review = obj(run.get('review')).get('verdict')
    record['review_verdict'] = review if review in ('pass', 'revise') else None
    artifact = approved_artifact(run)
    if not artifact:
        record['reason'] = ('legacy' if run.get('workflow_version') != WORKFLOW_VERSION else
                            'rejected' if review == 'revise' else 'unapproved')
        return record

    sandbox = d['sandbox']
    fixture_marked = run.get('dry') is not None or run.get('model') in ('dry-fixture', 'demo-scripted')
    if (mode != ('dry' if sandbox else 'live') or (sandbox and not allow_dry) or
            (not sandbox and fixture_marked)):
        record['reason'] = 'mode_not_allowed'
    elif not nonempty(run_id):
        record['reason'] = 'missing_run_id'
    elif (c.get('workflow_id') != d['workflow_id'] or c.get('unit_id') != unit_id or
          not nonempty(batch_id) or (expected_batch is not None and batch_id != expected_batch) or
          (sandbox and c.get('sandbox') is not True) or (not sandbox and c.get('sandbox', False) is not False)):
        record['reason'] = 'continuity_mismatch'
    else:
        same_slot = next((b for b in adopted(d) if (b['unit_id'], b['batch_id']) == (unit_id, batch_id)), None)
        if same_slot is not None:
            if same_slot.get('source_sha256') == record['source_sha256']:
                return same_slot
            record['reason'] = 'batch_already_approved'
        elif (unit_id, batch_id) != next_slot(d):
            record['reason'] = 'out_of_sequence'
        elif c.get('parent') != (parent_ref(d['approved_head']) if d['approved_head'] else None):
            record['reason'] = 'parent_mismatch'
        elif any(b['run_id'] == run_id for b in adopted(d)):
            record['reason'] = 'run_already_used'
        else:
            by_id = {e['id']: e for e in run['events']}
            events = [by_id[eid] for eid in artifact['event_ids']]
            landing, open_threads = line_progress(project, artifact)
            scene_count = next(u['scene_count'] for u in d['units'] if u['unit_id'] == unit_id)
            return {**record, 'disposition': 'approved', 'review_verdict': 'pass',
                    'workflow_id': d['workflow_id'], 'sandbox': sandbox, 'parent': c.get('parent'),
                    'scene_count': scene_count,
                    **{k: artifact[k] for k in ('draft_id', 'sha256', 'writer_task_id',
                                                'reviewer_task_id', 'event_ids')},
                    'segmenter_task_id': artifact.get('segmenter_task_id'),
                    'draft_chars': len(artifact['text']), 'dialogue_ratio': ratio_quoted(artifact['text']),
                    'event_count': len(events), 'given_lines_landed': landing,
                    'state_changes': state_changes(project, events), 'open_threads': open_threads}
    return record


def fill(d, run, unit_id, *, batch=None, allow_dry=False):
    require_structure(d)
    if unit_id not in {u['unit_id'] for u in d['units']}:
        raise OutlineError(f'计划中不存在单元：{unit_id}')
    record = attempt_from_run(d, run, unit_id, expected_batch=batch, allow_dry=allow_dry)
    # A previously out-of-sequence artifact can be retried once its predecessor exists.
    for prior in d['backfill']:
        if prior is record or (prior.get('source_sha256') == record['source_sha256'] and
                               prior.get('unit_id') == unit_id and prior.get('reason') == record.get('reason') and
                               prior.get('disposition') == record['disposition']):
            return prior, False
    d['backfill'].append(record)
    if record['disposition'] == 'approved':
        d['approved_head'] = slot_ref(record)
    return record, True


def line_key(line):
    return tuple(line.get(k) for k in ('line_id', 'actor_id', 'text_sha256'))


def open_threads(records):
    pending = {}
    resolved = set()
    for b in records:
        for link in b['given_lines_landed']['links']:
            key = line_key(link)
            resolved.add(key)
            pending.pop(key, None)
        for line in b['open_threads']:
            key = line_key(line)
            if key not in resolved:
                pending.setdefault(key, {**line, 'from': b['unit_id'], 'from_batch': b['batch_id']})
    return list(pending.values())


def diff(d):
    """计划与已批准链对比；其他导入只计为诊断。"""
    require_structure(d)
    by_unit = {u['unit_id']: [] for u in d['units']}
    for b in adopted(d):
        by_unit[b['unit_id']].append(b)
    all_threads = open_threads(adopted(d))
    rows = []
    for u in d['units']:
        uid = u['unit_id']
        batches = batch_ids(u)
        records = by_unit[uid]
        approved_batches = [r['batch_id'] for r in records]
        attempts = [b for b in d['backfill'] if b.get('unit_id') == uid and b.get('disposition') != 'approved']
        pending = batches[len(records):]
        threads = [t for t in all_threads if t['from'] == uid]
        gaps = []
        if pending:
            gaps.append('待批准：' + '、'.join(pending))
        if threads:
            gaps.append('给定句待兑现：' + '、'.join(t['line_id'] for t in threads[:3]) +
                        (f'（共 {len(threads)} 条）' if len(threads) > 3 else ''))
        state = ('partial' if records else 'missing') if pending else ('drift' if gaps else 'done')
        rows.append({'unit_id': uid, 'state': state, 'approved_batches': approved_batches,
                     'pending_batches': pending, 'diagnostic_attempts': len(attempts),
                     'open_threads': threads,
                     'planned': {'scenes': u['scene_count'], 'goal': u.get('goal', ''),
                                 'given_lines': u.get('given_lines', [])},
                     'actual': ({'draft_chars': sum(b['draft_chars'] for b in records),
                                 'event_count': sum(b['event_count'] for b in records),
                                 'head': slot_ref(records[-1])} if records else None),
                     'gaps': gaps})
    return rows


def plan_next(d, count):
    require_structure(d)
    if type(count) is not int or count < 1:
        raise OutlineError('草案数量必须是正整数')
    if d['next']:
        raise OutlineError('已有可编辑草案；不会覆盖，请先编辑并 promote')
    pending = next_slot(d)
    if pending:
        raise OutlineError(f'不能越过待批准批次 {pending[0]}/{pending[1]} 推演新单元')
    last = d['units'][-1]['unit_id'] if d['units'] else None
    carried = open_threads(adopted(d))
    proposals = []
    for i in range(1, count + 1):
        proposals.append({'unit_id': f"U{len(d['units']) + i}", 'status': 'proposed',
                          'after': proposals[-1]['unit_id'] if proposals else last,
                          'scene_count': 2, 'goal': '', 'conflict': '', 'stake': '',
                          'given_lines': [], 'carried': carried if i == 1 else [], 'open_questions': []})
    return {'after': last, 'carried_from_last': carried, 'proposed': proposals}


def promote(d, count=None):
    require_structure(d)
    n = len(d['next']) if count is None else count
    if type(n) is not int or not 1 <= n <= len(d['next']):
        raise OutlineError('没有足够的草案可转为正式计划')
    if not nonempty(obj(d.get('premise')).get('mainline')):
        raise OutlineError('须先补齐 premise.mainline')
    selected = d['next'][:n]
    errors, _ = unit_errors(selected, offset=len(d['units']),
                            preceding=d['units'][-1]['unit_id'] if d['units'] else None, proposals=True)
    if errors:
        raise OutlineError('；'.join(errors))
    promoted = [{**u, 'status': 'planned'} for u in selected]
    d['units'].extend(promoted)
    d['next'] = d['next'][n:]
    return promoted


# No run object or arbitrary extra template field is copied to the output.
PROJECT_KEYS = ('title', 'scene_goal', 'author_rules', 'opening', 'writing_style', 'max_actor_turns',
                'max_staff_turns', 'para_max_len', 'max_revise_rounds', 'min_dialogue_ratio',
                'behavior_author', 'pov', 'thought_enabled', 'thought_allow')
PROJECT_ROWS = {
    'actors': ('id', 'name', 'public_name', 'profile', 'private_memory'),
    'facts': ('id', 'text', 'known_by', 'share_with', 'reader_visible'),
    'initial_events': ('kind', 'speaker_id', 'text', 'visible_to', 'fact_ids', 'reader_visible', 'line_ids'),
    'staff': ('id', 'name', 'kind', 'brief'),
    'given_lines': ('id', 'actor_id', 'text', 'note', 'deferred'),
}


def project_from_template(d, template, *, unit=None, batch=None):
    from workbench.engine import validate_project

    require_structure(d)
    pending = next_slot(d)
    if not pending:
        raise OutlineError('没有待执行批次；请先建立或 promote 计划单元')
    uid, bid = pending
    if (unit is not None and unit != uid) or (batch is not None and batch != bid):
        raise OutlineError(f'下一待执行批次是 {uid}/{bid}，不得跳过')

    def pick(source, keys):
        return {k: copy.deepcopy(source[k]) for k in keys if k in source}

    def rows(source, key, keys):
        value = source[key]
        if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
            raise OutlineError(f'模板 {key} 必须是对象数组')
        return [pick(row, keys) for row in value]

    if not isinstance(template, dict):
        raise OutlineError('项目模板必须是 JSON 对象')
    project = pick(template, PROJECT_KEYS)
    for key, keys in PROJECT_ROWS.items():
        if key in template:
            project[key] = rows(template, key, keys)
    if 'style_rules' in template:
        style = template['style_rules']
        if not isinstance(style, dict):
            raise OutlineError('模板 style_rules 必须是对象')
        project['style_rules'] = pick(style, ('scene_allow',))
        for key, fields in {'molds': ('id', 'pattern', 'label', 'per_1000'), 'tics': ('word', 'label')}.items():
            if key in style:
                project['style_rules'][key] = rows(style, key, fields)

    continuity = {'workflow_id': d['workflow_id'], 'unit_id': uid, 'batch_id': bid}
    if d['sandbox']:
        continuity['sandbox'] = True
    if d['approved_head']:
        continuity['parent'] = parent_ref(d['approved_head'])
    project['continuity'] = continuity
    project = validate_project(project)

    # Do not register absent facts or teach newly present / unauthorized actors.
    # Fact text must match, not just IDs. Explicit template seeds/visibility stay intact.
    known = {}
    for b in adopted(d):
        for fact in b['state_changes']['fact_registry']:
            key = (fact['fact_id'], fact['text_sha256'])
            known.setdefault(key, {}).update(dict.fromkeys(fact['known_by']))
    for fact in project['facts']:
        key = (fact['id'], digest(fact['text']))
        allowed = set(fact['share_with']) | set(fact['known_by'])
        fact['known_by'].extend(a for a in known.get(key, {}) if a in allowed and a not in fact['known_by'])
    return project


def cmd_init(a):
    if not valid_workflow(a.workflow):
        raise OutlineError('workflow 须为 1–120 个字母、数字、下划线或短横线')
    write_json(a.out, blank(a.workflow, a.title, sandbox=a.sandbox), overwrite=a.force)
    print(f'已建立 {a.out}' + ('（沙盒）' if a.sandbox else ''))
    return 0


def cmd_add(a):
    d = load(a.outline)
    require_structure(d)
    if d['next']:
        raise OutlineError('已有候选单元；不得用 add 覆盖其编号，请先处理草案')
    if a.scenes < 1:
        raise OutlineError('场景数必须是正整数')
    uid = next_unit_id(d['units'])
    d['units'].append({'unit_id': uid, 'scene_count': a.scenes, 'goal': a.goal,
                       'conflict': '', 'stake': '', 'given_lines': [], 'status': 'planned'})
    save(a.outline, d)
    print(f'已添加 {uid}（{a.scenes} 场景）')
    return 0


def cmd_check(a):
    errors, warnings = check(load(a.outline))
    for w in warnings:
        print(f'警告 {w}')
    for e in errors:
        print(f'错误 {e}')
    print(f'{len(errors)} 项错误' if errors else f'通过（{len(warnings)} 项警告）')
    return int(bool(errors))


def cmd_fill(a):
    d = load(a.outline)
    record, changed = fill(d, read_json(a.run), a.unit, batch=a.batch, allow_dry=a.allow_dry)
    if changed:
        save(a.outline, d)
    if record['disposition'] != 'approved':
        print(f"{a.unit} 仅保留诊断：{record['reason']}（批准头未变）")
        return 1
    lines = record['given_lines_landed']
    print(f"{a.unit}/{record['batch_id']} 已批准回填：{record['draft_chars']} 字，"
          f"给定句 {lines['landed']}/{lines['total']}")
    return 0


def cmd_diff(a):
    d = load(a.outline)
    if a.json:
        print(json.dumps(diff(d), ensure_ascii=False, indent=2))
        return 0
    for row in diff(d):
        mark = {'done': '✓', 'drift': '≠', 'missing': '·', 'partial': '◐'}[row['state']]
        print(f"{mark} {row['unit_id']}", end='')
        if row['actual']:
            print(f"  {row['actual']['draft_chars']} 字", end='')
        if row['gaps']:
            print('  ' + '；'.join(row['gaps']), end='')
        if row['diagnostic_attempts']:
            print(f"  （诊断尝试 {row['diagnostic_attempts']} 条）", end='')
        print()
    return 0


def cmd_next(a):
    d = load(a.outline)
    plan = plan_next(d, a.units)
    d['next'] = plan['proposed']
    save(a.outline, d)
    print('候选单元：' + '、'.join(p['unit_id'] for p in d['next']))
    print('草案只含结构位；填完后用 check 校验并显式 promote。')
    return 0


def cmd_promote(a):
    d = load(a.outline)
    promoted = promote(d, a.units)
    save(a.outline, d)
    print('已纳入计划：' + '、'.join(u['unit_id'] for u in promoted))
    return 0


def cmd_project(a):
    d = load(a.outline)
    project = project_from_template(d, read_json(a.template), unit=a.unit, batch=a.batch)
    write_json(a.out, project)
    c = project['continuity']
    print(f"已生成 {c['unit_id']}/{c['batch_id']} 工作台项目：{a.out}")
    return 0


def main():
    ap = argparse.ArgumentParser(description='剧情大纲：批准回填、推演及接续工作台项目')
    sub = ap.add_subparsers(dest='cmd', required=True)

    def command(name, help_text, func, *, outline_path=True):
        p = sub.add_parser(name, help=help_text)
        if outline_path:
            p.add_argument('--outline', required=True)
        p.set_defaults(func=func)
        return p

    p = command('init', '建立空大纲', cmd_init, outline_path=False)
    p.add_argument('--workflow', required=True)
    p.add_argument('--title', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--force', action='store_true')
    p.add_argument('--sandbox', action='store_true', help='独立于正式链的 dry 试跑大纲')
    p = command('add', '追加计划单元', cmd_add)
    p.add_argument('--scenes', type=int, default=2)
    p.add_argument('--goal', default='')
    command('check', '校验大纲及可编辑草案', cmd_check)
    p = command('fill', '保留运行尝试；仅通过证据与接续校验者可推进', cmd_fill)
    p.add_argument('--run', required=True, help='工作台运行 JSON')
    p.add_argument('--unit', required=True)
    p.add_argument('--batch', help='预期批次（须与工作台项目相同）')
    p.add_argument('--allow-dry', action='store_true', help='只在沙盒大纲接受已批准的 dry 产物')
    p = command('diff', '计划与已批准实际对比', cmd_diff)
    p.add_argument('--json', action='store_true')
    p = command('next', '生成不跳批的后续可编辑草案', cmd_next)
    p.add_argument('--units', type=int, default=1)
    p = command('promote', '显式将草案转为计划', cmd_promote)
    p.add_argument('--units', type=int, help='转正草案的前 N 个，默认全部')
    p = command('project', '用显式模板生成下一待执行批次项目', cmd_project)
    p.add_argument('--template', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--unit')
    p.add_argument('--batch')
    a = ap.parse_args()
    try:
        return a.func(a)
    except (OSError, ValueError) as exc:
        print(f'错误 {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
