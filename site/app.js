/* Static public replay: audit data, wording sources and delivery status are separate. */
const STEP_MS = 5000;
const S = { demo: null, systems: {}, nodes: [], taskIndex: new Map(), rounds: {}, cursor: -1,
  timer: null, playing: false, loadId: 0 };
const $ = selector => document.querySelector(selector);
const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
};
const STATUS = { idle: '未开始', running: '运行中', paused: '已暂停', cancelled: '已取消',
  error: '失败', rejected: '复核未通过', completed: '已结束', superseded: '已被重试取代' };
const KIND = { cognition: '认知复查', checkpoint: '检查点复核', controller: '调度决定', actor: '角色回应',
  staff: '设定交代', writer: '连续成文', reviewer: '独立复核', segmenter: '段落整理' };
const TAG_CLASS = { approved: 'approved', legacy_pass: 'legacy-pass', legacy_revise: 'legacy-revise' };
const HISTORICAL = new Set(['legacy_pass', 'legacy_revise']);
const PALETTE = ['#146252', '#986117', '#79529d', '#356c9c', '#a34d66', '#687c24', '#ad5a38',
  '#357e88', '#a74a88', '#55609e', '#6a824c', '#93613f', '#7c6960', '#875d73', '#4e7775'];
const statusLabel = value => Object.hasOwn(STATUS, value) ? STATUS[value] : value || '未记录';
const kindLabel = value => Object.hasOwn(KIND, value) ? KIND[value] : value || '未记录';
const pct = value => Number.isFinite(value) ? `${Math.round(value * 100)}%` : '—';
const printable = value => value === undefined ? '未记录' : typeof value === 'string' ? value : JSON.stringify(value, null, 2);

function approvalLabel(demo) {
  if (demo.approval_status === 'approved') return '已批准';
  if (demo.approval_status === 'legacy_pass') return '历史记录 · 复核通过';
  if (demo.approval_status === 'legacy_revise') return '历史记录 · 复核退回';
  if (demo.status === 'error') return '运行失败 · 无批准稿';
  if (demo.approval_status === 'legacy_unverified') return '历史记录 · 未核验';
  return '无批准稿';
}

function reviewLabel(demo) {
  if (demo.review_verdict === 'pass') return '记录为通过';
  if (demo.review_verdict === 'revise') return '记录为退回修改';
  return '未记录';
}

async function fetchData(filename) {
  const response = await fetch(`data/demos/${filename}`);
  if (!response.ok) throw new Error(`Replay request failed (${response.status})`);
  const data = await response.json();
  if (filename !== 'systems.json' && data.schema_version !== 2) throw new Error('Unsupported replay schema');
  return data;
}

function empty(text) {
  $('#stage-body').hidden = true;
  $('#stage-empty').hidden = false;
  $('#stage-empty').textContent = text;
}

async function boot() {
  try {
    const { demos } = await fetchData('index.json');
    // The requests also carry the system text inline; the v1 table is a fallback.
    fetchData('systems.json').then(systems => { S.systems = systems; }).catch(() => {});
    $('#demo-count').textContent = `${demos.length} 份运行档案`;
    $('#rail-hint').textContent = '已批准优先 · 失败记录最后';
    const list = $('#demo-list');
    const requested = new URLSearchParams(window.location.search).get('demo');
    let selected;
    for (const demo of demos) {
      const button = el('button', 'demo-item');
      button.type = 'button';
      button.setAttribute('aria-pressed', 'false');
      button.append(el('span', 'lbl', demo.label));
      const chars = demo.draft_chars == null ? '' : ` · ${demo.draft_chars} 字`;
      button.append(el('span', 'meta', `${demo.task_count} 任务 · ${demo.created_at?.slice(0, 10) || '日期未记录'}${chars}`));
      button.append(el('span', `tag ${Object.hasOwn(TAG_CLASS, demo.approval_status) ? TAG_CLASS[demo.approval_status] : ''}`, approvalLabel(demo)));
      button.addEventListener('click', () => load(demo.id, button));
      list.append(button);
      if (demo.id === requested) selected = button;
    }
    if (selected || list.firstElementChild) (selected || list.firstElementChild).click();
    else empty('暂无已公开的运行档案。');
  } catch {
    $('#demo-count').textContent = '未载入';
    empty('无法载入公开回放索引。请确认回放数据已生成。');
  }
}

async function load(id, button) {
  if (!/^[0-9a-f]{32}$/.test(id)) return;
  const request = ++S.loadId;
  window.StoryDraftSources.hide();
  stop();
  S.demo = null;
  S.nodes = [];
  S.cursor = -1;
  for (const item of document.querySelectorAll('.demo-item')) item.setAttribute('aria-pressed', String(item === button));
  empty('正在载入回放…');

  try {
    const demo = await fetchData(`${id}.json`);
    if (request !== S.loadId) return;
    S.demo = demo;
    S.taskIndex = new Map();
    demo.tasks.forEach((task, index) => S.taskIndex.set(task.id, S.taskIndex.has(task.id) ? null : index));
    $('#demo-title').textContent = demo.label;
    $('#demo-evidence').textContent = `${approvalLabel(demo)} · 运行：${statusLabel(demo.status)} · 复核：${reviewLabel(demo)}`;
    $('#demo-goal').textContent = demo.scene_goal || '';
    $('#demo-highlight').textContent = demo.highlight || '';
    $('#demo-note').textContent = demo.fanfic_note || '';
    const stats = [['岗位', demo.agent_count], ['任务', demo.task_count], ['角色轮', demo.actor_turns],
      ['事件', demo.event_count], ['正文字数', demo.draft_chars], ['对白', pct(demo.dialogue_ratio)],
      ['事件文字匹配', pct(demo.attribution_coverage)]];
    $('#demo-stats').replaceChildren(...stats.map(([label, value]) => {
      const stat = el('div', 'stat');
      stat.append(el('b', '', value ?? '—'), el('span', '', label));
      return stat;
    }));
    buildTrack(demo);
    buildDraft(demo);
    buildRunDetails(demo);
    $('#stage-empty').hidden = true;
    $('#stage-body').hidden = false;
    seek(-1);
  } catch {
    if (request === S.loadId) {
      S.demo = null;
      S.nodes = [];
      empty('无法载入这份回放。请选择其他档案，或重试。');
    }
  }
}

function agentName(demo, id) {
  return demo.agents.find(agent => agent.id === id)?.name || id || '岗位未记录';
}

function agentInk(demo, id) {
  const index = demo.agents.findIndex(agent => agent.id === id);
  return index >= 0 ? PALETTE[index % PALETTE.length] : '#657078';
}

function buildTrack(demo) {
  const track = $('#track');
  track.replaceChildren();
  S.nodes = demo.tasks.map((task, index) => {
    const li = el('li', `node ${task.status === 'error' ? 'err' : ''}`);
    const button = el('button', 'node-button');
    button.type = 'button';
    button.style.setProperty('--agent-ink', agentInk(demo, task.agent_id));
    button.append(el('span', 'idx', `#${task.seq == null ? '—' : String(task.seq).padStart(2, '0')}`),
      el('span', 'who', task.agent_name || agentName(demo, task.agent_id)),
      el('span', 'what', `${kindLabel(task.kind)} · ${statusLabel(task.status)}`));
    button.addEventListener('click', () => seek(index, true));
    li.append(button);
    track.append(li);
    return li;
  });
}

function ref(label, taskId) {
  const index = S.taskIndex.get(taskId);
  if (!Number.isInteger(index)) return el('span', 'muted', label);
  const button = el('button', 'ref', label);
  button.type = 'button';
  button.addEventListener('click', () => seek(index, true));
  return button;
}

function buildDraft(demo) {
  const panel = $('#draftContent'), proof = $('#proof');
  const historical = HISTORICAL.has(demo.approval_status);
  const approval = demo.approval_status === 'approved' ? demo.approval : null;
  const run = { ...demo, approval, draft: approval ? demo.source_draft : demo.draft,
    delivery: { approved: Boolean(approval) } };
  const status = approvalLabel(demo);
  $('#outputFootnote').textContent = status;
  $('#draftCount').textContent = `${demo.draft_chars ?? 0} 字`;
  proof.replaceChildren();
  if ((!approval && !historical) || !demo.draft) {
    const emptyState = el('div', 'empty-state');
    const symbol = el('span', 'empty-state-symbol', '◇');
    symbol.setAttribute('aria-hidden', 'true');
    emptyState.append(symbol, el('h3', '', status), el('p', '', demo.status === 'error'
      ? '运行失败，没有交付稿。仍可逐轮查看任务和事件原文。'
      : '没有可展示的正文。'));
    panel.replaceChildren(emptyState);
    S.rounds = window.StoryProvenance.buildProvenance({ ...run, draft: '' }).rounds;
    return;
  }
  const mapping = window.StoryDraftSources.render(panel, run, {
    final: Boolean(approval), expectedText: demo.draft, edition: historical ? status : undefined,
    appendEvidence: (content, segment) => appendReplayEvidence(content, segment, approval),
    onTask: id => {
      const index = S.taskIndex.get(id);
      if (!Number.isInteger(index)) return;
      seek(index, true);
      $('#inspect-title').scrollIntoView({ block: 'nearest' });
    },
  });
  S.rounds = mapping.rounds;
  if (!approval) return;
  const refs = el('div', 'proof-links');
  for (const [label, id] of [['主写', approval.writer_task_id], ['复核', approval.reviewer_task_id], ['分段', approval.segmenter_task_id]]) {
    if (id) refs.append(ref(`${label} ${id}`, id));
  }
  const details = el('details', 'proof-details');
  details.append(el('summary', '', '交付校验信息'), el('code', '', `${approval.draft_id} · SHA-256 ${approval.sha256}`));
  details.append(record('给定句与版本证据', approval));
  const lines = el('div', 'proof-links');
  for (const link of approval.line_links || []) {
    lines.append(ref(`给定句 ${link.line_id || link.event_id} · ${agentName(demo, link.actor_id)}`, link.source_task_id));
  }
  proof.append(refs, details, lines);
}

function appendReplayEvidence(content, segment, approval) {
  const linked = id => Number.isInteger(S.taskIndex.get(id));
  const items = [];
  if (linked(segment.candidate_task_id)) {
    items.push(`候选返回：${segment.candidate_task_id}`);
    if (!linked(segment.adoption_task_id)) items.push('主控采用：未核验到独立任务');
  }
  if (linked(segment.adoption_task_id)) {
    const wording = segment.task_id === segment.adoption_task_id ? '主控裁定措辞' : '沿用候选措辞';
    items.push(`主控采用：${segment.adoption_task_id} · ${wording}`);
  }
  if (linked(segment.writer_task_id)) items.push(`主写统稿：${segment.writer_task_id}`);
  if (approval && segment.writer_task_id === approval.writer_task_id && linked(approval.segmenter_task_id)) {
    items.push(`终稿分段：${approval.segmenter_task_id} · 通过换行校验`);
  }
  for (const line of approval?.line_links || []) {
    if ((segment.event_ids || []).includes(line.event_id)) items.push(`给定句核验：${line.line_id || line.event_id}`);
  }
  if (items.length) {
    const list = el('ol', 'source-chain replay-evidence');
    for (const item of items) list.append(el('li', '', item));
    content.append(el('h4', 'replay-evidence-title', '经过哪些处理'), list);
  }
}

function seek(index, manual = false) {
  if (!S.demo) return;
  if (manual) stop();
  S.cursor = Math.max(-1, Math.min(S.demo.tasks.length - 1, index));
  S.nodes.forEach((node, i) => {
    node.classList.toggle('seen', i <= S.cursor);
    node.classList.toggle('now', i === S.cursor);
    node.firstElementChild.setAttribute('aria-current', i === S.cursor ? 'step' : 'false');
  });
  const node = S.nodes[S.cursor];
  if (node) $('#track').scrollLeft = node.offsetLeft - $('#track').offsetLeft - ($('#track').clientWidth - node.clientWidth) / 2;
  const task = S.demo.tasks[S.cursor];
  for (const mark of document.querySelectorAll('#draftContent .source-mark')) {
    mark.classList.toggle('replay-current', Boolean(task?.id && task.id === mark.dataset.taskId));
  }
  $('#progress').textContent = `${S.cursor + 1} / ${S.demo.tasks.length}`;
  $('#btn-step').disabled = S.cursor >= S.demo.tasks.length - 1;
  $('#btn-play').disabled = !S.demo.tasks.length;
  $('#btn-reset').disabled = !S.demo.tasks.length;
  renderInspect(task);
}

function play() {
  if (!S.demo?.tasks.length || S.playing) return;
  if (S.cursor >= S.demo.tasks.length - 1) seek(-1);
  S.playing = true;
  $('#btn-play').textContent = '暂停';
  function tick() {
    if (!S.playing) return;
    seek(S.cursor + 1);
    if (S.cursor >= S.demo.tasks.length - 1) stop();
    else S.timer = setTimeout(tick, STEP_MS);
  }
  S.timer = setTimeout(tick, STEP_MS);
}

function stop() {
  S.playing = false;
  clearTimeout(S.timer);
  S.timer = null;
  $('#btn-play').textContent = '播放';
}

function record(title, value, open = false) {
  const item = el('details', 'record');
  item.open = open;
  item.append(el('summary', '', title));
  // Long records are retained in full but only formatted when actually opened.
  function fill() {
    if (item.open && item.childElementCount === 1) item.append(el('pre', 'record-value', printable(value)));
  }
  item.addEventListener('toggle', fill);
  fill();
  return item;
}

function metadata(entries) {
  const list = el('dl', 'kv');
  for (const [label, value] of entries) list.append(el('dt', '', label), el('dd', '', value ?? '未记录'));
  return list;
}

function renderInspect(task) {
  const box = $('#inspect');
  box.replaceChildren();
  if (!task) {
    box.append(el('p', 'muted', '选择任务，或点正文标色，查看完整逐轮请求与响应。'));
    return;
  }
  const usage = task.usage || {}, round = S.rounds[task.id] || {};
  const input = task.input || {}, messages = Array.isArray(input.messages) ? input.messages : null;
  const system = input.system ?? S.systems[input.system_ref];
  box.append(metadata([
    ['岗位', `${task.agent_name || agentName(S.demo, task.agent_id)} · ${kindLabel(task.kind)}`],
    ['任务', `${task.id} · #${task.seq}`], ['岗位调用', round.agent_round], ['角色尝试', round.actor_turn],
    ['状态', statusLabel(task.status)], ['阶段', task.phase], ['结束原因', task.stop_reason],
    ['开始', task.started_at], ['结束', task.finished_at], ['模型', task.model], ['请求模型', task.requested_model],
    ['输入 tokens', usage.input_tokens], ['输出 tokens', usage.output_tokens],
    ['缓存读取 tokens', usage.cache_read_input_tokens], ['消息条数', messages?.length ?? input.message_count],
  ]));
  if (task.attempt != null || task.retry_of || task.superseded_by) {
    const retry = el('div', 'proof-links');
    retry.append(el('span', 'muted', `尝试 ${task.attempt ?? '—'}`));
    for (const [label, id] of [['重试自', task.retry_of], ['被替换为', task.superseded_by]]) {
      if (id) retry.append(ref(`${label} ${id}`, id));
    }
    box.append(retry);
  }
  box.append(record(`系统指令${input.system_ref ? `（${input.system_ref}）` : ''}`, system, true));
  const request = el('details', 'record request');
  request.open = true;
  request.append(el('summary', '', `请求消息${messages ? `（${messages.length} 条）` : ''}`));
  if (messages?.length) {
    messages.forEach((message, i) => {
      const role = message && typeof message === 'object' ? message.role : '';
      const details = el('div', 'message');
      details.append(el('h4', '', `${i + 1} · ${role || '消息'}`),
        el('pre', 'record-value', printable(message && Object.hasOwn(message, 'content') ? message.content : message)));
      request.append(details);
    });
  } else request.append(el('p', 'muted', messages ? '实际请求没有消息。' : '原件未保存完整请求消息。'));
  box.append(request, record('原始响应', task.raw_output, true));
  const related = (S.demo.events || []).filter(e => e.source_task_id === task.id || e.adoption_task_id === task.id);
  if (related.length) {
    const events = el('div', 'events');
    events.append(el('h4', '', '关联采用事件'));
    for (const event of related) {
      const block = el('div', 'event');
      block.append(el('b', '', `${event.id} · ${agentName(S.demo, event.speaker_id)} · ${event.kind}`),
        el('pre', 'record-value', event.text));
      events.append(block);
    }
    box.append(events);
  }
  if (task.error != null) box.append(record('错误详情', task.error, true));
  if (task.output != null) box.append(record('结构化产物', task.output));
  if (task.decision != null) box.append(record('采用与裁定', task.decision));
  if (input.projection != null) box.append(record('输入装配记录', input.projection));
  box.append(record('完整任务 JSON（含用量与版本字段）', task));
}

function buildRunDetails(demo) {
  const box = $('#run-details');
  const { tasks, events, project, review, ...rest } = demo;
  box.replaceChildren(el('h3', '', '整次运行详情'), metadata([
    ['运行标题', demo.title], ['模式', demo.mode], ['模型', demo.model], ['开始于', demo.created_at], ['更新于', demo.updated_at],
    ['交代轮', demo.staff_turns], ['输入 tokens 合计', demo.total_input_tokens], ['输出 tokens 合计', demo.total_output_tokens],
    ['运行提示', demo.notice],
  ]), record('项目与角色数据', project), record('复核结论与原始问题', review),
  record(`采用事件原文（${events?.length ?? 0} 条）`, events), record('其余运行字段与版本记录', rest));
  if (demo.error != null) box.append(record('运行错误详情', demo.error));
}

$('#btn-play').addEventListener('click', () => (S.playing ? stop() : play()));
$('#btn-step').addEventListener('click', () => seek(S.cursor + 1, true));
$('#btn-reset').addEventListener('click', () => seek(-1, true));
document.addEventListener('keydown', event => {
  if (event.target.closest('button, [role=button], select, input, textarea, a, summary, #sourcePopover')) return;
  if (event.key === ' ') { event.preventDefault(); S.playing ? stop() : play(); }
  if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
    event.preventDefault();
    seek(S.cursor + (event.key === 'ArrowRight' ? 1 : -1), true);
  }
});
boot();
