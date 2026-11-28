#!/usr/bin/env python3
"""确保串行创作工作台在线：没开就拉起，已开就复用，端口被占则报告而不另起。

  python3 tools/server_control.py ensure --port 8765   # 幂等：确保在线
  python3 tools/server_control.py status --port 8765   # 只探测
  python3 tools/server_control.py stop   --port 8765   # 只停本工具拉起的实例

拉起时日志写 data/server.log，pid 写 data/server.pid。仅绑定 127.0.0.1。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
PID_FILE = ROOT / 'data' / 'server.pid'
LOG_FILE = ROOT / 'data' / 'server.log'


def base_of(port: int) -> str:
    return f'http://127.0.0.1:{port}'


def probe(port: int, timeout: float = 2.0):
    """返回 (ok, detail)。ok 表示 /api/config 正常应答。"""
    url = base_of(port) + '/api/config'
    try:
        with urlopen(url, timeout=timeout) as response:
            data = json.loads(response.read().decode('utf-8'))
        return True, data
    except HTTPError as exc:
        exc.close()
        return False, f'端口 {port} 有服务但不健康（HTTP {exc.code}）'
    except (URLError, TimeoutError, OSError):
        return False, '未运行'


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('127.0.0.1', port))
            return True
        except OSError:
            return False


def wait_ready(port: int, seconds: float = 20.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        ok, detail = probe(port, timeout=1.0)
        if ok:
            return True, detail
        time.sleep(0.25)
    return False, '启动后仍未就绪'


def ensure(port: int, timeout_env: str | None = None) -> int:
    ok, detail = probe(port)
    if ok:
        print(f'已在运行：{base_of(port)}｜模型 {detail.get("model")}｜凭据 '
              f'{"已配置" if detail.get("credential_configured") else "缺失"}')
        return 0

    if not port_free(port):
        print(f'端口 {port} 已被其他进程占用，且 {detail}。请换端口或先释放该端口，'
              f'不自动另起实例。', file=sys.stderr)
        return 3

    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault('STORY_TIMEOUT', timeout_env or '900')
    log = LOG_FILE.open('ab')
    process = subprocess.Popen(
        [sys.executable, '-u', str(ROOT / 'server.py'), '--port', str(port)],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    PID_FILE.write_text(str(process.pid), encoding='utf-8')
    ready, detail = wait_ready(port)
    if not ready:
        print(f'拉起失败：{detail}。日志见 {LOG_FILE}', file=sys.stderr)
        return 1
    print(f'已启动：{base_of(port)}｜pid {process.pid}｜模型 {detail.get("model")}｜'
          f'STORY_TIMEOUT={env["STORY_TIMEOUT"]} 秒｜日志 {LOG_FILE}')
    return 0


def status(port: int) -> int:
    ok, detail = probe(port)
    if ok:
        print(f'在线 {base_of(port)}｜模型 {detail.get("model")}｜凭据 '
              f'{"已配置" if detail.get("credential_configured") else "缺失"}')
        return 0
    print(f'离线 {base_of(port)}｜{detail}')
    return 1


def stop(port: int) -> int:
    if not PID_FILE.is_file():
        print('没有本工具记录的服务进程；若确有实例在跑，请自行结束。', file=sys.stderr)
        return 1
    try:
        pid = int(PID_FILE.read_text(encoding='utf-8').strip())
    except ValueError:
        print('pid 文件损坏，未结束任何进程。', file=sys.stderr)
        return 1
    try:
        os.kill(pid, 15)
    except ProcessLookupError:
        PID_FILE.unlink(missing_ok=True)
        print('记录的进程已不存在，已清理 pid 文件。')
        return 0
    except PermissionError:
        print(f'无权结束 pid {pid}。', file=sys.stderr)
        return 1
    for _ in range(40):
        if probe(port, timeout=0.5)[0] is False:
            break
        time.sleep(0.25)
    PID_FILE.unlink(missing_ok=True)
    print(f'已停止 pid {pid}。历史运行仍在 data/runs/。')
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description='确保串行创作工作台在线')
    parser.add_argument('action', choices=['ensure', 'status', 'stop'])
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    return {'ensure': ensure, 'status': status, 'stop': stop}[args.action](args.port)


if __name__ == '__main__':
    sys.exit(main())
