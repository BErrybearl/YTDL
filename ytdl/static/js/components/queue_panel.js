// YTDL 下载队列面板：状态筛选、并发调节、任务卡片与实时日志抽屉。
//
// 依赖注入（由 app.js 调用）：
//   mountQueuePanel(container, store, api)
//   - container：<section id="tab-queue"> 等容器元素
//   - store：state.js 的 store（getState / setState / subscribe）
//   - api：api.js 的 api（pauseTask / getTaskLogs / setConcurrency ...）
// 返回卸载函数；任务数据来自 store.tasks，日志增量来自 SSE 的 task_log。

const MIN_CONCURRENCY = 1;
const MAX_CONCURRENCY = 8;
const DEFAULT_CONCURRENCY = 3;
const LOG_LIMIT = 300; // 与服务端 get_logs 默认条数保持一致
const STYLE_ID = 'ytdl-queue-panel-styles';

const STATUS_FILTERS = [
  { key: 'all', label: '全部' },
  { key: 'running', label: '下载中' },
  { key: 'queued', label: '排队中' },
  { key: 'paused', label: '已暂停' },
  { key: 'completed', label: '已完成' },
  { key: 'failed', label: '失败' },
];

const MODE_LABELS = { video: '视频', audio: '音频', custom: '自定义' };

// 单个任务操作：按钮动作 -> API 方法与提示文案
const TASK_ACTIONS = {
  pause: { method: 'pauseTask', message: '已暂停任务。' },
  resume: { method: 'resumeTask', message: '已继续任务。' },
  cancel: { method: 'cancelTask', message: '已取消任务。' },
  retry: { method: 'retryTask', message: '已重新加入队列。' },
  delete: { method: 'deleteTask', message: '已删除任务记录。', reload: true },
};

// ---------------------------------------------------------------------------
// 通用小工具
// ---------------------------------------------------------------------------

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key.startsWith('on') && typeof value === 'function') {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (value === true) node.setAttribute(key, '');
    else node.setAttribute(key, value);
  }
  for (const child of [].concat(children)) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function clampNumber(value, min, max) {
  const number = Number(value);
  if (!Number.isFinite(number)) return min;
  return Math.min(max, Math.max(min, Math.round(number)));
}

function formatPercent(value) {
  if (value >= 100) return '100%';
  return `${value.toFixed(1).replace(/\.0$/, '')}%`;
}

function formatBytes(value) {
  const size = Number(value);
  if (!Number.isFinite(size) || size <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let index = 0;
  let current = size;
  while (current >= 1024 && index < units.length - 1) {
    current /= 1024;
    index += 1;
  }
  const digits = index === 0 || current >= 100 ? 0 : 1;
  return `${current.toFixed(digits)} ${units[index]}`;
}

function formatDuration(seconds) {
  const total = Math.round(Number(seconds));
  if (!Number.isFinite(total) || total <= 0) return '';
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  const mm = hours ? String(minutes).padStart(2, '0') : String(minutes);
  return `${hours ? `${hours}:` : ''}${mm}:${String(rest).padStart(2, '0')}`;
}

function readState(store) {
  if (!store) return {};
  if (typeof store.getState === 'function') return store.getState() || {};
  if (typeof store.get === 'function') return store.get() || {};
  return {};
}

function subscribeStore(store, listener) {
  if (!store) return () => {};
  const register = store.subscribe || store.listen;
  if (typeof register !== 'function') return () => {};
  const off = register.call(store, listener);
  return typeof off === 'function' ? off : () => {};
}

function apiCall(api, name, ...args) {
  const method = api?.[name];
  if (typeof method !== 'function') {
    return Promise.reject(new Error(`前端 API 缺少 ${name} 方法，请检查 api.js。`));
  }
  return Promise.resolve(method.apply(api, args));
}

// 在当前日志数组中定位上次快照的末行，只取之后新增的内容。
function linesSince(previous, current) {
  if (!current.length) return [];
  if (!previous.length) return current.slice();
  const last = previous[previous.length - 1];
  for (let index = current.length - 1; index >= 0; index -= 1) {
    if (current[index] === last) return current.slice(index + 1);
  }
  // 环形缓冲已丢弃旧行时，全部按新增处理，由 mergeTail 再做重叠去重。
  return current.slice();
}

// 合并两段日志，消除首尾重叠，避免拉取历史与 SSE 增量重复。
function mergeTail(base, extra) {
  if (!extra.length) return base.slice();
  if (!base.length) return extra.slice();
  const max = Math.min(base.length, extra.length);
  for (let size = max; size > 0; size -= 1) {
    let matched = true;
    for (let offset = 0; offset < size; offset += 1) {
      if (base[base.length - size + offset] !== extra[offset]) {
        matched = false;
        break;
      }
    }
    if (matched) return base.concat(extra.slice(size));
  }
  return base.concat(extra);
}

// 状态徽章：运行中再按阶段细分混流 / 后处理。
function badgeOf(task) {
  if (task.status === 'running') {
    if (task.phase === 'merging') return { key: 'merging', label: '混流' };
    if (task.phase === 'postprocessing' || task.phase === 'subtitles') {
      return { key: 'postprocessing', label: '后处理' };
    }
    return { key: 'running', label: '下载中' };
  }
  if (task.status === 'queued') return { key: 'queued', label: '排队' };
  if (task.status === 'paused') return { key: 'paused', label: '已暂停' };
  if (task.status === 'completed') return { key: 'completed', label: '已完成' };
  if (task.status === 'failed') return { key: 'failed', label: '失败' };
  if (task.status === 'cancelled') return { key: 'cancelled', label: '已取消' };
  return { key: 'queued', label: '排队' };
}

// 模式 / 预设 / 画质标签；预设名与参数重复时自动去重。
function buildTags(task, state) {
  const options = task.options || {};
  const tags = [MODE_LABELS[options.mode] || '视频'];
  const preset = (state.presets || []).find(item => item.id === options.preset_id);
  if (preset?.name) tags.push(preset.name);
  if (options.mode === 'audio') {
    const format = String(options.audio_format || '').toUpperCase();
    if (format) tags.push(format);
  } else {
    if (options.max_height) tags.push(`${options.max_height}P`);
    const container = String(options.container || '').toUpperCase();
    if (container) tags.push(container);
  }
  const seen = new Set();
  const result = [];
  for (const text of tags) {
    if (!text || seen.has(text)) continue;
    seen.add(text);
    result.push({ text, dim: false });
  }
  const duration = formatDuration(task.duration);
  if (duration) result.push({ text: `时长 ${duration}`, dim: true });
  return result;
}

// 按状态给出操作按钮，完成态优先“打开文件”，无历史记录时退回“查看历史”。
function actionDescriptors(task, state) {
  if (task.status === 'running' || task.status === 'queued') {
    return [
      { key: 'pause', label: '暂停' },
      { key: 'cancel', label: '取消', tone: 'danger' },
    ];
  }
  if (task.status === 'paused') {
    return [
      { key: 'resume', label: '继续', tone: 'primary' },
      { key: 'cancel', label: '取消', tone: 'danger' },
    ];
  }
  if (task.status === 'failed' || task.status === 'cancelled') {
    return [
      { key: 'retry', label: '重试' },
      { key: 'delete', label: '删除', tone: 'danger' },
    ];
  }
  if (task.status === 'completed') {
    const history = (state.history || []).find(item => item.task_id === task.id);
    return history
      ? [
        { key: 'open', label: '打开文件', tone: 'primary' },
        { key: 'history', label: '查看历史' },
      ]
      : [{ key: 'history', label: '查看历史' }];
  }
  return [];
}

// ---------------------------------------------------------------------------
// 组件样式：只作用于 .queue-panel 与通知条，颜色优先使用 tokens.css 变量。
// ---------------------------------------------------------------------------

const STYLE_TEXT = `
.queue-panel {
  --q-border: var(--color-border, #dfe4ef);
  --q-border-strong: var(--color-border-strong, #c6d0e2);
  --q-surface: var(--color-surface, #ffffff);
  display: flex;
  flex-direction: column;
  gap: var(--space-4, 16px);
  color: var(--color-text, #172033);
  font-family: var(--font-sans, "Segoe UI", "Microsoft YaHei", sans-serif);
  font-size: var(--text-base, 14px);
}
.queue-panel [hidden] { display: none !important; }
.queue-panel h3 { margin: 0; font-size: inherit; }
.queue-panel p { margin: 0; }

.queue-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px 20px;
  padding: 12px 16px;
  background: var(--q-surface);
  border: 1px solid var(--q-border);
  border-radius: var(--radius-lg, 14px);
  box-shadow: var(--shadow-sm, none);
}
.queue-filters { display: flex; flex-wrap: wrap; gap: 6px; }
.queue-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 12px;
  border: 1px solid var(--q-border);
  border-radius: var(--radius-pill, 999px);
  background: var(--color-surface-2, #f8fafc);
  color: var(--color-text-muted, #58657a);
  font: inherit;
  font-size: var(--text-sm, 13px);
  cursor: pointer;
  transition: background-color .15s, border-color .15s, color .15s;
}
.queue-chip:hover { background: var(--color-surface-hover, #eff3fb); }
.queue-chip[aria-pressed="true"] {
  background: var(--color-primary-soft, #e7efff);
  border-color: var(--color-primary, #2563eb);
  color: var(--color-primary, #2563eb);
  font-weight: 600;
}
.queue-chip-count {
  min-width: 1.5em;
  padding: 0 4px;
  border-radius: var(--radius-pill, 999px);
  background: rgba(15, 23, 42, .07);
  font-size: var(--text-2xs, 11px);
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.queue-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 12px 16px; }
.queue-concurrency {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--text-sm, 13px);
  color: var(--color-text-muted, #58657a);
}
.queue-concurrency output {
  min-width: 1.2em;
  color: var(--color-text, #172033);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.queue-concurrency input[type="range"] { width: 120px; accent-color: var(--color-primary, #2563eb); }
.queue-toolbar-actions { display: flex; flex-wrap: wrap; gap: 8px; }

.queue-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: var(--control-height-sm, 30px);
  padding: 0 12px;
  border: 1px solid var(--q-border);
  border-radius: var(--radius-sm, 6px);
  background: var(--q-surface);
  color: var(--color-text, #172033);
  font: inherit;
  font-size: var(--text-sm, 13px);
  white-space: nowrap;
  cursor: pointer;
  transition: background-color .15s, border-color .15s, color .15s;
}
.queue-btn:hover:not(:disabled) {
  background: var(--color-surface-hover, #eff3fb);
  border-color: var(--q-border-strong);
}
.queue-btn:disabled { opacity: .55; cursor: not-allowed; }
.queue-btn[data-tone="primary"] {
  background: var(--color-primary, #2563eb);
  border-color: transparent;
  color: var(--color-primary-contrast, #ffffff);
}
.queue-btn[data-tone="primary"]:hover:not(:disabled) { background: var(--color-primary-hover, #1d4ed8); }
.queue-btn[data-tone="danger"] { color: var(--color-error, #dc2626); }
.queue-btn[data-tone="danger"]:hover:not(:disabled) {
  background: var(--color-error-soft, #fdeaea);
  border-color: var(--color-error, #dc2626);
}
.queue-panel button:focus-visible,
.queue-panel input:focus-visible,
.queue-log-view:focus-visible {
  outline: 2px solid var(--color-primary, #2563eb);
  outline-offset: 2px;
}

.queue-list { display: flex; flex-direction: column; gap: 12px; }
.queue-card {
  overflow: hidden;
  background: var(--q-surface);
  border: 1px solid var(--q-border);
  border-radius: var(--radius-lg, 14px);
  box-shadow: var(--shadow-sm, none);
  transition: border-color .2s, box-shadow .2s;
}
.queue-card:hover { box-shadow: var(--shadow-md, none); }
.queue-card[data-status="failed"] { border-color: var(--color-error, #dc2626); }
.queue-card[data-status="paused"] { border-color: var(--color-warning, #b45309); }
.queue-card-main { display: flex; gap: var(--space-3, 12px); padding: 12px 16px; }

.queue-thumb {
  position: relative;
  flex: 0 0 148px;
  aspect-ratio: 16 / 9;
  overflow: hidden;
  border-radius: var(--radius-md, 10px);
  background: var(--color-bg-subtle, #eaedf6);
}
.queue-thumb img { display: block; width: 100%; height: 100%; object-fit: cover; }
.queue-thumb-fallback {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 26px;
  color: var(--color-text-faint, #8b95a7);
}
.queue-thumb.has-image .queue-thumb-fallback { display: none; }

.queue-body { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; gap: 8px; }
.queue-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.queue-title {
  font-size: var(--text-md, 16px);
  font-weight: 600;
  line-height: 1.35;
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow-wrap: anywhere;
}
.queue-badge {
  flex: 0 0 auto;
  padding: 3px 9px;
  border-radius: var(--radius-pill, 999px);
  background: var(--color-bg-subtle, #eaedf6);
  color: var(--color-text-muted, #58657a);
  font-size: var(--text-xs, 12px);
  font-weight: 600;
  white-space: nowrap;
}
.queue-badge[data-status="running"] {
  background: var(--color-primary-soft, #e7efff);
  color: var(--color-primary, #2563eb);
}
.queue-badge[data-status="merging"],
.queue-badge[data-status="postprocessing"] {
  background: var(--color-info-soft, #e3f3fd);
  color: var(--color-info, #0369a1);
}
.queue-badge[data-status="paused"] {
  background: var(--color-warning-soft, #fdf1dc);
  color: var(--color-warning, #b45309);
}
.queue-badge[data-status="completed"] {
  background: var(--color-success-soft, #e5f7ec);
  color: var(--color-success, #15803d);
}
.queue-badge[data-status="failed"] {
  background: var(--color-error-soft, #fdeaea);
  color: var(--color-error, #dc2626);
}
.queue-badge[data-status="cancelled"] {
  background: var(--color-bg-subtle, #eaedf6);
  color: var(--color-text-faint, #8b95a7);
}

.queue-tags { display: flex; flex-wrap: wrap; gap: 6px; }
.queue-tag {
  padding: 2px 8px;
  border: 1px solid var(--q-border);
  border-radius: var(--radius-xs, 4px);
  background: var(--color-surface-2, #f8fafc);
  color: var(--color-text-muted, #58657a);
  font-size: var(--text-2xs, 11px);
}
.queue-tag--dim { border-style: dashed; }

.queue-progress {
  height: 8px;
  overflow: hidden;
  border-radius: var(--radius-pill, 999px);
  background: var(--color-bg-subtle, #eaedf6);
}
.queue-progress-fill {
  width: 0;
  height: 100%;
  border-radius: inherit;
  background: linear-gradient(90deg, var(--color-primary, #2563eb), var(--color-info, #0369a1));
  transition: width .35s ease, background-color .3s;
}
.queue-card[data-status="paused"] .queue-progress-fill { background: var(--color-warning, #b45309); }
.queue-card[data-status="completed"] .queue-progress-fill { background: var(--color-success, #15803d); }
.queue-card[data-status="failed"] .queue-progress-fill { background: var(--color-error, #dc2626); }

.queue-stats {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 14px;
  color: var(--color-text-muted, #58657a);
  font-size: var(--text-xs, 12px);
  font-variant-numeric: tabular-nums;
}
.queue-percent { font-size: var(--text-sm, 13px); font-weight: 700; color: var(--color-text, #172033); }

.queue-error {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  border-left: 3px solid var(--color-error, #dc2626);
  border-radius: var(--radius-sm, 6px);
  background: var(--color-error-soft, #fdeaea);
  font-size: var(--text-sm, 13px);
  overflow-wrap: anywhere;
}
.queue-error-msg { color: var(--color-error, #dc2626); font-weight: 600; }
.queue-error-hint { color: var(--color-text-muted, #58657a); }

.queue-card-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.queue-logs-toggle { margin-left: auto; }

.queue-logs {
  border-top: 1px solid var(--q-border);
  background: var(--color-log-bg, #0b1017);
}
.queue-logs-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  padding: 8px 14px;
  background: var(--color-log-surface, #131a24);
  border-bottom: 1px solid var(--color-log-border, #263243);
  color: var(--color-log-muted, #8192a8);
  font-size: var(--text-xs, 12px);
}
.queue-logs-bar strong {
  color: var(--color-log-text, #cbd8ea);
  font-size: var(--text-sm, 13px);
}
.queue-logs-autoscroll { display: inline-flex; align-items: center; gap: 5px; cursor: pointer; }
.queue-logs-autoscroll input { accent-color: var(--color-log-accent, #7fb6ff); }
.queue-logs-copy {
  margin-left: auto;
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--color-log-border, #263243);
  border-radius: var(--radius-xs, 4px);
  background: transparent;
  color: var(--color-log-text, #cbd8ea);
  font: inherit;
  font-size: var(--text-xs, 12px);
  cursor: pointer;
}
.queue-logs-copy:hover {
  border-color: var(--color-log-accent, #7fb6ff);
  color: var(--color-log-accent, #7fb6ff);
}
.queue-log-view {
  max-height: 260px;
  margin: 0;
  padding: 12px 14px;
  overflow: auto;
  background: var(--color-log-bg, #0b1017);
  color: var(--color-log-text, #cbd8ea);
  font-family: var(--font-mono, Consolas, "Microsoft YaHei Mono", monospace);
  font-size: var(--text-xs, 12px);
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  tab-size: 4;
}

.queue-empty {
  padding: 36px 16px;
  border: 1px dashed var(--q-border);
  border-radius: var(--radius-lg, 14px);
  background: var(--q-surface);
  color: var(--color-text-muted, #58657a);
  text-align: center;
}

.queue-toast {
  padding: 10px 14px;
  border: 1px solid var(--q-border, #dfe4ef);
  border-radius: var(--radius-md, 10px);
  background: var(--color-surface, #ffffff);
  box-shadow: var(--shadow-lg, none);
  color: var(--color-text, #172033);
  font-size: var(--text-sm, 13px);
}
.queue-toast[data-kind="success"] {
  border-color: var(--color-success, #15803d);
  color: var(--color-success, #15803d);
}
.queue-toast[data-kind="error"] {
  border-color: var(--color-error, #dc2626);
  color: var(--color-error, #dc2626);
}

@media (max-width: 720px) {
  .queue-card-main { flex-direction: column; }
  .queue-thumb { flex-basis: auto; width: 100%; max-width: 320px; }
  .queue-logs-toggle { margin-left: 0; }
}
@media (prefers-reduced-motion: reduce) {
  .queue-progress-fill, .queue-card, .queue-btn, .queue-chip { transition: none; }
}
`;

function ensureStyles() {
  if (!document.head || document.getElementById(STYLE_ID)) return;
  const style = document.createElement('style');
  style.id = STYLE_ID;
  style.textContent = STYLE_TEXT;
  document.head.append(style);
}

function notify(message, kind = 'info') {
  const text = String(message || '').trim();
  if (!text) return;
  const box = document.getElementById('toast-container');
  if (!box) {
    console.warn('[queue]', text);
    return;
  }
  const toast = el('div', { class: 'queue-toast', 'data-kind': kind, role: 'status' }, text);
  box.append(toast);
  window.setTimeout(() => toast.remove(), kind === 'error' ? 6000 : 3500);
}

// ---------------------------------------------------------------------------
// 卡片 DOM：只创建一次，后续按任务字段就地更新，保证进度条过渡与日志滚动。
// ---------------------------------------------------------------------------

function createCard(handlers) {
  const image = el('img', {
    alt: '',
    loading: 'lazy',
    decoding: 'async',
    referrerpolicy: 'no-referrer',
    hidden: true,
  });
  const fallback = el('span', { class: 'queue-thumb-fallback', 'aria-hidden': 'true' }, '▶');
  const thumb = el('div', { class: 'queue-thumb' }, [image, fallback]);
  image.addEventListener('load', () => thumb.classList.add('has-image'));
  image.addEventListener('error', () => {
    thumb.classList.remove('has-image');
    image.removeAttribute('src');
    image.hidden = true;
  });

  const title = el('h3', { class: 'queue-title' });
  const badge = el('span', { class: 'queue-badge' });
  const head = el('div', { class: 'queue-head' }, [title, badge]);
  const tags = el('div', { class: 'queue-tags' });

  const fill = el('div', { class: 'queue-progress-fill' });
  const bar = el('div', {
    class: 'queue-progress',
    role: 'progressbar',
    'aria-valuemin': '0',
    'aria-valuemax': '100',
    'aria-valuenow': '0',
  }, fill);

  const percent = el('span', { class: 'queue-percent' });
  const speed = el('span');
  const eta = el('span');
  const size = el('span');
  const stats = el('div', { class: 'queue-stats' }, [percent, speed, eta, size]);

  const errorMsg = el('p', { class: 'queue-error-msg' });
  const errorHint = el('p', { class: 'queue-error-hint' });
  const errorBox = el('div', { class: 'queue-error', role: 'note', hidden: true }, [errorMsg, errorHint]);

  const actions = el('div', { class: 'queue-card-actions' });
  const logsToggle = el('button', {
    type: 'button',
    class: 'queue-btn queue-logs-toggle',
    'aria-expanded': 'false',
  }, '实时日志');

  const logView = el('pre', { class: 'queue-log-view', tabindex: '0' });
  const autoScroll = el('input', { type: 'checkbox' });
  autoScroll.checked = true;
  const autoLabel = el('label', { class: 'queue-logs-autoscroll' }, [autoScroll, '自动滚底']);
  const copyButton = el('button', { type: 'button', class: 'queue-logs-copy' }, '复制日志');
  const logsBar = el('div', { class: 'queue-logs-bar' }, [
    el('strong', {}, '实时日志'),
    autoLabel,
    copyButton,
  ]);
  const logsPanel = el('div', { class: 'queue-logs', hidden: true }, [logsBar, logView]);

  const body = el('div', { class: 'queue-body' }, [head, tags, bar, stats, errorBox, actions]);
  const main = el('div', { class: 'queue-card-main' }, [thumb, body]);
  const card = el('article', { class: 'queue-card', role: 'listitem' }, [main, logsPanel]);

  const rec = {
    el: card,
    task: null,
    refs: {
      image, fallback, thumb, title, badge, tags, bar, fill, percent, speed, eta, size,
      errorBox, errorMsg, errorHint, actions, logsToggle, logsPanel, logView, autoScroll,
      copyButton,
    },
    thumbUrl: null,
    tagSignature: '',
    actionSignature: '',
    logsOpen: false,
    logsLoaded: false,
    logsLoading: false,
    logLines: [],
    logPending: [],
    logSnapshot: [],
    autoScroll: true,
  };

  actions.addEventListener('click', event => {
    const button = event.target.closest('button[data-action]');
    if (!button || !rec.task) return;
    handlers.onAction(button, rec.task, button.dataset.action);
  });
  logsToggle.addEventListener('click', () => handlers.onToggleLogs(rec));
  copyButton.addEventListener('click', () => handlers.onCopyLogs(rec));
  autoScroll.addEventListener('change', () => handlers.onAutoScroll(rec, autoScroll.checked));

  return rec;
}

// ---------------------------------------------------------------------------
// 挂载入口
// ---------------------------------------------------------------------------

export function mountQueuePanel(container, store, api) {
  if (!container) throw new Error('队列面板需要有效的容器元素。');
  ensureStyles();

  let state = readState(store);
  let filter = 'all';
  let sliderTimer = 0;
  let sliderDirtyUntil = 0;
  let concurrencyRequest = 0;
  let pendingConcurrency = null; // 已提交但服务端摘要尚未回写的并发数
  let pendingConcurrencyAt = 0;
  let destroyed = false;
  const cards = new Map();
  const chipRefs = new Map();

  // ---------- 控制栏 ----------
  const filterGroup = el('div', { class: 'queue-filters', role: 'group', 'aria-label': '按状态筛选' });
  for (const item of STATUS_FILTERS) {
    const count = el('span', { class: 'queue-chip-count', 'aria-hidden': 'true' }, '0');
    const button = el('button', {
      type: 'button',
      class: 'queue-chip',
      'data-filter': item.key,
      'aria-pressed': String(item.key === filter),
    }, [item.label, count]);
    button.addEventListener('click', () => {
      if (filter === item.key) return;
      filter = item.key;
      updateChips();
      renderList();
    });
    chipRefs.set(item.key, { button, count });
    filterGroup.append(button);
  }

  const concurrencyOutput = el('output', { 'aria-live': 'polite' }, String(DEFAULT_CONCURRENCY));
  const slider = el('input', {
    type: 'range',
    min: String(MIN_CONCURRENCY),
    max: String(MAX_CONCURRENCY),
    step: '1',
    'aria-label': '下载并发数',
  });
  slider.value = String(DEFAULT_CONCURRENCY);
  slider.addEventListener('input', () => onConcurrencyInput(false));
  slider.addEventListener('change', () => onConcurrencyInput(true));

  const concurrencyLabel = el('label', { class: 'queue-concurrency' }, [
    el('span', {}, '并发'),
    slider,
    concurrencyOutput,
  ]);

  const pauseAllButton = el('button', {
    type: 'button', class: 'queue-btn', 'data-action': 'pause-all',
  }, '全部暂停');
  const resumeAllButton = el('button', {
    type: 'button', class: 'queue-btn', 'data-action': 'resume-all',
  }, '全部继续');
  const clearButton = el('button', {
    type: 'button', class: 'queue-btn', 'data-action': 'clear-finished',
  }, '清理已完成');
  pauseAllButton.addEventListener('click', () => {
    runQueueAction(pauseAllButton, 'pauseAll', '已暂停全部任务。');
  });
  resumeAllButton.addEventListener('click', () => {
    runQueueAction(resumeAllButton, 'resumeAll', '已恢复全部任务。');
  });
  clearButton.addEventListener('click', () => {
    runQueueAction(clearButton, 'clearFinished', '已清理完成任务。', { reload: true });
  });
  const toolbarActions = el('div', { class: 'queue-toolbar-actions' }, [
    pauseAllButton,
    resumeAllButton,
    clearButton,
  ]);

  const toolbar = el('div', { class: 'queue-toolbar' }, [
    filterGroup,
    el('div', { class: 'queue-controls' }, [concurrencyLabel, toolbarActions]),
  ]);

  const listEl = el('div', { class: 'queue-list', role: 'list' });
  const emptyEl = el('p', { class: 'queue-empty', hidden: true });
  const root = el('div', { class: 'queue-panel' }, [toolbar, listEl, emptyEl]);
  container.replaceChildren(root);

  // ---------- 数据与渲染 ----------
  function currentLogs(taskId) {
    const byTask = state.logsByTask || {};
    const lines = byTask[taskId];
    return Array.isArray(lines) ? lines : [];
  }

  function setSliderValue(value) {
    const text = String(value);
    if (slider.value !== text) slider.value = text;
    concurrencyOutput.textContent = text;
  }

  function syncConcurrency(force = false) {
    if (!force && Date.now() < sliderDirtyUntil) return;
    const summary = state.summary || {};
    const current = Number(summary.concurrency ?? state.config?.concurrency);
    if (!Number.isFinite(current)) return;
    const serverValue = clampNumber(current, MIN_CONCURRENCY, MAX_CONCURRENCY);
    // 摘要可能比提交响应晚到，15 秒内优先显示已提交的值
    if (pendingConcurrency !== null && Date.now() - pendingConcurrencyAt < 15000) {
      if (serverValue === pendingConcurrency) {
        pendingConcurrency = null;
      } else {
        setSliderValue(pendingConcurrency);
        return;
      }
    } else {
      pendingConcurrency = null;
    }
    setSliderValue(serverValue);
  }

  function updateChips() {
    const tasks = Array.isArray(state.tasks) ? state.tasks : [];
    const counts = {
      all: tasks.length, running: 0, queued: 0, paused: 0, completed: 0, failed: 0,
    };
    for (const task of tasks) {
      if (Object.prototype.hasOwnProperty.call(counts, task.status) && task.status !== 'all') {
        counts[task.status] += 1;
      }
    }
    for (const [key, ref] of chipRefs) {
      const active = key === filter;
      ref.button.setAttribute('aria-pressed', String(active));
      ref.count.textContent = String(counts[key] ?? 0);
    }
  }

  function filteredTasks() {
    const tasks = Array.isArray(state.tasks) ? state.tasks : [];
    if (filter === 'all') return tasks;
    return tasks.filter(task => task.status === filter);
  }

  function updateCard(rec, task) {
    const { refs } = rec;
    rec.task = task;
    rec.el.dataset.status = task.status || 'queued';
    rec.el.dataset.taskId = task.id;

    const badge = badgeOf(task);
    refs.badge.dataset.status = badge.key;
    refs.badge.textContent = badge.label;

    const title = task.title || task.url || '未命名任务';
    if (refs.title.textContent !== title) refs.title.textContent = title;
    refs.title.title = task.url || title;

    const thumbUrl = typeof task.thumbnail === 'string' ? task.thumbnail : '';
    if (rec.thumbUrl !== thumbUrl) {
      rec.thumbUrl = thumbUrl;
      refs.thumb.classList.remove('has-image');
      if (thumbUrl) {
        refs.image.src = thumbUrl;
        refs.image.hidden = false;
      } else {
        refs.image.removeAttribute('src');
        refs.image.hidden = true;
      }
    }
    refs.fallback.textContent = task.options?.mode === 'audio' ? '♪' : '▶';

    const tags = buildTags(task, state);
    const tagSignature = tags.map(tag => `${tag.text}|${tag.dim ? 1 : 0}`).join('~');
    if (tagSignature !== rec.tagSignature) {
      rec.tagSignature = tagSignature;
      refs.tags.replaceChildren(...tags.map(tag => el(
        'span',
        { class: tag.dim ? 'queue-tag queue-tag--dim' : 'queue-tag' },
        tag.text,
      )));
    }

    const rawPercent = Number(task.progress);
    const clamped = Number.isFinite(rawPercent)
      ? Math.min(100, Math.max(0, rawPercent))
      : 0;
    const shown = task.status === 'completed' ? 100 : clamped;
    refs.fill.style.width = `${shown}%`;
    refs.bar.setAttribute('aria-valuenow', shown.toFixed(1));
    refs.percent.textContent = formatPercent(shown);

    const running = task.status === 'running';
    refs.speed.hidden = !(running && task.speed_text);
    refs.speed.textContent = task.speed_text || '';
    refs.eta.hidden = !(running && task.eta_text);
    refs.eta.textContent = task.eta_text ? `剩余 ${task.eta_text}` : '';
    const total = Number(task.total_bytes) || 0;
    const downloaded = Number(task.downloaded_bytes) || 0;
    let sizeText = '';
    if (total > 0) sizeText = `${formatBytes(downloaded)} / ${formatBytes(total)}`;
    else if (downloaded > 0) sizeText = `已下载 ${formatBytes(downloaded)}`;
    else if (task.status === 'completed' && task.output_path) sizeText = '文件已保存';
    refs.size.hidden = !sizeText;
    refs.size.textContent = sizeText;

    const hasError = (task.status === 'failed' || task.status === 'cancelled')
      && Boolean(task.error_message || task.error_hint);
    refs.errorBox.hidden = !hasError;
    if (hasError) {
      refs.errorMsg.textContent = task.error_message
        ? `错误原因：${task.error_message}`
        : '任务未能完成。';
      refs.errorHint.hidden = !task.error_hint;
      refs.errorHint.textContent = task.error_hint ? `排障建议：${task.error_hint}` : '';
    }

    const descriptors = actionDescriptors(task, state);
    const actionSignature = descriptors
      .map(item => `${item.key}:${item.label}:${item.tone || ''}`)
      .join('|');
    if (actionSignature !== rec.actionSignature) {
      rec.actionSignature = actionSignature;
      const buttons = descriptors.map(item => el('button', {
        type: 'button',
        class: 'queue-btn',
        'data-action': item.key,
        'data-tone': item.tone,
      }, item.label));
      refs.actions.replaceChildren(...buttons, refs.logsToggle);
    }
  }

  function renderLogView(rec) {
    const view = rec.refs.logView;
    if (rec.logLines.length) view.textContent = rec.logLines.join('\n');
    else if (rec.logLoading) view.textContent = '正在读取日志…';
    else view.textContent = '暂无日志输出。';
  }

  function scrollLogs(rec) {
    if (!rec.logsOpen || !rec.autoScroll) return;
    const view = rec.refs.logView;
    window.requestAnimationFrame(() => {
      if (!destroyed && rec.logsOpen) view.scrollTop = view.scrollHeight;
    });
  }

  function pumpLogs(rec) {
    if (!rec.task) return;
    const lines = currentLogs(rec.task.id);
    const appended = linesSince(rec.logSnapshot, lines);
    rec.logSnapshot = lines;
    if (!appended.length) return;
    if (rec.logLoading) {
      rec.logPending = mergeTail(rec.logPending, appended);
      return;
    }
    rec.logLines = mergeTail(rec.logLines, appended).slice(-LOG_LIMIT);
    if (rec.logsOpen) {
      renderLogView(rec);
      scrollLogs(rec);
    }
  }

  async function loadLogs(rec) {
    if (rec.logLoading || rec.logLoaded || !rec.task) return;
    const taskId = rec.task.id;
    rec.logLoading = true;
    // 先记录当前 SSE 缓冲，避免后端历史与已收增量重复
    rec.logSnapshot = currentLogs(taskId).slice();
    rec.logPending = [];
    renderLogView(rec);
    try {
      const data = await apiCall(api, 'getTaskLogs', taskId);
      if (destroyed) return;
      const lines = Array.isArray(data?.lines) ? data.lines.map(String) : [];
      rec.logLines = mergeTail(lines, rec.logPending).slice(-LOG_LIMIT);
      rec.logLoaded = true;
    } catch (error) {
      if (destroyed) return;
      rec.logLines = mergeTail(rec.logLines, rec.logPending).slice(-LOG_LIMIT);
      notify(`日志读取失败：${error.message || '未知错误'}`, 'error');
    } finally {
      rec.logLoading = false;
      if (!destroyed) {
        renderLogView(rec);
        scrollLogs(rec);
      }
    }
  }

  function toggleLogs(rec) {
    rec.logsOpen = !rec.logsOpen;
    rec.refs.logsPanel.hidden = !rec.logsOpen;
    rec.refs.logsToggle.setAttribute('aria-expanded', String(rec.logsOpen));
    rec.refs.logsToggle.textContent = rec.logsOpen ? '收起日志' : '实时日志';
    if (!rec.logsOpen) return;
    if (rec.logLoaded) {
      pumpLogs(rec);
      renderLogView(rec);
      scrollLogs(rec);
    } else {
      loadLogs(rec);
    }
  }

  async function copyLogs(rec) {
    const text = rec.logLines.join('\n').trimEnd();
    if (!text) {
      notify('当前没有可复制的日志。');
      return;
    }
    try {
      await writeClipboard(text);
      notify('已复制任务日志。', 'success');
    } catch {
      notify('复制失败，请手动选择日志文本复制。', 'error');
    }
  }

  function renderList() {
    const tasks = Array.isArray(state.tasks) ? state.tasks : [];
    const visible = filteredTasks();
    const visibleIds = new Set(visible.map(task => task.id));
    const taskIds = new Set(tasks.map(task => task.id));

    // 队列中已不存在的任务整卡移除
    for (const [id, rec] of cards) {
      if (!taskIds.has(id)) {
        rec.el.remove();
        cards.delete(id);
      }
    }

    // 按可见顺序就地重排；不在筛选中的卡片暂时移出 DOM，但保留日志状态
    let cursor = listEl.firstElementChild;
    for (const task of visible) {
      let rec = cards.get(task.id);
      if (!rec) {
        rec = createCard(handlers);
        cards.set(task.id, rec);
      }
      updateCard(rec, task);
      if (cursor === rec.el) cursor = cursor.nextElementSibling;
      else listEl.insertBefore(rec.el, cursor);
      if (rec.logsOpen) pumpLogs(rec);
    }
    for (const [id, rec] of cards) {
      if (!visibleIds.has(id) && rec.el.parentNode === listEl) rec.el.remove();
    }

    const isEmpty = visible.length === 0;
    emptyEl.hidden = !isEmpty;
    if (isEmpty) {
      const label = STATUS_FILTERS.find(item => item.key === filter)?.label || '全部';
      emptyEl.textContent = tasks.length
        ? `「${label}」下暂无任务。`
        : '队列为空，去「解析下载」添加任务吧。';
    }
  }

  function render() {
    if (destroyed) return;
    state = readState(store) || state;
    updateChips();
    syncConcurrency();
    renderList();
  }

  // ---------- 操作 ----------
  async function reloadTasks() {
    try {
      const data = await apiCall(api, 'getTasks', '');
      if (destroyed || !data) return;
      const setState = typeof store?.setState === 'function'
        ? store.setState.bind(store)
        : null;
      if (setState) {
        setState({
          tasks: Array.isArray(data.tasks) ? data.tasks : [],
          summary: data.summary || {},
        });
      } else {
        render();
      }
    } catch (error) {
      notify(`刷新队列失败：${error.message || '未知错误'}`, 'error');
    }
  }

  async function runQueueAction(button, method, message, options = {}) {
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    try {
      const result = await apiCall(api, method);
      const removed = Number(result?.removed);
      if (options.reload && Number.isFinite(removed)) {
        notify(`已清理 ${removed} 条任务。`, 'success');
      } else {
        notify(message, 'success');
      }
      if (options.reload) await reloadTasks();
    } catch (error) {
      notify(error.message || '操作失败，请稍后重试。', 'error');
    } finally {
      button.disabled = false;
      button.removeAttribute('aria-busy');
    }
  }

  function goHistory() {
    if (typeof store?.setState === 'function') {
      store.setState({ activeTab: 'history' });
    }
    try {
      window.location.hash = '#tab-history';
    } catch {
      // 地址栏不可用时仅依赖 store 的 activeTab
    }
  }

  async function openFile(button, task) {
    const history = (state.history || []).find(item => item.task_id === task.id);
    if (!history) {
      goHistory();
      return;
    }
    button.disabled = true;
    try {
      const result = await apiCall(api, 'openFile', history.id);
      if (result && result.ok === false) {
        notify(result.message || '打开文件失败。', 'error');
      } else {
        notify(result?.message || '已请求在资源管理器中打开文件。', 'success');
      }
    } catch (error) {
      notify(error.message || '打开文件失败。', 'error');
    } finally {
      button.disabled = false;
    }
  }

  async function handleAction(button, task, action) {
    if (!task) return;
    if (action === 'history') {
      goHistory();
      return;
    }
    if (action === 'open') {
      await openFile(button, task);
      return;
    }
    const config = TASK_ACTIONS[action];
    if (!config) return;
    if (action === 'delete' && !window.confirm('确定删除这条任务记录吗？已下载的文件不会被删除。')) {
      return;
    }
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    try {
      await apiCall(api, config.method, task.id);
      notify(config.message, 'success');
      if (config.reload) await reloadTasks();
    } catch (error) {
      notify(error.message || '操作失败，请稍后重试。', 'error');
    } finally {
      button.disabled = false;
      button.removeAttribute('aria-busy');
    }
  }

  // ---------- 并发数 ----------
  async function applyConcurrency(value) {
    const requestId = ++concurrencyRequest;
    try {
      const result = await apiCall(api, 'setConcurrency', value);
      if (destroyed || requestId !== concurrencyRequest) return;
      const applied = Number(result?.concurrency);
      const confirmed = clampNumber(
        Number.isFinite(applied) ? applied : value,
        MIN_CONCURRENCY,
        MAX_CONCURRENCY,
      );
      pendingConcurrency = confirmed;
      pendingConcurrencyAt = Date.now();
      setSliderValue(confirmed);
      sliderDirtyUntil = 0;
    } catch (error) {
      if (destroyed || requestId !== concurrencyRequest) return;
      pendingConcurrency = null;
      sliderDirtyUntil = 0;
      syncConcurrency(true);
      notify(error.message || '并发数调整失败。', 'error');
    }
  }

  function onConcurrencyInput(commit) {
    const value = clampNumber(Number(slider.value), MIN_CONCURRENCY, MAX_CONCURRENCY);
    concurrencyOutput.textContent = String(value);
    pendingConcurrency = null; // 用户重新拖动后以新值为准
    sliderDirtyUntil = Date.now() + 900; // 拖动期间不让服务端旧值回写
    window.clearTimeout(sliderTimer);
    if (commit) applyConcurrency(value);
    else sliderTimer = window.setTimeout(() => applyConcurrency(value), 220);
  }

  const handlers = {
    onAction: handleAction,
    onToggleLogs: toggleLogs,
    onCopyLogs: copyLogs,
    onAutoScroll(rec, checked) {
      rec.autoScroll = checked;
      if (checked) scrollLogs(rec);
    },
  };

  const unsubscribe = subscribeStore(store, render);
  syncConcurrency(true);
  render();

  return function destroy() {
    if (destroyed) return;
    destroyed = true;
    window.clearTimeout(sliderTimer);
    unsubscribe();
    cards.clear();
    container.replaceChildren();
  };
}

async function writeClipboard(text) {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.append(area);
  area.select();
  const copied = document.execCommand('copy');
  area.remove();
  if (!copied) throw new Error('execCommand copy failed');
}

export default mountQueuePanel;
