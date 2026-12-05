/**
 * YTDL REST API 客户端（零依赖，原生 fetch）。
 *
 * 契约来源：DESIGN.md 第 3 节。所有请求统一走 /api/ 前缀，
 * 非 2xx 响应按 {error, code} 解包为 ApiError，错误提示一律使用中文。
 */

const API_PREFIX = '/api/';
const DEFAULT_TIMEOUT_MS = 60_000;

/** 服务端返回的业务错误或网络层错误的统一载体。 */
export class ApiError extends Error {
  constructor(message, { code = '', status = 0, cause = null } = {}) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
    if (cause) this.cause = cause;
  }
}

/** 按 HTTP 状态给没有响应体的错误兜底中文提示。 */
function fallbackMessage(status) {
  if (status === 400) return '请求参数有误，请检查后重试。';
  if (status === 401 || status === 403) return '没有权限访问该资源。';
  if (status === 404) return '请求的接口或资源不存在。';
  if (status === 409) return '当前状态下无法完成该操作。';
  if (status === 422) return '提交的数据不符合要求。';
  if (status >= 500) return '服务内部错误，请查看服务端日志。';
  return `请求失败（HTTP ${status}）。`;
}

function buildUrl(path, query) {
  const url = API_PREFIX + String(path).replace(/^\/+/, '');
  if (!query) return url;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') continue;
    params.set(key, String(value));
  }
  const search = params.toString();
  return search ? `${url}?${search}` : url;
}

/**
 * 发起一次 JSON 请求。
 * @param {string} path 相对 /api/ 的路径，可带查询串
 * @param {{method?: string, body?: any, query?: object, timeout?: number}} options
 */
async function request(path, { method = 'GET', body, query, timeout = DEFAULT_TIMEOUT_MS } = {}) {
  const url = buildUrl(path, query);
  const init = { method, headers: { Accept: 'application/json' } };
  // 状态类接口不缓存，避免队列与历史读到旧数据。
  if (method === 'GET') init.cache = 'no-store';
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json; charset=utf-8';
    init.body = JSON.stringify(body);
  }

  // 用 AbortController 处理超时，避免界面一直卡在“加载中”。
  const controller = timeout > 0 ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeout) : null;
  if (controller) init.signal = controller.signal;

  let response;
  try {
    response = await fetch(url, init);
    if (response.status === 204) return {};
  } catch (error) {
    if (error && error.name === 'AbortError') {
      throw new ApiError('请求超时，请稍后重试。', { code: 'TIMEOUT', cause: error });
    }
    throw new ApiError('无法连接本地服务，请确认 YTDL 正在运行。', {
      code: 'NETWORK_ERROR',
      cause: error,
    });
  } finally {
    if (timer) clearTimeout(timer);
  }

  const text = await response.text().catch(() => '');
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }

  if (!response.ok) {
    throw new ApiError(data?.error || fallbackMessage(response.status), {
      code: data?.code || `HTTP_${response.status}`,
      status: response.status,
    });
  }
  // 个别 DELETE 接口可能返回空响应体，按成功处理。
  if (data === null && text === '') return {};
  if (data === null) {
    throw new ApiError('服务返回的数据格式无法解析。', {
      code: 'BAD_RESPONSE',
      status: response.status,
    });
  }
  return data;
}

/* ------------------------------------------------------------------ */
/* 健康检查与环境                                                      */
/* ------------------------------------------------------------------ */

export function getHealth() {
  return request('health');
}

export function upgradeEnv() {
  // 升级会联网下载 yt-dlp，给更宽的超时。
  return request('env/upgrade', { method: 'POST', timeout: 180_000 });
}

/* ------------------------------------------------------------------ */
/* 解析与任务                                                          */
/* ------------------------------------------------------------------ */

/**
 * 解析 URL。兼容三种入参：字符串（单链接）、字符串数组（批量）、原始对象。
 */
export function parse(input) {
  const body = typeof input === 'string'
    ? { url: input }
    : Array.isArray(input)
      ? { urls: input }
      : (input || {});
  return request('parse', { method: 'POST', body, timeout: 120_000 });
}

export function getTasks(status = '') {
  return request('tasks', { query: status ? { status } : undefined });
}

export function createTasks(items) {
  const list = Array.isArray(items) ? items : [items];
  return request('tasks', { method: 'POST', body: { items: list } });
}

export function pauseTask(taskId) {
  return request(`tasks/${encodeURIComponent(taskId)}/pause`, { method: 'POST' });
}

export function resumeTask(taskId) {
  return request(`tasks/${encodeURIComponent(taskId)}/resume`, { method: 'POST' });
}

export function cancelTask(taskId) {
  return request(`tasks/${encodeURIComponent(taskId)}/cancel`, { method: 'POST' });
}

export function retryTask(taskId) {
  return request(`tasks/${encodeURIComponent(taskId)}/retry`, { method: 'POST' });
}

export function deleteTask(taskId) {
  return request(`tasks/${encodeURIComponent(taskId)}`, { method: 'DELETE' });
}

export function getTaskLogs(taskId, limit) {
  return request(`tasks/${encodeURIComponent(taskId)}/logs`, { query: { limit } });
}

/* ------------------------------------------------------------------ */
/* 队列控制                                                            */
/* ------------------------------------------------------------------ */

export function pauseAll() {
  return request('queue/pause-all', { method: 'POST' });
}

export function resumeAll() {
  return request('queue/resume-all', { method: 'POST' });
}

export function clearFinished() {
  return request('queue/clear-finished', { method: 'POST' });
}

export function setConcurrency(concurrency) {
  const value = Number(concurrency);
  if (!Number.isInteger(value) || value < 1 || value > 8) {
    return Promise.reject(new ApiError('并发数必须是 1 到 8 之间的整数。', { code: 'BAD_CONCURRENCY' }));
  }
  return request('queue/concurrency', { method: 'POST', body: { concurrency: value } });
}

/* ------------------------------------------------------------------ */
/* 预设与模板                                                          */
/* ------------------------------------------------------------------ */

export function getPresets() {
  return request('presets');
}

export function savePreset(preset) {
  return request('presets', { method: 'POST', body: preset });
}

export function deletePreset(presetId) {
  return request(`presets/${encodeURIComponent(presetId)}`, { method: 'DELETE' });
}

export function previewTemplate(template) {
  return request('templates/preview', { method: 'POST', body: { template } });
}

/* ------------------------------------------------------------------ */
/* 历史与本地文件                                                      */
/* ------------------------------------------------------------------ */

export function getHistory(query = {}) {
  // 兼容直接传搜索词：getHistory('关键词')。
  const options = typeof query === 'string' ? { q: query } : (query || {});
  return request('history', {
    query: {
      q: options.q,
      media_type: options.media_type,
      limit: options.limit ?? 100,
      offset: options.offset ?? 0,
    },
  });
}

export function deleteHistory(historyId, deleteFile = false) {
  return request(`history/${encodeURIComponent(historyId)}`, {
    method: 'DELETE',
    query: deleteFile ? { delete_file: 1 } : undefined,
  });
}

export function openFile(historyId) {
  return request(`files/${encodeURIComponent(historyId)}/open`, { method: 'POST' });
}

/** 音视频预览地址，可直接作为 <video>/<audio> 的 src（服务端支持 Range）。 */
export function previewFileUrl(historyId) {
  return `${API_PREFIX}files/${encodeURIComponent(historyId)}/preview`;
}

// previewUrl 是更短的别名，组件两种写法都可用。
export const previewUrl = previewFileUrl;

/* ------------------------------------------------------------------ */
/* 设置与 Cookie                                                       */
/* ------------------------------------------------------------------ */

export function getSettings() {
  return request('settings');
}

export function updateSettings(patch) {
  return request('settings', { method: 'PUT', body: patch || {} });
}

export function uploadCookies(content) {
  return request('cookies/upload', { method: 'POST', body: { content } });
}

export function deleteCookies() {
  return request('cookies', { method: 'DELETE' });
}

/* ------------------------------------------------------------------ */
/* 服务生命周期                                                        */
/* ------------------------------------------------------------------ */

export function shutdown() {
  // 服务端返回 {ok} 后异步关闭，响应可能先于连接断开到达。
  return request('shutdown', { method: 'POST' });
}

export const api = {
  getHealth,
  upgradeEnv,
  parse,
  getTasks,
  createTasks,
  pauseTask,
  resumeTask,
  cancelTask,
  retryTask,
  deleteTask,
  getTaskLogs,
  pauseAll,
  resumeAll,
  clearFinished,
  setConcurrency,
  getPresets,
  savePreset,
  deletePreset,
  previewTemplate,
  getHistory,
  deleteHistory,
  openFile,
  previewFileUrl,
  previewUrl,
  getSettings,
  updateSettings,
  uploadCookies,
  deleteCookies,
  shutdown,
};

export default api;
