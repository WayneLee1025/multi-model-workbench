'use strict';

const $ = (id) => document.getElementById(id);
const task = $('task');
const state = {roles: [], runs: [], runtimes: {}, roleIssues: {}, defaultWorkspace: ''};
const jobStates = {
  queued: '排队中', pending: '等待中', running: '执行中', completed: '已完成',
  succeeded: '已完成', success: '已完成', failed: '执行失败', error: '执行失败',
  canceled: '已取消', cancelled: '已取消', skipped: '已跳过', preview: '预演', ready: '计划已就绪',
  interrupted: '已中断', canceling: '取消中', blocked: '已阻塞', planned: '待执行'
};
const engines = {
  codex: {
    name: 'Codex CLI',
    models: ['gpt-6.2-sol', 'gpt-6.2-astra'],
    hint: '使用本机 Codex CLI 和该工具当前的账号。模型 ID 必须与工具接受的名称一致。'
  },
  claude: {
    name: 'Claude Code CLI',
    models: ['claude-opus-5-5'],
    hint: '使用本机 Claude Code CLI 和该工具当前的账号。'
  },
  antigravity: {
    name: 'Antigravity',
    models: ['gemini-4-hydrogen-medium'],
    hint: '使用本机 Antigravity 命令行入口。仅处理任务和回执文本。'
  }
};
const identities = {
  pm: ['#7b8395', '#f0f1f4', 0], editor: ['#7367ba', '#f1effa', 1],
  frontend: ['#c95689', '#fcedf4', 2], backend: ['#4e78c0', '#edf3fb', 3],
  reviewer: ['#4e9c7c', '#eaf6f0', 4], ideas: ['#d9a233', '#fff5dc', 5],
  copy: ['#9667bf', '#f5eefb', 6], research: ['#428e9e', '#ebf5f7', 7],
  factcheck: ['#797c83', '#f2f0ef', 8]
};
const engineTitles = {claude: 'Claude Code', codex: 'Codex', antigravity: 'Antigravity'};
let directoryFilter = 'all';
const example = '请 @点子王 给“把一段会议记录变成行动清单”想两个简单做法；然后请 @主编 根据前一步的回执选一个做法，写成三步；最后请 @审查官 检查这三步能否独立完成。仅用本条消息和前序回执，不用读取文件。';
let currentView = 'roles';
let selectedRun = new URLSearchParams(window.location.search).get('run') || null;
let stateLoaded = false;
let plan = [];
let plannedPrompt = '';
let isSubmitting = false;
let mentionList = [];
let mentionIndex = 0;
let suppressMention = false;
let selectedWorkspace = localStorage.getItem('vv-workspace') || '';
const effectiveWorkspace = () => selectedWorkspace || state.defaultWorkspace;
async function openTemplates() {
  try {
    const catalog = await request('/api/workflows');
    $('template-id').replaceChildren(...Object.entries(catalog).map(([id, flow]) => new Option(flow.name, id)));
    showError('template-error', '');
    $('template-dialog').showModal();
  } catch (err) { flash(err.message); }
}

$('template-form').addEventListener('submit', async event => {
  event.preventDefault();
  const button = $('template-prepare');
  button.disabled = true;
  try {
    const payload = await request('/api/workflows/plan', 'POST', {
      template: $('template-id').value, brief: $('template-brief').value
    });
    task.value = plannedPrompt = payload.prompt;
    plan = payload.steps;
    $('template-dialog').close();
    setView('compose');
    renderInspector();
  } catch (err) { showError('template-error', err); }
  finally { button.disabled = false; }
});
let toastTimer;
let lastRunRender = '';
let lastStateView = '';

function escape(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  })[ch]);
}

function request(url, method = 'GET', data) {
  return fetch(url, {
    method,
    ...(data ? {body: JSON.stringify(data), headers: {'Content-Type': 'application/json'}} : {})
  }).then(async (response) => {
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || '请求失败，请重试。');
    return body;
  });
}

function flash(message) {
  const element = $('toast');
  element.textContent = message;
  element.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { element.hidden = true; }, 3600);
}

function showError(id, error) {
  const element = $(id);
  element.textContent = error?.message ?? error ?? '';
  element.hidden = !error;
}

function engineName(engine) {
  return engines[engine]?.name || engine;
}

function engineDetail(engine) {
  const runtime = state.runtimes[engine] || {};
  return runtime.detail || runtime.reason || runtime.message || engines[engine]?.hint || '';
}

function runtimeText(engine) {
  const runtime = state.runtimes[engine] || {};
  return runtime.available ? '入口就绪' : '未就绪';
}

function requestedModel(role) {
  return role.model_label || role.model || '引擎默认模型';
}

function roleIssue(role) {
  return state.roleIssues?.[role.id] || '';
}

function roleStatus(role, issue) {
  if (!issue) return runtimeText(role.engine);
  if (!role.model) return '缺少型号';
  if (!state.runtimes[role.engine]?.available) return '入口受阻';
  if (role.engine === 'antigravity' && role.access === 'workspace-write') return '权限受阻';
  return '型号受阻';
}

function accessText(role) {
  if (role.engine === 'antigravity') return '仅文本';
  return role.access === 'workspace-write' ? '工作区编辑' : '只读';
}

function roleMeta(role, includeReady = false) {
  const issue = roleIssue(role);
  const ready = state.runtimes[role.engine]?.available && !issue;
  const detail = issue || engineDetail(role.engine);
  const status = roleStatus(role, issue);
  return '<div class="role-card-info"><span class="tag">' + escape(engineName(role.engine)) + '</span>' +
    '<span class="tag" title="' + escape(role.model || '') + '">' + escape(requestedModel(role)) + '</span>' +
    (includeReady ? '<span class="tag ' + (ready ? '' : 'tag-pending') +
      '" title="' + escape(detail) + '">' + escape(status) + '</span>' : '') +
    '<span class="tag">' + accessText(role) + '</span></div>' +
    (includeReady && issue ? '<p class="role-issue">' + escape(issue) + '</p>' : '');
}

function renderEngineForm() {
  const engine = $('role-engine').value;
  const runtime = state.runtimes[engine];
  const configured = runtime?.models || engines[engine]?.models || [];
  $('model-options').innerHTML = configured.map((model) => {
    const id = typeof model === 'string' ? model : model.id;
    const label = typeof model === 'string' ? runtime?.model_labels?.[id] : model.label || model.name;
    return '<option value="' + escape(id) + '">' + escape(label) + '</option>';
  }).join('');
  $('role-model').placeholder = typeof configured[0] === 'string' ? configured[0] : configured[0]?.id || '输入该工具的模型 ID';
  $('engine-hint').textContent = runtimeText(engine) + ' · ' + engineDetail(engine);
  const textOnly = engine === 'antigravity';
  const access = $('role-access');
  access.options[0].textContent = textOnly ? '仅文本' : '只读';
  access.options[1].disabled = textOnly;
  if (textOnly) access.value = 'read-only';
  $('access-hint').hidden = !textOnly;
  renderModelHint();
}

function renderModelHint() {
  const modelHint = $('model-hint');
  const original = state.roles.find(({id}) => id === $('role-id').value);
  const sameModel = original?.engine === $('role-engine').value && original.model === $('role-model').value.trim();
  const issue = sameModel ? roleIssue(original) : '';
  modelHint.textContent = issue || '指定模型不可用时，此步骤会报告阻塞。需要换模型时，请重新配置职位。';
  modelHint.classList.toggle('issue-text', Boolean(issue));
}

function stepRole(step) {
  return typeof step.role === 'object' && step.role ? step.role
    : state.roles.find((role) => role.id === step.role) || {id: step.role, name: step.role};
}

function identity(role) {
  return Object.hasOwn(identities, role.id) ? identities[role.id] : ['#5d8379', '#edf3f1', -1];
}

function roleIcon(role) {
  const [accent, shade, slot] = identity(role);
  if (slot === -1) return '<span class="role-icon custom-icon" aria-hidden="true" style="--role-color:' + accent +
    ';--role-shade:' + shade + '">' + escape(Array.from(role.name || '职')[0]) + '</span>';
  return '<span class="role-icon portrait" aria-hidden="true" style="--portrait-x:' + (slot % 3 * 50) +
    '%;--portrait-y:' + (Math.floor(slot / 3) * 50) + '%"></span>';
}

function roleCard(role) {
  const [accent, shade] = identity(role);
  const id = escape(role.id);
  const issue = roleIssue(role);
  const cardClass = requestedModel(role).length > 18 ? 'role-card long-model' : 'role-card';
  return '<article class="' + cardClass + '" style="--role-color:' + accent + ';--role-shade:' + shade + '">' +
    '<span class="lanyard" aria-hidden="true"><i></i></span><div class="badge-body">' +
    '<div class="badge-photo">' + roleIcon(role) + '</div>' +
    '<div class="badge-title"><h2><button class="card-open" data-edit-role="' + id + '" aria-label="配置' +
    escape(role.name) + '">' + escape(role.name) + '</button></h2><span class="permission">' +
    accessText(role) + '</span></div><p class="badge-description">' + escape(role.description) + '</p>' +
    (issue ? '<span class="badge-issue" title="' + escape(issue) + '">' + escape(roleStatus(role, issue)) + '</span>' : '') +
    '</div><div class="badge-foot" title="' + escape(role.model) + '"><strong>' + escape(requestedModel(role)) +
    '</strong><span>' + escape(engineTitles[role.engine] || role.engine) + '</span></div>' +
    '<button class="badge-assign" data-assign="' + id + '" title="分派给' + escape(role.name) +
    '" aria-label="分派给' + escape(role.name) + '">@</button></article>';
}

function renderDirectory() {
  const query = $('role-search').value.trim().toLowerCase();
  const matches = state.roles.filter(role => (directoryFilter === 'all' || directoryFilter === role.engine) &&
    [role.name, role.description, role.model, requestedModel(role), engineTitles[role.engine]].some(value =>
      (value || '').toLowerCase().includes(query)));
  const grid = $('role-grid');
  grid.setAttribute('aria-busy', String(!stateLoaded));
  grid.innerHTML = matches.length ? matches.map(roleCard).join('') :
    '<div class="grid-message">' + (!stateLoaded ? '正在读取职位…' : !state.roles.length ? '暂无职位，点击「新建职位」添加。' :
    '没有符合条件的职位。<button class="link-btn" id="clear-search">清除筛选</button>') + '</div>';
  for (const filter of $('engine-filters').querySelectorAll('button')) {
    const key = filter.dataset.filter;
    const count = key === 'all' ? state.roles.length : state.roles.filter(r => r.engine === key).length;
    filter.querySelector('small').textContent = stateLoaded ? count : '';
    filter.setAttribute('aria-pressed', String(directoryFilter === key));
  }
}

function roleButton(role, extra = '') {
  const issue = roleIssue(role);
  const modelInfo = engineName(role.engine) + ' · ' + requestedModel(role);
  const tooltip = [modelInfo, issue].filter(Boolean).join(' · ');
  return '<button type="button" class="quick-role" data-mention="' + escape(role.id) + '" ' + extra +
    ' title="' + escape(tooltip) + '">' +
    roleIcon(role) + '<div><div class="quick-role-heading"><strong>' + escape(role.name) + '</strong>' +
    (issue ? '<span class="quick-issue">' + escape(roleStatus(role, issue)) + '</span>' : '') + '</div><small>' +
    escape(modelInfo) + '</small></div></button>';
}

function statusDot(status) {
  const kind = status === 'succeeded' ? 'success' : status;
  return '<i aria-hidden="true" class="dot ' + escape(kind) + '"></i>';
}

function statusText(status) {
  return jobStates[status] || status || '等待中';
}

function renderShell() {
  const history = $('history');
  const known = state.runs.length;
  $('history-count').textContent = known;
  const historyScroll = history.scrollTop;
  const historyEntries = !known ? '<p class="empty-side">暂无任务记录</p>' : state.runs.map((run) =>
    '<button class="' + (selectedRun === run.id && currentView === 'run' ? 'active' : '') +
    '" data-run="' + escape(run.id) + '">' + statusDot(run.status) + '<span>' +
    escape((run.mode === 'preview' ? '预演 · ' : '') + (run.title || run.prompt || '调度任务')) + '</span></button>'
  ).join('');
  history.innerHTML = historyEntries;
  $('all-history').innerHTML = historyEntries;
  history.scrollTop = historyScroll;
  $('runtime-status').innerHTML = Object.keys(engines).map((engine) => {
    const runtime = state.runtimes[engine] || {};
    return '<section class="runtime-entry"><div><strong>' + escape(engineTitles[engine]) + '</strong><span><i class="dot ' +
      (runtime.available ? 'green' : '') + '"></i>' + escape(runtimeText(engine)) + '</span></div><p>' + escape(engineDetail(engine)) + '</p></section>';
  }).join('');
  $('quick-roles').innerHTML = state.roles.map((role) => roleButton(role)).join('') ||
    '<p class="plan-note">新建一个职位后即可编排任务。</p>';
  const ready = Object.values(state.runtimes).filter(r => r.available).length;
  $('runtime-count').textContent = stateLoaded ? ready + ' / ' + Object.keys(engines).length : '';
  $('view-count').textContent = currentView === 'roles' && stateLoaded ? state.roles.length + ' 位' : '';
  $('side-count').textContent = stateLoaded ? state.roles.length : '';
  $('side-roles').innerHTML = state.roles.map(role => '<button class="side-role" data-edit-role="' + escape(role.id) +
    '">' + roleIcon(role) + '<span><strong>' + escape(role.name) + '</strong><small>' + escape(role.description) +
    '</small></span></button>').join('');
  $('team-stack').innerHTML = ['ideas', 'editor', 'reviewer'].map(id => state.roles.find(role => role.id === id))
    .filter(Boolean).map(roleIcon).join('');
  renderDirectory();
}

async function refresh(force = false) {
  try {
    const snapshot = await request('/api/state');
    Object.assign(state, snapshot);
    stateLoaded = true;
    const key = JSON.stringify([state.roles, state.runs?.map(({steps, ...run}) => run), state.runtimes, state.roleIssues, currentView, selectedRun]);
    if (force || key !== lastStateView) {
      lastStateView = key;
      renderShell();
      if (currentView === 'roles') renderInspector();
      if ($('role-dialog').open) renderEngineForm();
      if (!$('mentions').hidden) updateMentions(false);
    }
    if (currentView === 'run') renderRun();
  } catch (error) {
    if (force) flash(error.message);
  }
}

function setView(view) {
  currentView = view;
  document.body.dataset.view = view;
  const url = new URL(window.location.href);
  if (view === 'run' && selectedRun) url.searchParams.set('run', selectedRun);
  else url.searchParams.delete('run');
  window.history.replaceState(null, '', url);
  $('compose-view').hidden = view !== 'compose';
  $('roles-view').hidden = view !== 'roles';
  $('run-view').hidden = view !== 'run';
  $('new-task').classList.toggle('active', view === 'compose');
  $('roles-nav').classList.toggle('active', view === 'roles');
  $('breadcrumb').textContent = {compose: '新任务', roles: '职位', run: '任务详情'}[view];
  $('side-team').hidden = view !== 'roles';
  $('side-history').hidden = view === 'roles';
  $('workspace-button').hidden = view === 'roles';
  $('add-role').hidden = view !== 'roles';
  renderShell();
  if (view === 'run') renderRun(true);
  renderInspector();
  window.scrollTo({top: 0});
}

function mentionMatch() {
  if (task.selectionStart !== task.selectionEnd) return null;
  return task.value.slice(0, task.selectionStart).match(/(?<![a-zA-Z0-9_])[@＠]([^\s@＠,，。！？、；;：:]+)?$/u);
}

function closeMentions() {
  $('mentions').hidden = true;
  task.removeAttribute('aria-activedescendant');
}

function mentionOption(role, index) {
  const issue = roleIssue(role);
  const binding = engineName(role.engine) + ' · ' + requestedModel(role);
  return '<button type="button" class="mention-option" data-mention="' + escape(role.id) +
    '" id="mention-' + index + '" role="option" tabindex="-1" aria-selected="' + (index === mentionIndex) +
    '" title="' + escape(issue || binding) + '">' + roleIcon(role) + '<span class="mention-content"><strong>' +
    escape(role.name) + '</strong><small>' + escape(binding) + '</small></span>' +
    (issue ? '<span class="mention-warning">' + escape(roleStatus(role, issue)) + '</span>' : '') + '</button>';
}

function updateMentions(reset = true) {
  if (reset) mentionIndex = 0;
  const match = suppressMention ? null : mentionMatch();
  const target = $('mentions');
  if (!match || document.activeElement !== task) {
    closeMentions();
    return;
  }
  const query = (match[1] || '').toLowerCase();
  mentionList = state.roles.filter((role) => role.name.toLowerCase().includes(query));
  target.hidden = false;
  mentionIndex = Math.min(mentionIndex, Math.max(0, mentionList.length - 1));
  const options = mentionList.map(mentionOption).join('') || '<p class="mention-empty">暂无匹配的职位</p>';
  target.innerHTML = '<div class="mention-heading"><strong>选择职位</strong><small>↑ ↓ 切换 · Enter 选择</small></div>' +
    '<div class="mention-list">' + options + '</div>';
  if (mentionList.length) {
    task.setAttribute('aria-activedescendant', 'mention-' + mentionIndex);
    if (!reset) $('mention-' + mentionIndex)?.scrollIntoView({block: 'nearest'});
  } else {
    task.removeAttribute('aria-activedescendant');
  }
}

function insertRole(role, completion = false) {
  if (!role) return;
  const match = completion && mentionMatch();
  const pos = task.selectionStart;
  const from = match ? pos - match[0].length : pos;
  const prefix = !match && from > 0 && !/[\s，。；、,;：:]$/.test(task.value.slice(0, from)) ? ' ' : '';
  task.setRangeText(prefix + '@' + role.name + ' ', from, task.selectionEnd, 'end');
  suppressMention = true;
  task.focus();
  invalidatePlan();
  updateMentions();
}

function invalidatePlan() {
  if (plan.length && task.value.trim() !== plannedPrompt) {
    plan = [];
    plannedPrompt = '';
    renderInspector();
  }
  showError('task-error', '');
}

task.addEventListener('input', () => {
  suppressMention = false;
  invalidatePlan();
  updateMentions();
});
task.addEventListener('compositionend', () => {
  suppressMention = false;
  updateMentions();
});
task.addEventListener('click', () => {
  suppressMention = false;
  updateMentions();
});
task.addEventListener('blur', closeMentions);
task.addEventListener('keydown', (event) => {
  if (event.isComposing) return;
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    closeMentions();
    if (!$('plan-button').disabled) buildPlan();
    return;
  }
  if ($('mentions').hidden) return;
  if (event.key === 'Escape') {
    event.preventDefault();
    suppressMention = true;
    updateMentions();
  } else if (mentionList.length && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
    event.preventDefault();
    const delta = event.key === 'ArrowDown' ? 1 : -1;
    mentionIndex = (mentionIndex + delta + mentionList.length) % mentionList.length;
    updateMentions(false);
  } else if (mentionList.length && ['Enter', 'Tab'].includes(event.key)) {
    event.preventDefault();
    insertRole(mentionList[mentionIndex], true);
  }
});
$('mentions').addEventListener('pointerdown', (event) => event.preventDefault());

function renderInspector() {
  const inspector = $('inspector-content');
  if (currentView === 'roles') {
    $('inspector-title').textContent = '执行工具';
    $('inspector-description').textContent = '查看本机入口及连接状态。';
    inspector.innerHTML = '<div class="engine-list">' + Object.keys(engines).map((engine) =>
      '<section class="engine-card"><div><strong>' + escape(engineName(engine)) + '</strong><span class="tag ' +
      (state.runtimes[engine]?.available ? '' : 'tag-pending') + '">' + escape(runtimeText(engine)) + '</span></div><p>' +
      escape(engineDetail(engine)) + '</p></section>'
    ).join('') + '</div><p class="plan-note">在职位配置中选择执行工具并填写模型 ID，保存后可在下一次安排任务时使用。</p>';
    return;
  }
  if (currentView === 'run') {
    $('inspector-title').textContent = '运行信息';
    $('inspector-description').textContent = '跟踪执行进度。';
    const run = state.runs.find(({id}) => id === selectedRun);
    if (!run) {
      inspector.innerHTML = '';
      return;
    }
    const done = run.steps.filter((step) => step.status === 'completed').length;
    inspector.innerHTML = '<div class="run-progress"><div><strong>已完成职位</strong><span>' + done + ' / ' +
      run.steps.length + '</span></div><progress value="' + done + '" max="' + run.steps.length +
      '" aria-label="已完成职位"></progress></div><dl class="run-context"><dt>运行方式</dt><dd>' +
      (run.mode === 'preview' ? '本地预演' : '真实执行') + '</dd><dt>工作目录</dt><dd class="workspace-path">' +
      escape(run.workspace) + '</dd></dl>';
    return;
  }
  $('inspector-title').textContent = '调度计划';
  $('inspector-description').textContent = '查看阶段、角色和执行顺序。';
  if (!plan.length) {
    inspector.innerHTML = '<p class="plan-empty">任务里选好职位后，点击「生成调度计划」。你可以在这里调整分工和执行顺序。</p>';
    return;
  }
  inspector.innerHTML = '<p class="plan-note">同阶段的只读职位并行，写入步骤按顺序执行。后续阶段读取前序回执。</p>' +
    '<div class="plan-steps">' + plan.map((step, index) => {
      const role = stepRole(step);
      return '<article class="plan-step"><div class="plan-step-head">' + roleIcon(role) + '<span>' +
        escape(role.name) + '</span><label class="phase-control">阶段<input type="number" class="phase-input" min="1" max="12" value="' +
        escape(step.phase) + '" data-phase="' + index + '" aria-label="' + escape(role.name) +
        '的阶段"></label></div>' + roleMeta(role, true) + '<textarea rows="2" maxlength="4000" data-step-task="' + index + '" aria-label="' + escape(role.name) +
        '的子任务">' + escape(step.task) + '</textarea></article>';
    }).join('') + '</div><dl class="run-context"><dt>工作目录</dt><dd class="workspace-path">' +
    escape(effectiveWorkspace()) + '</dd></dl>' +
    '<p id="plan-error" class="error" role="alert" hidden></p><div class="plan-actions"><button id="preview-run" class="secondary">预演</button>' +
    '<button id="live-run" class="primary">启动真实执行</button></div>';
}

async function buildPlan() {
  const prompt = task.value.trim();
  if (!prompt) {
    showError('task-error', '请输入任务描述，并用 @ 指定职位。');
    task.focus();
    return;
  }
  $('plan-button').disabled = true;
  $('plan-button').setAttribute('aria-busy', 'true');
  closeMentions();
  showError('task-error', '');
  try {
    const payload = await request('/api/plan', 'POST', {prompt});
    if (prompt !== task.value.trim()) return;
    plan = payload.steps;
    plannedPrompt = prompt;
    renderInspector();
    if (window.innerWidth <= 800) $('inspector-title').scrollIntoView({behavior: 'smooth'});
  } catch (error) {
    showError('task-error', error);
  } finally {
    $('plan-button').disabled = false;
    $('plan-button').removeAttribute('aria-busy');
  }
}

async function start(mode) {
  if (isSubmitting || task.value.trim() !== plannedPrompt) return;
  if (plan.some((step) => !String(step.task).trim() || !Number.isInteger(step.phase) || step.phase < 1 || step.phase > 12)) {
    showError('plan-error', '每项分工都需要任务说明和 1 至 12 的阶段编号。');
    return;
  }
  isSubmitting = true;
  $('preview-run').disabled = true;
  $('live-run').disabled = true;
  showError('plan-error', '');
  try {
    const {id} = await request('/api/runs', 'POST', {
      prompt: plannedPrompt,
      workspace: effectiveWorkspace(),
      mode,
      steps: plan
    });
    selectedRun = id;
    await refresh();
    setView('run');
    flash(mode === 'preview' ? '预演已提交' : '真实执行已提交');
  } catch (error) {
    if ($('plan-error')) showError('plan-error', error);
    else flash(error.message);
  } finally {
    isSubmitting = false;
    if ($('preview-run')) $('preview-run').disabled = false;
    if ($('live-run')) $('live-run').disabled = false;
  }
}

function renderRun(force = false) {
  const run = state.runs.find(({id}) => id === selectedRun);
  const signature = JSON.stringify([stateLoaded, run]);
  if (!force && signature === lastRunRender) return;
  lastRunRender = signature;
  if (!run) {
    $('run-view').innerHTML = '<div class="run-intro">' +
      (stateLoaded ? '这个任务不在当前工作台的历史记录中。' : '正在读取任务…') + '</div>';
    return;
  }
  const active = ['queued', 'running', 'pending'].includes(run.status);
  const phases = Array.from(new Set(run.steps.map((step) => step.phase))).sort((left, right) => left - right);
  $('run-view').innerHTML = '<div class="page-head run-heading"><div><h1>任务回执</h1><p>' + statusDot(run.status) + ' ' +
    escape(statusText(run.status)) + ' · ' + (run.mode === 'preview' ? '本地预演' : '真实执行') +
    '</p></div><div class="plan-actions"><button class="secondary" id="reuse-run">沿用任务描述</button>' +
    '<button id="receipt-download" class="secondary">下载回执</button>' +
    (active ? '<button class="danger" id="cancel-run">停止运行</button>' : '') + '</div></div>' +
    '<div class="run-intro"><div><strong>任务描述</strong><p>' + escape(run.prompt) + '</p></div></div>' +
    (run.error ? '<p class="run-error">' + escape(run.error) + '</p>' : '') +
    phases.map((phase) => '<section class="receipt-phase"><h2 class="run-phase">阶段 ' + escape(phase) + '</h2>' +
      run.steps.filter((step) => step.phase === phase).map((step) => {
        const role = stepRole(step);
        const result = typeof step.result === 'object' && step.result ? JSON.stringify(step.result, null, 2) : step.result;
        const activeStep = ['queued', 'pending', 'planned', 'running'].includes(step.status);
        const actualModel = step.actual_model || (activeStep ? '等待回传' : '引擎未回传');
        const modelAudit = '<dl class="model-audit"><dt>执行工具</dt><dd>' + escape(engineName(role.engine)) +
          '</dd><dt>请求模型</dt><dd>' + escape(role.model || '引擎默认模型') + '</dd><dt>访问范围</dt><dd>' +
          accessText(role) + '</dd>' +
          (run.mode === 'live' ? '<dt>实际模型</dt><dd>' + escape(actualModel) + '</dd>' : '') + '</dl>';
        return '<article class="run-step"><div class="run-step-head">' + roleIcon(role) + '<div class="receipt-author"><h3>' +
          escape(role.name) + '</h3><span>' + escape(engineName(role.engine)) + ' · ' + escape(requestedModel(role)) +
          '</span></div><span class="tag receipt-state ' + (step.status === 'blocked' ? 'tag-pending' : '') + '">' +
          statusDot(step.status) + escape(statusText(step.status)) + '</span></div><div class="receipt-body">' +
          modelAudit + '<p class="receipt-request">' + escape(step.task) + '</p>' +
          (result ? '<div class="run-result">' + escape(result) + '</div>' : '') +
          (step.error ? '<div class="run-error">' + escape(step.error) + '</div>' : '') + '</div></article>';
      }).join('') + '</section>').join('');
  if (currentView === 'run') renderInspector();
}

function openRole(role) {
  $('role-id').value = role?.id || '';
  $('role-dialog-title').textContent = role ? '配置职位' : '新建职位';
  $('role-name').value = role?.name || '';
  $('role-desc').value = role?.description || '';
  $('role-engine').innerHTML = Object.keys(engines).map((engine) => '<option value="' + engine + '">' +
    escape(engineName(engine)) + '</option>').join('');
  $('role-engine').value = role?.engine || 'codex';
  $('role-model').value = role?.model || '';
  $('role-access').value = role?.access || 'read-only';
  renderEngineForm();
  $('delete-role').hidden = !role;
  showError('role-error', '');
  $('role-dialog').showModal();
}

document.addEventListener('click', (event) => {
  const button = event.target.closest('button');
  if (!button) return;
  if (button.dataset.close) $(button.dataset.close).close();
  if (button.dataset.filter) {
    directoryFilter = button.dataset.filter;
    renderDirectory();
  }
  if (button.dataset.assign) {
    const role = state.roles.find(r => r.id === button.dataset.assign);
    setView('compose');
    insertRole(role);
  }
  if (button.dataset.mention) {
    insertRole(state.roles.find((role) => role.id === button.dataset.mention), Boolean(button.closest('#mentions')));
  }
  if (button.dataset.editRole) openRole(state.roles.find((role) => role.id === button.dataset.editRole));
  if (button.dataset.run) {
    if ($('history-dialog').open) $('history-dialog').close();
    selectedRun = button.dataset.run;
    setView('run');
  }
  const actions = {
    'new-task': () => { task.value = ''; invalidatePlan(); setView('compose'); task.focus(); },
    'template-open': openTemplates,
    'receipt-download': () => {
      const run = state.runs.find(item => item.id === selectedRun);
      if (!run) return;
      const link = document.createElement('a');
      const url = URL.createObjectURL(new Blob([JSON.stringify(run, null, 2)], {type:'application/json'}));
      link.href = url;
      link.download = 'receipt-' + run.id + '.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
    'roles-nav': () => setView('roles'),
    'all-runs': () => $('history-dialog').showModal(),
    'show-runtimes': () => $('runtime-dialog').showModal(),
    'clear-search': () => { directoryFilter = 'all'; $('role-search').value = ''; renderDirectory(); $('role-search').focus(); },
    'manage-roles': () => setView('roles'),
    'add-role': () => openRole(),
    'workspace-button': () => {
      $('workspace-path').value = selectedWorkspace || state.defaultWorkspace;
      $('workspace-dialog').showModal();
    },
    'example': () => { task.value = example; invalidatePlan(); task.focus(); },
    'insert-mention': () => {
      const pos = task.selectionStart;
      const prefix = /[a-zA-Z0-9_]/.test(task.value.charAt(pos - 1)) ? ' ' : '';
      task.setRangeText(prefix + '@', pos, task.selectionEnd, 'end');
      suppressMention = false;
      task.focus();
      invalidatePlan();
      updateMentions();
    },
    'plan-button': buildPlan,
    'preview-run': () => start('preview'),
    'live-run': () => start('live'),
    'reuse-run': () => {
      const run = state.runs.find(({id}) => id === selectedRun);
      if (!run) return;
      selectedWorkspace = run.workspace;
      task.value = run.prompt;
      invalidatePlan();
      setView('compose');
      task.focus();
    },
    'cancel-run': async () => {
      if (!confirm('确定停止当前运行吗？已经执行的工作可能已写入项目目录。')) return;
      try {
        await request('/api/runs/' + encodeURIComponent(selectedRun) + '/cancel', 'POST', {});
        await refresh(true);
      } catch (error) { flash(error.message); }
    },
    'delete-role': async () => {
      if (!confirm('确定删除这个职位吗？')) return;
      try {
        await request('/api/roles/' + encodeURIComponent($('role-id').value), 'DELETE');
        $('role-dialog').close();
        plan = [];
        renderInspector();
        await refresh(true);
      } catch (error) { showError('role-error', error); }
    }
  };
  actions[button.id]?.();
});

$('inspector-content').addEventListener('input', (event) => {
  const control = event.target;
  if (control.dataset.phase !== undefined) plan[Number(control.dataset.phase)].phase = Number(control.value);
  if (control.dataset.stepTask !== undefined) plan[Number(control.dataset.stepTask)].task = control.value;
});

$('workspace-form').addEventListener('submit', (event) => {
  event.preventDefault();
  selectedWorkspace = $('workspace-path').value.trim();
  localStorage.setItem('vv-workspace', selectedWorkspace);
  $('workspace-dialog').close();
  renderInspector();
  flash('已保存项目目录');
});

$('role-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  try {
    const id = $('role-id').value;
    await request('/api/roles', 'POST', {
      ...(id ? {id} : {}),
      name: $('role-name').value.trim(),
      description: $('role-desc').value.trim(),
      engine: $('role-engine').value,
      model: $('role-model').value.trim(),
      access: $('role-access').value
    });
    $('role-dialog').close();
    plan = [];
    renderInspector();
    await refresh(true);
    flash('职位已保存');
  } catch (error) {
    showError('role-error', error);
  }
});

$('role-engine').addEventListener('change', () => {
  $('role-model').value = '';
  renderEngineForm();
});
$('role-model').addEventListener('input', renderModelHint);
$('role-search').addEventListener('input', renderDirectory);

setView(selectedRun ? 'run' : 'roles');
refresh(true);
setInterval(refresh, 1700);
