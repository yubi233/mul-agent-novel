/* 回放页：读取 export_demos.py 导出的真实运行记录，按时间轴播放。
   归因逻辑移植自工作台的 provenance.js：正文逐字匹配已采用事件，
   命中则标该 agent 颜色，未命中标「主写组织」。 */

const S = {
  index: null,
  systems: {},
  demo: null,
  nodes: [],
  cursor: -1,
  timer: null,
  playing: false,
};

const $ = (s) => document.querySelector(s);
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};

/* ---------- 载入 ---------- */

async function boot() {
  try {
    S.index = await (await fetch('data/demos/index.json')).json();
  } catch (e) {
    $('#demo-count').textContent = '数据未生成';
    $('#stage-empty').innerHTML =
      '<p>没找到回放数据。先在仓库根运行：<br><code>python3 tools/export_demos.py --runs &lt;data/runs 目录&gt; --out site/data/demos</code></p>';
    return;
  }
  try {
    S.systems = await (await fetch('data/demos/systems.json')).json();
  } catch (e) {
    S.systems = {};
  }

  const demos = S.index.demos || [];
  $('#demo-count').textContent = `${demos.length} 次真实运行`;
  $('#rail-hint').textContent = '按时间排序';

  demos.forEach((d) => {
    const b = el('button', 'demo-item');
    b.innerHTML = `
      <span class="lbl"></span>
      <span class="meta"></span>
      <span class="tag"></span>`;
    b.querySelector('.lbl').textContent = d.label;
    b.querySelector('.meta').textContent =
      `${d.task_count} 任务 · ${d.draft_chars} 字 · ${(d.created_at || '').slice(5, 10)}`;
    const tag = b.querySelector('.tag');
    if (d.review_verdict === 'revise') {
      tag.textContent = '复核退回';
      tag.classList.add('revise');
    } else {
      tag.textContent = d.review_verdict === 'pass' ? '复核通过' : '已完成';
    }
    b.addEventListener('click', () => load(d.id, b));
    $('#demo-list').appendChild(b);
  });

  if (demos.length) {
    $('#demo-list').firstChild.click();
  }
}

/* ---------- 载入单个 demo ---------- */

async function load(id, btn) {
  stop();
  document.querySelectorAll('.demo-item').forEach((n) => n.classList.remove('on'));
  if (btn) btn.classList.add('on');
  setNode(null);

  const demo = await (await fetch(`data/demos/${id}.json`)).json();
  S.demo = demo;
  S.cursor = -1;

  $('#stage-empty').hidden = true;
  $('#stage-body').hidden = false;

  $('#demo-title').textContent = demo.title;
  $('#demo-goal').textContent = demo.scene_goal || '';

  const review = demo.review || {};
  const stats = [
    ['agent', demo.agent_count, ''],
    ['任务', demo.tasks.length, ''],
    ['角色轮', demo.actor_turns ?? '—', ''],
    ['字数', demo.draft_chars, ''],
    ['对白', pct(demo.dialogue_ratio), ''],
    ['归因', pct(demo.attribution_coverage), demo.attribution_coverage < 0.3 ? 'flag' : ''],
  ];
  $('#demo-stats').innerHTML = stats
    .map(([k, v, c]) => `<div class="stat ${c}"><b>${v}</b><span>${k}</span></div>`)
    .join('');

  buildTrack(demo);
  buildDraft(demo);
  renderInspect(null);
  updateProgress();
  $('#btn-step').disabled = false;
}

const pct = (x) => (x == null ? '—' : `${Math.round(x * 100)}%`);

/* ---------- 轨迹 ---------- */

function buildTrack(demo) {
  const track = $('#track');
  track.innerHTML = '';
  S.nodes = demo.tasks.map((t, i) => {
    const li = el('li', `node ${t.status === 'error' ? 'err' : ''}`);
    li.innerHTML = `
      <span class="idx">#${String(t.seq).padStart(2, '0')}</span>
      <span class="who"></span>
      <span class="what"></span>`;
    li.querySelector('.who').textContent = t.agent_name || t.agent_id;
    li.querySelector('.what').textContent = kindLabel(t.kind);
    li.title = `${t.agent_name} · ${kindLabel(t.kind)} · ${t.status}`;
    li.style.setProperty('--k', agentInk(demo, t.agent_id));
    li.style.borderTopColor = agentInk(demo, t.agent_id);
    li.addEventListener('click', () => seek(i, true));
    track.appendChild(li);
    return li;
  });
}

const KIND = {
  controller: '调度决定',
  actor: '角色回应',
  staff: '设定交代',
  writer: '连续成文',
  reviewer: '独立复核',
  segmenter: '段落整理',
};
const kindLabel = (k) => KIND[k] || k;

function agentInk(demo, id) {
  const i = (demo.agents || []).findIndex((a) => a.id === id);
  const palette = ['#146252','#986117','#79529d','#356c9c','#a34d66','#687c24','#ad5a38','#357e88','#a74a88','#55609e','#6a824c','#93613f','#7c6960','#875d73','#4e7775'];
  return i >= 0 && i < palette.length ? palette[i] : '#69747b';
}
function agentClass(demo, id) {
  const i = (demo.agents || []).findIndex((a) => a.id === id);
  return i >= 0 && i < 15 ? `c${i}` : 'cau';
}

/* ---------- 正文与归因 ---------- */

let SPANS = [];   // {text, taskId, agentId}
let PARAS = [];   // [startIdx, endIdx] into SPANS

function buildDraft(demo) {
  SPANS = attribute(demo);
  const box = $('#draft');
  box.innerHTML = '';
  PARAS = [];

  // 以空行分段重排
  let para = [];
  let paraStart = 0;
  SPANS.forEach((sp, i) => {
    const pieces = sp.text.split(/(\n\s*\n)/);
    pieces.forEach((piece) => {
      if (/^\n\s*\n$/.test(piece)) {
        if (para.length) {
          flushPara(box, para, paraStart, i - 1);
          PARAS.push([paraStart, i - 1]);
          para = [];
          paraStart = i;
        }
      } else if (piece) {
        if (!para.length) paraStart = i;
        para.push({ ...sp, text: piece, idx: i });
      }
    });
  });
  if (para.length) {
    flushPara(box, para, paraStart, SPANS.length - 1);
    PARAS.push([paraStart, SPANS.length - 1]);
  }
}

function taskIndexOf(taskId) {
  // 'initial'＝作者在项目里预置的开场事件，没有对应任务，从第 0 步起就算已落位。
  if (taskId === 'initial') return 0;
  if (!taskId) return -1;
  return S.demo.tasks.findIndex((t) => t.id === taskId);
}

function flushPara(box, items, s, e) {
  const p = el('p', 'fill');
  // 段落点亮以「本段最靠后的任务序号」为准，和播放游标同一坐标系。
  let last = -1;
  items.forEach((it) => {
    last = Math.max(last, taskIndexOf(it.taskId));
    const span = el('span', `m ${agentClass(S.demo, it.agentId)}`);
    span.textContent = it.text;
    span.dataset.task = it.taskId || '';
    span.dataset.agent = it.agentId || '';
    span.title = it.taskId === 'initial'
      ? `${agentName(S.demo, it.agentId)} · 作者预置开场`
      : (it.taskId ? `${agentName(S.demo, it.agentId)} · ${it.taskId}` : '主写组织（未逐字对应角色原文）');
    span.addEventListener('click', () => {
      if (it.taskId && it.taskId !== 'initial') focusSource(it.taskId);
    });
    p.appendChild(span);
  });
  p.dataset.spanStart = s;
  p.dataset.spanEnd = e;
  p.dataset.litAt = last;
  if (last < 0) p.classList.add('lit');   // 无归因段（纯主写组织）一开始就亮
  box.appendChild(p);
}

function agentName(demo, id) {
  const a = (demo.agents || []).find((x) => x.id === id);
  return a ? a.name : (id === 'world' ? '世界' : id || '未知');
}

/** 逐字匹配已采用事件 → 该事件来源 agent。取最长匹配优先。 */
function attribute(demo) {
  const draft = demo.draft || '';
  if (!draft) return [];

  const cands = (demo.events || [])
    .filter((e) => e.text && e.text.trim().length >= 4)
    .map((e) => ({
      text: e.text,
      speaker: e.speaker_id,
      task: e.source_task_id === 'initial' ? 'initial' : e.source_task_id,
    }))
    .sort((a, b) => b.text.length - a.text.length);

  const marks = new Array(draft.length).fill(null);
  cands.forEach((c) => {
    let from = 0;
    for (;;) {
      const at = draft.indexOf(c.text, from);
      if (at < 0) break;
      let free = true;
      for (let i = at; i < at + c.text.length; i++) {
        if (marks[i]) { free = false; break; }
      }
      if (free) {
        for (let i = at; i < at + c.text.length; i++) {
          marks[i] = { task: c.task, agent: c.speaker };
        }
      }
      from = at + 1;
    }
  });

  // 合并相邻同源
  const out = [];
  let cur = null;
  for (let i = 0; i < draft.length; i++) {
    const m = marks[i];
    const key = m ? `${m.task}|${m.agent}` : '|';
    if (cur && cur.key === key) {
      cur.text += draft[i];
    } else {
      cur = { key, text: draft[i], taskId: m ? m.task : null, agentId: m ? m.agent : null };
      out.push(cur);
    }
  }
  return out;
}

/* ---------- 播放 ---------- */

function setNode(i) {
  S.nodes.forEach((n, k) => {
    n.classList.toggle('seen', k <= i);
    n.classList.toggle('now', k === i);
  });
  if (S.nodes[i]) {
    S.nodes[i].scrollIntoView({ block: 'nearest', inline: 'center', behavior: 'smooth' });
  }
}

function seek(i, manual) {
  if (!S.demo) return;
  i = Math.max(-1, Math.min(S.demo.tasks.length - 1, i));
  S.cursor = i;
  setNode(i);
  updateProgress();
  renderInspect(i >= 0 ? S.demo.tasks[i] : null);
  lightDraft(i);
  if (manual) stop();
}

function lightDraft(i) {
  const task = i >= 0 ? S.demo.tasks[i] : null;
  document.querySelectorAll('#draft p').forEach((p) => {
    const at = +p.dataset.litAt;
    const lit = !task || at < 0 || at <= i;
    p.classList.toggle('lit', lit);
    p.classList.toggle('fill', !lit);
  });
  document.querySelectorAll('#draft .m').forEach((m) => m.classList.remove('on'));
  if (!task) return;
  const hits = [...document.querySelectorAll('#draft .m')].filter(
    (m) => m.dataset.task === task.id
  );
  hits.forEach((m) => m.classList.add('on'));
  if (hits.length) hits[0].scrollIntoView({ block: 'center', behavior: 'smooth' });
}

function updateProgress() {
  const n = S.demo ? S.demo.tasks.length : 0;
  $('#progress').textContent = `${S.cursor + 1} / ${n}`;
}

function step() {
  if (!S.demo) return;
  if (S.cursor >= S.demo.tasks.length - 1) { stop(); return; }
  seek(S.cursor + 1);
}

function play() {
  if (!S.demo) return;
  if (S.cursor >= S.demo.tasks.length - 1) seek(-1);
  S.playing = true;
  $('#btn-play').textContent = '❚❚ 暂停';
  const base = +$('#speed').value;
  // 长批次按总时长自适应：目标整段 3–4 分钟，单步不短于 base 的 25%。
  // 5 秒档用于 30 步上下的样本；60+ 步会自动提速，免得一次回放拖到六分钟。
  const n = Math.max(1, S.demo.tasks.length - 1);
  const speed = Math.max(Math.round(base * 0.25), Math.min(base, Math.round(200000 / n)));
  const tick = () => {
    if (!S.playing) return;
    if (S.cursor >= S.demo.tasks.length - 1) { stop(); return; }
    step();
    S.timer = setTimeout(tick, speed);
  };
  S.timer = setTimeout(tick, 60);
}

function stop() {
  S.playing = false;
  clearTimeout(S.timer);
  $('#btn-play').textContent = '▶ 播放';
}

function reset() {
  stop();
  if (!S.demo) return;
  seek(-1);
}

/* ---------- 检视面板 ---------- */

function renderInspect(task) {
  const box = $('#inspect');
  if (!task) {
    box.innerHTML = '<p class="muted">播放或单步后显示当前任务的输入装配与原始响应。</p>';
    return;
  }
  const usage = task.usage || {};
  const sysRef = task.input ? task.input.system_ref : null;
  const sys = sysRef && S.systems[sysRef] ? S.systems[sysRef] : '';
  const related = adopted(task);

  const meta = [
    ['岗位', `${task.agent_name}（${task.kind}）`],
    ['任务', `${task.id} · #${task.seq}`],
    ['状态', task.status + (task.stop_reason ? ` · ${task.stop_reason}` : '')],
    ['模型', task.model || '—'],
    ['tokens', usage.input_tokens != null ? `入 ${usage.input_tokens} / 出 ${usage.output_tokens ?? 0}` : '—'],
  ];
  if (task.input && task.input.message_count != null) {
    meta.push(['消息', `${task.input.message_count} 条`]);
  }

  box.innerHTML = `
    <dl class="kv">${meta.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join('')}</dl>
    ${sys ? `<h4>系统指令（${sysRef}）</h4><div class="sys">${esc(sys)}</div>` : ''}
    ${related.length ? `<h4>本步采用的事件（进入正文）</h4>${related.map(evHtml).join('')}` : ''}
    <h4>原始响应</h4><div class="out">${esc(task.raw_output || task.error || '（无输出）')}</div>
  `;
}

function adopted(task) {
  if (!S.demo) return [];
  return (S.demo.events || []).filter((e) => e.source_task_id === task.id);
}

function evHtml(e) {
  return `<div class="ev"><b>${esc(agentName(S.demo, e.speaker_id))} · ${e.kind}</b><br>${esc(e.text)}</div>`;
}

function focusSource(taskId) {
  if (!S.demo || !taskId) return;
  const i = S.demo.tasks.findIndex((t) => t.id === taskId);
  if (i >= 0) seek(i, true);
}

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/* ---------- 绑定 ---------- */

$('#btn-play').addEventListener('click', () => (S.playing ? stop() : play()));
$('#btn-step').addEventListener('click', () => { stop(); step(); });
$('#btn-reset').addEventListener('click', reset);
$('#speed').addEventListener('change', () => {
  if (S.playing) { stop(); play(); }
});
document.addEventListener('keydown', (e) => {
  if (e.target.matches('select, input, textarea')) return;
  if (e.key === ' ') { e.preventDefault(); S.playing ? stop() : play(); }
  if (e.key === 'ArrowRight') { stop(); step(); }
  if (e.key === 'ArrowLeft') { stop(); seek(S.cursor - 1); }
});

boot();
