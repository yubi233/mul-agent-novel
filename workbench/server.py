#!/usr/bin/env python3
"""Local HTML5 workbench. Start: python3 server.py --port 8765"""
from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

if __package__:
    from .approval import WORKFLOW_VERSION, approved_artifact
    from .dry import list_scenarios, scenario_project, validate_dry_config
    from .engine import (BusyError, ENDPOINT, MISSING_CONFIG, Engine, MAX_EXTRA_TURNS, MODEL, ROOT, ValidationError,
                         dump, export_markdown, priced_entry_count, read_key, resolve_channel, run_cost, turn_limit)
else:
    from approval import WORKFLOW_VERSION, approved_artifact
    from dry import list_scenarios, scenario_project, validate_dry_config
    from engine import (BusyError, ENDPOINT, MISSING_CONFIG, Engine, MAX_EXTRA_TURNS, MODEL, ROOT, ValidationError,
                        dump, export_markdown, priced_entry_count, read_key, resolve_channel, run_cost, turn_limit)


class WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, engine, *, offline_only=False):
        self.engine = engine
        self.offline_only = offline_only
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    server_version = 'StoryWorkbench/1.0'

    def log_message(self, fmt, *args):
        # No bodies, prompts, model headers or credentials in access logs.
        print('[HTTP] ' + fmt % args, flush=True)

    def send_bytes(self, status, content, mime='application/json; charset=utf-8', filename=None, *, story_mode=None):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        if filename:
            self.send_header('Content-Disposition', 'attachment; filename="' + filename + '"')
        if story_mode:
            self.send_header('X-Story-Mode', story_mode)
        self.end_headers()
        try:
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, status, value):
        self.send_bytes(status, dump(value).encode('utf-8'))

    def local_request(self):
        port = self.server.server_port
        host = self.headers.get('Host', '')
        allowed = {f'127.0.0.1:{port}', f'localhost:{port}'}
        if host not in allowed:
            self.send_json(403, {'error': '只允许本机工作台地址访问。'})
            return False
        origin = self.headers.get('Origin')
        if origin and origin not in {f'http://{h}' for h in allowed}:
            self.send_json(403, {'error': '拒绝跨站请求。'})
            return False
        if self.headers.get('Sec-Fetch-Site') == 'cross-site':
            self.send_json(403, {'error': '拒绝跨站请求。'})
            return False
        return True

    def do_GET(self):
        if not self.local_request():
            return
        path = urlparse(self.path).path
        try:
            if path == '/api/config':
                table = self.server.engine.price_table
                configured = bool(MODEL and ENDPOINT)
                self.send_json(200, {'model': MODEL, 'endpoint': ENDPOINT, 'credential_configured': not self.server.offline_only and bool(read_key()),
                                     'model_configured': configured,
                                     'live_available': not self.server.offline_only and configured,
                                     'demo_available': True,
                                     'config_error': None if configured else MISSING_CONFIG,
                                     'prices': {'file': table['path'], 'default_currency': table['default_currency'],
                                                'loaded': not table['error'], 'error': table['error'],
                                                'channel': resolve_channel(table, ENDPOINT or None),
                                                'priced_entries': priced_entry_count(table)}})
            elif path == '/api/dry/scenarios':
                self.send_json(200, {'scenarios': list_scenarios()})
            elif path == '/api/example':
                self.send_bytes(200, (ROOT / 'examples/name-reveal.json').read_bytes())
            elif path == '/api/runs':
                self.send_json(200, {'runs': self.server.engine.store.summaries(price_table=self.server.engine.price_table)})
            elif path.startswith('/api/runs/'):
                parts = path.strip('/').split('/')
                if len(parts) not in {3, 4}:
                    raise KeyError()
                run = self.server.engine.store.get(parts[2])
                if len(parts) == 3:
                    run['cost'] = run_cost(self.server.engine.price_table, run)
                    run['delivery'] = {'approved': approved_artifact(run) is not None}
                    if run.get('workflow_version') == WORKFLOW_VERSION:
                        remaining = max(0, MAX_EXTRA_TURNS - sum(e['turns'] for e in run.get('budget_extensions', [])))
                        run['budget_remaining'] = {'per_extension': min(20, remaining), 'total_extension': remaining,
                                                   'actor_limit': turn_limit(run, 'actor'), 'staff_limit': turn_limit(run, 'staff')}
                    self.send_json(200, run)
                elif parts[3] == 'final.md':
                    artifact = approved_artifact(run)
                    if artifact is None:
                        self.send_json(409, {'error': '本次运行没有可核验的已批准终稿；未通过的稿件仅可作为审计记录导出。'})
                    else:
                        mode = run['mode']
                        prefix = {'dry': 'story-dry-test-final-', 'demo': 'story-demo-final-'}.get(mode, 'story-final-')
                        self.send_bytes(200, artifact['text'].encode('utf-8'), 'text/markdown; charset=utf-8',
                                        prefix + run['id'][:8] + '.md', story_mode=mode)
                elif parts[3] == 'export.json':
                    self.send_bytes(200, dump(run).encode('utf-8'), filename='story-audit-' + run['id'][:8] + '.json')
                elif parts[3] == 'export.md':
                    self.send_bytes(200, export_markdown(run, self.server.engine.price_table).encode('utf-8'),
                                    'text/markdown; charset=utf-8', 'story-audit-' + run['id'][:8] + '.md')
                else:
                    raise KeyError()
            elif path in {'/', '/index.html', '/app.js', '/styles.css', '/provenance.js', '/draft-sources.js'}:
                filename = 'index.html' if path == '/' else path[1:]
                target = ROOT / 'public' / filename
                mime = {'html': 'text/html', 'js': 'text/javascript', 'css': 'text/css'}[target.suffix[1:]]
                self.send_bytes(200, target.read_bytes(), mime + '; charset=utf-8')
            else:
                self.send_json(404, {'error': '页面或资源不存在。'})
        except KeyError:
            self.send_json(404, {'error': '运行不存在。'})
        except OSError:
            self.send_json(404, {'error': '资源尚未准备好。'})

    def do_POST(self):
        if not self.local_request():
            return
        if not self.headers.get('Content-Type', '').startswith('application/json'):
            self.send_json(415, {'error': '请发送 application/json。'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 1024 * 1024:
                raise ValidationError('请求体须为 1 字节至 1 MB。')
            body = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(body, dict):
                raise ValidationError('请求必须为 JSON 对象。')
            path = urlparse(self.path).path
            engine = self.server.engine
            if path == '/api/runs':
                mode = body.get('mode', 'demo')
                if mode not in ('live', 'demo', 'dry'):
                    raise ValidationError('运行模式须为 live、demo 或 dry。')
                if mode == 'live' and self.server.offline_only:
                    raise ValidationError('离线工作台不允许真实模型运行。')
                if mode == 'dry':
                    if 'scenario' not in body:
                        raise ValidationError('请选择离线测试场景。')
                    if 'project' in body:
                        raise ValidationError('离线测试使用固定的合成项目，不能提交创作设定。')
                    dry = validate_dry_config({key: body[key] for key in ('scenario', 'protocol') if key in body})
                    result = engine.create(scenario_project(dry['scenario']), mode, dry=dry)
                else:
                    if 'scenario' in body or 'protocol' in body:
                        raise ValidationError('测试场景和模拟协议只用于 dry 模式。')
                    result = engine.create(body.get('project'), mode)
                self.send_json(201, result)
                return
            parts = path.strip('/').split('/')
            if len(parts) != 4 or parts[:2] != ['api', 'runs']:
                raise KeyError()
            rid, action = parts[2:]
            if self.server.offline_only and action in {'step', 'start', 'retry'} and engine.store.get(rid)['mode'] == 'live':
                raise ValidationError('离线工作台不允许继续真实模型运行。')
            if action in {'step', 'start'}:
                result = engine.launch(rid, continuous=action == 'start', additional_turns=body.get('additional_turns', 0))
            elif action == 'retry':
                task_id = body.get('task_id')
                if not isinstance(task_id, str) or not task_id or task_id != task_id.strip():
                    raise ValidationError('重试须指定失败的任务 ID。')
                result = engine.retry(rid, task_id)
            elif action == 'pause':
                result = engine.pause(rid)
            elif action == 'cancel':
                result = engine.cancel(rid)
            else:
                raise KeyError()
            self.send_json(202, result)
        except (ValidationError, ValueError, UnicodeError) as exc:
            self.send_json(400, {'error': str(exc) if isinstance(exc, ValidationError) else '请求不是有效 JSON。'})
        except BusyError as exc:
            self.send_json(409, {'error': str(exc)})
        except KeyError:
            self.send_json(404, {'error': '运行或操作不存在。'})
        except Exception:
            self.send_json(500, {'error': '服务器内部错误，未返回敏感详情。'})


def main():
    parser = argparse.ArgumentParser(description='串行创作室：本地主控与角色协同工作台')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--data-dir', default=str(ROOT / 'data' / 'runs'))
    parser.add_argument('--offline-only', action='store_true', help='禁用真实请求，也不读取模型凭据')
    args = parser.parse_args()
    engine = Engine(Path(args.data_dir))
    server = WorkbenchServer(('127.0.0.1', args.port), engine, offline_only=args.offline_only)
    print(f'串行创作室：http://127.0.0.1:{server.server_port}', flush=True)
    if args.offline_only:
        print('离线模式：禁用真实模型 · 仅本机访问', flush=True)
    elif not MODEL or not ENDPOINT:
        print('[!] 尚未指定模型网关：设置 STORY_ENDPOINT 与 STORY_MODEL 后重启。'
              '未配置前只能跑演示与 dry 演练。', flush=True)
    else:
        print(f'模型：{MODEL} · 端点：{ENDPOINT} · 凭据已配置：{bool(read_key())} · 仅本机访问', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
