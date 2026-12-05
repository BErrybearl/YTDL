/**
 * YTDL 前端主框架。
 *
 * 职责：
 *  - 初始化顶栏（环境状态、队列摘要、主题、停止服务）与标签页切换；
 *  - 首次加载 health / settings / presets / tasks / history；
 *  - 连接 SSE 实时事件流并驱动状态渲染；
 *  - 按约定签名挂载三个组件模块，组件缺失时给出可读的降级提示。
 */

import store, {
  getState,
  setState,
  subscribe,
  connectEvents,
  disconnectEvents,
  setNotifier,
} from './state.js';
import { api } from './api.js';

const TAB_IDS = ['parse', 'queue', 'history', 'settings'];
const THEME_ORDER = ['system', 'light', 'dark'];
const THEME_LABEL = { system: '跟随系统', light: '浅色', dark: '深色' };
const MAX_TOASTS = 4;

const CONNECTION_TEXT = {
  connecting: '连接中…',
  online: '实时连接正常',
  reconnecting: '实时连接中断，正在重连…',
  offline: '未连接',
};

/** 组件挂载清单：签名固定为 mountXxx(container, store, api)。 */
const PANEL_DEFS = [
  {
    selector: '#tab-parse',
    module: './components/parser_panel.js',
    mount: 'mountParserPanel',
    label: '解析下载',
  },
  {
    selector: '#tab-queue',
    module: './components/queue_panel.js',
    mount: 'mountQueuePanel',
    label: '下载队列',
  },
  {
    selector: '#tab-history',
    module: './components/history_settings.js',
    mount: 'mountHistoryPanel',
    label: '历史文件',
  },
  {
    selector: '#tab-settings',
    module: './components/history_settings.js',
    mount: 'mountSettingsPanel',
    label: '预设与设置',
  },
];

const els = {};
const moduleCache = new Map();
let envWarningsShown = false;

function $(selector) {
  return document.querySelector(selector);
}

function errorMessage(error) {
  return (error && error.message) || '未知错误';
}

/* ------------------------------------------------------------------ */
/* Toast                                                               */
/* ------------------------------------------------------------------ */

function toast(message, type = 'info', timeout = 4_500) {
  const container = els.toasts;
  if (!container) return () => {};
  const node = document.createElement('div');
  node.className = `toast toast--${type}`;
  node.setAttribute('role', type === 'error' ? 'alert' : 'status');

  const text = document.createElement('span');
  text.className = 'toast__message';
  text.textContent = String(message ?? '');

  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'toast__close';
  close.textContent = '×';
  close.setAttribute('aria-label', '关闭提示');

  let timer = null;
  const dismiss = () => {
    if (!node.isConnected) return;
    if (timer) clearTimeout(timer);
    node.remove();
  };
  close.addEventListener('click', dismiss);

  node.append(text, close);
  container.append(node);
  while (container.children.length > MAX_TOASTS) {
    container.firstElementChild.remove();
  }
  if (timeout > 0) timer = setTimeout(dismiss, timeout);
  return dismiss;
}

/* ------------------------------------------------------------------ */
/* 顶栏渲染                                                            */
/* ------------------------------------------------------------------ */

function setPill(element, level, text, title = '') {
  if (!element) return;
  element.classList.remove('pill--ok', 'pill--warn', 'pill--bad', 'pill--pending');
  element.classList.add(`pill--${level}`);
  element.textContent = text;
  element.title = title;
}

function renderEnvironment(health) {
  if (!health) {
    setPill(els.pillYtdlp, 'pending', 'yt-dlp · 检测中');
    setPill(els.pillFfmpeg, 'pending', 'FFmpeg · 检测中');
    setPill(els.pillJs, 'pending', 'JS 运行时 · 检测中');
    return;
  }
  const env = health.env || {};
  setPill(
    els.pillYtdlp,
    env.yt_dlp_found ? 'ok' : 'bad',
    env.yt_dlp_found ? `yt-dlp ${env.yt_dlp_version || '已就绪'}` : 'yt-dlp 未找到',
    env.yt_dlp_path || '',
  );
  setPill(
    els.pillFfmpeg,
    env.ffmpeg_found ? 'ok' : 'bad',
    env.ffmpeg_found ? 'FFmpeg 已就绪' : 'FFmpeg 未找到',
    env.ffmpeg_path || '',
  );
  if (env.js_runtime) {
    const version = env.js_runtime_version ? ` ${env.js_runtime_version}` : '';
    setPill(els.pillJs, 'ok', `JS 运行时 ${env.js_runtime}${version}`, env.js_runtime_path || '');
  } else {
    setPill(els.pillJs, 'warn', 'JS 运行时 未找到', '部分 YouTube 格式解析可能需要 JS 运行时');
  }
}

function speedToBytes(value) {
  if (typeof value === 'number') return Number.isFinite(value) ? Math.max(0, value) : 0;
  if (!value) return 0;
  const match = String(value).trim().match(/^([\d.]+)\s*([KMGTP]?i?B)\s*(?:\/\s*s)?$/i);
  if (!match) return 0;
  const units = { B: 1, KB: 1e3, MB: 1e6, GB: 1e9, TB: 1e12 };
  const unit = match[2].toUpperCase();
  const factor = units[unit] ?? (unit.startsWith('K') ? 1024
    : unit.startsWith('M') ? 1024 ** 2
      : unit.startsWith('G') ? 1024 ** 3
        : unit.startsWith('T') ? 1024 ** 4 : 1);
  return Number.parseFloat(match[1]) * factor;
}

function formatSpeed(bytes) {
  if (!bytes) return '—';
  const units = ['B/s', 'KiB/s', 'MiB/s', 'GiB/s', 'TiB/s'];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  const digits = value >= 100 || index === 0 ? 0 : 1;
  return `${value.toFixed(digits)} ${units[index]}`;
}

function pickNumber(summary, keys) {
  if (!summary || typeof summary !== 'object') return undefined;
  for (const key of keys) {
    if (typeof summary[key] === 'number' && Number.isFinite(summary[key])) return summary[key];
  }
  return undefined;
}

function renderQueueSummary(state) {
  const tasks = Array.isArray(state.tasks) ? state.tasks : [];
  const summary = state.summary && typeof state.summary === 'object' ? state.summary : {};
  const counts = { running: 0, queued: 0, failed: 0 };
  let speed = 0;
  for (const task of tasks) {
    if (task.status === 'running') {
      counts.running += 1;
      speed += speedToBytes(task.speed_text);
    } else if (task.status === 'queued') {
      counts.queued += 1;
    } else if (task.status === 'failed') {
      counts.failed += 1;
    }
  }
  const running = pickNumber(summary, ['running', 'downloading', 'running_count']) ?? counts.running;
  const queued = pickNumber(summary, ['queued', 'pending', 'queued_count']) ?? counts.queued;
  const failed = pickNumber(summary, ['failed', 'failed_count']) ?? counts.failed;

  // 总速度允许服务端直接给数值，缺失时回退为运行中任务 speed_text 之和。
  let totalSpeed = summary.total_speed ?? summary.speed ?? summary.total_speed_text;
  if (typeof totalSpeed === 'string') {
    const parsed = speedToBytes(totalSpeed);
    totalSpeed = parsed > 0 ? parsed : null;
  }
  const speedText = typeof totalSpeed === 'number' ? formatSpeed(totalSpeed) : formatSpeed(speed);

  if (els.sumRunning) els.sumRunning.textContent = String(running);
  if (els.sumQueued) els.sumQueued.textContent = String(queued);
  if (els.sumFailed) els.sumFailed.textContent = String(failed);
  if (els.sumSpeed) els.sumSpeed.textContent = speedText;
}

function renderConnection(connection) {
  const key = CONNECTION_TEXT[connection] ? connection : 'connecting';
  const element = els.connection;
  if (!element) return;
  element.className = `connection connection--${key}`;
  element.textContent = CONNECTION_TEXT[key];
}

function renderTabs(state) {
  const active = TAB_IDS.includes(state.activeTab) ? state.activeTab : 'parse';
  for (const button of els.tabButtons) {
    const isActive = button.dataset.tab === active;
    button.classList.toggle('is-active', isActive);
    button.setAttribute('aria-selected', String(isActive));
    button.tabIndex = isActive ? 0 : -1;
  }
  for (const panel of els.panels) {
    panel.hidden = panel.id !== `tab-${active}`;
  }
  const hash = `#tab-${active}`;
  if (window.location.hash !== hash) {
    window.history.replaceState(null, '', hash);
  }
}

function renderQueueBadge(state) {
  const badge = els.queueCount;
  if (!badge) return;
  const active = (state.tasks || []).filter(
    (task) => task.status === 'running' || task.status === 'queued',
  ).length;
  badge.textContent = String(active);
  badge.hidden = active === 0;
  badge.setAttribute('aria-label', `进行中任务 ${active} 个`);
}

function applyTheme(theme) {
  const key = THEME_ORDER.includes(theme) ? theme : 'system';
  if (key === 'light' || key === 'dark') {
    document.documentElement.dataset.theme = key;
  } else {
    delete document.documentElement.dataset.theme;
  }
  if (els.themeToggle) {
    els.themeToggle.textContent = `主题：${THEME_LABEL[key]}`;
    els.themeToggle.dataset.theme = key;
    els.themeToggle.setAttribute('aria-label', `当前主题：${THEME_LABEL[key]}，点击切换`);
  }
}

function render(state) {
  renderEnvironment(state.health);
  renderQueueSummary(state);
  renderConnection(state.connection);
  renderTabs(state);
  renderQueueBadge(state);
  applyTheme(state.config?.theme || 'system');
}

/* ------------------------------------------------------------------ */
/* 首次数据加载                                                        */
/* ------------------------------------------------------------------ */

async function loadHealth() {
  const data = await api.getHealth();
  setState({ health: data, summary: data.queue || getState().summary });
  const warnings = data.env?.warnings;
  if (Array.isArray(warnings) && warnings.length > 0 && !envWarningsShown) {
    envWarningsShown = true;
    const extra = warnings.length > 1 ? `（另有 ${warnings.length - 1} 条提示）` : '';
    toast(`环境提醒：${warnings[0]}${extra}`, 'warning', 8_000);
  }
}

async function loadSettings() {
  const data = await api.getSettings();
  setState({
    config: data.config,
    cookiesFileExists: Boolean(data.cookies_file_exists),
  });
}

async function loadPresets() {
  const data = await api.getPresets();
  setState({ presets: Array.isArray(data.presets) ? data.presets : [] });
}

async function loadTasks() {
  const data = await api.getTasks();
  setState({
    tasks: Array.isArray(data.tasks) ? data.tasks : [],
    summary: data.summary && typeof data.summary === 'object' ? data.summary : {},
  });
}

async function loadHistory() {
  const data = await api.getHistory({ limit: 100, offset: 0 });
  setState({
    history: Array.isArray(data.items) ? data.items : [],
    historyTotal: Number(data.total) || 0,
  });
}

async function loadInitialData() {
  const results = await Promise.allSettled([
    loadHealth(),
    loadSettings(),
    loadPresets(),
    loadTasks(),
    loadHistory(),
  ]);
  const failed = results.filter((item) => item.status === 'rejected');
  if (failed.length > 0) {
    toast(`部分数据加载失败：${errorMessage(failed[0].reason)}`, 'error', 7_000);
  }
}

/* ------------------------------------------------------------------ */
/* 组件挂载                                                            */
/* ------------------------------------------------------------------ */

function loadModule(path) {
  if (!moduleCache.has(path)) {
    moduleCache.set(path, import(path));
  }
  return moduleCache.get(path);
}

function renderPanelError(container, label, error) {
  container.replaceChildren();
  const box = document.createElement('div');
  box.className = 'panel-error';
  const title = document.createElement('p');
  title.className = 'panel-error__title';
  title.textContent = `${label}面板加载失败`;
  const detail = document.createElement('p');
  detail.className = 'panel-error__detail';
  detail.textContent = errorMessage(error);
  box.append(title, detail);
  container.append(box);
}

async function mountPanels() {
  await Promise.all(PANEL_DEFS.map(async (def) => {
    const container = $(def.selector);
    if (!container) return;
    try {
      const module = await loadModule(def.module);
      const mount = module[def.mount];
      if (typeof mount !== 'function') {
        throw new Error(`模块 ${def.module} 未导出 ${def.mount}(container, store, api)`);
      }
      container.replaceChildren();
      mount(container, store, api);
    } catch (error) {
      console.error('[app] 组件挂载失败', def.module, error);
      renderPanelError(container, def.label, error);
    }
  }));
}

/* ------------------------------------------------------------------ */
/* 交互绑定                                                            */
/* ------------------------------------------------------------------ */

function cacheElements() {
  els.toasts = $('#toast-container');
  els.pillYtdlp = $('#pill-ytdlp');
  els.pillFfmpeg = $('#pill-ffmpeg');
  els.pillJs = $('#pill-js');
  els.sumRunning = $('#sum-running');
  els.sumQueued = $('#sum-queued');
  els.sumFailed = $('#sum-failed');
  els.sumSpeed = $('#sum-speed');
  els.connection = $('#connection');
  els.themeToggle = $('#theme-toggle');
  els.shutdown = $('#shutdown');
  els.shutdownOverlay = $('#shutdown-overlay');
  els.queueCount = $('#queue-count');
  els.previewModal = $('#preview-modal');
  els.previewTitle = $('#preview-title');
  els.previewContent = $('#preview-content');
  els.previewClose = $('#preview-close');
  els.tabButtons = [...document.querySelectorAll('.tab[data-tab]')];
  els.panels = [...document.querySelectorAll('[role="tabpanel"]')];
}

function setupToasts() {
  setNotifier(toast);
  // 组件若不便拿到 app 实例，也可派发 ytdl:toast 事件统一提示。
  document.addEventListener('ytdl:toast', (event) => {
    const detail = event.detail || {};
    toast(detail.message || '操作完成', detail.type || 'info', detail.timeout);
  });
  window.YTDL = Object.assign(window.YTDL || {}, { api, store, toast });
}

function activateTab(tab) {
  if (!TAB_IDS.includes(tab)) return;
  setState({ activeTab: tab });
}

function setupTabs() {
  for (const button of els.tabButtons) {
    button.addEventListener('click', () => activateTab(button.dataset.tab));
  }

  // 左右方向键在标签间移动，符合 tablist 的可访问性约定。
  const tabbar = document.querySelector('.tabs');
  tabbar?.addEventListener('keydown', (event) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const count = els.tabButtons.length;
    if (count === 0) return;
    const current = els.tabButtons.findIndex((button) => button.dataset.tab === getState().activeTab);
    let next = current < 0 ? 0 : current;
    if (event.key === 'ArrowLeft') next = (next - 1 + count) % count;
    if (event.key === 'ArrowRight') next = (next + 1) % count;
    if (event.key === 'Home') next = 0;
    if (event.key === 'End') next = count - 1;
    event.preventDefault();
    activateTab(els.tabButtons[next].dataset.tab);
    els.tabButtons[next].focus();
  });

  window.addEventListener('hashchange', () => {
    const match = /^#tab-(parse|queue|history|settings)$/.exec(window.location.hash || '');
    if (match) activateTab(match[1]);
  });

  const initial = /^#tab-(parse|queue|history|settings)$/.exec(window.location.hash || '');
  if (initial) activateTab(initial[1]);
}

async function cycleTheme() {
  const current = THEME_ORDER.includes(getState().config?.theme) ? getState().config.theme : 'system';
  const next = THEME_ORDER[(THEME_ORDER.indexOf(current) + 1) % THEME_ORDER.length];
  applyTheme(next);
  try {
    const data = await api.updateSettings({ theme: next });
    if (data?.config) setState({ config: data.config });
  } catch (error) {
    applyTheme(current);
    toast(`主题设置保存失败：${errorMessage(error)}`, 'error');
  }
}

function setupTheme() {
  els.themeToggle?.addEventListener('click', cycleTheme);
}

function revealShutdown() {
  if (els.shutdownOverlay) els.shutdownOverlay.hidden = false;
  if (els.shutdown) els.shutdown.disabled = true;
  if (els.themeToggle) els.themeToggle.disabled = true;
}

async function handleShutdown() {
  const confirmed = window.confirm('停止服务会先暂停下载队列并关闭本地服务，确定继续吗？');
  if (!confirmed) return;
  if (els.shutdown) els.shutdown.disabled = true;
  try {
    await api.shutdown();
    disconnectEvents();
    setState({ connection: 'offline' });
    revealShutdown();
    toast('服务已停止，可以关闭此页面。', 'info', 0);
  } catch (error) {
    if (els.shutdown) els.shutdown.disabled = false;
    toast(`停止服务失败：${errorMessage(error)}`, 'error', 6_000);
  }
}

function setupShutdown() {
  els.shutdown?.addEventListener('click', handleShutdown);
}

/* ------------------------------------------------------------------ */
/* 媒体预览弹窗                                                        */
/* ------------------------------------------------------------------ */

function clearPreview() {
  if (!els.previewContent) return;
  // 关闭前停止播放并释放媒体资源，避免后台继续出声。
  for (const media of els.previewContent.querySelectorAll('video, audio')) {
    try {
      media.pause();
      media.removeAttribute('src');
      media.load();
    } catch {
      /* 忽略个别浏览器的释放异常 */
    }
  }
  els.previewContent.replaceChildren();
}

function openPreview(title = '媒体预览') {
  const dialog = els.previewModal;
  if (!dialog) return null;
  if (els.previewTitle) els.previewTitle.textContent = title;
  if (typeof dialog.showModal === 'function') {
    if (!dialog.open) dialog.showModal();
  } else {
    dialog.setAttribute('open', '');
  }
  return els.previewContent;
}

function closePreview() {
  const dialog = els.previewModal;
  if (!dialog) return;
  if (typeof dialog.close === 'function') {
    dialog.close();
  } else {
    dialog.removeAttribute('open');
    clearPreview();
  }
}

function setupPreview() {
  const dialog = els.previewModal;
  if (!dialog) return;
  els.previewClose?.addEventListener('click', closePreview);
  dialog.addEventListener('close', clearPreview);
  // 点击遮罩（dialog 自身区域）关闭弹窗。
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog) closePreview();
  });
  window.YTDL = Object.assign(window.YTDL || {}, { openPreview, closePreview });
}

/* ------------------------------------------------------------------ */
/* 启动                                                                */
/* ------------------------------------------------------------------ */

function boot() {
  cacheElements();
  setupToasts();
  setupTabs();
  setupTheme();
  setupShutdown();
  setupPreview();

  subscribe(render);
  render(getState());

  connectEvents();
  // 组件与首屏数据并行加载，任一失败都不阻塞其他部分。
  mountPanels();
  loadInitialData();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', boot, { once: true });
} else {
  boot();
}
