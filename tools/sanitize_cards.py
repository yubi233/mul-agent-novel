#!/usr/bin/env python3
"""把内部剧情结构卡库转换为可公开发布的通用模式卡库。

两份输入：
  --cards  结构卡目录（每张卡一个 JSON，含四拍/代价/反模式等字段）
  --index  分类索引（每张卡的 F 功能 / M 机制 / 尺度 / 胜判据 / 时机标签）

处理原则：
1. 原著定位字段整字段删除：`source_chapters`（章节号）、`span`（章节区间）、
   `source_sha256`（指向原著章节卡原文）。
2. `evidence_summary` 整字段删除——它是原著逐章剧情摘要，含人物、地名与
   具体情节，无法靠替换词脱敏。结构信息在四拍字段里另有保留。
3. 结构字段只做术语通用化：把某一部作品私有的体系词换成题材中立说法。
   若仍残留作品专名，按句剔除（宁缺一句，不留线索）。
4. ID 从 T-XXX-NNN 改为 P-NNN，去掉原族前缀，读者无法反推原著分类。
5. 来源等级改写为 `source_kind`：observed（结构在多部作品复现）/ draft。

输出：
  <out>/cards.json       全部模式卡（数组）
  <out>/_id_map.json     旧 ID → 新 ID 对照（供本项目内部追溯，不含原著信息）
  <out>/index.json       F/M 标签表 + 精简检索索引

用法：
    python3 tools/sanitize_cards.py --cards <dir> --index <index.json> --out data/cards
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

# 原著私有体系词 → 题材中立说法。顺序敏感：长词必须先替换。
TERM_MAP = [
    ('涅槃碑', '公开测试碑'), ('涅槃丹', '突破丹药'), ('涅槃金榜', '公开战绩榜'),
    ('涅槃', '突破'),
    ('符师塔', '技艺考核塔'), ('天符师', '高阶技匠'), ('符师', '技匠'),
    ('祖符', '本源之物'),
    ('灵魂力量', '感知力量'), ('灵魂力', '感知力'),
    ('精神力', '感知力'),
    ('元力', '本源之力'),
    ('武学', '技法'),
    ('斗气', '本源之力'),
]

# 脱敏识别表：这些词一旦出现在结构字段里就说明该处仍需清理。
# 本表只用于检测与剔除，不构成仓库内容；公开卡库里不应出现其中任何一项。
PROPER_NOUNS = [
    '武动', '斗破', '大主宰', '天蚕', '土豆',
    '林动', '牧尘', '萧炎', '应欢欢', '绫清竹', '青檀', '洛璃', '唐芊儿',
    '温清璇', '萧门', '林氏', '林琅天', '苏柔', '姚翎', '罗逸', '常凌',
    '药老', '美杜莎', '纳兰', '萧薰儿', '紫妍', '凤清儿', '海波东', '林修崖',
    '阴傀宗', '道宗', '元门', '云岚宗', '易宗', '血岩地', '加玛', '乌坦',
    '迦南', '米特尔', '天焚', '天元', '百朝', '大炎', '炎城', '阳城',
    '雪岚', '青阳', '冷月', '血衣', '天魔', '三宗', '九幽', '魔碑', '神魄',
    '生死玄境', '三元境', '造化境', '天罡境', '祖境', '地心', '异火', '纳戒',
]

KEEP = [
    'name', 'purpose', 'trigger_context', 'goal_or_stake', 'obstacle',
    'reversal', 'payoff', 'cost_boundary', 'state_change', 'anti_patterns',
    'migration', 'design_targets',
]

AXIS_LABEL = {
    'conflict_facecycle': '对抗与颜面',
    'tournament': '竞赛考核',
    'map_faction': '势力与舞台',
    'fortune_treasure': '机缘与取物',
    'volume_structure': '卷级结构',
    'character_relations': '人物关系',
    'power_system': '力量体系',
}


def clean(value):
    if isinstance(value, list):
        return [clean(v) for v in value]
    if not isinstance(value, str):
        return value
    out = value
    for src, dst in TERM_MAP:
        out = out.replace(src, dst)
    if any(n in out for n in PROPER_NOUNS):
        parts = re.split(r'(?<=[；。！？])', out)
        kept = [p for p in parts if p.strip() and not any(n in p for n in PROPER_NOUNS)]
        out = ''.join(kept).strip()
    return out


def build_card(raw, new_id, idx_entry):
    card = {
        'card_id': new_id,
        'axis': raw.get('primary_axis', ''),
        'axis_label': AXIS_LABEL.get(raw.get('primary_axis', ''), raw.get('primary_axis', '')),
    }
    for key in KEEP:
        v = clean(raw.get(key))
        if v in ('', [], None):
            continue
        card[key] = v

    if idx_entry:
        for src, dst in (('functions', 'functions'), ('mechanisms', 'mechanisms'),
                         ('scales', 'scales'), ('results', 'results'),
                         ('constraints', 'constraints'),
                         ('win_condition', 'win_condition'), ('timing', 'timing'),
                         ('signature', 'signature')):
            v = clean(idx_entry.get(src))
            if v in ('', [], None):
                continue
            card[dst] = v

    level = raw.get('evidence_level')
    card['source_kind'] = 'observed' if level in ('A', 'B', 'C') else 'draft'
    return card


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cards', required=True)
    ap.add_argument('--index', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()

    card_dir, out = Path(args.cards), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    index_raw = json.loads(Path(args.index).read_text(encoding='utf-8'))
    by_old = {c['technique_id']: c for c in index_raw.get('cards', [])}

    paths = sorted(card_dir.glob('*.json'))
    if not paths:
        raise SystemExit(f'{card_dir} 没有 JSON 卡')

    cards, mapping, emptied = [], [], []
    for i, p in enumerate(paths, start=1):
        raw = json.loads(p.read_text(encoding='utf-8'))
        old = raw.get('technique_id', '')
        new_id = f'P-{i:03d}'
        card = build_card(raw, new_id, by_old.get(old))
        cards.append(card)
        mapping.append({'old': old, 'new': new_id, 'name': card.get('name', '')})
        if not card.get('reversal') or not card.get('payoff') or not card.get('obstacle'):
            emptied.append(new_id)

    # 泄漏自检
    residual = []
    for c in cards:
        s = json.dumps(c, ensure_ascii=False)
        for n in PROPER_NOUNS:
            if n in s:
                residual.append((c['card_id'], n))

    (out / 'cards.json').write_text(json.dumps(cards, ensure_ascii=False, indent=1), encoding='utf-8')
    (out / '_id_map.json').write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding='utf-8')

    index = {
        'schema_version': '1.0',
        'card_count': len(cards),
        'note': '通用模式卡检索层。F=推进功能，M=因果机制；标签是检索面，不是技法 ID，也不构成质量裁定。',
        'functions': index_raw.get('functions', {}),
        'mechanisms': index_raw.get('mechanisms', {}),
        'cards': [
            {
                'card_id': c['card_id'],
                'name': c.get('name', ''),
                'axis': c.get('axis', ''),
                'functions': c.get('functions', []),
                'mechanisms': c.get('mechanisms', []),
                'scales': c.get('scales', []),
                'signature': c.get('signature', ''),
            }
            for c in cards
        ],
    }
    (out / 'index.json').write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding='utf-8')

    print(f'转换 {len(paths)} 张卡 → {out}')
    print(f'  写出 cards.json / index.json / _id_map.json')
    if residual:
        print(f'  ⚠ 残留专名 {len(residual)} 处：{residual[:10]}')
    else:
        print('  ✓ 泄漏自检通过：无残留作品专名')
    if emptied:
        print(f'  ⚠ 结构字段缺失（需人工补写）：{emptied}')


if __name__ == '__main__':
    main()
