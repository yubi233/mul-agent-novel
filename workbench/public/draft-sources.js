/* Author-only provenance view. No model calls, HTML interpolation or story mutation. */
(() => {
  'use strict';
  const el = (tag, cls, value) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (value !== undefined) node.textContent = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
    return node;
  };
  const arr = value => Array.isArray(value) ? value : [];
  let bubble = null, anchor = null, current = null, pinned = false, closing = null;
  let showColors = true;
  try { showColors = localStorage.getItem('serial-studio:source-colors') !== 'off'; } catch (_) {}

  function colorClass(run, id) {
    const index = arr(run?.agents).findIndex(agent => agent.id === id);
    return index >= 0 && index < 20 ? `source-color-${index}` : id === '_author' ? 'source-color-author' : 'source-color-unknown';
  }
  function decorate(node, run, id) {
    node.classList.add('agent-colored', colorClass(run, id));
    return node;
  }
  function hide(restoreFocus = false) {
    clearTimeout(closing);
    if (!bubble) return;
    const previous = anchor;
    if (anchor) { anchor.setAttribute('aria-expanded', 'false'); anchor.classList.remove('source-open'); }
    bubble.hidden = true; anchor = null; current = null; pinned = false;
    if (restoreFocus && previous?.isConnected) {
      previous.focus({ preventScroll: true });
      // The focus handler opens on focus; Escape should still dismiss it.
      bubble.hidden = true; anchor = null; current = null; pinned = false;
      previous.setAttribute('aria-expanded', 'false'); previous.classList.remove('source-open');
    }
  }
  function cancelHide() { clearTimeout(closing); }
  function scheduleHide() {
    cancelHide();
    closing = setTimeout(() => {
      if (!pinned && !bubble?.matches(':hover') && !bubble?.contains(document.activeElement) && document.activeElement !== anchor) hide();
    }, 220);
  }
  function ensureBubble() {
    if (bubble) return;
    bubble = el('section', 'source-popover');
    bubble.id = 'sourcePopover'; bubble.hidden = true; bubble.tabIndex = -1;
    bubble.setAttribute('role', 'dialog');
    bubble.setAttribute('aria-modal', 'false');
    bubble.setAttribute('aria-labelledby', 'sourcePopoverTitle');
    bubble.addEventListener('pointerenter', cancelHide);
    bubble.addEventListener('pointerleave', scheduleHide);
    bubble.addEventListener('focusin', cancelHide);
    bubble.addEventListener('focusout', scheduleHide);
    bubble.addEventListener('toggle', position, true);
    document.body.append(bubble);
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !bubble.hidden) { event.preventDefault(); hide(true); }
    });
    document.addEventListener('pointerdown', event => {
      if (!bubble.hidden && !bubble.contains(event.target) && !anchor?.contains(event.target)) hide();
    });
    document.addEventListener('scroll', event => {
      if (!bubble.hidden && !bubble.contains(event.target)) position();
    }, true);
    window.addEventListener('resize', position);
  }
  function position() {
    if (!bubble || bubble.hidden || !anchor?.isConnected) return;
    const rect = anchor.getBoundingClientRect();
    const viewportHeight = window.visualViewport?.height || innerHeight;
    if (rect.bottom < 0 || rect.top > innerHeight) { hide(); return; }
    const width = bubble.getBoundingClientRect().width;
    if (innerWidth <= 600) {
      bubble.style.left = '10px';
      bubble.style.top = `${Math.max(10, viewportHeight - bubble.offsetHeight - 10)}px`;
      bubble.dataset.placement = 'sheet';
    } else {
      const height = bubble.offsetHeight;
      const beside = innerWidth >= 1100 && rect.right + width + 24 <= innerWidth;
      const left = beside ? rect.right + 12 : Math.max(12, Math.min(rect.left, innerWidth - width - 12));
      const below = rect.bottom + 10;
      const fitsBelow = below + height <= viewportHeight - 12;
      const top = beside ? rect.top - 12 : fitsBelow ? below : rect.top - height - 10;
      bubble.style.left = `${left}px`;
      bubble.style.top = `${Math.max(12, Math.min(top, viewportHeight - height - 12))}px`;
      bubble.dataset.placement = beside ? 'right' : fitsBelow ? 'below' : 'above';
    }
  }
  function section(title, value, cls = '') {
    const part = el('section', `source-detail ${cls}`);
    part.append(el('h4', '', title), el('pre', 'source-message', value || '（无）'));
    return part;
  }
  function details(title, value, cls = '') {
    const part = el('details', `source-details ${cls}`);
    part.append(el('summary', '', title), el('pre', 'source-message', value || '（未记录）'));
    return part;
  }
  function taskLabel(run, mapping, tid) {
    const task = arr(run.tasks).find(t => t.id === tid);
    if (!task) return '未记录调用轮次';
    const round = mapping.rounds?.[tid];
    let label = `总任务 #${String(task.seq ?? '').padStart(2, '0')} · ${task.id}`;
    if (round?.agent_round) label = `该 agent 第 ${round.agent_round} 次 · ${label}`;
    if (round?.actor_turn) label += ` · 角色第 ${round.actor_turn} 次尝试（含失败）`;
    return label;
  }
  function open(mark, segment, run, mapping, callbacks, pin = false) {
    ensureBubble(); cancelHide();
    if (anchor === mark && !bubble.hidden) {
      if (pin) pinned = true;
      return;
    }
    if (anchor) { anchor.setAttribute('aria-expanded', 'false'); anchor.classList.remove('source-open'); }
    anchor = mark; current = segment; pinned = pin;
    mark.setAttribute('aria-expanded', 'true'); mark.classList.add('source-open');
    bubble.className = `source-popover ${colorClass(run, segment.agent_id)}`;
    const task = arr(run.tasks).find(t => t.id === segment.task_id);
    const candidate = arr(run.tasks).find(t => t.id === segment.candidate_task_id);
    const writer = arr(run.tasks).find(t => t.id === segment.writer_task_id);
    const adopted = arr(run.events).filter(e => arr(segment.event_ids).includes(e.id));
    const name = arr(run.agents).find(a => a.id === segment.agent_id)?.name || (segment.agent_id === '_author' ? '作者开场' : '来源待核');
    const heading = el('header', 'source-popover-heading');
    const title = el('h3', ''); title.id = 'sourcePopoverTitle';
    title.append(el('span', 'source-dot'), document.createTextNode(name));
    const close = el('button', 'source-close', '×');
    close.type = 'button'; close.setAttribute('aria-label', '关闭来源气泡');
    close.addEventListener('click', () => hide(true));
    heading.append(title, close);
    const content = el('div', 'source-popover-content');
    content.append(el('p', 'source-round', segment.kind === 'initial' ? '作者提供 · 开场事件 · 无 agent 调用轮次' : taskLabel(run, mapping, segment.task_id)));
    content.append(el('span', 'source-match', segment.label || (segment.match === 'exact' ? '逐字对应采用原文' : '主写组织')));
    if (segment.explanation) content.append(el('p', 'source-explanation', segment.explanation));
    content.append(section('正文中的文字', segment.text, 'source-selected-text'));
    if (segment.kind === 'initial') {
      content.append(section('作者提供的开场消息', adopted.map(e => e.text).join('\n')));
    } else if (segment.match === 'exact') {
      const raw = candidate?.output || task?.output;
      if (segment.kind === 'speech') content.append(section('角色实际说出口的原话', raw?.speech));
      else if (segment.kind === 'thought') content.append(section('已采用的角色内心（未说出口）', raw?.private_thought));
      else if (segment.kind === 'observation') content.append(section('交代岗的已采用原稿', raw?.content));
      else {
        content.append(section('角色本人写的行为正文', raw?.attempt));
        content.append(section('主控采用的行为（逐字）', adopted.map(e => e.text).join('\n')));
      }
      if (segment.adoption_task_id) {
        content.append(el('p', 'source-chain', `采用：${taskLabel(run, mapping, segment.adoption_task_id)}`));
      }
      if (writer) content.append(el('p', 'source-chain', `统稿：${taskLabel(run, mapping, writer.id)}`));
      const wordingTask = task || candidate;
      if (wordingTask?.raw_output) content.append(details('查看来源任务的原始响应', wordingTask.raw_output));
      if (wordingTask?.input) content.append(details('查看来源任务的实际输入', wordingTask.input));
      if (candidate && candidate !== wordingTask && candidate.raw_output) {
        content.append(details('查看角色候选的原始响应', candidate.raw_output));
      }
    } else if (segment.kind === 'writer') {
      content.append(el('p', 'source-explanation', '这段文字可核对到主写响应，但无法逐字关联到已采用的角色消息。它可能是衔接、描写或改写，不推断为某个角色的原话。'));
      if (task?.raw_output) content.append(details('查看主写完整真实响应', task.raw_output));
      if (task?.input) content.append(details('查看主写本轮实际输入', task.input));
    } else {
      content.append(el('p', 'source-explanation', '现有记录不足以唯一确定来源，未将它标成任何角色的原产物。'));
      if (arr(segment.alternatives).length) content.append(details('可能对应的记录（未自动选定）', segment.alternatives));
    }
    callbacks.appendEvidence?.(content, segment, run);
    const meta = el('p', 'source-model', run.mode === 'demo' ? '预录演示 · demo-scripted · 非真实模型产物'
      : run.mode === 'dry' ? '离线测试 · 合成协议响应 · 非真实模型产物' : `模型：${task?.model || run.model || '未记录'}`);
    content.append(meta);
    const footer = el('footer', 'source-popover-actions');
    const sourceTaskId = segment.candidate_task_id || segment.task_id;
    if (sourceTaskId && arr(run.tasks).some(t => t.id === sourceTaskId)) {
      const view = el('button', 'text-button', '查看完整任务 →'); view.type = 'button';
      view.addEventListener('click', () => { hide(); callbacks.onTask?.(sourceTaskId, 'raw'); });
      footer.append(view);
    }
    if (segment.adoption_task_id) {
      const view = el('button', 'text-button', '查看主控裁定 →'); view.type = 'button';
      view.addEventListener('click', () => { hide(); callbacks.onTask?.(segment.adoption_task_id, 'raw'); });
      footer.append(view);
    }
    footer.append(el('span', 'source-popover-hint', '点击文字固定气泡 · Esc 关闭'));
    bubble.replaceChildren(heading, content, footer);
    bubble.hidden = false; position();
  }
  function render(container, run, callbacks = {}) {
    hide();
    const final = callbacks.final === true && run.delivery?.approved === true;
    const mapping = window.StoryProvenance.buildProvenance(run, { final });
    if (typeof callbacks.expectedText === 'string' &&
        mapping.segments.map(segment => segment.text).join('') !== callbacks.expectedText) {
      mapping.segments = [];
    }
    const article = el('article', 'draft-article source-article');
    const mode = {demo: '预录演示', dry: '离线测试 · 合成项目'}[run.mode];
    const version = run.draft_version?.id ? `正文 ${run.draft_version.id}` : '历史正文 · 版本未核验';
    const edition = callbacks.edition ?? (final ? (run.approval?.segmenter_task_id ? '已批准终稿（分段版）' : '已批准终稿') : '作者审计稿');
    article.append(el('div', 'article-kicker', [mode, version, edition].filter(Boolean).join(' · ')), el('h3', '', run.title || run.project?.title || '正文'));
    const controls = el('div', 'source-toolbar');
    const toggleLabel = el('label', 'source-toggle');
    const toggle = el('input', ''); toggle.type = 'checkbox'; toggle.checked = showColors; toggle.id = 'sourceColorToggle';
    toggleLabel.append(toggle, document.createTextNode('按 agent 标色'));
    controls.append(toggleLabel, el('span', 'source-help', '悬停查看来源 · 点击固定 · 触屏轻点'));
    const legend = el('div', 'source-legend'); legend.setAttribute('aria-label', 'Agent 来源颜色图例');
    const used = new Set(mapping.segments.filter(s => s.text.trim()).map(s => s.agent_id));
    const legends = [...mapping.legend];
    if (used.has('_author')) legends.push({agent_id:'_author', name:'作者开场', role:'非 agent'});
    if (used.has('_unknown')) legends.push({agent_id:'_unknown', name:'来源待核', role:'未唯一确认'});
    for (const a of legends) {
      const item = el('span', `source-legend-item ${colorClass(run, a.agent_id)}${used.has(a.agent_id) ? '' : ' no-direct-source'}`);
      item.dataset.agentId = a.agent_id;
      item.title = used.has(a.agent_id) ? `${a.name} · 本文有对应来源` : `${a.name} · 本文无可逐字关联片段`;
      item.append(el('span', 'source-dot'), el('span', '', a.name));
      if (!used.has(a.agent_id)) item.append(el('small', '', '无直引'));
      legend.append(item);
    }
    const note = el('p', 'source-method-note', '实线：逐字对应已采用消息；虚线：主写组织、未逐字对应角色原文。作者开场与来源待核另列。标色不会改动正文。');
    const body = el('div', `draft-text source-manuscript${showColors ? '' : ' sources-off'}`);
    body.id = 'sourceManuscript';
    if (!mapping.segments.length && callbacks.expectedText) body.textContent = callbacks.expectedText;
    for (const [index, s] of mapping.segments.entries()) {
      if (!s.text.trim()) { body.append(document.createTextNode(s.text)); continue; }
      const mark = el('mark', `source-mark ${colorClass(run, s.agent_id)}${s.match === 'exact' ? ' source-exact' : ' source-organized'}`, s.text);
      mark.dataset.agentId = s.agent_id; mark.dataset.sourceKind = s.kind; mark.dataset.sourceMatch = s.match;
      mark.dataset.taskId = s.task_id || ''; mark.dataset.segmentIndex = String(index);
      mark.tabIndex = showColors ? 0 : -1; mark.setAttribute('role', 'button');
      mark.setAttribute('aria-expanded', 'false'); mark.setAttribute('aria-haspopup', 'dialog'); mark.setAttribute('aria-controls', 'sourcePopover');
      const label = legends.find(a => a.agent_id === s.agent_id)?.name || '来源待核';
      mark.setAttribute('aria-label', `${label}：${s.text}。查看来源。`);
      mark.addEventListener('pointerenter', event => {
        if (showColors && event.pointerType !== 'touch' && !pinned) open(mark, s, run, mapping, callbacks);
      });
      mark.addEventListener('pointerleave', scheduleHide);
      mark.addEventListener('focus', () => { if (showColors && !pinned) open(mark, s, run, mapping, callbacks); });
      mark.addEventListener('blur', scheduleHide);
      mark.addEventListener('click', () => {
        if (!showColors) return;
        if (anchor === mark && pinned) { hide(); return; }
        open(mark, s, run, mapping, callbacks, true);
      });
      mark.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); mark.click(); }
      });
      body.append(mark);
    }
    toggle.addEventListener('change', () => {
      showColors = toggle.checked; hide();
      body.classList.toggle('sources-off', !showColors);
      body.querySelectorAll('.source-mark').forEach(mark => {mark.tabIndex = showColors ? 0 : -1;});
      legend.classList.toggle('source-muted', !showColors);
      try { localStorage.setItem('serial-studio:source-colors', showColors ? 'on' : 'off'); } catch (_) {}
    });
    if (!showColors) legend.classList.add('source-muted');
    article.append(controls, legend, note, body);
    container.replaceChildren(article);
    ensureBubble();
    return mapping;
  }
  window.StoryDraftSources = {render, hide, decorate, colorClass};
})();
