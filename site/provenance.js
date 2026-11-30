/* Pure, dependency-free source mapping for the author view. No DOM or HTML.
 *
 * Offsets are JavaScript UTF-16 offsets, end-exclusive. Concatenating segment.text
 * always reconstructs the displayed draft (run.draft by default). Only reader-visible
 * events in that version's snapshot supply matchable text;
 * task inputs, private_thought, memories and pending candidates are never searched.
 *
 * task_id identifies the wording producer; candidate_task_id identifies the actor
 * attempt; adoption_task_id identifies a verified controller adoption. Missing or
 * ambiguous links are null. The versioned writer and optional segmenter are
 * checked against the displayed text; old records use exact writer output only.
 * All task attempts count in rounds (ordered by numeric seq, with input order
 * as a tie-breaker); actor_turn counts actor attempts, not spent actor budget.
 *
 * Legend order is run.agents order, including currently unused agents. _author and
 * _unknown are neutral UI categories, not additional agents/color indices.
 * alternatives use the same source metadata as segments, without text/offsets.
 */
(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.StoryProvenance = factory();
}(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const own = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
  const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
  const array = value => Array.isArray(value) ? value : [];
  const id = value => typeof value === 'string' && value.length ? value : null;
  const seq = task => Number.isFinite(task.seq) ? task.seq : null;
  const completed = task => object(task) && task.status === 'completed' && !task.error &&
    !(object(task.decision) && task.decision.adopted === false);
  const word = /[\p{L}\p{N}\p{M}\p{Pc}]/u;
  const unspaced = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
  const lineBreak = /[\r\n\u2028\u2029]/;
  const quotes = new Map([['“', '”'], ['‘', '’'], ['「', '」'], ['『', '』'], ['"', '"'], ["'", "'"]]);
  const closers = new Set(quotes.values());
  const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;

  // Line breaks are layout, not wording: a segmented paragraph may wrap inside a
  // long action or a quoted line. Search a break-stripped copy and map offsets back.
  function flatView(text) {
    const pieces = [], index = [];
    for (let i = 0; i < text.length; i++) {
      if (lineBreak.test(text[i])) continue;
      pieces.push(text[i]);
      index.push(i);
    }
    return { text: pieces.join(''), index };
  }

  function pointBefore(text, offset) {
    if (!offset) return '';
    const last = text.charCodeAt(offset - 1);
    const previous = text.charCodeAt(offset - 2);
    return text.slice(offset - (last >= 0xDC00 && last <= 0xDFFF && previous >= 0xD800 && previous <= 0xDBFF ? 2 : 1), offset);
  }

  function pointAt(text, offset) {
    return offset < text.length ? String.fromCodePoint(text.codePointAt(offset)) : '';
  }

  function boundary(text, offset) {
    const before = text.charCodeAt(offset - 1);
    const after = text.charCodeAt(offset);
    return !(before >= 0xD800 && before <= 0xDBFF && after >= 0xDC00 && after <= 0xDFFF);
  }

  // Do not invent Chinese word segmentation. Short unspaced text is handled by
  // the stricter quote/paragraph rule below; spaced-language words need edges.
  function wholeWord(text, start, end) {
    const first = pointAt(text, start), last = pointBefore(text, end);
    const previous = pointBefore(text, start), next = pointAt(text, end);
    return !(word.test(first) && !unspaced.test(first) && word.test(previous)) &&
      !(word.test(last) && !unspaced.test(last) && word.test(next));
  }

  function standalone(text, start, end) {
    for (let i = start - 1; i >= 0 && !lineBreak.test(text[i]); i--) {
      if (!/\s/.test(text[i])) return false;
    }
    for (let i = end; i < text.length && !lineBreak.test(text[i]); i++) {
      if (!/\s/.test(text[i])) return false;
    }
    return true;
  }

  // Parse pairs once so a closing ASCII quote and the next opening quote cannot
  // be mistaken for an enclosing pair. Existing/nested quote marks stay intact.
  function quoteBlocks(text) {
    const inside = new Map(), outside = new Set(), stack = [];
    for (let i = 0; i < text.length; i++) {
      const ch = text[i];
      if (!quotes.has(ch) && !closers.has(ch)) continue;
      let slashes = 0;
      for (let j = i - 1; j >= 0 && text[j] === '\\'; j--) slashes++;
      if (slashes % 2) continue;
      if (ch === "'" && /[A-Za-z0-9]/.test(text[i - 1] || '') && /[A-Za-z0-9]/.test(text[i + 1] || '')) continue;
      const top = stack[stack.length - 1];
      if (top && quotes.get(top.ch) === ch) {
        stack.pop();
        inside.set((top.start + 1) + ':' + i, { start: top.start, end: i + 1 });
        outside.add(top.start + ':' + (i + 1));
      } else if (quotes.has(ch)) stack.push({ ch, start: i });
    }
    return { inside, outside };
  }

  function buildProvenance(input, { final = false } = {}) {
    const run = object(input) ? input : {};
    const versioned = run.workflow_version === 2;
    const version = object(run.draft_version) ? run.draft_version : {};
    const approval = final && run.delivery?.approved === true ? run.approval : null;
    const original = typeof run.draft === 'string' ? run.draft : '';
    const isSegmented = Boolean(approval?.segmenter_task_id && typeof run.final_draft === 'string');
    const draft = isSegmented ? run.final_draft : original;
    const agents = new Map(), legend = [];
    for (const agent of array(run.agents)) {
      if (!object(agent) || !id(agent.id) || agents.has(agent.id) || agent.id === '_author' || agent.id === '_unknown') continue;
      const item = {
        agent_id: agent.id,
        name: typeof agent.name === 'string' ? agent.name : agent.id,
        role: typeof agent.role === 'string' ? agent.role : '',
        color_index: legend.length
      };
      agents.set(agent.id, item);
      legend.push(item);
    }

    const ordered = array(run.tasks).filter(object).map((task, index) => ({ task, index }));
    ordered.sort((a, b) => (seq(a.task) ?? Infinity) - (seq(b.task) ?? Infinity) || a.index - b.index);
    const tasks = new Map(), positions = new Map(), counts = new Map(), rounds = {};
    let actorTurn = 0;
    ordered.forEach(({ task }, index) => {
      const aid = id(task.agent_id), tid = id(task.id);
      const round = (counts.get(aid) || 0) + 1;
      counts.set(aid, round);
      if (task.kind === 'actor') actorTurn++;
      if (!tid) return;
      if (tasks.has(tid)) {
        tasks.set(tid, null); // A repeated ID cannot identify a unique source.
        delete rounds[tid];
      } else {
        tasks.set(tid, task);
        positions.set(tid, index);
        Object.defineProperty(rounds, tid, {
          value: { task_seq: seq(task), agent_round: round, actor_turn: task.kind === 'actor' ? actorTurn : null },
          configurable: true, enumerable: true
        });
      }
    });

    const isWriter = task => completed(task) && task.kind === 'writer' && task.agent_id === 'writer';
    let writer = null;
    if (versioned) {
      const known = tasks.get(version.writer_task_id);
      const segmenter = tasks.get(approval?.segmenter_task_id);
      const segmentVerified = !isSegmented || (completed(segmenter) && segmenter.kind === 'segmenter' &&
        segmenter.output === draft && draft.replace(/\r\n|\n/g, '') === original.replace(/\r\n|\n/g, '') &&
        positions.get(segmenter.id) > positions.get(known?.id));
      if (version.id && isWriter(known) && known.output === original && segmentVerified &&
          (!approval || (approval.draft_id === version.id && approval.writer_task_id === known.id))) writer = known;
    } else {
      for (const { task } of ordered) {
        if (tasks.get(task.id) === task && isWriter(task) && (task.output === draft || task.raw_output === draft)) writer = task;
      }
    }
    const writerId = writer ? writer.id : null;
    const eventIds = new Set(array(version.event_ids));
    const displayEvents = array(run.events).filter(event => object(event) && event.reader_visible !== false &&
      (!versioned || (writer && eventIds.has(event.id))));
    const afterWriter = task => writer && positions.get(task.id) > positions.get(writer.id);
    const name = aid => agents.has(aid) ? agents.get(aid).name : aid;
    const sourceMeta = (event, overrides) => Object.assign({
      agent_id: '_unknown', kind: 'unknown', event_ids: id(event.id) ? [event.id] : [],
      task_id: null, candidate_task_id: null, adoption_task_id: null,
      writer_task_id: writerId, match: 'unresolved',
      label: '来源未核验 · 采用事件逐字匹配',
      explanation: '正文逐字包含当前采用事件，但现有任务记录不足以核验其文字来源。'
    }, overrides);
    const unresolved = (event, reason, candidateId) => [sourceMeta(event, {
      candidate_task_id: candidateId || null,
      explanation: '正文逐字匹配当前事件' + (id(event.id) ? ' ' + event.id : '') + '；' + reason + '，不能归因给角色或主控。'
    })];

    const controllers = ordered.map(entry => entry.task).filter(task =>
      tasks.get(task.id) === task && task.kind === 'controller' && task.agent_id === 'controller' && completed(task) &&
      object(task.output) && object(task.output.adoption) && task.output.adoption.verdict === 'accept');

    function adoptedEventMatches(adopted, event, source) {
      return object(adopted) && adopted.kind === event.kind && adopted.text === event.text &&
        (!own(adopted, 'speaker_id') || adopted.speaker_id === source.agent_id) &&
        (!own(adopted, 'source_task_id') || adopted.source_task_id === source.id);
    }

    function sources(event) {
      if (!object(event) || typeof event.text !== 'string' || !event.text.trim()) return [];
      if (event.verdict && event.verdict !== 'accept') return [];
      if (event.source_task_id === 'initial') {
        if (!['speech', 'action', 'observation', 'thought'].includes(event.kind)) return [];
        return [sourceMeta(event, {
          agent_id: '_author', kind: 'initial', task_id: 'initial', match: 'exact',
          label: '作者初始设定 · 采用原文',
          explanation: '正文与作者提供的初始事件' + (id(event.id) ? ' ' + event.id : '') + '逐字一致；说话人身份不代表该文字由角色任务生成。'
        })];
      }
      if (!['speech', 'action', 'thought', 'observation'].includes(event.kind)) return [];
      const source = tasks.get(event.source_task_id);
      if (!source) return unresolved(event, '来源任务缺失或 ID 不唯一', id(event.source_task_id));
      if (!completed(source) || afterWriter(source)) return [];
      if (own(source, 'decision') && (!object(source.decision) || source.decision.verdict !== 'accept')) return [];
      const staff = source.kind === 'staff' && event.kind === 'observation';
      if ((!staff && (source.kind !== 'actor' || event.kind === 'observation')) || !id(source.agent_id) || !agents.has(source.agent_id) ||
          ['controller', 'writer', 'reviewer', 'segmenter'].includes(source.agent_id)) {
        return unresolved(event, '来源不是已声明角色的完成任务', source.id);
      }
      if (own(event, 'speaker_id') && event.speaker_id !== source.agent_id) return unresolved(event, '事件说话人与来源角色不一致', source.id);
      if (!object(source.output)) return unresolved(event, '角色结构化产物缺失', source.id);
      const decision = object(source.decision) ? source.decision : {};
      if (Array.isArray(decision.events) && !decision.events.some(item => adoptedEventMatches(item, event, source))) {
        return unresolved(event, '角色采用记录未包含这条完整事件', source.id);
      }
      const candidateId = id(decision.candidate_id) || id(event.candidate_id);
      if (id(decision.candidate_id) && id(event.candidate_id) && decision.candidate_id !== event.candidate_id) {
        return unresolved(event, '事件与采用记录的候选 ID 冲突', source.id);
      }
      const matchingAdoptions = candidateId ? controllers.filter(task =>
        positions.get(task.id) > positions.get(source.id) && task.output.adoption.candidate_id === candidateId &&
        array(task.output.adoption.events).some(item => adoptedEventMatches(item, event, source))) : [];
      const adoptions = matchingAdoptions.filter(task => !afterWriter(task) &&
        (!event.adoption_task_id || event.adoption_task_id === task.id));
      // An actor may finish before the writer but only be accepted afterward.
      if (matchingAdoptions.length && matchingAdoptions.every(afterWriter)) return [];
      if ((versioned || staff) && !adoptions.length) return unresolved(event, '缺少与该事件匹配的主控采用任务', source.id);
      if (event.adoption_task_id && !adoptions.length) return unresolved(event, '采用任务不匹配', source.id);
      if (staff && source.output.content !== event.text) return unresolved(event, '事件不等于交代岗完整稿件', source.id);
      const actorWording = staff ? true : event.kind === 'speech' ? source.output.speech === event.text
        : event.kind === 'thought' ? source.output.private_thought === event.text
        : source.output.attempt === event.text;
      if (event.kind === 'speech' && !actorWording) return unresolved(event, '事件对白不等于角色 output.speech 的完整原话', source.id);
      if (event.kind === 'thought' && !actorWording) return unresolved(event, '内心事件不等于角色 output.private_thought 的原文', source.id);
      if (event.kind === 'action' && (typeof source.output.attempt !== 'string' || !source.output.attempt)) {
        return unresolved(event, '角色产物没有有效行动尝试', source.id);
      }
      if (!actorWording && !adoptions.length) return unresolved(event, '动作文字不等于角色 attempt，且没有匹配候选 ID 与完整事件的已完成主控采用记录', source.id);
      const links = adoptions.length ? adoptions : [null];
      return links.map(adoption => {
        const aid = actorWording ? source.agent_id : 'controller';
        const wording = actorWording ?
          (staff ? '交代岗 output.content 的完整稿件' : event.kind === 'speech' ? '角色 output.speech 的完整原话'
            : event.kind === 'thought' ? '角色 output.private_thought 的完整内心原文，角色本人未说出口'
            : '角色 output.attempt 的完整措辞（结果是否成立由采用记录裁定）') :
          '主控 output.adoption.events 的动作裁定原文，不是角色 attempt 原文';
        return sourceMeta(event, {
          agent_id: aid, kind: event.kind, task_id: actorWording ? source.id : adoption.id,
          candidate_task_id: source.id, adoption_task_id: adoption ? adoption.id : null, match: 'exact',
          label: name(aid) + (actorWording
            ? (staff ? ' · 交代稿原文' : event.kind === 'speech' ? ' · 对白原文' : event.kind === 'thought' ? ' · 内心原文（未说出口）' : ' · 动作尝试原文')
            : ' · 动作裁定原文'),
          explanation: '正文逐字匹配采用事件' + (id(event.id) ? ' ' + event.id : '') + '，并核验为' + wording + '；候选任务 ' + source.id +
            (adoption ? '，采用任务 ' + adoption.id + '。' : '；未找到可核验的主控采用任务，采用任务链接留空。')
        });
      });
    }

    const blocks = quoteBlocks(draft), occurrences = new Map();
    const flattened = flatView(draft);
    const oneLine = value => value.replace(/[\r\n]/g, '');
    const offsets = [0];
    if (versioned) for (const unit of draft) offsets.push(offsets.at(-1) + unit.length);
    const storedSpans = new Map();
    for (const span of array(isSegmented ? approval?.event_spans : version.event_spans)) {
      if (!object(span) || !id(span.event_id) || !Number.isInteger(span.start) || !Number.isInteger(span.end) ||
          span.start < 0 || span.end <= span.start || span.end >= offsets.length) continue;
      storedSpans.set(span.event_id, storedSpans.has(span.event_id) ? null : [offsets[span.start], offsets[span.end]]);
    }
    for (const event of displayEvents) {
      const evidence = sources(event);
      if (!evidence.length) continue;
      const length = Array.from(event.text).length;
      const span = storedSpans.get(event.id);
      if (versioned && (span || event.kind !== 'observation')) {
        if (!span) continue;
        const [start, end] = span;
        const shown = draft.slice(start, end);
        // Segmentation may wrap a long action inside the paragraph; line breaks
        // are not text changes and must not invalidate a verified span.
        const flat = value => value.replace(/[\r\n]/g, '');
        const valid = event.kind === 'speech'
          ? blocks.outside.has(start + ':' + end) && shown[0] === '“' && shown.at(-1) === '”' &&
            flat(shown.slice(1, -1)) === flat(event.text.replace(/^“([\s\S]*)”$/, '$1'))
          : flat(shown) === flat(event.text);
        if (!valid) continue;
        const key = start + ':' + end;
        if (!occurrences.has(key)) occurrences.set(key, { start, end, length, evidence: new Map() });
        for (const proof of evidence) occurrences.get(key).evidence.set(JSON.stringify(proof), proof);
        continue;
      }
      if (versioned && event.kind === 'observation') {
        const only = draft.indexOf(event.text);
        if (only >= 0 && draft.indexOf(event.text, only + 1) >= 0) continue;
      }
      // Match on the break-stripped copy so a paragraph wrap inside a verified
      // action or quoted line cannot demote the whole passage to "unverified".
      const needle = oneLine(event.text);
      for (let from = 0; from <= flattened.text.length - needle.length;) {
        const hit = flattened.text.indexOf(needle, from);
        if (hit < 0) break;
        from = hit + 1;
        if (!needle.length) break;
        let start = flattened.index[hit], end = flattened.index[hit + needle.length - 1] + 1;
        if (!boundary(draft, start) || !boundary(draft, end) || !wholeWord(draft, start, end)) continue;
        let quoted = false;
        if (event.kind === 'speech') {
          quoted = blocks.outside.has(start + ':' + end);
          let enclosing = blocks.inside.get(start + ':' + end);
          while (enclosing) {
            quoted = true;
            start = enclosing.start;
            end = enclosing.end;
            enclosing = blocks.inside.get(start + ':' + end);
          }
        }
        if (length < 4 && !quoted && !standalone(draft, start, end)) continue;
        // Group by the original exact occurrence, before extending speech quotes.
        // Identical speech/action text must retain both sources even if only the
        // speech candidate includes surrounding punctuation in its display range.
        const key = hit + ':' + (hit + needle.length);
        if (!occurrences.has(key)) occurrences.set(key, { start, end, length, evidence: new Map() });
        const match = occurrences.get(key);
        match.start = Math.min(match.start, start);
        match.end = Math.max(match.end, end);
        for (const proof of evidence) match.evidence.set(JSON.stringify(proof), proof);
      }
    }

    // Quoted and unquoted source copies can cover the same complete block. Quote
    // punctuation is not evidence that one of those otherwise identical sources
    // supplied this occurrence, even when their stored string lengths differ.
    const displayRanges = new Map();
    for (const match of occurrences.values()) {
      const key = match.start + ':' + match.end;
      const existing = displayRanges.get(key);
      if (!existing) displayRanges.set(key, match);
      else {
        existing.length = Math.max(existing.length, match.length);
        for (const [proofKey, proof] of match.evidence) existing.evidence.set(proofKey, proof);
      }
    }
    // Longest complete source text wins globally; earlier position breaks ties.
    // We never clip a losing phrase into a spurious partial exact match.
    const candidates = Array.from(displayRanges.values()).sort((a, b) =>
      b.length - a.length || (b.end - b.start) - (a.end - a.start) || a.start - b.start || a.end - b.end);
    const occupied = new Uint8Array(draft.length), chosen = [];
    for (const match of candidates) {
      let overlaps = false;
      for (let i = match.start; i < match.end; i++) {
        if (occupied[i]) { overlaps = true; break; }
      }
      if (overlaps) continue;
      occupied.fill(1, match.start, match.end);
      chosen.push(match);
    }
    chosen.sort((a, b) => a.start - b.start);

    const fallback = {
      agent_id: writer ? 'writer' : '_unknown', kind: writer ? 'writer' : 'unknown', event_ids: [],
      task_id: writerId, candidate_task_id: null, adoption_task_id: null, writer_task_id: writerId,
      match: writer ? 'writer' : 'unresolved',
      label: writer ? '主写组织 · 未逐字对应采用原文' : '来源未核验 · 无匹配主写产物',
      explanation: writer ? '已完成主写任务 ' + writerId + ' 的产物与全文完全一致；此段未逐字对应可核验的完整采用原文。这里只确认主写组织，不能据此判断原创内容或改写了哪个角色。' :
        '此段没有可唯一核验的完整采用原文，也没有与全文完全一致的已完成主写产物，来源未确定。'
    };
    const segments = [];
    function append(start, end, meta) {
      if (start < end) segments.push(Object.assign({ start, end, text: draft.slice(start, end) }, meta, { event_ids: meta.event_ids.slice() }));
    }
    let cursor = 0;
    for (const match of chosen) {
      append(cursor, match.start, fallback);
      const alternatives = Array.from(match.evidence.entries()).sort((a, b) => compare(a[0], b[0])).map(entry => entry[1]);
      let meta = alternatives[0];
      if (alternatives.length > 1) {
        meta = {
          agent_id: '_unknown', kind: 'unknown',
          event_ids: Array.from(new Set(alternatives.flatMap(item => item.event_ids))).sort(compare),
          task_id: null, candidate_task_id: null, adoption_task_id: null, writer_task_id: writerId,
          match: 'unresolved', label: '来源不唯一 · 多条采用记录逐字匹配',
          explanation: '这段完整文字同时对应多个事件或采用任务；正文没有足够证据区分来源或轮次，不能任意选取第一条记录。详见 alternatives。',
          alternatives
        };
      }
      append(match.start, match.end, meta);
      cursor = match.end;
    }
    append(cursor, draft.length, fallback);
    return { segments, legend, rounds };
  }

  return { buildProvenance };
}));
