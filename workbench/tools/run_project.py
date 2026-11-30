#!/usr/bin/env python3
"""运行本地串行创作；只在交付得到核验时返回成功。

  python3 tools/run_project.py --project project.json [--step] [--out final.md]
  python3 tools/run_project.py --mode dry --scenario rehearsal
  python3 tools/run_project.py --run RUN_ID [--step] [--turns N]
  python3 tools/run_project.py --run RUN_ID --retry-task TASK_ID

退出码：0 已批准交付；1 暂停、未通过、失败或无可验证终稿；2 调用或参数错误；3 轮询超时。
显式重试仅执行指定失败任务的一次尝试，不自动接着连续运行。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

if __package__:
    from .server_control import ensure, probe
else:
    from server_control import ensure, probe


class APIError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def call(base, path, payload=None, *, markdown=False):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = Request(base + path, data=data,
                  headers={'content-type': 'application/json'} if data is not None else {})
    try:
        with urlopen(req, timeout=30) as response:
            if markdown and response.headers.get_content_type() != 'text/markdown':
                raise APIError('终稿接口未返回 Markdown。')
            document = response.read().decode('utf-8')
            return document if markdown else json.loads(document)
    except HTTPError as exc:
        with exc:
            detail = exc.read(4096).decode('utf-8', 'replace')
        raise APIError(f'接口 {path} 返回 HTTP {exc.code}：{detail}', exc.code) from None
    except (URLError, TimeoutError, OSError) as exc:
        raise APIError(f'无法连接 {base}{path}：{exc}') from None
    except (UnicodeError, ValueError):
        raise APIError(f'接口 {path} 返回了无法解析的响应。') from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='在本地创建、继续或重试串行创作运行')
    parser.add_argument('--base', default='http://127.0.0.1:8765')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--project', help='项目 JSON 文件路径（live / demo）')
    source.add_argument('--run', help='继续已保存的运行，使用其原有模式')
    parser.add_argument('--mode', choices=['live', 'demo', 'dry'])
    parser.add_argument('--scenario', help='离线测试场景 ID（仅 dry）')
    parser.add_argument('--protocol', choices=['anthropic', 'openai'], help='模拟协议（仅 dry）')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--retry-task', help='仅重试已有运行中指定的失败任务 ID')
    action.add_argument('--step', action='store_true', help='只推进一个任务')
    parser.add_argument('--turns', type=int, default=0, help='显式追加预算；只用于已有检查点的连续运行')
    parser.add_argument('--out', help='仅在终稿获准时另存正文，不包含审计记录')
    parser.add_argument('--max-wait', type=int, default=3600, help='轮询上限（秒）')
    parser.add_argument('--quiet', action='store_true', help='不输出每次轮询中的任务进度')
    parser.add_argument('--no-autostart', action='store_true', help='服务没开时不自动拉起')
    args = parser.parse_args(argv)

    if args.run is not None and not re.fullmatch(r'[a-zA-Z0-9_-]+', args.run):
        parser.error('--run 须为有效运行 ID。')
    if args.run and (args.mode or args.scenario is not None or args.protocol):
        parser.error('--run 使用已保存的模式、测试场景与协议，不接受 --mode、--scenario 或 --protocol。')
    if args.retry_task is not None and (not args.run or not args.retry_task.strip()):
        parser.error('--retry-task 须配合 --run 并指定失败任务 ID。')
    if args.turns < 0 or (args.turns and (not args.run or args.step or args.retry_task)):
        parser.error('--turns 必须为非负整数，且非零值只用于 --run 的连续运行。')
    if args.max_wait < 1:
        parser.error('--max-wait 至少为 1 秒。')

    base = args.base.rstrip('/')
    try:
        uri = urlparse(base)
        port = uri.port
    except ValueError:
        parser.error('--base 不是有效的本地工作台地址。')
    if (uri.scheme != 'http' or uri.hostname not in ('127.0.0.1', 'localhost') or not port or
            uri.username is not None or uri.path or uri.params or uri.query or uri.fragment):
        parser.error('--base 须为 http://127.0.0.1:端口 或 http://localhost:端口。')

    payload = None
    if not args.run:
        mode = args.mode or 'live'
        if mode == 'dry':
            if args.project or not args.scenario or not args.scenario.strip():
                parser.error('dry 须指定 --scenario，且不接受 --project；测试只使用合成项目。')
            payload = {'mode': 'dry', 'scenario': args.scenario}
            if args.protocol:
                payload['protocol'] = args.protocol
        else:
            if args.scenario is not None or args.protocol or not args.project:
                parser.error('新建 live / demo 须指定 --project，且不接受 --scenario 或 --protocol。')
            path = Path(args.project)
            try:
                project = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError) as exc:
                print(f'无法读取项目 JSON：{exc}', file=sys.stderr)
                return 2
            payload = {'mode': mode, 'project': project}

    if not probe(port, timeout=1.5)[0]:
        if args.no_autostart:
            print(f'服务未在 {base} 运行；去掉 --no-autostart 可自动拉起。', file=sys.stderr)
            return 2
        if ensure(port) != 0:
            return 2

    try:
        return run_project(base, args, payload)
    except APIError as exc:
        print(str(exc), file=sys.stderr)
        return 2


def run_project(base, args, payload):
    run = (call(base, f'/api/runs/{quote(args.run, safe="")}') if args.run
           else call(base, '/api/runs', payload))
    rid = run['id']
    path = f'/api/runs/{quote(rid, safe="")}'
    mode = run.get('mode')
    label = {'dry': 'dry · 离线测试（合成项目）', 'demo': 'demo · 预录演示'}.get(mode, mode)
    print(f'运行 {rid}｜模式 {label}｜{len(run.get("agents") or [])} 个 agent｜项目「{run["title"]}」', flush=True)
    for item in run.get('preflight') or []:
        print(f'  预检[{item.get("code")}] {item.get("message")}', flush=True)
    print(f'完整记录：{base}{path}', flush=True)
    readonly = run.get('workflow_version') != 2
    if args.retry_task is not None:
        call(base, path + '/retry', {'task_id': args.retry_task})
    elif (not readonly and run['status'] in {'idle', 'paused'} and not run.get('retry_task_id') and
          (bool(args.turns) if run.get('blocked_budget') else not args.turns and run.get('phase') != 'hold')):
        action = 'step' if args.step else 'start'
        call(base, path + '/' + action, {'additional_turns': args.turns} if args.turns else {})
    elif args.turns or args.step:
        print('当前运行不能执行所选操作；请核对运行状态与重试任务。', file=sys.stderr)
        return 1

    deadline = time.monotonic() + args.max_wait
    last_progress = None
    while True:
        final = call(base, path)
        tasks = final.get('tasks') or []
        latest = tasks[-1] if tasks else None
        progress = (final['status'], latest.get('id') if latest else None, latest.get('status') if latest else None)
        if not args.quiet and progress != last_progress:
            if latest:
                print(f'  #{latest.get("seq", "?")} {latest.get("agent_name", "")}／{latest.get("kind", "")} '
                      f'→ {latest.get("status", "")}', flush=True)
            else:
                print(f'  状态 {final["status"]}／{final.get("phase", "")}', flush=True)
        last_progress = progress
        if final['status'] != 'running' or readonly:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print(f'轮询超过 {args.max_wait} 秒；请查阅运行记录，未自动重试。', file=sys.stderr)
            return 3
        time.sleep(min(.5, remaining))

    print(f'结果：{final["status"]}｜任务 {len(tasks)}｜采用事件 {len(final.get("events") or [])}')
    cost = final.get('cost') if isinstance(final.get('cost'), dict) else {}
    if mode in ('dry', 'demo'):
        print(f'费用：{label}，不产生模型费用')
    elif cost.get('table_error'):
        print(f'费用：无法换算（{cost["table_error"]}）')
    elif cost.get('totals'):
        extra = f'（另有 {cost["unpriced_calls"]} 次调用无单价，仅计 tokens）' if cost.get('unpriced_calls') else ''
        print('费用：' + ' + '.join(f'{currency} {value}' for currency, value in sorted(cost['totals'].items())) + extra)
    else:
        print('费用：无已填单价（model_prices.json 待填写），仅计 tokens')
    if final.get('error'):
        print(f'错误：{final["error"]}', file=sys.stderr)
    if final.get('notice'):
        print(f'运行提示：{final["notice"]}')
    if final.get('checkpoint'):
        print(f'成文前检查点：{final["checkpoint"].get("reason") or "待处理"}')
    if final.get('checkpoint_review'):
        check = final['checkpoint_review']
        print(f'检查点复核：{check.get("decision", "")} · {check.get("reason", "")}（不等于正文通过）')
    budget = final.get('budget_remaining') or {}
    if budget:
        print(f'预算：角色 {final.get("actor_turns", "—")}/{budget["actor_limit"]} · '
              f'交代 {final.get("staff_turns", "—")}/{budget["staff_limit"]} · '
              f'累计追加余量 {budget["total_extension"]} 轮')
    for extension in final.get('budget_extensions') or []:
        print(f'追加：{extension.get("target")} +{extension.get("turns")} 轮 · {extension.get("reason")}')
    version = final.get('draft_version') or {}
    if version.get('id'):
        review_task = next((task for task in tasks if task.get('id') == final.get('review_task_id') and
                            task.get('status') == 'completed' and task.get('kind') == 'reviewer' and
                            task.get('reviewed_version') == version['id'] and
                            task.get('reviewed_sha256') == version.get('sha256')), None)
        verdict = (final.get('review') or {}).get('verdict') if review_task else None
        print(f'正文复核：{version["id"]} · {verdict or "当前稿未复核"}')
    if final.get('retry_task_id'):
        tid = final['retry_task_id']
        failed = next((task for task in tasks if task.get('id') == tid), {})
        print(f'失败位置：{failed.get("agent_name", "")}／{failed.get("kind", "")}｜{tid}｜{failed.get("error") or ""}', file=sys.stderr)
        print(f'可显式重试：--run {rid} --retry-task {tid}', file=sys.stderr)

    if final['status'] != 'completed' or not (final.get('delivery') or {}).get('approved'):
        print('没有可核验的已批准终稿；未写文件，正文草稿仅可在作者审计中查看。', file=sys.stderr)
        return 1
    try:
        draft = call(base, path + '/final.md', markdown=True)
    except APIError as exc:
        if exc.status == 409:
            print(str(exc), file=sys.stderr)
            return 1
        raise
    if args.out:
        out = Path(args.out)
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            # Keep the body byte-for-byte identical to the approval-gated endpoint.
            out.write_bytes(draft.encode('utf-8'))
        except OSError as exc:
            print(f'无法写入已批准终稿：{exc}', file=sys.stderr)
            return 2
        print(f'{label}｜已批准终稿写入 {out}（{len(draft)} 字）')
    else:
        print(f'\n--- {label}｜已批准终稿 ---\n{draft}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
