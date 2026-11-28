#!/usr/bin/env python3
"""模式卡检索。按推进功能、因果机制、尺度或字面关键词筛候选结构。

检索结果是候选面，不是适配裁定：真正命中要回读卡里的 trigger_context、
reversal、cost_boundary 与 anti_patterns 再判断。

用法：
    python3 tools/find_card.py list
    python3 tools/find_card.py show P-001
    python3 tools/find_card.py search --function F3 --limit 5
    python3 tools/find_card.py search --function F2 --mechanism M2 --limit 10
    python3 tools/find_card.py search --axis 势力与舞台 --scale 跨事件长线
    python3 tools/find_card.py search --query 放话 --json
    python3 tools/find_card.py stats
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / 'data' / 'cards'


def load():
    cards = json.loads((DATA / 'cards.json').read_text(encoding='utf-8'))
    index = json.loads((DATA / 'index.json').read_text(encoding='utf-8'))
    return cards, index


def brief(card):
    return {
        'card_id': card['card_id'],
        'name': card.get('name', ''),
        'axis': card.get('axis_label', ''),
        'functions': card.get('functions', []),
        'mechanisms': card.get('mechanisms', []),
        'scales': card.get('scales', []),
        'signature': card.get('signature', ''),
    }


def pick(values, want):
    """多值取交集，重复传入同一标签也取交集（与 CLI 语义一致）。"""
    if not want:
        return True
    return all(w in values for w in want)


def cmd_list(args):
    cards, _ = load()
    for card in cards:
        print(f"{card['card_id']}  [{card.get('axis_label','')}]  {card.get('name','')}")
    print(f'\n共 {len(cards)} 张', file=sys.stderr)


def cmd_show(args):
    cards, _ = load()
    hit = next((c for c in cards if c['card_id'].lower() == args.card.lower()), None)
    if not hit:
        print(f'没有这张卡：{args.card}', file=sys.stderr)
        return 1
    print(json.dumps(hit, ensure_ascii=False, indent=1))
    return 0


def cmd_search(args):
    cards, _ = load()
    out = []
    for card in cards:
        if not pick(card.get('functions', []), args.function):
            continue
        if not pick(card.get('mechanisms', []), args.mechanism):
            continue
        if not pick(card.get('scales', []), args.scale):
            continue
        if args.axis and args.axis not in (card.get('axis', ''), card.get('axis_label', '')):
            continue
        if args.query:
            body = json.dumps(card, ensure_ascii=False)
            if args.query not in body:
                continue
        out.append(card)
    out.sort(key=lambda c: c['card_id'])
    if args.limit:
        out = out[:args.limit]

    if args.json:
        print(json.dumps([brief(c) for c in out], ensure_ascii=False, indent=1))
        return 0
    if not out:
        print('没有精确匹配。放宽标签再试——标签无命中不等于库内无覆盖，'
              '可改用 --query 或 --axis 浏览相邻结构。')
        return 1
    for card in out:
        print(f"{card['card_id']}  {card.get('name','')}")
        print(f"  轴：{card.get('axis_label','')}  功能：{'/'.join(card.get('functions',[])) or '未分类'}"
              f"  机制：{'/'.join(card.get('mechanisms',[])) or '未分类'}")
        if card.get('signature'):
            print(f"  结构：{card['signature']}")
        print(f"  触发：{card.get('trigger_context','')}")
        print(f"  代价边界：{card.get('cost_boundary','')}")
        print(f"  反模式：{card.get('anti_patterns','')}")
        print()
    print(f'共 {len(out)} 张候选。检索排序不是适配判定，请回读原卡四拍再决定。', file=sys.stderr)
    return 0


def cmd_stats(args):
    cards, index = load()
    from collections import Counter
    axes = Counter(c.get('axis_label', '') for c in cards)
    funcs = Counter(f for c in cards for f in c.get('functions', []))
    mechs = Counter(m for c in cards for m in c.get('mechanisms', []))
    print(f'模式卡 {len(cards)} 张\n')
    print('按轴：')
    for k, v in axes.most_common():
        print(f'  {k}: {v}')
    print('\n按推进功能：')
    for k in sorted(funcs):
        name = index.get('functions', {}).get(k, {}).get('name', '')
        print(f'  {k} {name}: {funcs[k]}')
    print('\n按因果机制：')
    for k in sorted(mechs):
        name = index.get('mechanisms', {}).get(k, {}).get('name', '')
        print(f'  {k} {name}: {mechs[k]}')
    uncat = [c['card_id'] for c in cards if not c.get('functions')]
    if uncat:
        print(f'\n未分类功能：{uncat}')
    return 0


def main():
    ap = argparse.ArgumentParser(description='通用剧情模式卡检索')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('list', help='列出全部卡')
    p.set_defaults(func=cmd_list)

    p = sub.add_parser('show', help='看一张卡全文')
    p.add_argument('card')
    p.set_defaults(func=cmd_show)

    p = sub.add_parser('search', help='按标签筛候选')
    p.add_argument('--function', action='append', default=[], help='F1–F6，可重复')
    p.add_argument('--mechanism', action='append', default=[], help='M1–M9，可重复')
    p.add_argument('--scale', action='append', default=[],
                   help='局部操作 / 完整事件 / 跨事件长线 / 卷级终局，可重复')
    p.add_argument('--axis', default='', help='按轴筛，可填中文名或英文键')
    p.add_argument('--query', default='', help='字面子串查找（不是语义搜索）')
    p.add_argument('--limit', type=int, default=0)
    p.add_argument('--json', action='store_true')
    p.set_defaults(func=cmd_search)

    p = sub.add_parser('stats', help='库统计')
    p.set_defaults(func=cmd_stats)

    args = ap.parse_args()
    sys.exit(args.func(args))


if __name__ == '__main__':
    main()
