#!/usr/bin/env python3
"""从项目 JSON 文件跑一次串行创作，供 skill 的「串行创作工作台」调用协议使用。

用法：
  python3 tools/run_project.py --project project.json                 # 连续跑到结束
  python3 tools/run_project.py --project project.json --step          # 只跑一个任务
  python3 tools/run_project.py --project project.json --mode demo     # 预录示例，不计费
  python3 tools/run_project.py --project project.json --out draft.md  # 另存正文

退出码：0 完成/暂停/预算触顶；1 运行出错；2 参数或建运行失败；3 轮询超时。
不自动重试，不掩盖失败原因。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from server_control import ensure, probe


def call(base, path, payload=None, method=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = Request(base + path, data=data, method=method or ('POST' if data is not None else 'GET'),
                  headers={'content-type': 'application/json'} if data is not None else {})
    try:
        with urlopen(req, timeout=30) as response:
            return json.loads(response.read().decode('utf-8'))
    except HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')
        exc.close()
        raise SystemExit(f'接口 {path} 返回 HTTP {exc.code}：{detail}') from None
    except (URLError, TimeoutError, OSError) as exc:
        raise SystemExit(f'无法连接 {base}{path}：{exc}') from None


def main() -> int:
    parser = argparse.ArgumentParser(description='按项目 JSON 跑一次串行创作')
    parser.add_argument('--base', default='http://127.0.0.1:8765')
    parser.add_argument('--project', required=True, help='项目 JSON 文件路径')
    parser.add_argument('--mode', default='live', choices=['live', 'demo'])
    parser.add_argument('--step', action='store_true', help='只推进一个任务')
    parser.add_argument('--turns', type=int, default=0, help='预算触顶时追加的角色轮数')
    parser.add_argument('--out', help='把正文另存到此文件')
    parser.add_argument('--max-wait', type=int, default=3600, help='轮询上限（秒）')
    parser.add_argument('--quiet', action='store_true', help='只在状态变化时输出')
    parser.add_argument('--no-autostart', action='store_true', help='服务没开时不自动拉起')
    args = parser.parse_args()

    path = Path(args.project)
    if not path.is_file():
        print(f'找不到项目文件：{path}', file=sys.stderr)
        return 2
    try:
        project = json.loads(path.read_text(encoding='utf-8'))
    except ValueError as exc:
        print(f'项目不是有效 JSON：{exc}', file=sys.stderr)
        return 2

    base = args.base.rstrip('/')
    port = urlparse(base).port or 8765
    if not probe(port, timeout=1.5)[0]:
        if args.no_autostart:
            print(f'服务未在 {base} 运行；去掉 --no-autostart 可自动拉起。', file=sys.stderr)
            return 2
        code = ensure(port)
        if code != 0:
            return 2

    run = call(base, '/api/runs', {'mode': args.mode, 'project': project})
    rid = run['id']
    print(f'运行 {rid}｜模式 {args.mode}｜{len(run["agents"])} 个 agent｜项目「{run["title"]}」', flush=True)
    for item in run.get('preflight') or []:
        label = {'warn': '⚠', 'info': 'ℹ'}.get(item.get('severity'), '·')
        print(f'  {label} 预检[{item.get("code")}] {item.get("message")}', flush=True)

    action = 'step' if args.step else 'start'
    body = {'additional_turns': args.turns} if args.turns else {}
    call(base, f'/api/runs/{rid}/{action}', body)

    deadline = time.time() + args.max_wait
    seen = -1
    last_status = None
    while time.time() < deadline:
        current = call(base, f'/api/runs/{rid}')
        tasks = current.get('tasks') or []
        if len(tasks) != seen or current['status'] != last_status:
            if seen >= 0 and len(tasks) > seen + 1 and not args.quiet:
                print(f'  …其间另有 {len(tasks) - seen - 1} 个任务已完成', flush=True)
            seen, last_status = len(tasks), current['status']
            latest = tasks[-1] if tasks else None
            if latest and not args.quiet:
                print(f'  #{latest["seq"]:02d} {latest["agent_name"]}／{latest["kind"]} '
                      f'→ {latest["status"]}'
                      + (f'（{latest["error"]}）' if latest.get('error') else ''), flush=True)
            elif not latest and not args.quiet:
                print(f'  状态 {current["status"]}／{current["phase"]}', flush=True)
        if current['status'] in {'idle', 'completed', 'error', 'cancelled', 'paused'}:
            break
        time.sleep(3)
    else:
        print(f'轮询超过 {args.max_wait} 秒，运行仍在进行；用 GET /api/runs/{rid} 继续查看。', file=sys.stderr)
        return 3

    final = call(base, f'/api/runs/{rid}')
    tasks = final.get('tasks') or []
    print(f'\n结果：{final["status"]}｜任务 {len(tasks)}｜采用事件 {len(final.get("events") or [])}')
    cost = final.get('cost') if isinstance(final.get('cost'), dict) else {}
    if args.mode == 'demo':
        print('费用：演示模式不计费')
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
        print(f'notice：{final["notice"]}')
    if final.get('blocked_budget'):
        print(f'预算触顶：actor_turns={final.get("actor_turns")}，需显式追加轮数后继续')

    draft = final.get('final_draft') or final.get('draft') or ''
    if draft:
        if args.out:
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(draft + '\n', encoding='utf-8')
            label = '分段正文稿' if final.get('final_draft') else '正文'
            print(f'{label}已写入 {out}（{len(draft)} 字）')
        else:
            print('\n--- 正文 ---\n' + draft)
    else:
        print('（本次没有产出正文）', file=sys.stderr)

    review = final.get('review')
    if review:
        verdict = review.get('verdict') if isinstance(review, dict) else None
        print(f'\n复核：{verdict or review}')
    print(f'\n完整记录：{base}/api/runs/{rid}')
    return 0 if final['status'] in {'completed', 'paused'} and not final.get('error') else 1


if __name__ == '__main__':
    sys.exit(main())
