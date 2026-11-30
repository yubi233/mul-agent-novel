/* Static public replay. All evidence comes from the exported approval record. */
const STEP_MS = 5000;
const S = { demo: null, nodes: [], cursor: -1, timer: null, playing: false, loadId: 0 };
const $ = (selector) => document.querySelector(selector);
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};

const STATUS = { idle: '未开始', running: '运行中', paused: '已暂停', cancelled: '已取消',
  error: '失败', rejected: '复核未通过', completed: '已结束', superseded: '已被重试取代' };
const KIND = { cognition: '认知复查', controller: '调度决定', actor: '角色回应', staff: '设定交代', writer: '连续成文',
  reviewer: '独立复核', segmenter: '段落整理' };
const statusLabel = (status) => STATUS[status] || '未记录';
const kindLabel = (kind) => KIND[kind] || '未记录';

const TAG_CLASS = { approved: 'approved', legacy_pass: 'legacy-pass', legacy_revise: 'legacy-revise' };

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

function noDraftReason(demo) {
  if (demo.status === 'error') return '运行失败，未交付批准正文。这里只回放留存的任务元数据。';
  if (demo.approval_status === 'legacy_unverified') {
    return '这条历史记录没有留存正文，也没有可核验的批准链。只回放任务元数据。';
  }
  return '未找到可核验的批准产物。不展示正文或来源归因。';
}

// 历史正文：当时确实有稿、也有复核结论，但没有当前门禁的版本批准链。
// 正文照原样展示，标题栏写明它是什么，不冒充已批准终稿。
const HISTORICAL = new Set(['legacy_pass', 'legacy_revise']);
function historicalNote(demo) {
  if (demo.approval_status === 'legacy_pass') {
    return '这条记录留有当时的复核「通过」，但它产生于版本门禁之前：没有稿件哈希、事件快照与可核验的批准链，因此不标为已批准终稿。';
  }
  return '这条记录留有当时的复核「退回修改」：正文按原样保留，作为未通过样本展示，不是交付稿。';
}

async function fetchData(filename) {
  const response = await fetch(`data/demos/${filename}`);
  if (!response.ok) throw new Error(`Replay request failed (${response.status})`);
  const data = await response.json();
  if (data.schema_version !== 2) throw new Error('Unsupported replay schema');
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
    $('#demo-count').textContent = `${demos.length} 份运行档案`;
    $('#rail-hint').textContent = '已批准优先 · 失败记录最后';
    const list = $('#demo-list');
    for (const demo of demos) {
      const button = el('button', 'demo-item');
      button.type = 'button';
      button.setAttribute('aria-pressed', 'false');
      button.append(el('span', 'lbl', demo.label));
      const date = demo.created_at?.slice(0, 10) || '日期未记录';
      const chars = demo.draft_chars == null ? '' : ` · ${demo.draft_chars} 字`;
      button.append(el('span', 'meta', `${demo.task_count} 任务 · ${date}${chars}`));
      button.append(el('span', `tag ${TAG_CLASS[demo.approval_status] || ''}`, approvalLabel(demo)));
      button.addEventListener('click', () => load(demo.id, button));
      list.append(button);
    }
    if (list.firstElementChild) list.firstElementChild.click();
    else empty('暂无已公开的运行档案。');
  } catch {
    $('#demo-count').textContent = '未载入';
    empty('无法载入公开回放索引。请确认 data/demos 中的回放数据已生成。');
  }
}

async function load(id, button) {
  if (!/^[0-9a-f]{32}$/.test(id)) return;
  const request = ++S.loadId;
  stop();
  S.demo = null;
  S.nodes = [];
  S.cursor = -1;
  document.querySelectorAll('.demo-item').forEach((item) => {
    item.setAttribute('aria-pressed', String(item === button));
  });
  empty('正在载入回放…');

  try {
    const demo = await fetchData(`${id}.json`);
    if (request !== S.loadId) return;
    S.demo = demo;
    $('#demo-title').textContent = demo.label;
    $('#demo-evidence').textContent = `${approvalLabel(demo)} · 运行：${statusLabel(demo.status)} · 复核：${reviewLabel(demo)}`;
    $('#demo-note').textContent = demo.fanfic_note;
    const stats = [
      ['岗位', demo.agent_count], ['任务', demo.task_count], ['角色轮', demo.actor_turns],
      ['事件（计数）', demo.event_count], ['批准正文（字）', demo.draft_chars],
    ];
    $('#demo-stats').replaceChildren(...stats.map(([label, value]) => {
      const stat = el('div', 'stat');
      stat.append(el('b', '', value ?? '—'), el('span', '', label));
      return stat;
    }));
    buildTrack(demo);
    buildDraft(demo);
    seek(-1);
    $('#stage-empty').hidden = true;
    $('#stage-body').hidden = false;
  } catch {
    if (request === S.loadId) {
      S.demo = null;
      S.nodes = [];
      empty('无法载入这份回放。请选择其他档案，或重试。');
    }
  }
}

/* ---------- Timeline ---------- */
function buildTrack(demo) {
  const track = $('#track');
  track.replaceChildren();
  S.nodes = demo.tasks.map((task, index) => {
    const li = el('li', `node ${task.status === 'error' ? 'err' : ''}`);
    const button = el('button', 'node-button');
    button.type = 'button';
    button.append(el('span', 'idx', `#${task.seq == null ? '—' : String(task.seq).padStart(2, '0')}`),
      el('span', 'who', agentName(demo, task.agent_id)),
      el('span', 'what', `${kindLabel(task.kind)} · ${statusLabel(task.status)}`));
    button.addEventListener('click', () => seek(index, true));
    li.append(button);
    track.append(li);
    return li;
  });
}

function agentName(demo, id) {
  return demo.agents.find((agent) => agent.id === id)?.name || '岗位未记录';
}

function focusSource(taskId) {
  if (!S.demo) return;
  const index = S.demo.tasks.findIndex((task) => task.id === taskId);
  if (index !== -1) seek(index, true);
}

/* ---------- Approved manuscript and given-line proof ---------- */
function buildDraft(demo) {
  const body = $('#draft');
  const proof = $('#proof');
  body.replaceChildren();
  proof.replaceChildren();
  if (HISTORICAL.has(demo.approval_status) && typeof demo.draft === 'string' && demo.draft) {
    // 历史正文没有经过版本门禁，因此不做逐句来源标注：没有可核验的证据链，
    // 任何标色都会把「推测」当成「证据」展示。
    $('#draft-hint').textContent = demo.approval_status === 'legacy_pass' ? '当时的通过稿' : '当时的退回稿';
    body.append(el('p', 'muted note', historicalNote(demo)));
    body.append(el('div', 'prose', demo.draft));
    return;
  }
  if (demo.approval_status !== 'approved' || !demo.approval || typeof demo.draft !== 'string') {
    $('#draft-hint').textContent = '未公开';
    body.append(el('p', 'muted', noDraftReason(demo)));
    return;
  }
  const approval = demo.approval;
  $('#draft-hint').textContent = '只标出已核验的给定句链接';
  const refs = el('div', 'proof-links');
  for (const [label, id] of [['主写', approval.writer_task_id], ['复核', approval.reviewer_task_id],
    ['分段', approval.segmenter_task_id]]) {
    if (!id) continue;
    const link = el('button', 'ref', `${label} ${id}`);
    link.type = 'button';
    link.addEventListener('click', () => focusSource(id));
    refs.append(link);
  }
  const details = el('details', 'proof-details');
  details.append(el('summary', '', '交付校验信息'), el('code', '', `${approval.draft_id} · SHA-256 ${approval.sha256}`));
  proof.append(refs, details);

  const prose = el('div', 'prose');
  // Exporter offsets are Unicode code points, not JavaScript UTF-16 indices.
  const chars = Array.from(demo.draft);
  let cursor = 0;
  for (const link of approval.line_links) {
    if (link.start < cursor || link.end <= link.start || link.end > chars.length) continue;
    prose.append(document.createTextNode(chars.slice(cursor, link.start).join('')));
    const text = chars.slice(link.start, link.end).join('');
    const source = link.source_task_id;
    const taskLink = source && source !== 'initial';
    const span = el(taskLink ? 'button' : 'mark', 'line-link', text);
    const actor = agentName(demo, link.actor_id);
    const sourceLabel = source === 'initial' ? '作者预置事件' : source ? `事件记录指向 ${source}` : '无可用任务链接';
    span.title = `${actor} · ${link.event_id} · ${sourceLabel}`;
    if (taskLink) {
      span.type = 'button';
      span.dataset.task = source;
      span.setAttribute('aria-label', `${text}，${span.title}`);
      span.addEventListener('click', () => focusSource(source));
    }
    prose.append(span);
    cursor = link.end;
  }
  prose.append(document.createTextNode(chars.slice(cursor).join('')));
  body.append(prose);
}

/* ---------- Playback ---------- */
function seek(index, manual = false) {
  if (!S.demo) return;
  if (manual) stop();
  S.cursor = Math.max(-1, Math.min(S.demo.tasks.length - 1, index));
  S.nodes.forEach((node, i) => {
    node.classList.toggle('seen', i <= S.cursor);
    node.classList.toggle('now', i === S.cursor);
    node.firstElementChild.setAttribute('aria-current', i === S.cursor ? 'step' : 'false');
  });
  S.nodes[S.cursor]?.scrollIntoView({ block: 'nearest', inline: 'center' });
  const task = S.demo.tasks[S.cursor];
  for (const mark of document.querySelectorAll('.line-link[data-task]')) {
    mark.classList.toggle('on', Boolean(task?.id && mark.dataset.task === task.id));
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

/* ---------- Public task details ---------- */
function renderInspect(task) {
  const box = $('#inspect');
  box.replaceChildren();
  if (!task) {
    box.append(el('p', 'muted', '选择一项任务，查看公开的岗位、时序、状态与用量。'));
    return;
  }
  const usage = task.usage;
  const meta = [
    ['岗位', `${agentName(S.demo, task.agent_id)} · ${kindLabel(task.kind)}`],
    ['任务 ID', task.id], ['状态', statusLabel(task.status)], ['结束原因', task.stop_reason],
    ['开始', task.started_at], ['结束', task.finished_at], ['模型', task.model],
    ['输入 tokens', usage.input_tokens], ['输出 tokens', usage.output_tokens],
    ['缓存读取 tokens', usage.cache_read_input_tokens],
  ];
  const list = el('dl', 'kv');
  for (const [label, value] of meta) list.append(el('dt', '', label), el('dd', '', value ?? '未记录'));
  box.append(list);
  const related = (S.demo.approval?.line_links || []).filter((link) => link.source_task_id === task.id && task.id);
  if (related.length) {
    const events = el('ul', 'proof-events');
    for (const link of related) events.append(el('li', '', `${link.event_id} · ${agentName(S.demo, link.actor_id)} · 给定句链接`));
    box.append(el('h4', '', '批准正文关联事件'), events);
  }
}

$('#btn-play').addEventListener('click', () => (S.playing ? stop() : play()));
$('#btn-step').addEventListener('click', () => seek(S.cursor + 1, true));
$('#btn-reset').addEventListener('click', () => seek(-1, true));
document.addEventListener('keydown', (event) => {
  if (event.target.matches('button, select, input, textarea, a, summary')) return;
  if (event.key === ' ') { event.preventDefault(); S.playing ? stop() : play(); }
  if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
    event.preventDefault();
    seek(S.cursor + (event.key === 'ArrowRight' ? 1 : -1), true);
  }
});
boot();
