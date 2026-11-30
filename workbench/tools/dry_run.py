#!/usr/bin/env python3
"""Run the fixture catalog directly through Engine, with no server or network."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dry import DEFAULT_PROTOCOL, DEFAULT_SCENARIO, PROTOCOLS, list_scenarios, scenario_project
from engine import BusyError, Engine, ValidationError, approved_artifact


def _parser():
    return argparse.ArgumentParser(
        description='直接运行离线排练：不启动 HTTP 服务，不连网关，不读模型凭据，不计费。',
        epilog=(
            '例：python3 workbench/tools/dry_run.py --scenario rehearsal --protocol openai --retry\n'
            '例：python3 workbench/tools/dry_run.py --run-dir ./dry-runs\n'
            '    python3 workbench/tools/dry_run.py --run-dir ./dry-runs --resume RUN_ID --retry\n'
            '退出码：0 已完成；1 失败或等待显式重试；2 参数/文件错误；3 暂停。'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )


def _wait(app, rid):
    app.worker.join()
    return app.store.get(rid)


def _retryable_task(run):
    return run.get('retry_task_id') if run['status'] in {'error', 'paused'} else None


def _advance(app, run, *, step, retry):
    rid = run['id']
    if run['status'] not in {'completed', 'cancelled', 'error', 'rejected'} and not _retryable_task(run):
        # A manual budget block is reported, never silently overridden. A queued
        # checkpoint, in contrast, is an actual task and must be allowed to run.
        if not run.get('blocked_budget') or run['phase'] == 'checkpoint':
            app.launch(rid, continuous=not step)
            run = _wait(app, rid)
            if step:
                return run
    task_id = _retryable_task(run)
    if retry and task_id:
        app.retry(rid, task_id)
        run = _wait(app, rid)
        if not step and run['status'] == 'paused' and not _retryable_task(run) and not run.get('blocked_budget'):
            app.launch(rid, continuous=True)
            run = _wait(app, rid)
    return run


def _show(run, start, persistent):
    print(f'离线排练 {run["id"]}｜{run["dry"]["scenario"]}／{run["dry"]["protocol"]}｜不计费')
    for task in run['tasks'][start:]:
        output = task.get('output')
        decision = output.get('decision') if isinstance(output, dict) else None
        outcome = f' → {decision}' if decision else ''
        error = f'｜{task["error"]}' if task.get('error') else ''
        print(f'  {task["id"]} {task["kind"]}（尝试 {task["attempt"]}）：{task["status"]}{outcome}{error}')
    print(f'结果：{run["status"]}／{run["phase"]}｜{len(run["events"])} 条事件')
    if run.get('notice'):
        print(run['notice'])
    if _retryable_task(run):
        if persistent:
            print(f'可加 --resume {run["id"]} --retry（使用同一 --run-dir）。')
        else:
            print('本次为临时记录；可在新排练加 --retry，或用 --run-dir 保存记录后再恢复。')


def main(argv=None):
    scenarios = list_scenarios()
    parser = _parser()
    parser.add_argument('--all', action='store_true', help='验证整个场景目录在两个协议下均可恢复到获准稿')
    parser.add_argument('--list', action='store_true', help='列出场景和模拟故障后退出')
    parser.add_argument('--scenario', choices=[s['name'] for s in scenarios],
                        help=f'新排练的场景（默认 {DEFAULT_SCENARIO}）')
    parser.add_argument('--protocol', choices=PROTOCOLS,
                        help=f'新排练的模拟协议（默认 {DEFAULT_PROTOCOL}）')
    parser.add_argument('--run-dir', type=Path, help='保存运行 JSON 的目录；省略时用临时目录')
    parser.add_argument('--resume', metavar='RUN_ID', help='从 --run-dir 恢复排练；沿用已保存的场景和协议')
    parser.add_argument('--retry', action='store_true', help='显式允许一次重试（默认遇到故障停下）')
    parser.add_argument('--step', action='store_true', help='只推进一步；若已停在故障处，可与 --retry 一起用')
    parser.add_argument('--out', type=Path, help='只在完成后将正文另存为 UTF-8 文本')
    parser.add_argument('--json', action='store_true', help='在标准输出打印完整结果 JSON；配合 --list 输出目录 JSON')
    args = parser.parse_args(argv)
    if args.resume and (not args.run_dir or args.scenario or args.protocol):
        parser.error('--resume 需要 --run-dir，且不能重选场景或协议。')
    if args.all:
        if args.list or args.scenario or args.protocol or args.run_dir or args.resume or args.step or args.out:
            parser.error('--all 不与单场景、输出、列表或恢复选项合用。')
        results = []
        for entry in scenarios:
            for protocol in PROTOCOLS:
                name = entry['name']
                with tempfile.TemporaryDirectory(prefix='novel-dry-') as path:
                    app = Engine(path, auto_retries=0)
                    run = app.create(scenario_project(name), 'dry', dry={'scenario': name, 'protocol': protocol})
                    end = _advance(app, run, step=False, retry=True)
                    result = {'scenario': name, 'protocol': protocol, 'status': end['status'],
                              'approved': approved_artifact(end) is not None}
                    results.append(result)
                    if not args.json:
                        print(f'{protocol} / {name}: {"通过" if result["approved"] else end["status"]}')
        if args.json:
            print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0 if all(r['approved'] for r in results) else 1
    if args.list:
        if args.json:
            print(json.dumps(scenarios, ensure_ascii=False, indent=2))
        else:
            for scenario in scenarios:
                print(f'{scenario["name"]}\t{scenario["description"]}')
        return 0

    directory = nullcontext(args.run_dir) if args.run_dir else tempfile.TemporaryDirectory(prefix='novel-dry-')
    try:
        with directory as path:
            # dry 脚本按尝试次数注入故障；自动重试会绕过脚本，故显式关掉。
            app = Engine(path, auto_retries=0)
            if args.resume:
                run = app.store.get(args.resume)
                if run['mode'] != 'dry':
                    raise ValidationError('只能恢复 dry 运行；未执行该运行。')
            else:
                config = {'scenario': args.scenario or DEFAULT_SCENARIO,
                          'protocol': args.protocol or DEFAULT_PROTOCOL}
                run = app.create(scenario_project(config['scenario']), 'dry', dry=config)
            start = len(run['tasks'])
            run = _advance(app, run, step=args.step, retry=args.retry)
            if run['status'] == 'completed':
                artifact = approved_artifact(run)
                if artifact is None:
                    raise ValidationError('运行不存在可导出的已批准正文。')
                if args.out:
                    args.out.write_bytes(artifact['text'].encode('utf-8'))
    except (BusyError, KeyError, OSError, ValidationError) as exc:
        print(f'离线排练失败：{exc}', file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(run, ensure_ascii=False, indent=2))
    else:
        _show(run, start, args.run_dir is not None)
    if run['status'] == 'completed':
        return 0
    if run['status'] == 'paused' and not _retryable_task(run):
        return 3
    return 1


if __name__ == '__main__':
    sys.exit(main())
