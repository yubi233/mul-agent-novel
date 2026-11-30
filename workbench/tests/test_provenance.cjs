'use strict';

// No packages, providers, or network. Run: node tests/test_provenance.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { buildProvenance } = require('../public/provenance.js');

let passed = 0;
function test(name, body) {
  try {
    body();
    passed++;
    console.log('ok - ' + name);
  } catch (error) {
    console.error('not ok - ' + name);
    throw error;
  }
}

function makeRun(draft = '') {
  return {
    draft,
    agents: [
      { id: 'controller', name: '主控', role: '串行调度' },
      { id: 'ana', name: '安娜', role: '角色' },
      { id: 'bob', name: '鲍勃', role: '角色' },
      { id: 'writer', name: '主写', role: '连续成文' },
      { id: 'reviewer', name: '复核', role: '独立检查' }
    ],
    tasks: [], events: []
  };
}

function addAccepted(run, text, options = {}) {
  const number = run.tasks.length + 1;
  const tid = options.taskId || 'T' + String(number).padStart(3, '0');
  const aid = options.agent || 'ana';
  const kind = options.kind || 'speech';
  const candidate = options.candidate || 'C' + String(number).padStart(3, '0');
  const entry = { kind, text };
  const decision = { candidate_id: candidate, verdict: 'accept', events: [entry] };
  const source = {
    id: tid, seq: options.seq || number, agent_id: aid, kind: 'actor', status: 'completed',
    output: { speech: kind === 'speech' ? text : '', attempt: kind === 'action' ? text : '', private_thought: '' },
    decision
  };
  if (options.output) source.output = options.output;
  run.tasks.push(source);
  const adoption = {
    id: options.adoptionId || 'T' + String(number + 1).padStart(3, '0'), seq: (options.seq || number) + 1,
    agent_id: 'controller', kind: 'controller', status: 'completed',
    output: { adoption: { candidate_id: candidate, verdict: 'accept', events: [{ kind, text }] } }
  };
  if (options.controller !== false) run.tasks.push(adoption);
  const event = { id: options.eventId || 'E' + String(run.events.length + 1).padStart(3, '0'), kind, text, speaker_id: aid, source_task_id: tid };
  run.events.push(event);
  return { source, adoption, event };
}

function addWriter(run, extra = {}) {
  const task = Object.assign({
    id: 'W' + (run.tasks.length + 1), seq: run.tasks.length + 1, agent_id: 'writer', kind: 'writer',
    status: 'completed', output: run.draft, raw_output: run.draft
  }, extra);
  run.tasks.push(task);
  return task;
}

function at(result, text, occurrence = 0) {
  const matching = result.segments.filter(segment => segment.text.includes(text));
  assert.ok(matching[occurrence], 'Missing segment containing ' + JSON.stringify(text));
  return matching[occurrence];
}

function checked(run, options = {}) {
  const snapshot = JSON.stringify(run);
  const result = buildProvenance(run, options);
  const draft = options.final && run.delivery?.approved && run.approval?.segmenter_task_id ? run.final_draft : typeof run.draft === 'string' ? run.draft : '';
  assert.equal(JSON.stringify(run), snapshot, 'Mapping must not mutate the run');
  assert.equal(result.segments.map(segment => segment.text).join(''), draft);
  let cursor = 0;
  for (const segment of result.segments) {
    assert.equal(segment.start, cursor, 'Segments must be contiguous');
    assert.ok(segment.end > segment.start, 'No empty segments');
    assert.equal(segment.text, draft.slice(segment.start, segment.end));
    assert.equal(segment.end - segment.start, segment.text.length, 'Offsets must use UTF-16');
    for (const offset of [segment.start, segment.end]) {
      const before = draft.charCodeAt(offset - 1), after = draft.charCodeAt(offset);
      assert.ok(!(before >= 0xD800 && before <= 0xDBFF && after >= 0xDC00 && after <= 0xDFFF), 'Do not split surrogate pairs');
    }
    assert.ok(['speech', 'action', 'thought', 'observation', 'writer', 'initial', 'unknown'].includes(segment.kind));
    assert.ok(['exact', 'writer', 'unresolved'].includes(segment.match));
    assert.equal(typeof segment.label, 'string');
    assert.equal(typeof segment.explanation, 'string');
    assert.ok(Array.isArray(segment.event_ids));
    for (const key of ['task_id', 'candidate_task_id', 'adoption_task_id', 'writer_task_id']) assert.ok(Object.hasOwn(segment, key));
    cursor = segment.end;
  }
  assert.equal(cursor, draft.length);
  assert.equal(new Set(result.legend.map(item => item.color_index)).size, result.legend.length);
  assert.ok(result.legend.every(item => Number.isInteger(item.color_index) && item.color_index >= 0 && item.color_index <= 19));
  return result;
}

// Public-only excerpt transcribed from the actual completed prerecorded demo.
// Private cards, memories, prompts, raw traces and credentials are not fixtures.
function demoExcerpt() {
  const run = makeRun('“等一下，你是朱竹清吧？”\n\n朱竹清看住了他。\n\n“你怎么知道我的名字？”\n\n“我叫拓跋坤。至于怎么认出你的，现在不方便说。你要走，我不拦。”\n\n“不方便说？那你为什么帮我？”\n\n“在这里看着人被杀，我做不到。你还有什么想问的，可以接着问。”\n\n朱竹清望了一眼巷口，仍与他保持着距离。\n\n“那就在巷口说。”');
  run.agents = [
    { id: 'controller', name: '主控', role: '串行调度' },
    { id: 'tuoba', name: '拓跋坤', role: '角色' },
    { id: 'zhu', name: '朱竹清', role: '角色' },
    { id: 'writer', name: '主写', role: '连续成文' },
    { id: 'reviewer', name: '复核', role: '独立检查' }
  ];
  run.tasks.push({ id: 'T001', seq: 1, agent_id: 'controller', kind: 'controller', status: 'completed', output: { adoption: null } });
  run.events.push({ id: 'E001', kind: 'speech', text: '等一下，你是朱竹清吧？', speaker_id: 'tuoba', source_task_id: 'initial' });
  addAccepted(run, '你怎么知道我的名字？', { agent: 'zhu' });
  addAccepted(run, '我叫拓跋坤。至于怎么认出你的，现在不方便说。你要走，我不拦。', { agent: 'tuoba' });
  addAccepted(run, '不方便说？那你为什么帮我？', { agent: 'zhu' });
  addAccepted(run, '在这里看着人被杀，我做不到。你还有什么想问的，可以接着问。', { agent: 'tuoba' });
  const last = addAccepted(run, '那就在巷口说。', { agent: 'zhu' });
  const action = { kind: 'action', text: '朱竹清望了一眼巷口，仍与少年保持距离。' };
  last.source.output.attempt = action.text;
  last.source.decision.events.push(action);
  last.adoption.output.adoption.events.push(action);
  run.events.push({ ...action, id: 'E007', speaker_id: 'zhu', source_task_id: 'T010' });
  addWriter(run, { id: 'T012' });
  run.tasks.push({ id: 'T013', seq: 13, agent_id: 'reviewer', kind: 'reviewer', status: 'completed' });
  return run;
}

function assertDemo(run) {
  const result = checked(run);
  const exact = result.segments.filter(segment => segment.match === 'exact');
  assert.deepEqual(exact.map(segment => segment.event_ids), [['E001'], ['E002'], ['E003'], ['E004'], ['E005'], ['E006']]);
  assert.equal(exact[0].agent_id, '_author');
  assert.equal(exact[0].kind, 'initial');
  assert.equal(exact[0].task_id, 'initial');
  assert.equal(exact[0].candidate_task_id, null);
  assert.equal(exact[1].agent_id, 'zhu');
  assert.equal(exact[1].candidate_task_id, 'T002');
  assert.equal(exact[1].adoption_task_id, 'T003');
  assert.ok(exact.every(segment => segment.text.startsWith('“') && segment.text.endsWith('”')));
  assert.ok(result.segments.every(segment => segment.writer_task_id === 'T012'));
  assert.equal(at(result, '朱竹清看住了他。').kind, 'writer');
  assert.equal(at(result, '朱竹清望了一眼巷口，仍与他保持着距离。').kind, 'writer');
  assert.equal(result.segments.some(segment => segment.event_ids.includes('E007')), false, 'Paraphrased action must not fuzzy-match');
  assert.deepEqual(result.rounds.T010, { task_seq: 10, agent_round: 3, actor_turn: 5 });
  assert.deepEqual(result.rounds.T011, { task_seq: 11, agent_round: 6, actor_turn: null });
  return result;
}

test('real prerecorded demo wording and source chains', () => assertDemo(demoExcerpt()));

test('current local demo files obey the same contract when present', () => {
  const directory = path.join(__dirname, '../data/runs');
  if (!fs.existsSync(directory)) return;
  let count = 0;
  for (const filename of fs.readdirSync(directory)) {
    if (!filename.endsWith('.json')) continue;
    const run = JSON.parse(fs.readFileSync(path.join(directory, filename), 'utf8'));
    if (run.mode === 'demo' && run.status === 'completed' && run.draft === demoExcerpt().draft) {
      assertDemo(run);
      count++;
    }
  }
  console.log('  verified ' + count + ' local completed demo run(s); embedded public excerpt always tested');
});

test('author speech and observations never become fake actor output', () => {
  const run = makeRun('“是你回来了吗？”\n门外已经亮起灯火。');
  run.events = [
    { id: 'I1', text: '是你回来了吗？', kind: 'speech', source_task_id: 'initial', speaker_id: 'ana' },
    { id: 'I2', text: '门外已经亮起灯火。', kind: 'observation', source_task_id: 'initial', speaker_id: 'world' }
  ];
  const result = checked(run);
  for (const segment of result.segments.filter(item => item.event_ids.length)) {
    assert.equal(segment.agent_id, '_author');
    assert.equal(segment.kind, 'initial');
    assert.equal(segment.match, 'exact');
  }
  assert.equal(result.segments.filter(item => item.event_ids.length).length, 2);
});

test('private thoughts, rejected, failed, cancelled and future candidates never supply matches', () => {
  const run = makeRun('私密念头不能归因。\n被拒绝的完整台词。\n出错的完整台词。\n未完成的完整台词。\n仅归档的完整台词。\n未来候选的完整台词。\n角色记忆不可搜索。\n提示输入不可搜索。');
  const accepted = addAccepted(run, '真正采用的完整台词。');
  accepted.source.output.private_thought = '私密念头不能归因。';
  accepted.source.input = { content: '提示输入不可搜索。' };
  run.events.push({ id: 'BAD_THOUGHT', source_task_id: accepted.source.id, kind: 'private_thought', text: accepted.source.output.private_thought });
  const rejected = addAccepted(run, '被拒绝的完整台词。');
  rejected.source.decision.verdict = 'reject';
  const failed = addAccepted(run, '出错的完整台词。');
  failed.source.status = 'error';
  const pending = addAccepted(run, '未完成的完整台词。');
  pending.source.status = 'running';
  const cancelled = addAccepted(run, '仅归档的完整台词。');
  cancelled.source.decision = { adopted: false };
  const future = addAccepted(run, '未来候选的完整台词。');
  run.events.splice(run.events.indexOf(future.event), 1);
  run.pending_candidate = { speech: '未来候选的完整台词。', task_id: future.source.id };
  run.actor_memories = { ana: [{ text: '角色记忆不可搜索。' }] };
  addWriter(run);
  const result = checked(run);
  assert.ok(result.segments.every(segment => segment.kind === 'writer' && segment.event_ids.length === 0));
  assert.equal(result.rounds[pending.source.id].actor_turn, 4, 'Failed and pending attempts count');
});

test('only exact completed writer output or raw output permits writer fallback', () => {
  const run = makeRun('正文完全保留。\n\n也保留换行。');
  const stale = addWriter(run, { output: 'old draft', raw_output: 'old draft' });
  assert.equal(checked(run).segments[0].agent_id, '_unknown');
  stale.output = run.draft + ' ';
  assert.equal(checked(run).segments[0].match, 'unresolved', 'No trimming or fuzzy match');
  stale.output = run.draft;
  stale.status = 'running';
  assert.equal(checked(run).segments[0].match, 'unresolved');
  stale.status = 'completed';
  stale.error = 'invalid response';
  assert.equal(checked(run).segments[0].match, 'unresolved');
  stale.error = null;
  stale.output = null;
  stale.raw_output = run.draft;
  const latest = addWriter(run, { id: 'FINAL', seq: 99 });
  addWriter(run, { id: 'LATER_STALE', seq: 100, output: 'different', raw_output: 'different' });
  run.tasks.reverse();
  const segment = checked(run).segments[0];
  assert.equal(segment.agent_id, 'writer');
  assert.equal(segment.writer_task_id, latest.id);
  assert.equal(segment.task_id, latest.id);
  assert.equal(segment.label, '主写组织 · 未逐字对应采用原文');
  assert.ok(segment.explanation.includes('不能据此判断原创内容或改写了哪个角色'));
});

test('accepted duplicate wording across agents is unknown with complete alternatives', () => {
  const run = makeRun('“请先听我解释。”\n“请先听我解释。”');
  const a = addAccepted(run, '请先听我解释。', { agent: 'ana' });
  const b = addAccepted(run, '请先听我解释。', { agent: 'bob' });
  const writer = addWriter(run);
  const result = checked(run);
  const matches = result.segments.filter(segment => segment.event_ids.length);
  assert.equal(matches.length, 2);
  for (const segment of matches) {
    assert.equal(segment.agent_id, '_unknown');
    assert.equal(segment.kind, 'unknown');
    assert.equal(segment.match, 'unresolved');
    assert.equal(segment.task_id, null);
    assert.equal(segment.candidate_task_id, null);
    assert.equal(segment.writer_task_id, writer.id);
    assert.deepEqual(segment.event_ids, [a.event.id, b.event.id]);
    assert.deepEqual(new Set(segment.alternatives.map(item => item.task_id)), new Set([a.source.id, b.source.id]));
    assert.ok(segment.alternatives.every(item => item.adoption_task_id));
  }
  run.events.reverse();
  assert.deepEqual(checked(run), result, 'Ambiguity must not depend on event order');
});

test('identical speech and action text remain ambiguous despite speech quote expansion', () => {
  const run = makeRun('“她望着窗外没有说话。”');
  const speech = addAccepted(run, '她望着窗外没有说话。');
  const action = addAccepted(run, '她望着窗外没有说话。', { agent: 'bob', kind: 'action' });
  const result = checked(run);
  const segment = result.segments[0];
  assert.equal(segment.text, run.draft);
  assert.equal(segment.agent_id, '_unknown');
  assert.equal(segment.alternatives.length, 2);
  assert.deepEqual(segment.event_ids, [speech.event.id, action.event.id]);
  run.events.reverse();
  assert.deepEqual(checked(run), result);
});

test('identical wording from two rounds of the same actor is also ambiguous', () => {
  const run = makeRun('“我已经准备好了。”');
  addAccepted(run, '我已经准备好了。');
  addAccepted(run, '我已经准备好了。');
  const segment = checked(run).segments[0];
  assert.equal(segment.agent_id, '_unknown');
  assert.equal(segment.alternatives.length, 2);
  assert.ok(segment.alternatives.every(item => item.agent_id === 'ana'));
});

test('repeated occurrences from one source remain attributable, duplicate records do not create a second source', () => {
  const run = makeRun('“请慢一点走。”\n“请慢一点走。”');
  const entry = addAccepted(run, '请慢一点走。');
  run.events.push({ ...entry.event });
  const exact = checked(run).segments.filter(item => item.match === 'exact');
  assert.equal(exact.length, 2);
  assert.ok(exact.every(item => item.agent_id === 'ana' && !item.alternatives));
});

test('short speech needs a complete quote block or a standalone paragraph', () => {
  const run = makeRun('带路人走在道路上。\n“带路”\n"带路"\n「带路」\n带路\n“请带路吧”\n路过。\n路\n这是路标。');
  const short = addAccepted(run, '带路');
  const single = addAccepted(run, '路', { agent: 'bob' });
  const exact = checked(run).segments.filter(item => item.match === 'exact');
  assert.deepEqual(exact.filter(item => item.event_ids[0] === short.event.id).map(item => item.text), ['“带路”', '"带路"', '「带路」', '带路']);
  assert.deepEqual(exact.filter(item => item.event_ids[0] === single.event.id).map(item => item.text), ['路']);
});

test('quotes do not qualify short action text and ASCII closing/opening quotes are not a block', () => {
  const run = makeRun('“抬手”\n抬手\n"甲"带路"乙"\n"带路"');
  const action = addAccepted(run, '抬手', { kind: 'action' });
  const speech = addAccepted(run, '带路', { agent: 'bob' });
  const result = checked(run);
  assert.deepEqual(result.segments.filter(item => item.event_ids[0] === action.event.id).map(item => item.text), ['抬手']);
  assert.deepEqual(result.segments.filter(item => item.event_ids[0] === speech.event.id).map(item => item.text), ['"带路"']);
});

test('already quoted and nested speech preserves each punctuation character exactly once', () => {
  const run = makeRun('“「带路」”\n“先听我把话说完。”\n"Don\'t leave me."');
  addAccepted(run, '「带路」');
  addAccepted(run, '“先听我把话说完。”', { agent: 'bob' });
  addAccepted(run, "Don't leave me.");
  const exact = checked(run).segments.filter(item => item.match === 'exact');
  assert.deepEqual(exact.map(item => item.text), ['“「带路」”', '“先听我把话说完。”', '"Don\'t leave me."']);
});

test('quoted and unquoted copies of the same speech do not manufacture uniqueness', () => {
  const run = makeRun('“请听我把话说完。”');
  addAccepted(run, '请听我把话说完。');
  addAccepted(run, '“请听我把话说完。”', { agent: 'bob' });
  const result = checked(run);
  assert.equal(result.segments.length, 1);
  assert.equal(result.segments[0].agent_id, '_unknown');
  assert.equal(result.segments[0].alternatives.length, 2);
});

test('matching a substring of a larger quote never consumes that quote punctuation', () => {
  const run = makeRun('“我会在这里等你。然后一起离开。”');
  addAccepted(run, '我会在这里等你。');
  const exact = checked(run).segments.find(item => item.match === 'exact');
  assert.equal(exact.text, '我会在这里等你。');
  assert.equal(exact.start, 1);
});

test('complete longer phrase wins overlap without clipping the shorter event', () => {
  const run = makeRun('“我们现在马上离开这里。”\n现在马上离开');
  const short = addAccepted(run, '现在马上离开');
  const long = addAccepted(run, '我们现在马上离开这里。', { agent: 'bob' });
  const result = checked(run);
  assert.equal(result.segments[0].agent_id, 'bob');
  assert.deepEqual(result.segments[0].event_ids, [long.event.id]);
  assert.equal(result.segments[0].text, '“我们现在马上离开这里。”');
  assert.deepEqual(result.segments.at(-1).event_ids, [short.event.id]);
  run.events.reverse();
  assert.deepEqual(checked(run), result);
});

test('equal-length crossing overlaps choose the earlier complete phrase deterministically', () => {
  const run = makeRun('甲乙丙丁戊己庚辛');
  addAccepted(run, '甲乙丙丁戊');
  addAccepted(run, '丁戊己庚辛', { agent: 'bob' });
  const result = checked(run);
  assert.equal(result.segments[0].text, '甲乙丙丁戊');
  assert.equal(result.segments[0].agent_id, 'ana');
  assert.equal(result.segments[1].text, '己庚辛');
  assert.equal(result.segments[1].match, 'unresolved');
});

test('Latin word boundaries prevent unrelated substrings and preserve decomposed characters', () => {
  const run = makeRun('cartwheel chart\ncart\n"cart"\ncartoon\n e\u0301clair \n clair ');
  addAccepted(run, 'cart');
  addAccepted(run, 'clair', { agent: 'bob' });
  const exact = checked(run).segments.filter(item => item.match === 'exact');
  assert.deepEqual(exact.map(item => item.text), ['cart', '"cart"', 'clair']);
});

test('UTF-16 offsets preserve emoji, combining text, and short-text code-point boundaries', () => {
  const run = makeRun('😀前言\n“走吧🚀朋友！”\n尾声🧭\n🛤️😀\n🛤️😀继续\n“😀”');
  addAccepted(run, '走吧🚀朋友！');
  addAccepted(run, '🛤️😀', { agent: 'bob' });
  addAccepted(run, '😀');
  // An invalid half-surrogate source must not split an actual emoji.
  addAccepted(run, '\uDE00');
  const result = checked(run);
  const speech = at(result, '走吧🚀朋友！');
  assert.equal(speech.start, run.draft.indexOf('“走吧'));
  assert.equal(speech.text, '“走吧🚀朋友！”');
  const short = result.segments.filter(item => item.agent_id === 'bob');
  assert.equal(short.length, 1);
  assert.equal(short[0].text, '🛤️😀');
  assert.equal(at(result, '🛤️😀继续').match, 'unresolved');
});

test('malicious text stays literal data in CommonJS and browser UMD', () => {
  const payload = '<img src=x onerror="globalThis.pwned=true"><script>throw 1</script>&';
  const run = makeRun('“' + payload + '”');
  run.agents[1].name = '<svg onload=attack()>';
  addAccepted(run, payload);
  const result = checked(run);
  assert.equal(result.segments[0].text, run.draft);
  assert.ok(result.segments[0].label.includes('<svg onload=attack()>'));
  const context = { window: {} };
  const code = fs.readFileSync(path.join(__dirname, '../public/provenance.js'), 'utf8');
  vm.runInNewContext(code, context, { filename: 'provenance.js' });
  assert.equal(typeof context.window.StoryProvenance.buildProvenance, 'function');
  const browserResult = context.window.StoryProvenance.buildProvenance(run);
  assert.deepEqual(JSON.parse(JSON.stringify(browserResult)), result);
  assert.equal(context.pwned, undefined);
  assert.deepEqual(Object.keys(context.window.StoryProvenance), ['buildProvenance']);
});

test('same-role colors are unique in declared order and stable when tasks append', () => {
  const run = makeRun();
  run.agents.splice(3, 0, ...Array.from({ length: 15 }, (_, index) => ({ id: 'extra' + index, name: '角色' + index, role: '角色' })));
  const before = checked(run).legend;
  assert.equal(before.length, 20);
  assert.deepEqual(before.map(item => item.color_index), Array.from({ length: 20 }, (_, index) => index));
  assert.notEqual(before[1].color_index, before[2].color_index);
  addAccepted(run, '下一个角色的完整台词。', { agent: 'bob' });
  addAccepted(run, '之后才发言的完整台词。', { agent: 'ana' });
  addWriter(run);
  assert.deepEqual(checked(run).legend, before);
  run.tasks.reverse();
  assert.deepEqual(checked(run).legend, before);
});

test('rounds use real sequence and count all attempts, independent of display order', () => {
  const run = makeRun();
  run.tasks = [
    { id: 'T40', seq: 40, agent_id: 'bob', kind: 'actor', status: 'completed' },
    { id: 'T10', seq: 10, agent_id: 'ana', kind: 'actor', status: 'error' },
    { id: 'T20', seq: 20, agent_id: 'controller', kind: 'controller', status: 'error' },
    { id: 'T30', seq: 30, agent_id: 'ana', kind: 'actor', status: 'running' },
    { id: 'T50', seq: 50, agent_id: 'controller', kind: 'controller', status: 'completed' },
    { id: 'T60', seq: 60, agent_id: 'writer', kind: 'writer', status: 'completed' }
  ];
  const rounds = checked(run).rounds;
  assert.deepEqual(rounds.T10, { task_seq: 10, agent_round: 1, actor_turn: 1 });
  assert.deepEqual(rounds.T30, { task_seq: 30, agent_round: 2, actor_turn: 2 });
  assert.deepEqual(rounds.T40, { task_seq: 40, agent_round: 1, actor_turn: 3 });
  assert.deepEqual(rounds.T50, { task_seq: 50, agent_round: 2, actor_turn: null });
  assert.deepEqual(rounds.T60, { task_seq: 60, agent_round: 1, actor_turn: null });
});

test('unchanged adopted action belongs to actor wording; adjusted result belongs to controller', () => {
  const run = makeRun('她伸手扶住了门框。\n门被推开了一条窄缝。');
  const actor = addAccepted(run, '她伸手扶住了门框。', { kind: 'action' });
  const controller = addAccepted(run, '门被推开了一条窄缝。', {
    kind: 'action', agent: 'bob', output: { speech: '', attempt: '尝试推开门。', private_thought: '' }
  });
  const result = checked(run);
  assert.equal(at(result, '她伸手扶住了门框。').agent_id, 'ana');
  const adjudicated = at(result, '门被推开了一条窄缝。');
  assert.equal(adjudicated.agent_id, 'controller');
  assert.equal(adjudicated.kind, 'action');
  assert.equal(adjudicated.task_id, controller.adoption.id);
  assert.equal(adjudicated.candidate_task_id, controller.source.id);
  assert.equal(adjudicated.adoption_task_id, controller.adoption.id);
  assert.ok(adjudicated.explanation.includes('不是角色 attempt 原文'));
  assert.equal(at(result, actor.event.text).task_id, actor.source.id);
});

test('adoption must match completed controller, candidate ID and exact kind/text', () => {
  for (const corrupt of [
    item => { item.adoption.status = 'running'; },
    item => { item.adoption.status = 'error'; },
    item => { item.adoption.error = 'invalid output'; },
    item => { item.adoption.kind = 'reviewer'; },
    item => { item.adoption.agent_id = 'ana'; },
    item => { item.adoption.output.adoption.candidate_id = 'UNRELATED'; },
    item => { item.adoption.output.adoption.verdict = 'reject'; },
    item => { item.adoption.output.adoption.events[0].text += '修改'; },
    item => { item.adoption.output.adoption.events[0].kind = 'speech'; },
    item => { item.adoption.seq = 0; },
    item => { item.event.candidate_id = 'CONFLICT'; }
  ]) {
    const run = makeRun('门被推开了一条窄缝。');
    const entry = addAccepted(run, run.draft, { kind: 'action', output: { speech: '', attempt: '尝试推门。' } });
    corrupt(entry);
    addWriter(run);
    const segment = checked(run).segments[0];
    assert.equal(segment.agent_id, '_unknown');
    assert.equal(segment.match, 'unresolved');
    assert.equal(segment.task_id, null);
    assert.equal(segment.adoption_task_id, null);
    assert.deepEqual(segment.event_ids, [entry.event.id]);
  }
});

test('candidate ID can come from event only when decision does not provide it', () => {
  const run = makeRun('门被推开了一条窄缝。');
  const entry = addAccepted(run, run.draft, { kind: 'action', output: { speech: '', attempt: '尝试推门。' } });
  delete entry.source.decision;
  entry.event.candidate_id = entry.adoption.output.adoption.candidate_id;
  assert.equal(checked(run).segments[0].agent_id, 'controller');
  delete entry.event.candidate_id;
  assert.equal(checked(run).segments[0].agent_id, '_unknown', 'Never guess candidate IDs from task ID conventions');
});

test('multiple valid adoption tasks keep ambiguous source chains', () => {
  const run = makeRun('门被推开了一条窄缝。');
  const entry = addAccepted(run, run.draft, { kind: 'action', output: { speech: '', attempt: '尝试推门。' } });
  run.tasks.push({ ...entry.adoption, id: 'T003', seq: 3 });
  const segment = checked(run).segments[0];
  assert.equal(segment.agent_id, '_unknown');
  assert.equal(segment.alternatives.length, 2);
  assert.deepEqual(segment.alternatives.map(item => item.adoption_task_id).sort(), ['T002', 'T003']);
});

test('missing actor source, mismatched speech and wrong speaker remain explicitly unverified', () => {
  for (const corrupt of [
    (run, item) => { run.tasks = run.tasks.filter(task => task.id !== item.source.id); },
    (run, item) => { item.source.output.speech = '与当前事件不同的原话。'; },
    (run, item) => { item.event.speaker_id = 'bob'; },
    (run, item) => { item.source.output = null; },
    (run, item) => { item.source.kind = 'reviewer'; },
    (run, item) => { item.source.decision.events = []; },
    (run, item) => { run.tasks.push({ ...item.source }); },
    (run, item) => { item.source.agent_id = 'undeclared'; }
  ]) {
    const run = makeRun('“这句话需要核验来源。”');
    const entry = addAccepted(run, '这句话需要核验来源。');
    corrupt(run, entry);
    addWriter(run);
    const segment = checked(run).segments[0];
    assert.equal(segment.agent_id, '_unknown');
    assert.equal(segment.kind, 'unknown');
    assert.equal(segment.match, 'unresolved');
    assert.deepEqual(segment.event_ids, [entry.event.id]);
    assert.equal(segment.task_id, null);
  }
});

test('valid actor wording can have an honestly absent adoption link', () => {
  const run = makeRun('“这句话确实来自角色。”');
  const entry = addAccepted(run, '这句话确实来自角色。', { controller: false });
  delete entry.source.decision;
  const segment = checked(run).segments[0];
  assert.equal(segment.agent_id, 'ana');
  assert.equal(segment.match, 'exact');
  assert.equal(segment.adoption_task_id, null);
  assert.ok(segment.explanation.includes('未找到可核验'));
});

test('later accepted events cannot claim an earlier writer draft', () => {
  const run = makeRun('“稍后才产生的完整台词。”');
  const writer = addWriter(run);
  addAccepted(run, '稍后才产生的完整台词。');
  const segment = checked(run).segments[0];
  assert.equal(segment.agent_id, 'writer');
  assert.equal(segment.writer_task_id, writer.id);
  assert.deepEqual(segment.event_ids, []);
});

test('an older candidate adopted only after the writer cannot claim that draft', () => {
  const run = makeRun('“稍后才被采用的台词。”');
  const entry = addAccepted(run, '稍后才被采用的台词。', { controller: false });
  const writer = addWriter(run);
  entry.adoption.id = 'LATE';
  entry.adoption.seq = 100;
  run.tasks.push(entry.adoption);
  const segment = checked(run).segments[0];
  assert.equal(segment.agent_id, 'writer');
  assert.equal(segment.writer_task_id, writer.id);
  assert.deepEqual(segment.event_ids, []);
});

test('no action attempt cannot be invented by a controller adoption', () => {
  const run = makeRun('门被推开了一条窄缝。');
  addAccepted(run, run.draft, { kind: 'action', output: { speech: '请开门。', attempt: '' } });
  assert.equal(checked(run).segments[0].agent_id, '_unknown');
});

test('empty and malformed inputs are safe; dangerous object keys stay data', () => {
  assert.deepEqual(buildProvenance(null), { segments: [], legend: [], rounds: {} });
  assert.deepEqual(buildProvenance({ draft: 12, agents: null, tasks: {}, events: null }), { segments: [], legend: [], rounds: {} });
  const run = makeRun('“普通的完整台词。”');
  addAccepted(run, '普通的完整台词。', { taskId: '__proto__' });
  run.tasks.push(null, false);
  run.events.push(null, { text: '', kind: 'speech' }, { text: ' ', kind: 'speech' });
  const result = checked(run);
  assert.equal(result.segments[0].task_id, '__proto__');
  assert.ok(Object.hasOwn(result.rounds, '__proto__'));
  assert.equal(Object.getPrototypeOf(result.rounds), Object.prototype);
  assert.equal({}.task_seq, undefined);
});

test('staff wording is attributed only with its exact adoption evidence', () => {
  const run = makeRun('这段交代源于专门岗位。');
  run.agents.push({ id: 'context', name: '交代员' });
  const entry = addAccepted(run, run.draft, { kind: 'observation', agent: 'context', output: { content: run.draft } });
  entry.source.kind = 'staff';
  entry.event.adoption_task_id = entry.adoption.id;
  addWriter(run);
  const source = checked(run).segments[0];
  assert.equal(source.agent_id, 'context');
  assert.equal(source.kind, 'observation');
  assert.equal(source.task_id, entry.source.id);
  assert.equal(source.adoption_task_id, entry.adoption.id);
  entry.source.output.content = '另一段交代。';
  assert.equal(checked(run).segments[0].match, 'unresolved');
  entry.event.reader_visible = false;
  assert.equal(checked(run).segments[0].kind, 'writer');
});

test('version bounds quoted evidence and maps segmented text without reassigning writer', () => {
  const speech = '同一句话';
  const run = makeRun('📜开场。“同一句话”“同一句话”');
  run.workflow_version = 2;
  const one = addAccepted(run, speech);
  const two = addAccepted(run, speech, { agent: 'bob' });
  const writer = addWriter(run);
  const quote = '“同一句话”';
  const first = Array.from('📜开场。').length;
  const size = Array.from(quote).length;
  const spans = [one, two].map((entry, i) => ({event_id: entry.event.id, start: first + size * i, end: first + size * (i + 1)}));
  run.draft_version = {id: 'D001', writer_task_id: writer.id, event_ids: [one.event.id, two.event.id], event_spans: spans};
  addWriter(run, {id: 'OTHER_WRITER'});
  const result = checked(run);
  assert.deepEqual(result.segments.filter(item => item.match === 'exact').map(item => item.agent_id), ['ana', 'bob']);
  assert.ok(result.segments.every(item => item.writer_task_id === writer.id));
  run.final_draft = '📜开场。\n' + quote + '\n' + quote;
  run.approval = {draft_id: 'D001', writer_task_id: writer.id, segmenter_task_id: 'S1',
    event_spans: spans.map((span, i) => ({...span, start: span.start + i + 1, end: span.end + i + 1}))};
  run.tasks.push({id:'S1', kind:'segmenter', agent_id:'segmenter', status:'completed', seq: 20, output: run.final_draft});
  assert.deepEqual(checked(run, { final: true }).segments, result.segments, 'Use original until server authorizes delivery');
  run.delivery = {approved:true};
  const segmented = checked(run, { final: true });
  assert.deepEqual(segmented.segments.filter(item => item.match === 'exact').map(item => item.agent_id), ['ana', 'bob']);
  assert.equal(segmented.segments[1].start, '📜开场。\n'.length);
  run.draft_version.writer_task_id = 'MISSING';
  assert.ok(checked(run, { final: true }).segments.every(item => item.match === 'unresolved'));
});

console.log('\n' + passed + ' provenance tests passed.');
