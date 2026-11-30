"""Versioned delivery evidence shared by the engine, outline and public exporter."""
import hashlib
import json
import re

WORKFLOW_VERSION = 2


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def event_digest(events):
    return digest(json.dumps(events, ensure_ascii=False, sort_keys=True, separators=(',', ':')))


def without_breaks(text):
    return text.replace('\r\n', '\n').replace('\n', '')


OPEN_QUOTES = '“「『'
CLOSE_QUOTES = '”」』'


def unquote(text):
    """去掉成对的中文引号。作者可能用「」也可能用“”，两者都是合法对白体例。"""
    return text[1:-1] if len(text) >= 2 and text[0] in OPEN_QUOTES and text[-1] in CLOSE_QUOTES else text


def strip_breaks(text):
    return text.replace('\r', '').replace('\n', '')


def quote_blocks(text):
    """Top-level balanced quote blocks in order, each with its break-free inner text.

    `index[k]` is the text offset of the k-th character of `key`, so a position
    inside the concatenated inner text maps back to a manuscript offset.
    """
    blocks, stack = [], []
    pairs = dict(zip(OPEN_QUOTES, CLOSE_QUOTES))
    for i, char in enumerate(text):
        if char in OPEN_QUOTES:
            stack.append((char, i))
        elif char in CLOSE_QUOTES and stack:
            opener, start = stack.pop()
            if pairs.get(opener) == char and not stack:
                key, index = [], []
                for offset in range(start + 1, i):
                    if text[offset] not in '\r\n':
                        key.append(text[offset])
                        index.append(offset)
                blocks.append({'start': start, 'end': i + 1, 'key': ''.join(key), 'index': index})
    return blocks


def quote_runs(text, blocks, wanted):
    """Minimal runs of adjacent quotes whose combined inner text equals `wanted`.

    A long line of speech may be set as several consecutive quoted paragraphs
    (「…」「…」), the usual way to keep dialogue readable without shortening it.
    Only whitespace may sit between the fragments; narration between them would
    make the attribution ambiguous, so it is not accepted as one speech.
    """
    runs = []
    for i, first in enumerate(blocks):
        parts, index = [], []
        for j in range(i, len(blocks)):
            if j > i and text[blocks[j - 1]['end']:blocks[j]['start']].strip():
                break
            parts.append(blocks[j]['key'])
            index.extend(blocks[j]['index'])
            joined = ''.join(parts)
            if len(joined) > len(wanted):
                break
            if joined == wanted:
                runs.append({'start': first['start'], 'end': blocks[j]['end'],
                             'key': joined, 'index': list(index)})
                break
    return runs


def landing_evidence(text, events, given_lines, declared=None):
    """Match only whole dialogue quotes and whole verbatim event content.

    An unambiguous match can be derived. Repetition/identical speech by different
    speakers requires explicit manuscript spans; one span cannot cover two events.
    Supplying a span is not semantic proof of speaker attribution: the reviewer
    also receives the span, speaker and event evidence to check against the prose.
    """
    blocks = quote_blocks(text)
    by_id = {e['id']: e for e in events if e.get('reader_visible', True)}
    required = {e['id'] for e in by_id.values() if e['kind'] in {'speech', 'action', 'thought'}}
    spans, issues, occupied = {}, [], []
    runs_cache = {}

    def runs_for(key):
        if key not in runs_cache:
            runs_cache[key] = quote_runs(text, blocks, key)
        return runs_cache[key]

    def matches(e, start, end):
        if not (type(start) is int and type(end) is int and 0 <= start < end <= len(text)):
            return False
        # Line breaks never count as evidence: segmentation may split a long
        # action into paragraphs and a wrapped quote may carry a newline.
        if e['kind'] == 'speech':
            key = strip_breaks(unquote(e['text']))
            return any(run['start'] == start and run['end'] == end for run in runs_for(key))
        # 动作原文里可以夹带角色说出口的话（「…」）。只要这一段与采用原文
        # 逐字一致，就算落位；是否把台词写成了旁白由复核判断，不在机械层拦。
        return strip_breaks(text[start:end]) == strip_breaks(e['text'])

    def add(eid, start, end):
        if eid in spans or any(start < b and a < end for a, b in occupied):
            return False
        spans[eid] = {'event_id': eid, 'start': start, 'end': end}
        occupied.append((start, end))
        return True

    if declared is not None:
        if not isinstance(declared, list) or len(declared) > len(by_id):
            issues.append('正文 event_spans 格式无效。')
        else:
            for span in declared:
                if not isinstance(span, dict) or not isinstance(span.get('event_id'), str):
                    issues.append('正文来源引用格式无效。')
                    continue
                eid, start, end = span['event_id'], span.get('start'), span.get('end')
                if eid not in by_id or not matches(by_id[eid], start, end) or not add(eid, start, end):
                    issues.append(f'{eid} 落位无效或与其他来源冲突。')
    repeated = {}
    for e in by_id.values():
        if e['kind'] == 'speech':
            key = strip_breaks(unquote(e['text']))
            repeated[key] = repeated.get(key, 0) + 1
    for eid, e in by_id.items():
        if eid in spans:
            continue
        if e['kind'] == 'speech':
            key = strip_breaks(unquote(e['text']))
            choices = [(run['start'], run['end']) for run in runs_for(key)]
            if repeated[key] != 1:
                choices = []
        elif eid in required and e['text']:
            choices = [(m.start(), m.end()) for m in re.finditer(re.escape(e['text']), text)
                       if matches(e, m.start(), m.end())]
        else:
            continue
        if len(choices) != 1 or not add(eid, *choices[0]):
            issues.append(f'{eid} 缺少唯一且逐字一致的正文落位。')
    line_links = []
    used = set()
    for pos, line in enumerate(given_lines, 1):
        lid = line.get('id', f'L{pos:03}')
        if line.get('deferred') is True:
            continue
        wanted = unquote(line['text'].strip())
        matching = [e for eid, e in by_id.items() if eid in spans and eid not in used and
                    e['kind'] == 'speech' and e.get('speaker_id') == line['actor_id'] and
                    (not e.get('line_ids') or lid in e['line_ids'])]
        # The line may be spoken and then followed by more words in the same quote
        # ("一碗。就一碗。" 后面再接一句), which still honors the verbatim contract.
        # Evidence points at the given line itself, not the whole adopted speech.
        found = None
        for e in matching:
            span = spans[e['id']]
            runs = [run for run in runs_for(strip_breaks(unquote(e['text'])))
                    if run['start'] == span['start'] and run['end'] == span['end']]
            for run in runs:
                at = run['key'].find(wanted)
                if at < 0:
                    continue
                if run['key'] == wanted:
                    # 整句就是这句给定句时，引号属于这句台词，一起标出来。
                    found = {'line_id': lid, 'actor_id': line['actor_id'], 'event_id': e['id'],
                             'start': run['start'], 'end': run['end']}
                else:
                    # 给定句嵌在更长的台词里：证据只标这句本身，不标整段引号。
                    found = {'line_id': lid, 'actor_id': line['actor_id'], 'event_id': e['id'],
                             'start': run['index'][at],
                             'end': run['index'][at + len(wanted) - 1] + 1}
                break
            if found:
                break
        if not matching:
            issues.append(f'{lid} 没有由指定角色说出对白。')
        elif found is None:
            issues.append(f'{lid} 的对白没有逐字出现：{wanted[:24]}')
        else:
            used.add(found['event_id'])
            shown = text[found['start']:found['end']]
            # 长台词拆成多个引号段时，给定句可能落在某一段内部，不带引号。
            if (shown[:1] in OPEN_QUOTES and shown[-1:] in CLOSE_QUOTES
                    and unquote(shown) == wanted) or strip_breaks(shown) == wanted:
                line_links.append(found)
            else:
                issues.append(f'{lid} 的正文范围与给定句不一致。')
    return list(spans.values()), line_links, issues


QUOTE_PAIRS = {'“': '”', '‘': '’', '「': '」', '『': '』'}


def quote_ranges(text):
    """Return (start, end) offsets of balanced quote blocks, end exclusive."""
    ranges, stack = [], []
    for i, char in enumerate(text):
        if stack and char == QUOTE_PAIRS[stack[-1][0]]:
            ranges.append((stack.pop()[1], i + 1))
        elif char in QUOTE_PAIRS:
            stack.append((char, i))
    return ranges


def overlong_paragraphs(text, cap):
    """Paragraphs longer than cap in the final segmented manuscript.

    Returns the length of each offender. Line breaks inside a quote are allowed
    (a long speech is normally set as several paragraphs), so a paragraph is
    measured whole, quotes included.
    """
    if cap <= 0:
        return []
    return [len(paragraph) for paragraph in text.splitlines()
            if paragraph.strip() and len(paragraph) > cap]


def splits_quote(old, new):
    """True when segmentation changed the quote structure instead of only breaking.

    A long speech may run across paragraphs: the opening quote stays in the first
    paragraph and the closing quote in the last, with the text unchanged. That is
    ordinary paragraphing and stays allowed. What is banned is changing the quote
    count — e.g. closing and reopening a quote to re-wrap it — because that adds or
    removes characters and would break every verbatim comparison.
    """
    kept_old = [i for i, c in enumerate(old) if c not in '\r\n']
    kept_new = [i for i, c in enumerate(new) if c not in '\r\n']
    if len(kept_old) != len(kept_new):
        raise ValueError('分段岗改动了正文文字；只允许调整换行。')
    if without_breaks(old) != without_breaks(new):
        raise ValueError('分段岗改动了正文文字；只允许调整换行。')
    return False


def remap_spans(old, new, spans):
    """Convert Unicode offsets after line-breaking, without changing event content."""
    if without_breaks(old) != without_breaks(new):
        raise ValueError('分段岗改动了正文文字；只允许调整换行。')
    old_count, total = [0], 0
    offsets = []
    for c in old:
        total += c not in '\r\n'
        old_count.append(total)
    for i, c in enumerate(new):
        if c not in '\r\n':
            offsets.append(i)
    if len(offsets) != total:
        raise ValueError('分段岗改动了正文文字；只允许调整换行。')
    result = []
    for span in spans:
        start, end = old_count[span['start']], old_count[span['end']]
        if start >= end:
            raise ValueError('分段导致来源范围丢失。')
        a, b = offsets[start], offsets[end - 1] + 1
        if strip_breaks(new[a:b]) != strip_breaks(old[span['start']:span['end']]):
            raise ValueError('分段破坏了已复核原话或事件的逐字落位。')
        result.append({**span, 'start': a, 'end': b})
    return result


def approved_artifact(run):
    """Return the exact deliverable, never infer approval from a flag or bare review."""
    try:
        if run.get('workflow_version') != WORKFLOW_VERSION or run.get('status') != 'completed' or run.get('phase') != 'done':
            return None
        item = run['approval']
        version = run['draft_version']
        draft = run['draft']
        tasks = {t['id']: t for t in run['tasks']}
        writer, reviewer = tasks[item['writer_task_id']], tasks[item['reviewer_task_id']]
        events = run['events']
        if ([e['id'] for e in events] != item['event_ids'] or item['event_ids'] != version['event_ids'] or
                event_digest(events) != version['event_sha256'] or
                event_digest(run['project']) != version['project_sha256'] or
                version['sha256'] != digest(draft) or item['draft_id'] != version['id'] or
                writer['id'] != version['writer_task_id'] or writer['kind'] != 'writer' or
                writer['status'] != 'completed' or writer['output'] != draft or
                reviewer['kind'] != 'reviewer' or reviewer['status'] != 'completed' or
                reviewer.get('reviewed_version') != version['id'] or
                reviewer.get('reviewed_sha256') != version['sha256'] or
                reviewer['seq'] <= writer['seq'] or reviewer['output']['verdict'] != 'pass' or
                reviewer['output'].get('issues') != [] or reviewer['output'] != run['review'] or
                version.get('mechanical_issues')):
            return None
        segment_id = item.get('segmenter_task_id')
        result = run['final_draft'] if segment_id else draft
        if segment_id:
            segment = tasks[segment_id]
            if (segment['kind'] != 'segmenter' or segment['status'] != 'completed' or
                    segment['seq'] <= reviewer['seq'] or segment['output'] != result or
                    without_breaks(result) != without_breaks(draft)):
                return None
        elif run['project'].get('para_max_len', 100) > 0:
            return None
        if not result or item['sha256'] != digest(result):
            return None
        evidence = item['event_spans']
        expected = remap_spans(draft, result, version['event_spans']) if segment_id else version['event_spans']
        if evidence != expected:
            return None
        _, links, issues = landing_evidence(result, events, run['project'].get('given_lines', []), evidence)
        if issues or links != item['line_links']:
            return None
        return {**item, 'text': result}
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None
