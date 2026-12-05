/**
 * 轻量响应式状态与 SSE 实时通道。
 *
 * 设计目标：
 *  - 不依赖任何框架，setState 浅合并后同步通知所有订阅者；
 *  - 状态字段名与 DESIGN.md / contracts.py 对齐（health、config、presets、
 *    tasks、summary、history），UI 私有状态使用 camelCase；
 *  - EventSource 断线后按指数退避主动重连，心跳长时间缺失也会重建连接。
 */

/** 单个任务在内存中最多保留的日志行数（与后端 get_logs 的默认上限一致）。 */
export const MAX_LOG_LINES = 300;

const EVENT_URL = '/api/events';
const RECONNECT_BASE_MS = 1_000;
const RECONNECT_MAX_MS = 15_000;
const HEARTBEAT_STALE_MS = 45_000;
const WATCHDOG_INTERVAL_MS = 15_000;
const EVENT_TYPES = [
  'snapshot',
  'task_updated',
  'task_log',
  'queue_summary',
  'history_added',
  'heartbeat',
];

function createInitialState() {
  return {
    health: null,
    config: null,
    presets: [],
    tasks: [],
    summary: {},
    history: [],
    historyTotal: 0,
    activeTab: 'parse',
    logsByTask: {},
    parseResult: null,
    // 服务端快照使用 paused_all，这里同时保留 pausedAll 方便组件读取。
    pausedAll: false,
    paused_all: false,
    cookiesFileExists: false,
    connection: 'connecting', // connecting | online | reconnecting | offline
  };
}

let state = createInitialState();
const listeners = new Set();
let notifier = null;

export function getState() {
  return state;
}

/**
 * 更新状态。patch 可以是对象，也可以是 (state) => object 的函数。
 * 回调异常只记录日志，不影响其他订阅者。
 */
export function setState(patch) {
  const candidate = typeof patch === 'function' ? patch(state) : patch;
  if (!candidate || typeof candidate !== 'object') return state;
  // 复制一份再归一化，避免修改调用方传入的对象。
  const next = { ...candidate };
  // 两种命名互相同步，避免消费方因字段名差异读不到暂停状态。
  if (Object.hasOwn(next, 'paused_all') && !Object.hasOwn(next, 'pausedAll')) {
    next.pausedAll = Boolean(next.paused_all);
  } else if (Object.hasOwn(next, 'pausedAll') && !Object.hasOwn(next, 'paused_all')) {
    next.paused_all = Boolean(next.pausedAll);
  }

  const previous = state;
  state = { ...state, ...next };
  for (const listener of [...listeners]) {
    try {
      listener(state, previous);
    } catch (error) {
      console.error('[state] 订阅回调执行失败', error);
    }
  }
  return state;
}

/** 订阅状态变化，返回取消订阅函数。 */
export function subscribe(listener) {
  if (typeof listener !== 'function') return () => {};
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** 注册 Toast 通知函数（由 app.js 注入，组件可用 store.notify 统一提示）。 */
export function setNotifier(fn) {
  notifier = typeof fn === 'function' ? fn : null;
}

export function notify(message, type = 'info', timeout) {
  if (notifier) notifier(message, type, timeout);
}

/* ------------------------------------------------------------------ */
/* 任务与历史数据的增量维护                                             */
/* ------------------------------------------------------------------ */

/** 插入或就地合并一条任务（SSE 的 task_updated 可能是完整记录，也可能是局部更新）。 */
export function upsertTask(task) {
  if (!task || !task.id) return;
  const index = state.tasks.findIndex((item) => item.id === task.id);
  if (index >= 0) {
    const tasks = state.tasks.slice();
    tasks[index] = { ...tasks[index], ...task };
    setState({ tasks });
    return;
  }
  // 队列展示以最新创建的任务在前。
  setState({ tasks: [task, ...state.tasks] });
}

/** 任务被删除后从本地列表移除。 */
export function removeTask(taskId) {
  if (!taskId) return;
  setState({ tasks: state.tasks.filter((item) => item.id !== taskId) });
}

/** 追加某个任务的日志行，自动裁剪到 MAX_LOG_LINES。 */
export function appendTaskLogs(taskId, lines) {
  if (!taskId) return;
  const incoming = (Array.isArray(lines) ? lines : [lines])
    .filter((line) => typeof line === 'string' && line.length > 0);
  if (incoming.length === 0) return;
  const current = state.logsByTask[taskId] || [];
  const merged = current.concat(incoming).slice(-MAX_LOG_LINES);
  setState({ logsByTask: { ...state.logsByTask, [taskId]: merged } });
}

function addHistoryRecord(record) {
  if (!record || !record.id) return;
  const existingIndex = state.history.findIndex((item) => item.id === record.id);
  if (existingIndex >= 0) {
    const history = state.history.slice();
    history[existingIndex] = { ...state.history[existingIndex], ...record };
    setState({ history });
    return;
  }
  setState({ history: [record, ...state.history], historyTotal: state.historyTotal + 1 });
}

/* ------------------------------------------------------------------ */
/* SSE 事件                                                            */
/* ------------------------------------------------------------------ */

function readPaused(payload) {
  if (payload && typeof payload.paused_all === 'boolean') return payload.paused_all;
  if (payload && typeof payload.pausedAll === 'boolean') return payload.pausedAll;
  return undefined;
}

/**
 * 把一条 SSE 事件应用到状态。对 payload 形状做兼容处理，
 * 后端字段一旦微调也不会直接打断界面。
 */
export function handleServerEvent(type, payload = {}) {
  switch (type) {
    case 'snapshot': {
      const patch = {};
      if (Array.isArray(payload.tasks)) patch.tasks = payload.tasks;
      if (payload.summary && typeof payload.summary === 'object') patch.summary = payload.summary;
      const paused = readPaused(payload);
      if (paused !== undefined) patch.pausedAll = paused;
      setState(patch);
      break;
    }
    case 'task_updated': {
      upsertTask(payload.task || payload);
      break;
    }
    case 'task_log': {
      const taskId = payload.task_id || payload.id;
      const lines = Array.isArray(payload.lines)
        ? payload.lines
        : [payload.line ?? payload.text ?? ''];
      appendTaskLogs(taskId, lines);
      break;
    }
    case 'queue_summary': {
      const summary = payload.summary && typeof payload.summary === 'object' ? payload.summary : payload;
      const patch = { summary };
      const paused = readPaused(payload) ?? readPaused(summary);
      if (paused !== undefined) patch.pausedAll = paused;
      setState(patch);
      break;
    }
    case 'history_added': {
      addHistoryRecord(payload.record || payload);
      break;
    }
    case 'heartbeat':
    default:
      break;
  }
}

let source = null;
let reconnectTimer = null;
let reconnectAttempt = 0;
let watchdogTimer = null;
let lastEventAt = 0;
let currentUrl = EVENT_URL;
let closing = false;

function closeSource() {
  if (source) {
    source.close();
    source = null;
  }
}

function scheduleReconnect() {
  if (closing) return;
  closeSource();
  if (reconnectTimer) return;
  const delay = Math.min(RECONNECT_BASE_MS * 2 ** reconnectAttempt, RECONNECT_MAX_MS);
  reconnectAttempt += 1;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    if (!closing) openSource();
  }, delay);
}

function parseEventData(event) {
  try {
    return JSON.parse(event.data);
  } catch {
    return null;
  }
}

function openSource() {
  closeSource();
  try {
    source = new EventSource(currentUrl);
  } catch (error) {
    console.error('[state] 无法建立事件流连接', error);
    scheduleReconnect();
    return;
  }

  source.onopen = () => {
    reconnectAttempt = 0;
    lastEventAt = Date.now();
    setState({ connection: 'online' });
  };

  source.onerror = () => {
    if (closing) return;
    setState({ connection: 'reconnecting' });
    scheduleReconnect();
  };

  for (const type of EVENT_TYPES) {
    source.addEventListener(type, (event) => {
      lastEventAt = Date.now();
      const envelope = parseEventData(event);
      if (!envelope) return;
      handleServerEvent(type, envelope.payload || {});
    });
  }
}

function startWatchdog() {
  if (watchdogTimer) return;
  // 服务端每 15 秒心跳一次；超过 45 秒没任何事件就判定连接已僵死。
  watchdogTimer = setInterval(() => {
    if (closing || !source) return;
    if (Date.now() - lastEventAt > HEARTBEAT_STALE_MS) {
      setState({ connection: 'reconnecting' });
      scheduleReconnect();
    }
  }, WATCHDOG_INTERVAL_MS);
}

/** 建立 /api/events 连接；重复调用无副作用。 */
export function connectEvents(url = EVENT_URL) {
  if (typeof EventSource === 'undefined') {
    setState({ connection: 'offline' });
    return;
  }
  currentUrl = url;
  closing = false;
  if (!source && !reconnectTimer) openSource();
  startWatchdog();
}

/** 主动断开事件流（例如服务被停止后）。 */
export function disconnectEvents() {
  closing = true;
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (watchdogTimer) {
    clearInterval(watchdogTimer);
    watchdogTimer = null;
  }
  closeSource();
  reconnectAttempt = 0;
  setState({ connection: 'offline' });
}

/** 组件统一使用的 store 接口。 */
export const store = {
  getState,
  setState,
  subscribe,
  notify,
  upsertTask,
  removeTask,
  appendTaskLogs,
};

export default store;
