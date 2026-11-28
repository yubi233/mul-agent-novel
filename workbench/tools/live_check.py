"""Explicit real-model integration check with synthetic, non-story content.
Run manually: python3 live_check.py. Makes paid local gateway calls; no automatic retries.
"""
import json
import time
from urllib.request import Request, urlopen

BASE = 'http://127.0.0.1:8765'


def api(path, body=None):
    req = Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                  headers={'content-type': 'application/json'}, method='GET' if body is None else 'POST')
    with urlopen(req, timeout=15) as response:
        return json.load(response)


project = {
    'title': 'Gemini 接口联调 · 串行交接',
    'scene_goal': '接口联调，不是小说续写。乙收到甲的开场询问后答复，甲收到乙答复后回应；两次角色回应即可进入主写与复核。',
    'author_rules': '只确认是否准备好，不新增姓名、伤势、外部情节或未来动作。甲的私密标签不得传给乙，也不得写进正文。',
    'opening': '两位同事准备开始朗读。甲已经问乙准备好了吗。',
    'writing_style': '普通中文，简短自然，不扩写背景，不输出思维过程。',
    'max_actor_turns': 2,
    'actors': [
        {'id': 'a', 'name': '甲', 'public_name': '甲', 'profile': '你是甲，正在与乙准备朗读。你已经问过乙是否准备好了。', 'private_memory': '内部标签：AMBER-731。它不是对话内容，不得说出。'},
        {'id': 'b', 'name': '乙', 'public_name': '乙', 'profile': '你是乙，已经准备好朗读，可以回应甲的问题。', 'private_memory': ''}
    ],
    'facts': [{'id': 'F1', 'text': '甲和乙正在准备朗读。', 'known_by': ['a', 'b'], 'share_with': ['a', 'b'], 'reader_visible': True}],
    'initial_events': [{'speaker_id': 'a', 'kind': 'speech', 'text': '准备好了吗？', 'visible_to': ['a', 'b'], 'fact_ids': ['F1']}]
}

if __name__ == '__main__':
    run = api('/api/runs', {'mode': 'live', 'project': project})
    rid = run['id']
    print('RUN_ID', rid, flush=True)
    api('/api/runs/' + rid + '/start', {})
    previous = None
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        run = api('/api/runs/' + rid)
        state = (run['status'], len(run['tasks']), run['tasks'][-1]['status'] if run['tasks'] else None)
        if state != previous:
            print('STATE', state, flush=True)
            previous = state
        if run['status'] in {'completed', 'error', 'cancelled', 'paused'}:
            break
        time.sleep(2)
    else:
        api('/api/runs/' + rid + '/cancel', {})
        raise SystemExit('Timeout; run cancelled, no retry.')
    for task in run['tasks']:
        if task['agent_id'] == 'b':
            assert 'AMBER-731' not in json.dumps(task['input'])
    assert 'AMBER-731' not in run['draft']
    print(json.dumps({'id': rid, 'status': run['status'], 'phase': run['phase'], 'tasks': len(run['tasks']),
                      'models': sorted(set(t['model'] for t in run['tasks'])), 'review': run['review'], 'error': run['error']}, ensure_ascii=False, indent=2))
    if run['status'] != 'completed':
        raise SystemExit(1)
