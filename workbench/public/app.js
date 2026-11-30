(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const nodes = {};
  document.querySelectorAll('[id]').forEach((node) => { nodes[node.id] = node; });
  const STATUS = {
    idle: '待开始', waiting: '等待中', running: '执行中', paused: '已暂停',
    completed: '已完成', error: '出错', cancelled: '已取消', rejected: '未通过',
    legacy: '历史 · 仅审计', superseded: '失败 · 已有后续尝试'
  };
  const KIND = { controller: '主控调度', actor: '角色回应', staff: '设定交代', writer: '正文成文', reviewer: '正文复核', segmenter: '正文分段', checkpoint: '成文前检查点复核', cognition: '认知复查' };
  const MODE = { demo: 'DEMO · 预录演示', live: 'LIVE · 真实创作', dry: 'DRY · 离线测试' };
  const CHECK = { hold: '保留检查点', write: '据现有材料成文', extend: '追加互动' };
  const isLegacy = run => Boolean(run && (run.status === 'legacy' || run.workflow_version !== 2));
  const hasDelivery = run => run?.delivery?.approved === true;
  const taskKind = task => KIND[task.phase === 'checkpoint' || task.kind === 'checkpoint' ? 'checkpoint' : task.kind] || task.kind;
  const PHASE = {
    init: '准备就绪', initialized: '准备就绪', idle: '准备就绪', planning: '主控规划',
    controller: '主控调度', acting: '角色回应', actor: '角色回应', adjudicating: '主控裁定',
    writing: '正文成文', writer: '正文成文', reviewing: '审阅检查', reviewer: '审阅检查',
    checkpoint: '成文前检查点复核', hold: '保留检查点', segmenter: '按段落整理',
    completed: '本次创作已结束', done: '本次创作已结束', cancelled: '运行已取消'
  };
  const REVIEW_LABELS = {
    summary: '审阅摘要', verdict: '审阅结论', passed: '是否通过', score: '评分',
    issues: '发现的问题', suggestions: '修改建议', recommendations: '改进建议',
    strengths: '亮点', continuity: '连贯性', consistency: '一致性',
    character_consistency: '人物一致性', privacy: '视角与信息隔离',
    information_isolation: '信息隔离', scene_goal: '场景目标', approved: '审核通过'
  };
  const FALLBACK_PROJECT = {
    title: '雨夜茶馆',
    scene_goal: '在最后一班渡船出发前，让两位各有隐情的陌生人决定是否同行。',
    actors: [
      { id: 'lin', name: '林岚', role: '寻人的旅客', profile: '克制而敏锐，习惯先观察再发问。', private_memory: '她收到一封落款模糊的信，约她今晚到渡口。' },
      { id: 'zhou', name: '周砚', role: '守口如瓶的船工', profile: '言辞简短，愿意帮助人，但不轻易交底。', private_memory: '他认得信上的字迹，但不确定对方是否可信。' }
    ]
  };
  const state = {
    config: null, example: null, scenarios: [], runs: [], run: null, selectedRunId: null,
    selectedTaskId: null, selectedAgentId: null, followLatest: true,
    workspaceTab: 'draft', inspectorTab: 'input', selectionEpoch: 0,
    pollTimer: null, readingRun: false, loadingRun: false,
    pending: new Map(), connectionIssues: new Map(), actionError: '',
    creating: false, initialLoading: true, formPrepared: false,
    runFingerprint: '', lastListRefresh: 0
  };

  function text(value) {
    if (value === null || value === undefined) return '';
    if (typeof value === 'string') return value;
    if (typeof value === 'object') return JSON.stringify(value, null, 2);
    return String(value);
  }
  function array(value) { return Array.isArray(value) ? value : []; }
  function record(value) { return value !== null && typeof value === 'object' && !Array.isArray(value); }
  function make(tag, className, content) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (content !== undefined) element.textContent = text(content);
    return element;
  }
  function replace(node, ...children) { node.replaceChildren(...children); }
  function storageGet(key) { try { return localStorage.getItem(key); } catch (_) { return null; } }
  function storageSet(key, value) { try { localStorage.setItem(key, value); } catch (_) { /* Storage may be unavailable. */ } }
  function displayStatus(status) { return STATUS[status] || text(status) || '等待中'; }
  function badge(status, label) {
    const known = ['running', 'completed', 'paused', 'error', 'cancelled', 'demo', 'live', 'dry', 'legacy', 'rejected', 'superseded'];
    return make('span', `badge badge-${known.includes(status) ? status : 'neutral'}`, label || displayStatus(status));
  }
  function dateText(value, includeTime = true) {
    if (!value) return '尚未记录';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return text(value);
    return date.toLocaleString('zh-CN', includeTime
      ? { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }
      : { month: '2-digit', day: '2-digit' });
  }
  function duration(task) {
    if (!task.started_at || !task.finished_at) return task.status === 'running' ? '调用进行中' : '—';
    const ms = new Date(task.finished_at) - new Date(task.started_at);
    if (!Number.isFinite(ms) || ms < 0) return '—';
    return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
  }
  function currencySymbol(code) {
    const key = text(code);
    return ({ USD: '$', CNY: '¥', EUR: '€', GBP: '£', JPY: 'JP¥' })[key] || (key ? `${key} ` : '');
  }
  function formatCost(value, currency) {
    if (!Number.isFinite(value)) return '';
    return `${currencySymbol(currency)}${value === 0 ? '0' : value.toFixed(value < 0.01 ? 6 : 4)}`;
  }
  function costTotals(cost) { return Object.entries(record(cost?.totals) ? cost.totals : {}); }
  function costSummaryText(cost) {
    if (!record(cost)) return '';
    if (cost.table_error) return '费用未知（价格表不可用）';
    const parts = costTotals(cost).map(([currency, value]) => formatCost(value, currency));
    if (Number.isFinite(cost.unpriced_calls) && cost.unpriced_calls > 0) parts.push(`${cost.unpriced_calls} 次调用无单价`);
    return parts.length ? parts.join(' + ') : '无可计费调用';
  }
  function listCostText(cost) {
    if (!record(cost)) return '';
    const parts = costTotals(cost).map(([currency, value]) => formatCost(value, currency));
    if (parts.length) return parts.join(' + ');
    return Number.isFinite(cost.unpriced_calls) && cost.unpriced_calls > 0 ? '未定价' : '';
  }
  function taskCostText(task) {
    if (state.run?.mode === 'demo') return '演示不计费';
    if (state.run?.mode === 'dry') return '离线测试不计费';
    const entry = record(state.run?.cost?.tasks) ? state.run.cost.tasks[task.id] : null;
    if (!record(entry)) return '未记录';
    return entry.priced ? formatCost(entry.total, entry.currency) : '无单价';
  }
  function taskNumber(task) { return `#${String(task.seq ?? '?').padStart(2, '0')}`; }
  function currentTask() { return array(state.run?.tasks).find((task) => task.id === state.selectedTaskId) || null; }
  function selectedAgent() { return array(state.run?.agents).find((agent) => agent.id === state.selectedAgentId) || null; }
  function agentName(id) {
    if (id === '*' || id === 'all' || id === 'public') return '所有获准角色';
    return array(state.run?.agents).find((agent) => agent.id === id)?.name
      || array(state.run?.project?.actors).find((actor) => actor.id === id)?.name || text(id) || '未标注';
  }
  function agentKind(agent) {
    if (Object.hasOwn(KIND, agent.kind)) return agent.kind;
    if (array(state.run?.project?.actors).some((actor) => actor.id === agent.id)) return 'actor';
    if (array(state.run?.project?.staff).some((staff) => staff.id === agent.id)) return 'staff';
    if (agent.id === 'segmenter') return 'segmenter';
    const lastTask = array(state.run?.tasks).find((task) => task.id === agent.last_task_id)
      || array(state.run?.tasks).find((task) => task.agent_id === agent.id);
    if (lastTask && KIND[lastTask.kind]) return lastTask.kind;
    const hint = `${text(agent.id)} ${text(agent.role)} ${text(agent.name)}`.toLowerCase();
    if (/controller|主控|调度/.test(hint)) return 'controller';
    if (/reviewer|审阅|审稿|审查/.test(hint)) return 'reviewer';
    if (/writer|成文|作家|执笔/.test(hint)) return 'writer';
    return 'actor';
  }
  function taskName(task) { return text(task.agent_name) || agentName(task.agent_id); }
  function issue(key, message) {
    if (message) state.connectionIssues.set(key, message);
    else state.connectionIssues.delete(key);
    const messages = [...state.connectionIssues.values()];
    nodes.connectionBanner.hidden = messages.length === 0;
    nodes.connectionMessage.textContent = messages.join(' · ');
  }

  async function api(path, options = {}) {
    const controller = new AbortController();
    const isRead = !options.method || options.method === 'GET';
    const timeout = isRead ? setTimeout(() => controller.abort(), 15000) : null;
    try {
      const response = await fetch(path, {
        ...options,
        credentials: 'same-origin',
        headers: { Accept: 'application/json', ...(options.body ? { 'Content-Type': 'application/json' } : {}), ...options.headers },
        signal: controller.signal,
        cache: 'no-store'
      });
      const body = await response.text();
      let data = null;
      if (body) {
        try { data = JSON.parse(body); }
        catch (_) { if (response.ok) throw new Error('本地服务返回的内容不是有效 JSON。'); }
      }
      if (!response.ok) {
        const detail = record(data) ? data.error || data.message || data.detail : null;
        throw new Error(detail ? text(detail) : `请求失败（HTTP ${response.status}）${body ? `：${body.slice(0, 300)}` : ''}`);
      }
      if (data === null) throw new Error('本地服务未返回运行数据。');
      return data;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('读取本地服务超时，请稍后重试。');
      if (error instanceof TypeError) throw new Error('无法连接本地服务，请确认后端正在运行。');
      throw error;
    } finally {
      if (timeout) clearTimeout(timeout);
    }
  }

  async function loadConfig() {
    try {
      const config = await api('/api/config');
      if (!record(config)) throw new Error('模型配置格式不正确。');
      state.config = config;
      issue('config', '');
    } catch (error) { issue('config', error.message); }
    renderConfig();
  }
  async function loadScenarios() {
    try {
      const data = await api('/api/dry/scenarios');
      const before = nodes.dryScenario.value;
      state.scenarios = array(data.scenarios).filter(item => record(item) && typeof (item.name || item.id) === 'string');
      replace(nodes.dryScenario, ...state.scenarios.map(item => {
        const option = make('option', '', item.name || item.id);
        option.value = item.name || item.id;
        return option;
      }));
      if (state.scenarios.some(item => (item.name || item.id) === before)) nodes.dryScenario.value = before;
    } catch (_) {
      state.scenarios = [];
      replace(nodes.dryScenario);
    }
    renderConfig();
  }
  async function loadExample() {
    try {
      const example = await api('/api/example');
      if (!record(example)) throw new Error('示例项目格式不正确。');
      state.example = example;
      issue('example', '');
    } catch (_) {
      state.example = null;
      // A local editable setup is safe to show; generated story data is never fabricated.
    }
  }
  async function loadRuns({ select = false } = {}) {
    nodes.refreshRuns.disabled = true;
    try {
      const data = await api('/api/runs');
      if (!record(data) || !Array.isArray(data.runs)) throw new Error('运行档案格式不正确。');
      state.runs = data.runs.filter((run) => record(run) && run.id);
      state.lastListRefresh = Date.now();
      issue('runs', '');
      renderRunList();
      if (select && !state.selectedRunId && state.runs.length) {
        const remembered = storageGet('serial-studio:selected-run');
        const chosen = state.runs.find((run) => run.id === remembered) || state.runs[0];
        await selectRun(chosen.id);
      }
    } catch (error) { issue('runs', error.message); }
    finally { nodes.refreshRuns.disabled = false; }
  }
  async function selectRun(id) {
    if (id === state.selectedRunId && state.run) return;
    clearTimeout(state.pollTimer);
    state.selectionEpoch += 1;
    state.selectedRunId = id;
    state.selectedTaskId = null;
    state.selectedAgentId = null;
    state.followLatest = true;
    state.run = null;
    state.runFingerprint = '';
    state.loadingRun = true;
    state.actionError = '';
    storageSet('serial-studio:selected-run', id);
    renderRunList();
    renderRun();
    await fetchSelectedRun();
  }
  async function fetchSelectedRun() {
    const id = state.selectedRunId;
    if (!id) return;
    const epoch = state.selectionEpoch;
    state.readingRun = true;
    try {
      const run = await api(`/api/runs/${encodeURIComponent(id)}`);
      if (epoch !== state.selectionEpoch) return;
      applyRun(run);
      issue('run', '');
    } catch (error) {
      if (epoch === state.selectionEpoch) issue('run', error.message);
    } finally {
      if (epoch === state.selectionEpoch) {
        state.readingRun = false;
        state.loadingRun = false;
        renderControls();
        if (!state.run) renderRun();
        schedulePoll();
      }
    }
  }
  function applyRun(run) {
    if (!record(run) || !run.id || !Array.isArray(run.tasks)) throw new Error('服务返回的运行记录不完整。');
    if (run.id !== state.selectedRunId) { updateRunSummary(run); return; }
    if (state.run && Number.isFinite(run.revision) && Number.isFinite(state.run.revision) && run.revision < state.run.revision) return;
    const fingerprint = JSON.stringify(run);
    if (fingerprint === state.runFingerprint) return;
    state.runFingerprint = fingerprint;
    state.run = run;
    state.loadingRun = false;
    const tasks = array(run.tasks);
    if (state.followLatest && tasks.length) {
      const latest = tasks[tasks.length - 1];
      state.selectedTaskId = latest.id;
      state.selectedAgentId = latest.agent_id;
    } else if (state.selectedTaskId && !tasks.some((task) => task.id === state.selectedTaskId)) {
      state.selectedTaskId = null;
    }
    updateRunSummary(run);
    renderRun();
  }
  function updateRunSummary(run) {
    const summary = {
      id: run.id, title: run.title || run.project?.title, status: isLegacy(run) ? 'legacy' : run.status, mode: run.mode,
      created_at: run.created_at, updated_at: run.updated_at, task_count: array(run.tasks).length,
      cost: record(run.cost) ? { totals: record(run.cost.totals) ? run.cost.totals : {}, unpriced_calls: run.cost.unpriced_calls } : undefined
    };
    const index = state.runs.findIndex((item) => item.id === run.id);
    if (index >= 0) state.runs[index] = summary;
    else state.runs.unshift(summary);
    renderRunList();
  }
  function shouldPoll() {
    const commands = state.pending.get(state.selectedRunId);
    return (state.run?.status === 'running' && !isLegacy(state.run)) ||
      (commands && (commands.has('step') || commands.has('start') || commands.has('retry')));
  }
  function schedulePoll() {
    clearTimeout(state.pollTimer);
    if (!shouldPoll() || document.hidden) return;
    state.pollTimer = setTimeout(async () => {
      if (!state.readingRun) await fetchSelectedRun();
      else schedulePoll();
    }, 1100);
  }
  async function command(action, payload = {}) {
    const run = state.run;
    if (!run) return;
    const id = run.id;
    const pending = state.pending.get(id) || new Set();
    if (pending.has(action)) return;
    pending.add(action);
    state.pending.set(id, pending);
    state.actionError = '';
    renderControls();
    schedulePoll();
    try {
      const updated = await api(`/api/runs/${encodeURIComponent(id)}/${action}`, { method: 'POST', body: JSON.stringify(payload) });
      if (state.selectedRunId === id) {
        applyRun(updated);
        await fetchSelectedRun();
      } else updateRunSummary(updated);
    } catch (error) {
      if (state.selectedRunId === id) {
        state.actionError = `${({ step: '单步执行', start: '连续运行', retry: '重试此任务', pause: '暂停', cancel: '取消' })[action]}未确认：${error.message} 未自动重试，请核对最新运行状态。`;
        // A failed response may still follow a successful server-side action. Read before a retry.
        await fetchSelectedRun();
      }
    } finally {
      pending.delete(action);
      if (!pending.size) state.pending.delete(id);
      if (state.selectedRunId === id) {
        renderControls();
        renderNotices();
        schedulePoll();
      }
    }
  }

  function renderConfig() {
    const config = state.config;
    nodes.modelBadge.textContent = text(state.run?.model || config?.model || '模型配置不可用');
    const prices = record(config?.prices) ? config.prices : null;
    const priceNote = prices
      ? `\n计费渠道：${text(prices.channel)}\n价格表：${prices.loaded ? `已加载（${Number(prices.priced_entries) || 0} 条已填单价，默认 ${text(prices.default_currency)}）` : `不可用：${text(prices.error)}`}\n费用为按单价表的事后换算，不是网关账单`
      : '\n价格表状态未知';
    nodes.modelBadge.title = config ? `当前运行模型：${text(state.run?.model || '尚未选择运行')}\n后端配置模型：${text(config.model)}\n服务端点：${text(config.endpoint)}\n${config.credential_configured ? '后端凭据已配置' : '后端凭据未配置'}${priceNote}` : '尚未读取到本地配置';
    nodes.modeLive.disabled = config?.live_available === false;
    nodes.modeDemo.disabled = config?.demo_available === false;
    nodes.modeDry.disabled = !state.scenarios.length;
    const modes = [nodes.modeDemo, nodes.modeLive, nodes.modeDry];
    if (modes.some(radio => radio.checked && radio.disabled)) {
      const available = modes.find(radio => !radio.disabled);
      if (available) available.checked = true;
    }
    renderModeHelp();
  }
  function renderModeHelp() {
    const config = state.config;
    const sampleNote = state.example ? '' : ' 示例接口尚未读取成功，当前可编辑本地起始模板。';
    nodes.dryFields.hidden = !nodes.modeDry.checked;
    nodes.projectFields.hidden = nodes.modeDry.checked;
    if (nodes.modeDry.checked) {
      const scenario = state.scenarios.find(item => (item.name || item.id) === nodes.dryScenario.value);
      nodes.modeHelp.textContent = '运行固定合成项目，不上传作者设定，不联网、不计模型费用。' + (scenario?.description ? ` ${scenario.description}` : '');
    } else if (!config) {
      nodes.modeHelp.textContent = `尚未读取到模型配置；真实模式暂不可用。${sampleNote}`;
    } else if (config.live_available === false) {
      nodes.modeHelp.textContent = `${text(config.config_error) || '后端尚未配置模型网关与模型名'}。配置后需重启服务。${sampleNote}`;
    } else if (nodes.modeLive.checked) {
      nodes.modeHelp.textContent = `真实模式将由后端请求 ${text(config.model) || '已配置模型'}。凭据只保留在后端，不会发送到本页面。${sampleNote}`;
    } else {
      nodes.modeHelp.textContent = `演示使用预录脚本，可改标题；其余项目设定须保持示例原样。编辑场景与角色请切换真实模式。${sampleNote}`;
    }
  }
  function renderRunList() {
    nodes.runCount.textContent = state.runs.length;
    if (!state.runs.length) {
      const wrap = make('div', 'sidebar-placeholder', state.initialLoading ? '正在读取本地档案…' : '还没有创作记录。每次运行都会在本地保存。');
      if (!state.initialLoading) {
        const button = make('button', 'empty-runs-action', '开启第一篇故事 →');
        button.type = 'button'; button.addEventListener('click', openNewRun); wrap.append(button);
      }
      replace(nodes.runList, wrap); return;
    }
    const scroll = nodes.runList.scrollTop;
    const horizontal = nodes.runList.scrollLeft;
    const fragment = document.createDocumentFragment();
    state.runs.forEach((run) => {
      const button = make('button', `run-item${run.id === state.selectedRunId ? ' selected' : ''}`);
      button.type = 'button';
      button.setAttribute('aria-pressed', String(run.id === state.selectedRunId));
      button.title = text(run.title) || '未命名运行';
      button.append(make('span', 'run-item-title', run.title || '未命名运行'));
      const meta = make('span', 'run-item-meta');
      meta.append(badge(run.status), make('span', '', `${Number(run.task_count) || 0} 步`), make('span', 'run-item-mode', MODE[run.mode]?.split(' · ')[0] || run.mode));
      const listCost = ['demo', 'dry'].includes(run.mode) ? '' : listCostText(run.cost);
      if (listCost) meta.append(make('span', 'run-item-cost', listCost));
      button.append(meta);
      button.addEventListener('click', () => { void selectRun(run.id); });
      fragment.append(button);
    });
    replace(nodes.runList, fragment);
    nodes.runList.scrollTop = scroll;
    nodes.runList.scrollLeft = horizontal;
  }
  function renderRun() {
    const run = state.run;
    nodes.runTitle.textContent = run ? text(run.title || run.project?.title || '未命名运行') : state.loadingRun ? '正在打开创作档案…' : '让每一次落笔，都有来处。';
    nodes.sceneGoal.textContent = run ? text(run.project?.scene_goal || '本次运行未设置场景目标。') : '从一个场景开始，让角色独立回应，让主控逐步裁定。';
    nodes.runPhase.textContent = run ? PHASE[run.phase] || text(run.phase) || '串行创作进行时' : 'A STORY, ONE STEP AT A TIME';
    const status = isLegacy(run) ? 'legacy' : run?.status;
    const chip = badge(status, run ? displayStatus(status) : '待开始');
    nodes.runStatus.className = chip.className;
    nodes.runStatus.textContent = chip.textContent;
    const tasks = array(run?.tasks);
    const completed = tasks.filter((task) => task.status === 'completed').length;
    const costPart = run ? ({ demo: '演示不计费', dry: '离线测试不计费' }[run.mode] || costSummaryText(run.cost)) : '';
    nodes.taskSummary.textContent = run
      ? `${completed} / ${tasks.length} 个任务完成 · ${array(run.events).length} 条采用事件` + (costPart ? ` · 费用 ${costPart}` : '')
      : '串行调度 · 可追溯记录';
    nodes.runUpdated.textContent = run ? `更新于 ${dateText(run.updated_at)}` : '内容保存在本地';
    nodes.demoNotice.hidden = run?.mode !== 'demo';
    nodes.dryNotice.hidden = run?.mode !== 'dry';
    nodes.dryDescription.textContent = run?.mode === 'dry' ? [run.dry?.scenario, run.dry?.protocol].filter(Boolean).join(' · ') : '';
    nodes.legacyNotice.hidden = !isLegacy(run);
    const draft = hasDelivery(run) ? (run.final_draft || run.draft) : run?.draft;
    nodes.draftCount.textContent = `${Array.from(text(draft).replace(/\s/g, '')).length.toLocaleString('zh-CN')} 字`;
    nodes.outputFootnote.textContent = hasDelivery(run) ? '已批准终稿 · 导出文件与本文一致。' : run?.draft ? '此稿仅供作者审计；未获准交付。' : '候选先裁定，采用后成文。';
    nodes.exportFinal.textContent = hasDelivery(run) ? (run.mode === 'dry' ? '下载测试终稿' : '下载终稿') : '终稿未获准';
    [[nodes.exportFinal, 'final.md'], [nodes.exportJson, 'export.json'], [nodes.exportMarkdown, 'export.md']].forEach(([link, filename]) => {
      if (run && (link !== nodes.exportFinal || hasDelivery(run))) {
        link.href = `/api/runs/${encodeURIComponent(run.id)}/${filename}`;
        link.setAttribute('download', ''); link.removeAttribute('aria-disabled'); link.removeAttribute('tabindex');
      } else {
        link.removeAttribute('href'); link.removeAttribute('download'); link.setAttribute('aria-disabled', 'true'); link.setAttribute('tabindex', '-1');
      }
    });
    renderControls(); renderNotices(); renderAgents(); renderTimeline(); renderDraft(); renderReview(); renderActivity(); renderInspector();
  }
  function renderControls() {
    const run = state.run;
    const pending = state.pending.get(state.selectedRunId) || new Set();
    const starting = ['step', 'start', 'retry'].some(action => pending.has(action));
    const terminal = isLegacy(run) || ['completed', 'cancelled', 'rejected'].includes(run?.status);
    const isRunning = run?.status === 'running' || starting;
    const canStart = run && !terminal && ['idle', 'paused'].includes(run.status) && !pending.size && !run.blocked_budget && !run.retry_task_id && run.phase !== 'hold';
    const heldBudget = run?.blocked_budget && !run.retry_task_id && !terminal;
    const room = run?.budget_remaining?.per_extension ?? 20;
    nodes.budgetControls.hidden = !heldBudget;
    nodes.budgetHelp.textContent = room > 0 ? `可显式追加 1–${room} 轮后继续。` : '累计追加额度已用完，不能继续加轮。';
    nodes.additionalTurns.max = String(Math.max(1, room));
    if (room > 0 && Number(nodes.additionalTurns.value) > room) nodes.additionalTurns.value = String(room);
    nodes.extendBudgetButton.disabled = !heldBudget || room < 1 || isRunning || pending.size > 0;
    nodes.additionalTurns.disabled = nodes.extendBudgetButton.disabled;
    nodes.retryTaskButton.hidden = !run?.retry_task_id || terminal;
    nodes.retryTaskButton.disabled = !run?.retry_task_id || terminal || isRunning || pending.size > 0 || !['paused', 'error'].includes(run?.status);
    nodes.stepButton.disabled = !canStart;
    nodes.startButton.disabled = !canStart;
    nodes.pauseButton.disabled = !run || !isRunning || pending.has('pause') || pending.has('cancel') || terminal;
    nodes.cancelButton.disabled = !run || terminal || pending.has('cancel');
    nodes.headerMode.className = badge(run?.mode).className;
    nodes.headerMode.textContent = run ? MODE[run.mode] || run.mode : '未选择运行';
    let status = run ? `${displayStatus(isLegacy(run) ? 'legacy' : run.status)} · ${array(run.tasks).length} 个任务` : state.loadingRun ? '正在读取运行…' : '准备好，开始一个新故事';
    if (pending.has('cancel')) status = '正在提交取消请求…';
    else if (pending.has('pause')) status = '正在请求暂停 · 当前调用结束后生效';
    else if (starting) status = '执行请求已提交 · 等待后端更新';
    nodes.headerStatus.textContent = status;
    nodes.modelBadge.textContent = text(run?.model || state.config?.model || '模型配置不可用');
  }
  function renderNotices() {
    let notice = text(state.run?.notice);
    if (/pause_requested/.test(notice)) notice = '暂停请求已收到：等待当前模型调用结束后生效，不会立即中断网络请求。';
    else if (/cancel_requested/.test(notice)) notice = '取消请求已收到：迟到响应只留存审计，不会继续采用或推进后续任务。';
    nodes.runtimeNotice.textContent = notice;
    nodes.runtimeNotice.hidden = !notice;
    nodes.runtimeError.textContent = state.run?.error ? `运行出错：${text(state.run.error)}` : '';
    nodes.runtimeError.hidden = !state.run?.error;
    nodes.actionError.textContent = state.actionError;
    nodes.actionError.hidden = !state.actionError;
    renderRecovery();
  }
  function failingTask(run) {
    const tasks = array(run?.tasks);
    const candidate = run?.retry_task_id || (['checkpoint', 'hold'].includes(run?.phase) ? run?.checkpoint?.failed_task_id : null);
    return (candidate ? tasks.find(task => task.id === candidate) : null) || tasks.findLast(task => task.status === 'error');
  }
  function renderRecovery() {
    const run = state.run;
    const failed = failingTask(run);
    nodes.recoveryControls.hidden = !failed;
    nodes.failureLocation.textContent = failed ? `${taskNumber(failed)} · ${taskName(failed)} · ${taskKind(failed)} · ${failed.id}${failed.error ? `：${failed.error}` : ''}` : '';
    const checkpoint = run?.checkpoint;
    const check = run?.checkpoint_review;
    const extensions = array(run?.budget_extensions);
    nodes.checkpointPanel.hidden = !checkpoint;
    if (checkpoint) {
      const header = make('strong', '', `成文前检查点 ${checkpoint.id || ''} · ${KIND[checkpoint.target] || checkpoint.target || '岗位未记录'}`);
      const detail = make('p', '', [checkpoint.reason, checkpoint.pending_candidate_id ? `快照中的待裁定候选 ${checkpoint.pending_candidate_id}` : '',
        `${array(checkpoint.event_ids).length} 条事件已采用`].filter(Boolean).join(' · '));
      const decision = checkpoint.id && check?.checkpoint_id === checkpoint.id
        ? [CHECK[check.decision] || check.decision, check.turns ? `追加 ${check.turns} 轮` : '', check.reason].filter(Boolean).join(' · ')
        : '尚无该检查点的复核结论。';
      replace(nodes.checkpointPanel, header, detail, make('p', '', `检查点复核：${decision}（不等于正文通过）`));
    }
    nodes.budgetPanel.hidden = !run || isLegacy(run);
    if (run && !isLegacy(run)) {
      const budget = run.budget_remaining || {};
      const row = make('p', '', `角色 ${run.actor_turns ?? '—'} / ${budget.actor_limit ?? run.project?.max_actor_turns ?? '—'} 轮 · ` +
        `交代 ${run.staff_turns ?? '—'} / ${budget.staff_limit ?? run.project?.max_staff_turns ?? '—'} 轮` +
        (Number.isInteger(budget.total_extension) ? ` · 累计追加余量 ${budget.total_extension} 轮` : ''));
      const section = [make('strong', '', '互动预算'), row];
      if (extensions.length) {
        const list = make('ul', 'review-list');
        extensions.forEach(extension => list.append(make('li', '', `${extension.checkpoint_id || '检查点'} · ${extension.source === 'author' ? '作者' : '检查点复核'}为${KIND[extension.target] || extension.target}追加 ${extension.turns} 轮：${extension.reason || '未记录理由'}`)));
        section.push(list);
      }
      replace(nodes.budgetPanel, ...section);
    }
  }
  function renderAgents() {
    const agents = array(state.run?.agents).map((agent, index) => ({ agent, index, kind: agentKind(agent) }))
      .sort((a, b) => (a.kind === 'controller' ? -1 : b.kind === 'controller' ? 1 : a.index - b.index));
    nodes.agentCount.textContent = agents.length;
    if (!agents.length) {
      replace(nodes.agentList, make('p', 'sidebar-placeholder', state.run ? '当前运行尚未建立执行节点。' : '创建运行后，角色与创作节点将在这里就位。'));
      return;
    }
    const scroll = nodes.agentList.scrollLeft;
    const fragment = document.createDocumentFragment();
    agents.forEach(({ agent, kind }) => {
      const chosen = agent.id === state.selectedAgentId;
      const button = make('button', `agent-item kind-${kind}${chosen ? ' selected' : ''}`);
      button.type = 'button'; button.setAttribute('aria-pressed', String(chosen));
      window.StoryDraftSources.decorate(button, state.run, agent.id);
      const avatar = make('span', 'agent-avatar', kind === 'controller' ? '控' : kind === 'writer' ? '文' : kind === 'reviewer' ? '审' : Array.from(text(agent.name))[0] || '角');
      const labels = make('span', 'agent-text');
      labels.append(make('span', 'agent-name', agent.name || agent.id), make('span', 'agent-role', agent.role || KIND[kind]));
      button.append(avatar, labels, make('span', `agent-state ${['running', 'completed', 'error'].includes(agent.status) ? agent.status : ''}`, displayStatus(agent.status || 'waiting')));
      button.addEventListener('click', () => {
        state.selectedAgentId = agent.id;
        const tasks = array(state.run?.tasks).filter((task) => task.agent_id === agent.id);
        state.selectedTaskId = tasks[tasks.length - 1]?.id || null;
        state.followLatest = false;
        renderAgents(); renderTimeline(); renderInspector();
      });
      fragment.append(button);
    });
    replace(nodes.agentList, fragment); nodes.agentList.scrollLeft = scroll;
  }
  function selectTask(id, reveal = false) {
    const task = array(state.run?.tasks).find((item) => item.id === id);
    if (!task) return;
    state.selectedTaskId = id; state.selectedAgentId = task.agent_id; state.followLatest = false;
    renderAgents(); renderTimeline(); renderInspector();
    if (reveal || window.matchMedia('(max-width: 1000px)').matches) {
      nodes.inspectorHeading.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' });
    }
  }
  function renderTimeline() {
    const tasks = array(state.run?.tasks);
    nodes.timelineCount.textContent = tasks.length;
    if (!tasks.length) {
      const empty = make('div', 'timeline-empty');
      ['主控调度', '→', '角色候选', '→', '主控裁定', '→', '成文与审阅'].forEach((label) => empty.append(make('span', '', label)));
      empty.append(make('small', '', state.run ? '运行已就绪，点击「单步执行」查看第一步实际请求' : '点击任务，可查看它真正收到和返回的内容'));
      replace(nodes.taskTimeline, empty); return;
    }
    const previousScroll = nodes.taskTimeline.scrollLeft;
    const fragment = document.createDocumentFragment();
    tasks.forEach((task) => {
      const button = make('button', `timeline-task${task.id === state.selectedTaskId ? ' selected' : ''}`);
      button.type = 'button'; button.setAttribute('aria-pressed', String(task.id === state.selectedTaskId));
      button.setAttribute('aria-label', `${taskNumber(task)} ${taskName(task)} ${taskKind(task)} ${displayStatus(task.status)}`);
      window.StoryDraftSources.decorate(button, state.run, task.agent_id);
      const top = make('span', 'timeline-task-top');
      top.append(make('span', 'task-number', taskNumber(task)), badge(task.status));
      button.append(top, make('span', 'timeline-task-name', taskName(task)), make('span', 'timeline-task-detail', taskKind(task) + (task.retry_of ? ` · 重试 ${task.retry_of}` : '')));
      button.addEventListener('click', () => selectTask(task.id));
      fragment.append(button);
    });
    replace(nodes.taskTimeline, fragment);
    nodes.taskTimeline.scrollLeft = state.followLatest ? nodes.taskTimeline.scrollWidth : previousScroll;
  }
  function emptyState(title, description, symbol = '文', action = false) {
    const wrap = make('div', 'empty-state');
    wrap.append(make('span', 'empty-state-symbol', symbol), make('h3', '', title), make('p', '', description));
    if (action) {
      const button = make('button', 'button button-primary', '新建一个创作运行  →');
      button.type = 'button'; button.addEventListener('click', openNewRun); wrap.append(button);
    }
    return wrap;
  }
  function renderDraft() {
    const run = state.run;
    if (!run?.draft) {
      window.StoryDraftSources.hide();
      const empty = emptyState(run ? '故事正在酝酿' : '把故事，交还给角色。', run
        ? '正文将在成文任务完成后出现。\n你可以先在串行轨迹中查看角色候选与主控裁定。'
        : '你设定场景，角色保有各自的秘密。\n从一次调度到一页正文，每一步都清晰可见。', '文', !run && !state.loadingRun);
      if (!run) empty.append(make('span', 'empty-state-kicker', '独立回应 / 逐步裁定 / 可追溯成文'));
      replace(nodes.draftContent, empty); return;
    }
    window.StoryDraftSources.render(nodes.draftContent, run, {
      final: hasDelivery(run),
      onTask: (id, tab) => { setTab('inspector', tab); selectTask(id, true); }
    });
  }
  function renderReview() {
    const run = state.run;
    const version = run?.draft_version;
    const task = array(run?.tasks).find(item => item.id === run?.review_task_id);
    const review = !isLegacy(run) && version?.id && version?.sha256 && task?.kind === 'reviewer' &&
      task.status === 'completed' && task.reviewed_version === version.id && task.reviewed_sha256 === version.sha256 ? run.review : null;
    if (!review) {
      const note = isLegacy(run) ? '历史记录的复核与稿件版本无法核验。可在任务检视查看旧记录。'
        : version?.id ? `当前稿 ${version.id} 尚无与本版本绑定的复核结论。之前的结果保留在任务检视。`
          : '正文复核将在正文成文后出现。成文前检查点复核不等于正文通过。';
      replace(nodes.reviewContent, emptyState('给文字一次回望', note, '审')); return;
    }
    const fragment = document.createDocumentFragment();
    const stateLabel = hasDelivery(run) ? '已批准交付' : review.verdict === 'pass'
      ? '正文复核通过，终稿交付尚未获准' : run.status === 'rejected' ? '未通过，仅供审计' : '退回，等待返修';
    fragment.append(make('p', 'review-intro', `${MODE[run.mode] || run.mode} · 当前稿 ${version.id} · ${stateLabel} · 复核任务 ${task.id}`));
    if (record(review)) {
      Object.entries(review).forEach(([key, value]) => {
        const section = make('section', 'review-field');
        section.append(make('h4', '', REVIEW_LABELS[key] || key));
        if (Array.isArray(value)) {
          if (!value.length) section.append(make('p', 'readable-text', '无'));
          else {
            const list = make('ul', 'review-list');
            value.forEach((item) => list.append(make('li', 'readable-text', item)));
            section.append(list);
          }
        } else section.append(make(record(value) ? 'pre' : 'p', record(value) ? 'code-block' : 'readable-text', typeof value === 'boolean' ? value ? '是' : '否' : value ?? '—'));
        fragment.append(section);
      });
      if (!Object.keys(review).length) fragment.append(make('p', 'muted small', '审阅返回空对象。可在原始输出中核对完整响应。'));
    } else fragment.append(make('pre', 'draft-text', review));
    replace(nodes.reviewContent, fragment);
  }
  function eventVisibility(event) {
    const visible = array(event.visible_to);
    return `可感知：${visible.length ? visible.map(agentName).join('、') : '未标注授权对象'}${array(event.fact_ids).length ? ` · 事实引用：${event.fact_ids.map(text).join('、')}` : ''}`;
  }
  function eventCard(event, compact = false) {
    const item = make('article', compact ? 'inspector-event' : 'event-row');
    const meta = make('div', 'event-meta');
    meta.append(make('span', 'event-speaker', agentName(event.speaker_id)), make('span', 'event-kind', ({ speech: '发言', action: '行动', observation: '观察', thought: '内心' })[event.kind] || event.kind));
    if (!compact && event.source_task_id) {
      const task = array(state.run?.tasks).find((entry) => entry.id === event.source_task_id);
      if (task) {
        const link = make('button', 'event-task-link', `查看来源 ${taskNumber(task)}`);
        link.type = 'button'; link.addEventListener('click', () => { setTab('inspector', 'adoption'); selectTask(task.id, true); }); meta.append(link);
      }
    }
    item.append(meta, make('p', '', event.text), make('div', 'event-visibility', eventVisibility(event)));
    return item;
  }
  function renderActivity() {
    const run = state.run;
    const events = array(run?.events);
    const pending = run?.pending_candidate;
    if (!events.length && !pending) {
      replace(nodes.activityContent, emptyState('每一步，都留下足迹', '主控采用的发言、行动与观察会在这里按顺序展示。\n角色候选与私有内容不会自动成为公开事件。', '迹')); return;
    }
    const fragment = document.createDocumentFragment();
    fragment.append(make('p', 'activity-heading', `已采用事件 · ${events.length} 条。每条事件仍受其可见范围约束。`));
    if (pending) {
      const note = make('div', 'pending-note');
      note.append(make('strong', '', `${agentName(pending.actor_id || pending.staff_id)} · 候选等待裁定`), make('p', '', pending.speech || '候选内容请查看对应任务原始输出。'), make('small', '', '尚未成为采用事件。私有内容仅在任务检视的作者视角中展示。'));
      if (pending.task_id) {
        const link = make('button', 'text-button', '查看候选审计 →'); link.type = 'button';
        link.addEventListener('click', () => { setTab('inspector', 'adoption'); selectTask(pending.task_id, true); }); note.append(link);
      }
      fragment.append(note);
    }
    events.forEach((event) => fragment.append(eventCard(event)));
    replace(nodes.activityContent, fragment);
  }

  function detailSection(label, value, className = '', suffix = '') {
    const section = make('section', 'detail-section');
    const heading = make('h3', '', label);
    if (suffix) heading.append(make('span', 'mono', suffix));
    section.append(heading, make('pre', `code-block${className ? ` ${className}` : ''}`, value));
    return section;
  }
  function scopeNote(title, description, authorOnly = false) {
    const note = make('div', `scope-note${authorOnly ? ' author-only' : ''}`);
    note.append(make('strong', '', title), make('span', '', description));
    return note;
  }
  function rawDetails(label, value, open = false) {
    const details = make('details', 'json-details');
    details.open = open;
    details.append(make('summary', '', label), make('pre', 'code-block', value));
    return details;
  }
  function renderInspector() {
    const task = currentTask();
    const agent = selectedAgent();
    if (!task) {
      replace(nodes.inspectorSummary, make('p', 'muted small', agent ? `${text(agent.name)} · ${displayStatus(agent.status || 'waiting')} · 尚无任务记录` : '点选一个节点或任务，展开完整执行记录。'));
      [nodes.inputContent, nodes.rawContent, nodes.adoptionContent].forEach((node) => {
        const placeholder = make('div', 'inspector-empty');
        placeholder.append(make('span', '', '⌁'), make('p', '', agent ? '这个节点尚未执行任务。\n实际调用开始后，输入会出现在这里。' : '选择一步，读懂它的来由。\n输入、响应与采用记录在此逐项展开。'));
        replace(node, placeholder);
      });
      return;
    }
    const summary = document.createDocumentFragment();
    const title = make('div', 'selected-task-title');
    title.append(make('span', '', `${taskNumber(task)} ${taskName(task)}`), badge(task.status));
    summary.append(title, make('p', 'selected-task-meta', `${taskKind(task)} · ${dateText(task.started_at)}\n${text(task.model || state.run.model || '模型未记录')}`));
    if (task.logical_task_id) summary.append(make('p', 'selected-task-meta', `逻辑任务 ${task.logical_task_id} · 第 ${task.attempt || 1} 次尝试` + (task.retry_of ? ` · 重试 ${task.retry_of}` : '') + (task.superseded_by ? ` · 后续 ${task.superseded_by}` : '')));
    if (task.reviewed_version) summary.append(make('p', 'selected-task-meta', `复核稿件：${task.reviewed_version}`));
    replace(nodes.inspectorSummary, summary);
    renderInput(task); renderRaw(task); renderAdoption(task);
  }
  function renderInput(task) {
    const fragment = document.createDocumentFragment();
    if (task.kind === 'controller') {
      fragment.append(scopeNote('主控 / 作者审计专用', '此请求可能含全局设定及各角色私有字段。作者可以完整查看；不得将它视为任何角色实际收到的输入。', true));
    } else if (task.kind === 'actor') {
      fragment.append(scopeNote('角色的实际输入', '下方逐项呈现本次发送给这个角色的实际请求。角色仅应接收本人信息、获准事实及可感知的已采用事件。'));
    } else {
      fragment.append(scopeNote('创作节点的实际输入', '下方是此节点本次收到的请求，不代表任何角色的视角。作者可查看完整审计记录。'));
    }
    const input = task.input;
    if (!record(input)) {
      fragment.append(detailSection('实际输入', input ?? '此任务尚未记录输入。'));
    } else {
      if (Object.prototype.hasOwnProperty.call(input, 'system')) fragment.append(detailSection('系统指令', input.system, '', 'SYSTEM'));
      array(input.messages).forEach((message, index) => {
        fragment.append(detailSection(`消息 ${index + 1}`, record(message) ? message.content : message, '', record(message) ? text(message.role).toUpperCase() : 'MESSAGE'));
      });
      if (Object.prototype.hasOwnProperty.call(input, 'projection')) {
        fragment.append(detailSection('输入投影 / 授权范围记录', input.projection, task.kind === 'controller' ? 'private-output' : '', 'PROJECTION'));
      }
      fragment.append(rawDetails('完整 input JSON · 核对全部字段', input));
    }
    replace(nodes.inputContent, fragment);
  }
  function renderRaw(task) {
    const fragment = document.createDocumentFragment();
    fragment.append(scopeNote('原始响应 / 作者可见', '此处展示后端保存的原始文本与结构化结果。角色候选、私有自述和最终采用事件是不同记录。', true));
    if (typeof task.raw_output === 'string' && task.raw_output.length) fragment.append(detailSection('原始响应文本', task.raw_output, 'raw-output', 'RAW'));
    else fragment.append(make('p', 'code-placeholder', task.status === 'running' ? '正在等待模型响应；收到后将在这里原样展示。' : '此任务没有保存原始响应文本。'));
    if (task.error) fragment.append(detailSection(task.error_kind ? `任务错误 · ${task.error_kind}` : '任务错误', task.error, 'private-output'));
    const metrics = make('dl', 'meta-grid');
    const entries = [
      ['模型', task.model || state.run.model || '未记录'], ['结束原因', task.stop_reason || (task.status === 'running' ? '等待返回' : '未记录')],
      ['输入 tokens', task.usage?.input_tokens ?? '未记录'], ['输出 tokens', task.usage?.output_tokens ?? '未记录'],
      ['费用', task.status === 'completed' || task.usage ? taskCostText(task) : '未计费'],
      ['调用耗时', duration(task)], ['结束时间', task.finished_at ? dateText(task.finished_at) : '未结束']
    ];
    entries.forEach(([label, value]) => { const cell = make('div', ''); cell.append(make('dt', '', label), make('dd', '', value)); metrics.append(cell); });
    fragment.append(metrics);
    if (task.output !== null && task.output !== undefined) fragment.append(rawDetails('结构化输出 output · 与原始响应分开留存', task.output));
    replace(nodes.rawContent, fragment);
  }
  function decisionReferences(decision, taskId) {
    if (!record(decision)) return false;
    return ['task_id', 'candidate_task_id', 'source_task_id', 'actor_task_id'].some((key) => decision[key] === taskId)
      || (record(decision.candidate) && decision.candidate.task_id === taskId);
  }
  function renderAdoption(task) {
    const fragment = document.createDocumentFragment();
    fragment.append(scopeNote('采用后，才进入事件流', '候选发言与私有自述不等于已采用事实。下方事件以服务端事件记录为准；“采用”也不表示所有角色均可见。'));
    const candidate = state.run.pending_candidate?.task_id === task.id ? state.run.pending_candidate : null;
    const output = record(task.output) ? task.output : {};
    const candidateOutput = record(output.candidate) ? output.candidate : output;
    if (task.kind === 'actor') {
      const speech = candidate?.speech ?? candidateOutput.speech;
      const thought = candidate?.private_thought ?? candidateOutput.private_thought;
      if (speech !== undefined && speech !== null) fragment.append(detailSection(candidate ? '候选发言 · 等待主控裁定' : '候选发言 · 不是最终采用文本', speech));
      if (thought !== undefined && thought !== null) {
        fragment.append(scopeNote('私有自述 / 仅供作者审计', '这是任务输出中显式保存的私有字段，不是公开事件，也不应自动传播给其他角色。', true));
        fragment.append(detailSection('private_thought', thought, 'private-output'));
      }
    }
    if (task.decision !== undefined && task.decision !== null) fragment.append(detailSection('主控决策记录', task.decision));
    const related = array(state.run.tasks).filter((item) => item.id !== task.id && decisionReferences(item.decision, task.id));
    related.forEach((item) => fragment.append(detailSection(`关联裁定 ${taskNumber(item)}`, item.decision)));
    const sourceIds = new Set([task.id, ...related.map((item) => item.id)]);
    const events = array(state.run.events).filter((event) => sourceIds.has(event.source_task_id));
    const section = make('section', 'detail-section');
    section.append(make('h3', '', `已采用事件 · ${events.length} 条`));
    if (events.length) events.forEach((event) => section.append(eventCard(event, true)));
    else section.append(make('p', 'adoption-empty', task.kind === 'writer' || task.kind === 'reviewer'
      ? '此节点的结果展示在正文或审阅页签中，不一定产生公开事件。'
      : candidate ? '该候选仍待裁定，尚不能作为已采用内容。' : '事件记录中没有与此任务直接关联的采用内容。可在活动记录中查看完整事件流。'));
    fragment.append(section);
    if (task.kind === 'actor' && task.status === 'completed' && !events.length && !candidate) {
      fragment.append(make('p', 'adoption-empty', '没有关联事件不代表已被拒绝；若后端未记录显式关联，请检查后续主控任务的裁定。'));
    }
    replace(nodes.adoptionContent, fragment);
  }

  function setTab(group, name, focus = false) {
    const isWorkspace = group === 'workspace';
    if (isWorkspace && name !== 'draft') window.StoryDraftSources.hide();
    const container = isWorkspace ? nodes.workspaceTabs : nodes.inspectorTabs;
    state[isWorkspace ? 'workspaceTab' : 'inspectorTab'] = name;
    container.querySelectorAll('[role="tab"]').forEach((button) => {
      const selected = button.dataset.tab === name;
      button.classList.toggle('active', selected);
      button.setAttribute('aria-selected', String(selected)); button.tabIndex = selected ? 0 : -1;
      $(button.getAttribute('aria-controls')).hidden = !selected;
      if (selected && focus) button.focus();
    });
  }
  function setupTabs(container, group) {
    container.addEventListener('click', (event) => {
      const button = event.target.closest('[role="tab"]');
      if (button) setTab(group, button.dataset.tab);
    });
    container.addEventListener('keydown', (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      const tabs = [...container.querySelectorAll('[role="tab"]')];
      const current = tabs.indexOf(document.activeElement);
      if (current < 0) return;
      event.preventDefault();
      const index = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (current + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
      setTab(group, tabs[index].dataset.tab, true);
    });
  }
  function resetExample() {
    const example = state.example || FALLBACK_PROJECT;
    nodes.projectJson.value = JSON.stringify(example, null, 2);
    nodes.newRunName.value = text(example.title);
    clearFormError(); renderModeHelp();
  }
  function openNewRun() {
    if (!state.formPrepared) { resetExample(); state.formPrepared = true; }
    clearFormError(); renderConfig();
    if (!nodes.newRunDialog.open) nodes.newRunDialog.showModal();
    (nodes.modeDry.checked ? nodes.dryScenario : nodes.newRunName).focus();
  }
  function clearFormError() {
    nodes.formError.hidden = true; nodes.formError.textContent = '';
    [nodes.projectJson, nodes.newRunName, nodes.modeLive, nodes.modeDemo, nodes.modeDry, nodes.dryScenario, nodes.dryProtocol].forEach(node => node.removeAttribute('aria-invalid'));
  }
  function formError(message, target = nodes.projectJson) {
    nodes.formError.textContent = message; nodes.formError.hidden = false;
    target.setAttribute('aria-invalid', 'true'); target.focus();
  }
  function validateProject(project) {
    if (!record(project)) return '项目必须是一个 JSON 对象，不能是数组或空值。';
    if (typeof project.scene_goal !== 'string' || !project.scene_goal.trim()) return '请在项目 JSON 中填写非空的 scene_goal 场景目标。';
    if (!Array.isArray(project.actors) || !project.actors.length) return '项目 actors 必须包含至少一名角色。';
    const ids = new Set();
    for (let i = 0; i < project.actors.length; i += 1) {
      const actor = project.actors[i];
      if (!record(actor) || typeof actor.id !== 'string' || !actor.id.trim() || typeof actor.name !== 'string' || !actor.name.trim()) return `第 ${i + 1} 名角色需要非空字符串 id 与 name。`;
      if (ids.has(actor.id)) return `角色 id 重复：${actor.id}。请为每名角色使用不同 id。`;
      ids.add(actor.id);
    }
    return '';
  }
  async function createRun(event) {
    event.preventDefault();
    if (state.creating) return;
    clearFormError();
    const mode = nodes.modeDry.checked ? 'dry' : nodes.modeLive.checked ? 'live' : 'demo';
    let payload;
    if (mode === 'dry') {
      if (!nodes.dryScenario.value) { formError('请选择离线测试场景。', nodes.dryScenario); return; }
      payload = { mode, scenario: nodes.dryScenario.value, protocol: nodes.dryProtocol.value };
    } else {
      const title = nodes.newRunName.value.trim();
      if (!title) { formError('请填写本次运行的标题。', nodes.newRunName); return; }
      let project;
      try { project = JSON.parse(nodes.projectJson.value); }
      catch (error) { formError(`JSON 语法有误：${error.message}`); return; }
      const validation = validateProject(project);
      if (validation) { formError(validation); return; }
      if (mode === 'live' && state.config?.live_available === false) {
        formError(state.config?.config_error || '后端尚未配置可用的模型网关，暂时无法建立真实运行。', nodes.modeLive); return;
      }
      if (mode === 'demo' && state.config?.demo_available === false) { formError('当前服务未提供演示模式。', nodes.modeDemo); return; }
      project.title = title;
      nodes.projectJson.value = JSON.stringify(project, null, 2);
      payload = { mode, project };
    }
    state.creating = true; nodes.createRunButton.disabled = true; nodes.closeNewRun.disabled = true;
    nodes.createRunButton.textContent = '正在建立…';
    try {
      const run = await api('/api/runs', { method: 'POST', body: JSON.stringify(payload) });
      if (!record(run) || !run.id || !Array.isArray(run.tasks)) throw new Error('服务返回的运行记录不完整。请刷新档案确认是否已建立。');
      clearTimeout(state.pollTimer); state.selectionEpoch += 1; state.selectedRunId = run.id;
      state.run = null; state.selectedTaskId = null; state.selectedAgentId = null;
      state.runFingerprint = ''; state.actionError = ''; state.followLatest = true; state.loadingRun = false; state.readingRun = false;
      storageSet('serial-studio:selected-run', run.id);
      applyRun(run); setTab('workspace', 'draft'); setTab('inspector', 'input');
      nodes.newRunDialog.close(); state.formPrepared = false;
      schedulePoll();
    } catch (error) {
      formError(`未确认建立成功：${error.message}\n请先刷新创作档案核对；页面不会自动重试，以免重复建立。`, mode === 'dry' ? nodes.dryScenario : nodes.projectJson);
      await loadRuns();
    } finally {
      state.creating = false; nodes.createRunButton.disabled = false; nodes.closeNewRun.disabled = false;
      nodes.createRunButton.textContent = '建立运行 →';
    }
  }

  nodes.newRunButton.addEventListener('click', openNewRun);
  nodes.closeNewRun.addEventListener('click', () => nodes.newRunDialog.close());
  nodes.newRunDialog.addEventListener('cancel', (event) => { if (state.creating) event.preventDefault(); });
  nodes.newRunDialog.addEventListener('click', (event) => {
    if (state.creating || event.target !== nodes.newRunDialog) return;
    const bounds = nodes.newRunDialog.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) nodes.newRunDialog.close();
  });
  nodes.newRunForm.addEventListener('submit', createRun);
  nodes.resetExample.addEventListener('click', resetExample);
  [nodes.modeDemo, nodes.modeLive, nodes.modeDry, nodes.dryScenario, nodes.dryProtocol].forEach((node) => node.addEventListener('change', () => { clearFormError(); renderModeHelp(); }));
  nodes.projectJson.addEventListener('input', clearFormError);
  nodes.newRunName.addEventListener('input', clearFormError);
  nodes.stepButton.addEventListener('click', () => { void command('step'); });
  nodes.startButton.addEventListener('click', () => { void command('start'); });
  nodes.pauseButton.addEventListener('click', () => { void command('pause'); });
  nodes.cancelButton.addEventListener('click', () => { void command('cancel'); });
  nodes.retryTaskButton.addEventListener('click', () => {
    const taskId = state.run?.retry_task_id;
    if (taskId) void command('retry', { task_id: taskId });
  });
  nodes.viewFailedTask.addEventListener('click', () => {
    const task = failingTask(state.run);
    if (task) { setTab('inspector', 'raw'); selectTask(task.id, true); }
  });
  nodes.extendBudgetButton.addEventListener('click', () => {
    const turns = Number(nodes.additionalTurns.value);
    const max = Number(nodes.additionalTurns.max);
    if (!Number.isInteger(turns) || turns < 1 || turns > max) {
      state.actionError = `追加预算须为 1–${max} 之间的整数。`;
      renderNotices(); nodes.additionalTurns.focus(); return;
    }
    void command('start', { additional_turns: turns });
  });
  nodes.refreshRuns.addEventListener('click', async () => {
    await loadRuns({ select: true });
    if (state.selectedRunId) await fetchSelectedRun();
  });
  nodes.retryConnection.addEventListener('click', async () => {
    nodes.retryConnection.disabled = true;
    await Promise.allSettled([loadConfig(), loadExample(), loadScenarios(), loadRuns({ select: true })]);
    if (state.selectedRunId) await fetchSelectedRun();
    nodes.retryConnection.disabled = false;
  });
  setupTabs(nodes.workspaceTabs, 'workspace'); setupTabs(nodes.inspectorTabs, 'inspector');
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearTimeout(state.pollTimer);
    else if (state.selectedRunId && !state.readingRun) void fetchSelectedRun();
  });
  window.addEventListener('focus', () => {
    if (Date.now() - state.lastListRefresh > 30000) void loadRuns();
  });
  window.addEventListener('beforeunload', () => clearTimeout(state.pollTimer));

  async function boot() {
    renderRun();
    await Promise.allSettled([loadConfig(), loadExample(), loadScenarios(), loadRuns({ select: true })]);
    state.initialLoading = false;
    renderRunList(); renderConfig();
  }
  void boot();
})();
