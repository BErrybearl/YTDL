// 历史文件与设置面板：只依赖传入的 store / api，不直接访问后端实现。
// 组件自行注入少量样式，保证在 app.css 尚未覆盖这些区域时也能正常排版。

const VIDEO_CONTAINERS = ['mp4', 'mkv', 'webm'];
const AUDIO_FORMATS = ['mp3', 'm4a', 'flac', 'opus', 'wav'];
const COOKIE_MODES = ['none', 'browser', 'file'];
const COOKIE_BROWSERS = ['edge', 'chrome', 'firefox', 'brave'];
const HEIGHT_OPTIONS = ['', '2160', '1440', '1080', '720', '480'];
const AUDIO_QUALITIES = ['0', '128K', '192K', '320K'];
const HEIGHT_LABELS = { '': '最佳画质', 2160: '4K 2160p', 1440: '2K 1440p', 1080: '1080p', 720: '720p', 480: '480p' };

let uid = 0;
const nextId = prefix => `${prefix}-${++uid}`;

/** 创建 DOM 节点的轻量助手，文本一律走 textContent，避免注入。 */
function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  const props = new Set(['value', 'checked', 'disabled', 'hidden', 'selected', 'multiple', 'open']);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class' || key === 'className') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key === 'style') node.style.cssText = value;
    else if (props.has(key)) node[key] = value;
    else if (key.startsWith('on') && typeof value === 'function') {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (value === true) node.setAttribute(key, '');
    else node.setAttribute(key, String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function field(labelText, control, help) {
  if (!control.id) control.id = nextId('hs-field');
  return h('div', { class: 'hs-field' },
    h('label', { for: control.id }, labelText),
    control,
    help ? h('p', { class: 'hs-help' }, help) : null,
  );
}

function section(title, description, ...children) {
  return h('section', { class: 'hs-section' },
    h('div', { class: 'hs-section-head' },
      h('h2', {}, title),
      description ? h('p', { class: 'hs-sub' }, description) : null,
    ),
    ...children,
  );
}

function storeState(store) {
  try {
    return (store && typeof store.getState === 'function' && store.getState()) || {};
  } catch {
    return {};
  }
}

function setStore(store, patch) {
  try {
    if (store && typeof store.setState === 'function') store.setState(patch);
  } catch {
    // 状态同步失败不影响面板本身。
  }
}

function toast(message, kind = 'info') {
  if (!message) return;
  const host = document.getElementById('toast-container') || document.body;
  const node = h('div', { class: `toast toast-${kind} hs-toast`, role: 'status' }, message);
  host.append(node);
  setTimeout(() => node.remove(), 4200);
}

function errorText(error) {
  if (!error) return '操作失败';
  return error.message || String(error);
}

async function withBusy(button, busyText, task) {
  const original = button.textContent;
  button.disabled = true;
  button.textContent = busyText;
  try {
    return await task();
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

function formatBytes(value) {
  const size = Number(value);
  if (!Number.isFinite(size) || size <= 0) return '大小未知';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let index = 0;
  let current = size;
  while (current >= 1024 && index < units.length - 1) {
    current /= 1024;
    index += 1;
  }
  return `${current >= 100 || index === 0 ? Math.round(current) : current.toFixed(1)} ${units[index]}`;
}

function formatDuration(seconds) {
  const total = Number(seconds);
  if (!Number.isFinite(total) || total <= 0) return '';
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = Math.floor(total % 60);
  return hours > 0
    ? `${hours}:${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
    : `${minutes}:${String(secs).padStart(2, '0')}`;
}

function formatTime(value) {
  if (!value) return '时间未知';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  try {
    return date.toLocaleString('zh-CN', { hour12: false });
  } catch {
    return date.toISOString();
  }
}

function isAudioRecord(record) {
  const type = String(record.media_type || '').toLowerCase();
  if (type === 'audio') return true;
  if (type === 'video') return false;
  return AUDIO_FORMATS.includes(String(record.container || '').toLowerCase());
}

function fileState(record) {
  const flag = record.file_exists ?? record.exists;
  if (flag === true) return { cls: 'ok', text: '文件存在' };
  if (flag === false) return { cls: 'missing', text: '文件缺失' };
  return { cls: 'unknown', text: '状态未知' };
}

function mediaSummary(record) {
  const type = isAudioRecord(record) ? '音频' : '视频';
  const container = String(record.container || '').trim().toUpperCase();
  return container ? `${type} · ${container}` : type;
}

/* ------------------------------------------------------------------ */
/* 通用弹窗                                                           */
/* ------------------------------------------------------------------ */

function confirmDialog({ title, message, confirmText = '确定', cancelText = '取消', danger = false, checkboxLabel = '' }) {
  // 不支持 <dialog> 的老浏览器退化为原生确认框。
  const probe = document.createElement('dialog');
  if (typeof probe.showModal !== 'function') {
    if (checkboxLabel) {
      const removeFile = window.confirm(`${message}\n\n${checkboxLabel}\n确定：同时处理；取消：跳过该选项。`);
      return Promise.resolve({ confirmed: window.confirm(`再次确认：${title}？`), checked: removeFile });
    }
    return Promise.resolve({ confirmed: window.confirm(`${title}\n\n${message}`), checked: false });
  }

  return new Promise(resolve => {
    let settled = false;
    const checkbox = checkboxLabel
      ? h('input', { type: 'checkbox', id: nextId('hs-confirm-option') })
      : null;
    const done = confirmed => {
      if (settled) return;
      settled = true;
      const checked = Boolean(checkbox && checkbox.checked);
      if (dialog.open) dialog.close();
      dialog.remove();
      resolve({ confirmed, checked });
    };
    const dialog = h('dialog', { class: 'hs-dialog', 'aria-label': title },
      h('div', { class: 'hs-dialog-card' },
        h('h3', {}, title),
        h('p', {}, message),
        checkbox ? h('label', { class: 'hs-check hs-confirm-check', for: checkbox.id }, checkbox, checkboxLabel) : null,
        h('div', { class: 'hs-actions hs-dialog-actions' },
          h('button', { type: 'button', class: 'hs-btn', onclick: () => done(false) }, cancelText),
          h('button', {
            type: 'button',
            class: `hs-btn ${danger ? 'hs-btn-danger' : 'hs-btn-primary'}`,
            onclick: () => done(true),
          }, confirmText),
        ),
      ),
    );
    dialog.addEventListener('cancel', event => {
      event.preventDefault();
      done(false);
    });
    dialog.addEventListener('close', () => done(false));
    document.body.append(dialog);
    dialog.showModal();
  });
}

function ensurePreviewDialog() {
  let dialog = document.getElementById('preview-modal');
  let content = document.getElementById('preview-content');
  if (!dialog) {
    dialog = h('dialog', { id: 'preview-modal', class: 'hs-preview-dialog', 'aria-label': '媒体预览' });
    content = h('div', { id: 'preview-content', class: 'hs-preview-content' });
    dialog.append(content, h('form', { method: 'dialog' }, h('button', { class: 'hs-btn' }, '关闭预览')));
    document.body.append(dialog);
  } else if (!content) {
    content = h('div', { id: 'preview-content', class: 'hs-preview-content' });
    dialog.prepend(content);
  }
  return { dialog, content };
}

/** 打开网页预览：原生 video / audio 直接请求支持 Range 的预览接口。 */
function openPreview(record, api) {
  const isAudio = isAudioRecord(record);
  const { dialog, content } = ensurePreviewDialog();
  const source = typeof api.previewUrl === 'function'
    ? api.previewUrl(record.id)
    : `/api/files/${encodeURIComponent(record.id)}/preview`;
  const media = isAudio
    ? h('audio', { controls: true, preload: 'metadata', src: source, class: 'hs-preview-audio' })
    : h('video', { controls: true, preload: 'metadata', playsinline: true, src: source, class: 'hs-preview-video' });
  const caption = h('div', { class: 'hs-preview-caption' },
    h('strong', {}, record.title || '未命名媒体'),
    h('span', {}, `${mediaSummary(record)} · ${formatBytes(record.file_size)}`),
  );
  content.replaceChildren(media, caption);
  media.addEventListener('error', () => {
    toast('预览加载失败，本地文件可能已被移动或删除。', 'error');
  });
  dialog.addEventListener('close', () => {
    media.pause();
    media.removeAttribute('src');
    try { media.load(); } catch { /* 某些浏览器释放资源时会抛错 */ }
    content.replaceChildren();
  }, { once: true });
  if (!dialog.open) {
    try { dialog.showModal(); } catch { dialog.setAttribute('open', ''); }
  }
}

/* ------------------------------------------------------------------ */
/* 历史文件面板                                                       */
/* ------------------------------------------------------------------ */

export function mountHistoryPanel(container, store, api) {
  ensureStyles();
  const root = h('div', { class: 'ytdl-hs history-panel' });
  const searchInput = h('input', {
    type: 'search',
    class: 'hs-input hs-search',
    placeholder: '搜索标题、URL 或视频 ID',
    'aria-label': '搜索下载历史',
  });
  const typeSelect = h('select', { class: 'hs-input hs-select', 'aria-label': '按类型筛选' },
    h('option', { value: '' }, '全部类型'),
    h('option', { value: 'video' }, '视频'),
    h('option', { value: 'audio' }, '音频'),
  );
  const refreshButton = h('button', { type: 'button', class: 'hs-btn' }, '刷新');
  const countLabel = h('span', { class: 'hs-count' }, '共 0 条');
  const list = h('div', { class: 'hs-list', role: 'list' });
  const empty = h('div', { class: 'hs-empty', hidden: true });
  const moreButton = h('button', { type: 'button', class: 'hs-btn hs-more', hidden: true }, '加载更多');

  root.append(
    h('div', { class: 'hs-panel-head' },
      h('div', {},
        h('h1', { class: 'hs-title' }, '历史文件'),
        h('p', { class: 'hs-sub' }, '查看已完成下载，预览、打开目录或重新入队。'),
      ),
    ),
    h('div', { class: 'hs-toolbar' }, searchInput, typeSelect, refreshButton, countLabel),
    list,
    empty,
    moreButton,
  );
  container.replaceChildren(root);

  let query = '';
  let mediaType = '';
  let records = [];
  let total = 0;
  let loadToken = 0;
  let searchTimer = 0;
  let historyRefreshTimer = 0;

  function renderItem(record) {
    const state = fileState(record);
    const isAudio = isAudioRecord(record);
    const thumbnail = h('img', {
      src: record.thumbnail || '',
      alt: '',
      loading: 'lazy',
      referrerpolicy: 'no-referrer',
    });
    thumbnail.addEventListener('error', () => {
      thumbnail.replaceWith(h('div', { class: 'hs-thumb-fallback', 'aria-hidden': 'true' }, isAudio ? '音' : '视'));
    });
    const thumb = h('div', { class: 'hs-thumb' },
      record.thumbnail ? thumbnail : h('div', { class: 'hs-thumb-fallback', 'aria-hidden': 'true' }, isAudio ? '音' : '视'),
    );
    if (record.file_path) thumb.title = record.file_path;

    const titleNode = record.url
      ? h('a', { href: record.url, target: '_blank', rel: 'noopener noreferrer' }, record.title || '未命名媒体')
      : h('span', {}, record.title || '未命名媒体');

    const meta = h('div', { class: 'hs-meta' },
      h('span', { class: 'hs-chip' }, mediaSummary(record)),
      h('span', {}, formatBytes(record.file_size)),
      record.duration ? h('span', {}, `时长 ${formatDuration(record.duration)}`) : null,
      h('span', {}, `完成于 ${formatTime(record.completed_at)}`),
    );

    const pathRow = h('div', { class: 'hs-path' },
      h('span', { class: 'hs-path-text', title: record.file_path || '' }, record.file_path || '未记录本地路径'),
      h('span', { class: `hs-file-state ${state.cls}` }, state.text),
    );

    const actions = h('div', { class: 'hs-actions' },
      h('button', { type: 'button', class: 'hs-btn', onclick: () => handlePreview(record) }, '网页预览'),
      h('button', { type: 'button', class: 'hs-btn', onclick: event => handleOpen(event.currentTarget, record) }, '打开文件夹'),
      h('button', { type: 'button', class: 'hs-btn', onclick: event => handleRedownload(event.currentTarget, record) }, '再次下载'),
      h('button', { type: 'button', class: 'hs-btn hs-btn-danger', onclick: () => handleDelete(record) }, '删除记录'),
    );

    return h('article', { class: 'hs-item', role: 'listitem', dataset: { id: record.id } },
      thumb,
      h('div', { class: 'hs-item-main' },
        h('h3', { class: 'hs-item-title' }, titleNode),
        meta,
        pathRow,
        actions,
      ),
    );
  }

  function renderList() {
    list.replaceChildren();
    empty.hidden = records.length > 0;
    if (!records.length) {
      empty.textContent = query || mediaType ? '没有匹配的下载记录，试试调整搜索或筛选条件。' : '还没有下载历史，完成一次下载后会自动出现在这里。';
    }
    for (const record of records) list.append(renderItem(record));
    countLabel.textContent = `共 ${total} 条`;
    moreButton.hidden = records.length >= total;
  }

  function renderError(message) {
    list.replaceChildren(
      h('div', { class: 'hs-error' },
        h('span', {}, message),
        h('button', { type: 'button', class: 'hs-btn', onclick: () => loadHistory() }, '重试'),
      ),
    );
    empty.hidden = true;
    moreButton.hidden = true;
    countLabel.textContent = '加载失败';
  }

  async function loadHistory(append = false) {
    if (typeof api.getHistory !== 'function') {
      renderError('当前接口不可用：缺少历史记录接口。');
      return;
    }
    const token = ++loadToken;
    const offset = append ? records.length : 0;
    if (!append) {
      list.replaceChildren(h('div', { class: 'hs-loading' }, '正在加载历史记录…'));
      countLabel.textContent = '加载中…';
    } else {
      moreButton.disabled = true;
      moreButton.textContent = '加载中…';
    }
    try {
      const data = await api.getHistory({
        q: query,
        media_type: mediaType,
        limit: 60,
        offset,
      });
      if (token !== loadToken) return;
      const items = Array.isArray(data?.items) ? data.items : [];
      records = append ? [...records, ...items] : items;
      total = Number.isFinite(Number(data?.total)) ? Number(data.total) : records.length;
      renderList();
    } catch (error) {
      if (token !== loadToken) return;
      renderError(`历史记录加载失败：${errorText(error)}`);
    } finally {
      if (token === loadToken) {
        moreButton.disabled = false;
        moreButton.textContent = '加载更多';
      }
    }
  }

  function handlePreview(record) {
    const state = fileState(record);
    if (state.cls === 'missing') {
      toast('本地文件不存在，无法预览。可先尝试打开文件夹确认。', 'warning');
      return;
    }
    openPreview(record, api);
  }

  async function handleOpen(button, record) {
    if (typeof api.openFile !== 'function') {
      toast('当前接口不可用：缺少打开文件夹接口。', 'error');
      return;
    }
    const state = fileState(record);
    if (state.cls === 'missing') {
      toast('本地文件不存在，无法打开所在文件夹。', 'warning');
      return;
    }
    try {
      await withBusy(button, '打开中…', async () => {
        const data = await api.openFile(record.id);
        if (data && data.ok === false) throw new Error(data.message || '打开文件夹失败');
        toast(data?.message || '已请求在资源管理器中打开文件。', 'success');
      });
    } catch (error) {
      toast(`打开文件夹失败：${errorText(error)}`, 'error');
    }
  }

  async function handleRedownload(button, record) {
    if (typeof api.createTasks !== 'function') {
      toast('当前接口不可用：缺少下载接口。', 'error');
      return;
    }
    if (!record.url) {
      toast('该记录缺少原始链接，无法再次下载。', 'warning');
      return;
    }
    const isAudio = isAudioRecord(record);
    const container = String(record.container || '').toLowerCase();
    const options = {
      mode: isAudio ? 'audio' : 'video',
      container: isAudio ? 'mp4' : (VIDEO_CONTAINERS.includes(container) ? container : 'mp4'),
      audio_format: isAudio && AUDIO_FORMATS.includes(container) ? container : 'mp3',
    };
    const item = {
      url: record.url,
      title: record.title || '',
      thumbnail: record.thumbnail || '',
      extractor: record.extractor || 'youtube',
      video_id: record.video_id || '',
      duration: record.duration ?? null,
      options,
      allow_duplicate: true,
    };
    try {
      await withBusy(button, '提交中…', async () => {
        const data = await api.createTasks([item]);
        const created = Array.isArray(data?.created) ? data.created.length : 0;
        const duplicates = Array.isArray(data?.duplicates) ? data.duplicates.length : 0;
        if (created > 0) toast(`已重新加入下载队列（${created} 个任务）。`, 'success');
        else if (duplicates > 0) toast('该媒体已存在下载记录，未重复创建任务。', 'info');
        else toast('下载请求已提交。', 'success');
      });
    } catch (error) {
      toast(`再次下载失败：${errorText(error)}`, 'error');
    }
  }

  async function handleDelete(record) {
    if (typeof api.deleteHistory !== 'function') {
      toast('当前接口不可用：缺少删除历史接口。', 'error');
      return;
    }
    const { confirmed, checked } = await confirmDialog({
      title: '删除历史记录',
      message: `确定删除「${record.title || record.id}」的记录吗？`,
      confirmText: '删除',
      danger: true,
      checkboxLabel: '同时删除本地文件（不可恢复）',
    });
    if (!confirmed) return;
    try {
      const data = await api.deleteHistory(record.id, checked);
      const deletedFile = Boolean(data?.file_deleted);
      if (checked && !deletedFile) {
        toast('记录已删除，但本地文件未能删除（可能不存在或不在允许目录）。', 'warning');
      } else if (checked) {
        toast('记录与本地文件已删除。', 'success');
      } else {
        toast('记录已删除，本地文件保留。', 'success');
      }
      await loadHistory();
    } catch (error) {
      toast(`删除失败：${errorText(error)}`, 'error');
    }
  }

  searchInput.addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => {
      query = searchInput.value.trim();
      loadHistory();
    }, 300);
  });
  searchInput.addEventListener('keydown', event => {
    if (event.key !== 'Enter') return;
    clearTimeout(searchTimer);
    query = searchInput.value.trim();
    loadHistory();
  });
  typeSelect.addEventListener('change', () => {
    mediaType = typeSelect.value;
    loadHistory();
  });
  refreshButton.addEventListener('click', () => {
    withBusy(refreshButton, '刷新中…', () => loadHistory()).catch(() => {});
  });
  moreButton.addEventListener('click', () => loadHistory(true));

  // SSE 推送 history_added 后，store 中的历史引用会变化，按当前筛选条件轻量刷新。
  let unsubscribe = () => {};
  if (store && typeof store.subscribe === 'function') {
    unsubscribe = store.subscribe((state, previous) => {
      if (!previous || state.history === previous.history) return;
      clearTimeout(historyRefreshTimer);
      historyRefreshTimer = window.setTimeout(() => loadHistory(), 300);
    });
  }

  loadHistory();

  return () => {
    clearTimeout(searchTimer);
    clearTimeout(historyRefreshTimer);
    unsubscribe();
    container.replaceChildren();
  };
}

/* ------------------------------------------------------------------ */
/* 设置面板                                                           */
/* ------------------------------------------------------------------ */

export function mountSettingsPanel(container, store, api) {
  ensureStyles();
  const root = h('div', { class: 'ytdl-hs settings-panel' });
  container.replaceChildren(root);

  const cached = storeState(store);
  let config = cached.config || {};
  let presets = Array.isArray(cached.presets) ? cached.presets : [];
  let cookiesExist = Boolean(cached.cookies_file_exists);
  let editingPresetId = '';
  let presetsLoaded = Array.isArray(cached.presets) && cached.presets.length > 0;
  let templateTimer = 0;

  /* ------------------------------ 基础与网络 ------------------------------ */
  const downloadDir = h('input', { type: 'text', class: 'hs-input', placeholder: '例如 D:\\媒体库\\YTDL', value: config.download_dir || '' });
  const concurrency = h('input', { type: 'number', class: 'hs-input', min: '1', max: '8', step: '1', value: String(config.concurrency || 3) });
  const autoDedup = h('input', { type: 'checkbox' });
  autoDedup.checked = config.auto_dedup !== false;
  const templateInput = h('input', { type: 'text', class: 'hs-input', placeholder: '%(title)s [%(id)s].%(ext)s', value: config.output_template || '' });
  const templateStatus = h('p', { class: 'hs-status', hidden: true });
  const proxyInput = h('input', { type: 'text', class: 'hs-input', placeholder: 'http://127.0.0.1:7890 或 socks5://127.0.0.1:1080', value: config.proxy || '' });
  const youtubeClientOptions = [
    ['default', '默认自动（推荐，搭配 Cookie 最稳）'],
    ['android_vr', 'Android VR（免 Cookie 备选）'],
    ['tv', 'TV 客户端（免 Cookie 备选）'],
    ['ios', 'iOS 客户端'],
    ['mweb', '移动网页（mweb）'],
    ['web_safari', 'Safari 网页（web_safari）'],
    ['web_embedded', '嵌入式网页（web_embedded）'],
  ];
  const youtubeClientSelect = h('select', { class: 'hs-input hs-select' },
    ...youtubeClientOptions.map(([val, label]) => h('option', { value: val }, label)),
  );
  youtubeClientSelect.value = youtubeClientOptions.some(([val]) => val === config.youtube_client)
    ? config.youtube_client
    : 'default';
  const extraArgs = h('input', { type: 'text', class: 'hs-input', placeholder: '例如 --limit-rate 5M', value: config.default_extra_args || '' });
  const saveBasic = h('button', { type: 'button', class: 'hs-btn hs-btn-primary' }, '保存基础设置');

  const basicSection = section('基础与网络', '这些值会作为新任务的默认配置。',
    h('div', { class: 'hs-grid' },
      field('默认下载目录', downloadDir, '支持中文与空格路径，任务完成后的文件保存到这里。'),
      field('默认并发数', concurrency, '可填 1–8，下载进行中也可在队列页临时调整。'),
      field('HTTP / SOCKS 代理地址', proxyInput, '留空表示直连；支持 http://、https://、socks5://、socks5h://。'),
      field('YouTube 客户端模式', youtubeClientSelect, '遇到防机器人验证时可尝试切换客户端，或配合下方 Cookie 认证。'),
      field('默认自定义 CLI 参数', extraArgs, '会追加到 yt-dlp 命令，禁止使用危险参数。'),
    ),
    h('label', { class: 'hs-check' }, autoDedup, '自动去重：同一媒体的已完成记录存在时提示或跳过'),
    field('默认命名模板', templateInput, '支持 yt-dlp 输出模板占位符，例如 %(title)s [%(id)s].%(ext)s。'),
    templateStatus,
    h('div', { class: 'hs-actions' }, saveBasic),
  );

  /* ------------------------------ Cookie 认证 ------------------------------ */
  const cookieModeName = nextId('hs-cookie-mode');
  const cookieRadios = {};
  const cookieBrowser = h('select', { class: 'hs-input hs-select' },
    ...COOKIE_BROWSERS.map(name => h('option', { value: name }, name)),
  );
  cookieBrowser.value = COOKIE_BROWSERS.includes(config.cookie_browser) ? config.cookie_browser : 'edge';

  const cookiesTextarea = h('textarea', {
    class: 'hs-input hs-textarea',
    rows: '6',
    placeholder: '粘贴 Netscape 格式的 cookies.txt 内容…',
  });
  const cookiesFileInput = h('input', { type: 'file', class: 'hs-file-input', accept: '.txt,text/plain' });
  const cookiesStatus = h('span', { class: 'hs-chip hs-cookie-state' }, '未上传 cookies.txt');
  const uploadCookiesBtn = h('button', { type: 'button', class: 'hs-btn hs-btn-primary' }, '上传并保存 cookies.txt');
  const clearCookiesBtn = h('button', { type: 'button', class: 'hs-btn' }, '清除 cookies.txt');
  const saveCookiesBtn = h('button', { type: 'button', class: 'hs-btn hs-btn-primary' }, '保存 Cookie 设置');
  const cookieFileArea = h('div', { class: 'hs-cookie-file' });

  for (const mode of COOKIE_MODES) {
    const input = h('input', { type: 'radio', name: cookieModeName, value: mode });
    input.checked = (config.cookie_mode || 'none') === mode;
    cookieRadios[mode] = input;
  }
  const cookieRadioRow = h('div', { class: 'hs-radio-row' },
    h('label', { class: 'hs-radio' }, cookieRadios.none, '不使用 Cookie'),
    h('label', { class: 'hs-radio' }, cookieRadios.browser, '读取浏览器 Cookie'),
    h('label', { class: 'hs-radio' }, cookieRadios.file, '使用 cookies.txt'),
  );

  function selectedCookieMode() {
    return COOKIE_MODES.find(mode => cookieRadios[mode].checked) || 'none';
  }

  function syncCookieUI() {
    const mode = selectedCookieMode();
    cookieBrowser.disabled = mode !== 'browser';
    cookieFileArea.hidden = mode !== 'file';
    cookiesStatus.textContent = cookiesExist ? '已上传 cookies.txt' : '未上传 cookies.txt';
    cookiesStatus.classList.toggle('ok', cookiesExist);
    cookiesStatus.classList.toggle('warn', !cookiesExist);
    clearCookiesBtn.disabled = !cookiesExist;
  }

  for (const mode of COOKIE_MODES) {
    cookieRadios[mode].addEventListener('change', syncCookieUI);
  }

  cookieFileArea.append(
    h('div', { class: 'hs-cookie-status-row' }, cookiesStatus),
    field('从文件导入', cookiesFileInput, '仅读取文本内容用于上传，不会写入仓库。'),
    field('cookies.txt 内容', cookiesTextarea, '也可以直接粘贴 Netscape 格式的 Cookie 文本。'),
    h('div', { class: 'hs-actions' }, uploadCookiesBtn, clearCookiesBtn),
  );

  const cookieSection = section('Cookie 认证', '部分视频需要登录 Cookie，可按需选择浏览器读取或上传文件。',
    cookieRadioRow,
    h('div', { class: 'hs-grid' },
      field('浏览器', cookieBrowser, '选择已登录目标网站的浏览器，读取时请关闭浏览器再试。'),
    ),
    cookieFileArea,
    h('div', { class: 'hs-actions' }, saveCookiesBtn),
  );

  /* ------------------------------ 预设管理 ------------------------------ */
  const presetList = h('div', { class: 'hs-preset-list' });
  const presetEditorHost = h('div', { class: 'hs-preset-editor-host' });
  const newPresetBtn = h('button', { type: 'button', class: 'hs-btn hs-btn-primary' }, '新建自定义预设');

  const presetForm = h('form', { class: 'hs-preset-form', hidden: true });
  const presetFormTitle = h('h3', {}, '新建自定义预设');
  const presetError = h('p', { class: 'hs-status error', hidden: true });
  const presetName = h('input', { type: 'text', class: 'hs-input', required: true, placeholder: '例如 我的 1080p 精简版' });
  const presetDescription = h('input', { type: 'text', class: 'hs-input', placeholder: '一句话说明该预设的用途' });
  const presetMode = h('select', { class: 'hs-input hs-select' },
    h('option', { value: 'video' }, '视频'),
    h('option', { value: 'audio' }, '音频'),
  );
  const presetFormat = h('select', { class: 'hs-input hs-select' });
  const presetHeight = h('select', { class: 'hs-input hs-select' },
    ...HEIGHT_OPTIONS.map(value => h('option', { value }, HEIGHT_LABELS[value] || value)),
  );
  const presetQuality = h('select', { class: 'hs-input hs-select' },
    ...AUDIO_QUALITIES.map(value => h('option', { value }, value === '0' ? '最佳音质' : value)),
  );
  const presetSubtitles = h('input', { type: 'checkbox' });
  const presetThumbnail = h('input', { type: 'checkbox' });
  const presetMetadata = h('input', { type: 'checkbox' });
  const presetChapters = h('input', { type: 'checkbox' });
  const presetTemplate = h('input', { type: 'text', class: 'hs-input', placeholder: '%(title)s [%(id)s].%(ext)s' });
  const presetExtra = h('input', { type: 'text', class: 'hs-input', placeholder: '例如 --limit-rate 5M' });
  const presetSubmit = h('button', { type: 'submit', class: 'hs-btn hs-btn-primary' }, '保存预设');
  const presetCancel = h('button', { type: 'button', class: 'hs-btn' }, '取消');
  const heightField = field('最高分辨率', presetHeight);
  const qualityField = field('音频质量', presetQuality);

  function fillPresetFormats(preferred) {
    const audio = presetMode.value === 'audio';
    const values = audio ? AUDIO_FORMATS : VIDEO_CONTAINERS;
    presetFormat.replaceChildren(...values.map(value => h('option', { value }, value.toUpperCase())));
    presetFormat.value = values.includes(preferred) ? preferred : values[0];
  }

  function syncPresetMode() {
    const audio = presetMode.value === 'audio';
    heightField.hidden = audio;
    qualityField.hidden = !audio;
    fillPresetFormats(audio ? 'mp3' : 'mp4');
  }
  presetMode.addEventListener('change', syncPresetMode);

  function resetPresetForm() {
    editingPresetId = '';
    presetFormTitle.textContent = '新建自定义预设';
    presetSubmit.textContent = '保存预设';
    presetName.value = '';
    presetDescription.value = '';
    presetMode.value = 'video';
    presetHeight.value = '1080';
    presetQuality.value = '0';
    presetSubtitles.checked = true;
    presetThumbnail.checked = true;
    presetMetadata.checked = true;
    presetChapters.checked = true;
    presetTemplate.value = '';
    presetExtra.value = '';
    presetError.hidden = true;
    syncPresetMode();
  }

  function openPresetForm(preset = null) {
    resetPresetForm();
    if (preset) {
      editingPresetId = preset.id;
      const options = preset.options || {};
      presetFormTitle.textContent = `编辑预设：${preset.name || preset.id}`;
      presetSubmit.textContent = '更新预设';
      presetName.value = preset.name || '';
      presetDescription.value = preset.description || '';
      presetMode.value = options.mode === 'audio' ? 'audio' : 'video';
      syncPresetMode();
      const preferred = presetMode.value === 'audio' ? options.audio_format : options.container;
      if (preferred) presetFormat.value = preferred;
      presetHeight.value = options.max_height === null || options.max_height === undefined ? '' : String(options.max_height);
      presetQuality.value = options.audio_quality || '0';
      const subtitles = Boolean(options.subtitles || options.embed_subtitles);
      presetSubtitles.checked = subtitles;
      presetThumbnail.checked = options.embed_thumbnail !== false;
      presetMetadata.checked = options.embed_metadata !== false;
      presetChapters.checked = options.embed_chapters !== false;
      presetTemplate.value = options.output_template || '';
      presetExtra.value = options.extra_args || '';
    }
    presetForm.hidden = false;
    presetName.focus();
  }

  function closePresetForm() {
    presetForm.hidden = true;
    resetPresetForm();
  }

  presetCancel.addEventListener('click', closePresetForm);
  newPresetBtn.addEventListener('click', () => openPresetForm());

  function presetMetaText(preset) {
    const options = preset.options || {};
    const audio = options.mode === 'audio';
    if (audio) {
      const format = String(options.audio_format || 'mp3').toUpperCase();
      const quality = options.audio_quality === '0' || !options.audio_quality ? '最佳音质' : options.audio_quality;
      return `音频 · ${format} · ${quality}`;
    }
    const container = String(options.container || 'mp4').toUpperCase();
    const height = options.max_height ? `${options.max_height}p` : '最佳画质';
    return `视频 · ${container} · 最高 ${height}`;
  }

  function renderPresets() {
    presetList.replaceChildren();
    if (!presetsLoaded && presets.length === 0) {
      presetList.append(h('p', { class: 'hs-help' }, '正在加载预设…'));
      return;
    }
    const builtin = presets.filter(preset => preset.builtin);
    const custom = presets.filter(preset => !preset.builtin);

    presetList.append(h('h3', { class: 'hs-subhead' }, `内置预设（${builtin.length}）`));
    if (!builtin.length) {
      presetList.append(h('p', { class: 'hs-help' }, '未获取到内置预设。'));
    } else {
      presetList.append(h('div', { class: 'hs-preset-row' }, ...builtin.map(preset =>
        h('div', { class: 'hs-preset-card builtin' },
          h('div', { class: 'hs-preset-head' },
            h('strong', {}, preset.name || preset.id),
            h('span', { class: 'hs-badge' }, '内置 · 只读'),
          ),
          h('p', { class: 'hs-preset-desc' }, preset.description || ''),
          h('div', { class: 'hs-preset-meta' }, presetMetaText(preset)),
        ),
      )));
    }

    presetList.append(h('h3', { class: 'hs-subhead' }, `自定义预设（${custom.length}）`));
    if (!custom.length) {
      presetList.append(h('p', { class: 'hs-help' }, '还没有自定义预设，点击“新建自定义预设”创建一个。'));
    } else {
      presetList.append(h('div', { class: 'hs-preset-row' }, ...custom.map(preset =>
        h('div', { class: 'hs-preset-card' },
          h('div', { class: 'hs-preset-head' },
            h('strong', {}, preset.name || preset.id),
            h('span', { class: 'hs-badge custom' }, '自定义'),
          ),
          h('p', { class: 'hs-preset-desc' }, preset.description || ''),
          h('div', { class: 'hs-preset-meta' }, presetMetaText(preset)),
          h('div', { class: 'hs-actions' },
            h('button', { type: 'button', class: 'hs-btn', onclick: () => openPresetForm(preset) }, '编辑'),
            h('button', { type: 'button', class: 'hs-btn hs-btn-danger', onclick: button => handleDeletePreset(button.currentTarget, preset) }, '删除'),
          ),
        ),
      )));
    }
  }

  async function loadPresets() {
    if (typeof api.getPresets !== 'function') {
      presetsLoaded = true;
      renderPresets();
      return;
    }
    try {
      const data = await api.getPresets();
      presets = Array.isArray(data?.presets) ? data.presets : [];
      presetsLoaded = true;
      renderPresets();
      setStore(store, { presets });
    } catch (error) {
      presetsLoaded = true;
      presetList.replaceChildren(h('p', { class: 'hs-error' }, `预设加载失败：${errorText(error)}`));
    }
  }

  async function handleDeletePreset(button, preset) {
    if (typeof api.deletePreset !== 'function') {
      toast('当前接口不可用：缺少删除预设接口。', 'error');
      return;
    }
    const { confirmed } = await confirmDialog({
      title: '删除自定义预设',
      message: `确定删除「${preset.name || preset.id}」吗？内置预设不受影响。`,
      confirmText: '删除',
      danger: true,
    });
    if (!confirmed) return;
    try {
      await withBusy(button, '删除中…', async () => {
        await api.deletePreset(preset.id);
        toast('自定义预设已删除。', 'success');
        if (editingPresetId === preset.id) closePresetForm();
        await loadPresets();
      });
    } catch (error) {
      toast(`删除预设失败：${errorText(error)}`, 'error');
    }
  }

  presetForm.addEventListener('submit', async event => {
    event.preventDefault();
    presetError.hidden = true;
    if (typeof api.savePreset !== 'function') {
      presetError.textContent = '当前接口不可用：缺少保存预设接口。';
      presetError.hidden = false;
      return;
    }
    const name = presetName.value.trim();
    if (!name) {
      presetError.textContent = '预设名称不能为空。';
      presetError.hidden = false;
      presetName.focus();
      return;
    }
    const mode = presetMode.value === 'audio' ? 'audio' : 'video';
    const template = presetTemplate.value.trim();
    if (template && typeof api.previewTemplate === 'function') {
      try {
        const preview = await api.previewTemplate(template);
        if (preview && preview.valid === false) {
          presetError.textContent = preview.message || '输出模板不合法。';
          presetError.hidden = false;
          return;
        }
      } catch (error) {
        presetError.textContent = `输出模板校验失败：${errorText(error)}`;
        presetError.hidden = false;
        return;
      }
    }
    const heightValue = presetHeight.value;
    const options = {
      mode,
      container: mode === 'video' ? presetFormat.value : 'mp4',
      max_height: mode === 'video' ? (heightValue === '' ? null : Number(heightValue)) : null,
      audio_format: mode === 'audio' ? presetFormat.value : 'mp3',
      audio_quality: mode === 'audio' ? presetQuality.value : '0',
      subtitles: mode === 'video' && presetSubtitles.checked,
      embed_subtitles: mode === 'video' && presetSubtitles.checked,
      embed_thumbnail: presetThumbnail.checked,
      embed_metadata: presetMetadata.checked,
      embed_chapters: presetChapters.checked,
      output_template: template || null,
      extra_args: presetExtra.value.trim(),
    };
    const payload = {
      name,
      description: presetDescription.value.trim(),
      builtin: false,
      options,
    };
    if (editingPresetId) payload.id = editingPresetId;
    try {
      await withBusy(presetSubmit, '保存中…', async () => {
        await api.savePreset(payload);
        toast(editingPresetId ? '自定义预设已更新。' : '自定义预设已创建。', 'success');
        closePresetForm();
        await loadPresets();
      });
    } catch (error) {
      presetError.textContent = `保存预设失败：${errorText(error)}`;
      presetError.hidden = false;
    }
  });

  presetForm.append(
    presetFormTitle,
    presetError,
    h('div', { class: 'hs-grid' },
      field('名称', presetName),
      field('描述', presetDescription),
      field('模式', presetMode),
      field('容器 / 音频格式', presetFormat),
      heightField,
      qualityField,
    ),
    h('div', { class: 'hs-checks' },
      h('label', { class: 'hs-check' }, presetSubtitles, '下载并嵌入字幕（仅视频）'),
      h('label', { class: 'hs-check' }, presetThumbnail, '嵌入封面'),
      h('label', { class: 'hs-check' }, presetMetadata, '嵌入元数据'),
      h('label', { class: 'hs-check' }, presetChapters, '嵌入章节'),
    ),
    h('div', { class: 'hs-grid' },
      field('命名模板（可选）', presetTemplate),
      field('额外 CLI 参数（可选）', presetExtra),
    ),
    h('div', { class: 'hs-actions' }, presetSubmit, presetCancel),
  );
  presetEditorHost.append(presetForm);

  const presetSection = section('下载预设管理', '内置预设只读，可在此基础上创建自己的常用组合。',
    h('div', { class: 'hs-actions' }, newPresetBtn),
    presetList,
    presetEditorHost,
  );

  /* ------------------------------ 环境体检 ------------------------------ */
  const envGrid = h('div', { class: 'hs-env-grid' });
  const envWarnings = h('div', { class: 'hs-warning-list' });
  const envVerdict = h('p', { class: 'hs-env-verdict' }, '正在读取环境信息…');
  const refreshEnvBtn = h('button', { type: 'button', class: 'hs-btn' }, '重新检测');
  const upgradeBtn = h('button', { type: 'button', class: 'hs-btn hs-btn-primary' }, '一键升级 yt-dlp');

  function envVersion(found, version) {
    if (!found) return '未找到';
    return version ? String(version) : '已安装';
  }

  function renderEnv(env) {
    envGrid.replaceChildren();
    envWarnings.replaceChildren();
    if (!env) {
      envVerdict.textContent = '未获取到环境信息。';
      envVerdict.className = 'hs-env-verdict warn';
      return;
    }
    const rows = [
      {
        label: 'Python',
        ok: Boolean(env.python_version),
        value: env.python_version || '未知',
        path: '',
      },
      {
        label: 'yt-dlp',
        ok: Boolean(env.yt_dlp_found),
        value: envVersion(env.yt_dlp_found, env.yt_dlp_version),
        path: env.yt_dlp_path || '',
      },
      {
        label: 'FFmpeg',
        ok: Boolean(env.ffmpeg_found),
        value: envVersion(env.ffmpeg_found),
        path: env.ffmpeg_path || '',
      },
      {
        label: 'FFprobe',
        ok: Boolean(env.ffprobe_found),
        value: envVersion(env.ffprobe_found),
        path: env.ffprobe_path || '',
      },
      {
        label: 'JS 运行时',
        ok: Boolean(env.js_runtime),
        value: env.js_runtime
          ? `${env.js_runtime}${env.js_runtime_version ? ` · ${env.js_runtime_version}` : ''}`
          : '未找到',
        path: env.js_runtime_path || '',
      },
    ];
    for (const row of rows) {
      envGrid.append(h('div', { class: 'hs-env-row' },
        h('span', { class: 'hs-env-label' }, row.label),
        h('span', { class: `hs-env-version ${row.ok ? 'ok' : 'warn'}` }, row.value),
        h('code', { class: 'hs-env-path', title: row.path || '' }, row.path || '—'),
      ));
    }

    const warnings = Array.isArray(env.warnings) ? env.warnings : [];
    if (warnings.length) {
      envWarnings.append(h('h3', { class: 'hs-subhead' }, '需要注意'));
      for (const warning of warnings) {
        envWarnings.append(h('p', { class: 'hs-warning' }, `⚠ ${warning}`));
      }
    }

    const ready = Boolean(env.yt_dlp_found && env.ffmpeg_found);
    envVerdict.textContent = ready
      ? (warnings.length ? '基础环境就绪，但仍有一些提示需要留意。' : '基础环境就绪。')
      : '环境不完整：请先安装缺失的 yt-dlp 或 FFmpeg。';
    envVerdict.className = `hs-env-verdict ${ready && !warnings.length ? 'ok' : 'warn'}`;
  }

  async function loadEnv() {
    if (typeof api.getHealth !== 'function') {
      envVerdict.textContent = '当前接口不可用：缺少健康检查接口。';
      envVerdict.className = 'hs-env-verdict warn';
      return false;
    }
    try {
      const health = await api.getHealth();
      renderEnv(health?.env);
      setStore(store, { health });
      return true;
    } catch (error) {
      envVerdict.textContent = `环境检测失败：${errorText(error)}`;
      envVerdict.className = 'hs-env-verdict warn';
      return false;
    }
  }

  refreshEnvBtn.addEventListener('click', () => {
    withBusy(refreshEnvBtn, '检测中…', async () => {
      const ok = await loadEnv();
      toast(ok ? '环境检测已完成。' : '环境检测失败，请稍后重试。', ok ? 'success' : 'error');
    }).catch(error => toast(`环境检测失败：${errorText(error)}`, 'error'));
  });

  upgradeBtn.addEventListener('click', () => {
    if (typeof api.upgradeEnv !== 'function') {
      toast('当前接口不可用：缺少升级接口。', 'error');
      return;
    }
    withBusy(upgradeBtn, '升级中…', async () => {
      const data = await api.upgradeEnv();
      if (data?.env) {
        renderEnv(data.env);
        const current = storeState(store).health || {};
        setStore(store, { health: { ...current, env: data.env } });
      }
      toast(data?.message || (data?.ok === false ? 'yt-dlp 升级失败。' : 'yt-dlp 已升级。'), data?.ok === false ? 'error' : 'success');
    }).catch(error => toast(`yt-dlp 升级失败：${errorText(error)}`, 'error'));
  });

  const envSection = section('环境体检', '检查下载链路依赖是否齐全，缺失项会直接影响下载与合并。',
    envVerdict,
    envGrid,
    envWarnings,
    h('div', { class: 'hs-actions' }, refreshEnvBtn, upgradeBtn),
  );

  root.append(basicSection, cookieSection, presetSection, envSection);

  /* ------------------------------ 配置加载与保存 ------------------------------ */
  function applyConfig(next) {
    config = next || {};
    downloadDir.value = config.download_dir || '';
    concurrency.value = String(config.concurrency || 3);
    autoDedup.checked = config.auto_dedup !== false;
    templateInput.value = config.output_template || '';
    proxyInput.value = config.proxy || '';
    youtubeClientSelect.value = youtubeClientOptions.some(([val]) => val === config.youtube_client)
      ? config.youtube_client
      : 'default';
    extraArgs.value = config.default_extra_args || '';
    cookieBrowser.value = COOKIE_BROWSERS.includes(config.cookie_browser) ? config.cookie_browser : 'edge';
    const mode = COOKIE_MODES.includes(config.cookie_mode) ? config.cookie_mode : 'none';
    for (const key of COOKIE_MODES) cookieRadios[key].checked = key === mode;
    syncCookieUI();
  }

  async function loadSettings() {
    if (typeof api.getSettings !== 'function') return;
    try {
      const data = await api.getSettings();
      applyConfig(data?.config);
      cookiesExist = Boolean(data?.cookies_file_exists);
      syncCookieUI();
      const patch = { cookies_file_exists: cookiesExist };
      if (data?.config) patch.config = data.config;
      setStore(store, patch);
    } catch (error) {
      toast(`设置加载失败：${errorText(error)}`, 'error');
    }
  }

  async function requestTemplatePreview() {
    if (typeof api.previewTemplate !== 'function') return;
    const template = templateInput.value.trim();
    if (!template) {
      templateStatus.hidden = true;
      return;
    }
    try {
      const data = await api.previewTemplate(template);
      templateStatus.hidden = false;
      templateStatus.className = `hs-status ${data?.valid ? 'ok' : 'error'}`;
      templateStatus.textContent = data?.valid
        ? `模板有效 · 预览：${data.preview || ''}`
        : `模板无效：${data?.message || '请检查占位符格式。'}`;
    } catch (error) {
      templateStatus.hidden = false;
      templateStatus.className = 'hs-status error';
      templateStatus.textContent = `模板预览失败：${errorText(error)}`;
    }
  }

  templateInput.addEventListener('input', () => {
    clearTimeout(templateTimer);
    templateTimer = window.setTimeout(requestTemplatePreview, 300);
  });

  saveBasic.addEventListener('click', () => {
    if (typeof api.updateSettings !== 'function') {
      toast('当前接口不可用：缺少保存设置接口。', 'error');
      return;
    }
    const dir = downloadDir.value.trim();
    const value = Number(concurrency.value);
    const template = templateInput.value.trim();
    if (!dir) {
      toast('默认下载目录不能为空。', 'warning');
      downloadDir.focus();
      return;
    }
    if (!Number.isInteger(value) || value < 1 || value > 8) {
      toast('并发数必须是 1–8 之间的整数。', 'warning');
      concurrency.focus();
      return;
    }
    if (!template) {
      toast('默认命名模板不能为空。', 'warning');
      templateInput.focus();
      return;
    }
    const patch = {
      download_dir: dir,
      concurrency: value,
      auto_dedup: autoDedup.checked,
      output_template: template,
      proxy: proxyInput.value.trim(),
      youtube_client: youtubeClientSelect.value,
      default_extra_args: extraArgs.value.trim(),
    };
    withBusy(saveBasic, '保存中…', async () => {
      if (typeof api.previewTemplate === 'function') {
        const preview = await api.previewTemplate(template);
        if (preview && preview.valid === false) {
          throw new Error(preview.message || '命名模板不合法。');
        }
      }
      const data = await api.updateSettings(patch);
      if (data?.config) {
        applyConfig(data.config);
        setStore(store, { config: data.config });
      }
      toast('基础设置已保存。', 'success');
      requestTemplatePreview();
    }).catch(error => toast(`保存失败：${errorText(error)}`, 'error'));
  });

  saveCookiesBtn.addEventListener('click', () => {
    if (typeof api.updateSettings !== 'function') {
      toast('当前接口不可用：缺少保存设置接口。', 'error');
      return;
    }
    const patch = {
      cookie_mode: selectedCookieMode(),
      cookie_browser: cookieBrowser.value,
    };
    const missingCookieFile = patch.cookie_mode === 'file' && !cookiesExist;
    withBusy(saveCookiesBtn, '保存中…', async () => {
      const data = await api.updateSettings(patch);
      if (data?.config) {
        applyConfig(data.config);
        setStore(store, { config: data.config });
      }
      toast(missingCookieFile ? 'Cookie 设置已保存，但 cookies.txt 尚未上传。' : 'Cookie 设置已保存。', missingCookieFile ? 'warning' : 'success');
    }).catch(error => toast(`保存 Cookie 设置失败：${errorText(error)}`, 'error'));
  });

  cookiesFileInput.addEventListener('change', async () => {
    const file = cookiesFileInput.files && cookiesFileInput.files[0];
    if (!file) return;
    try {
      const content = typeof file.text === 'function' ? await file.text() : await readFileWithReader(file);
      cookiesTextarea.value = content;
      toast(`已读取 ${file.name}，确认内容后再点击上传。`, 'info');
    } catch (error) {
      toast(`读取文件失败：${errorText(error)}`, 'error');
    } finally {
      cookiesFileInput.value = '';
    }
  });

  uploadCookiesBtn.addEventListener('click', () => {
    if (typeof api.uploadCookies !== 'function') {
      toast('当前接口不可用：缺少 Cookie 上传接口。', 'error');
      return;
    }
    const content = cookiesTextarea.value.trim();
    if (!content) {
      toast('请先粘贴或导入 cookies.txt 内容。', 'warning');
      cookiesTextarea.focus();
      return;
    }
    withBusy(uploadCookiesBtn, '上传中…', async () => {
      await api.uploadCookies(content);
      cookiesExist = true;
      cookiesTextarea.value = '';
      syncCookieUI();
      setStore(store, { cookies_file_exists: true });
      toast('cookies.txt 已保存到状态目录。', 'success');
    }).catch(error => toast(`上传 cookies.txt 失败：${errorText(error)}`, 'error'));
  });

  clearCookiesBtn.addEventListener('click', () => {
    if (typeof api.deleteCookies !== 'function') {
      toast('当前接口不可用：缺少 Cookie 删除接口。', 'error');
      return;
    }
    withBusy(clearCookiesBtn, '清除中…', async () => {
      await api.deleteCookies();
      cookiesExist = false;
      syncCookieUI();
      setStore(store, { cookies_file_exists: false });
      toast('cookies.txt 已清除。', 'success');
    }).catch(error => toast(`清除 cookies.txt 失败：${errorText(error)}`, 'error'))
      .finally(() => syncCookieUI());
  });

  function readFileWithReader(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(reader.error || new Error('无法读取文件'));
      reader.readAsText(file, 'utf-8');
    });
  }

  // 先用 store 中已有的配置 / 预设 / 环境占位，再异步校准。
  applyConfig(config);
  renderPresets();
  const cachedEnv = cached.health && cached.health.env ? cached.health.env : null;
  if (cachedEnv) renderEnv(cachedEnv);

  loadSettings();
  loadPresets();
  loadEnv();
  if (templateInput.value.trim()) requestTemplatePreview();

  return () => {
    clearTimeout(templateTimer);
    container.replaceChildren();
  };
}

/* ------------------------------------------------------------------ */
/* 样式                                                               */
/* ------------------------------------------------------------------ */

function ensureStyles() {
  if (document.getElementById('ytdl-history-settings-style')) return;
  const style = document.createElement('style');
  style.id = 'ytdl-history-settings-style';
  style.textContent = `
:where(.ytdl-hs) [hidden] { display: none !important; }
:where(.ytdl-hs) { color: var(--color-text, #172033); font-size: var(--text-base, 14px); line-height: 1.55; }
:where(.ytdl-hs h1, .ytdl-hs h2, .ytdl-hs h3) { margin: 0; line-height: 1.35; }
:where(.ytdl-hs h1) { font-size: var(--text-xl, 22px); }
:where(.ytdl-hs h2) { font-size: var(--text-lg, 18px); }
:where(.ytdl-hs h3) { font-size: var(--text-md, 16px); }
:where(.ytdl-hs .hs-sub) { margin: 4px 0 0; color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 13px); }
:where(.ytdl-hs .hs-panel-head) { margin-bottom: var(--space-4, 16px); }
:where(.ytdl-hs .hs-section) { background: var(--color-surface, #fff); border: 1px solid var(--color-border, #dfe4ef); border-radius: var(--radius-md, 10px); padding: var(--space-5, 20px); margin-bottom: var(--space-4, 16px); box-shadow: var(--shadow-sm, 0 1px 2px rgba(0,0,0,.06)); }
:where(.ytdl-hs .hs-section-head) { margin-bottom: var(--space-4, 16px); }
:where(.ytdl-hs .hs-subhead) { margin: var(--space-4, 16px) 0 var(--space-2, 8px); color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 13px); text-transform: none; }
:where(.ytdl-hs .hs-toolbar) { display: flex; flex-wrap: wrap; gap: var(--space-2, 8px); align-items: center; margin-bottom: var(--space-4, 16px); }
:where(.ytdl-hs .hs-search) { flex: 1 1 260px; min-width: 200px; }
:where(.ytdl-hs .hs-select) { flex: 0 1 150px; }
:where(.ytdl-hs .hs-count) { color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 13px); white-space: nowrap; }
:where(.ytdl-hs .hs-input) { width: 100%; box-sizing: border-box; min-height: var(--control-height, 36px); padding: 7px 10px; color: inherit; background: var(--color-surface-2, #f8fafc); border: 1px solid var(--color-border, #dfe4ef); border-radius: var(--radius-sm, 6px); font: inherit; }
:where(.ytdl-hs .hs-input:focus) { outline: none; border-color: var(--color-primary, #2563eb); box-shadow: var(--shadow-focus, 0 0 0 3px rgba(37,99,235,.38)); background: var(--color-surface, #fff); }
:where(.ytdl-hs .hs-input:disabled) { opacity: .55; cursor: not-allowed; }
:where(.ytdl-hs .hs-textarea) { resize: vertical; min-height: 120px; font-family: var(--font-mono, monospace); font-size: var(--text-sm, 13px); }
:where(.ytdl-hs .hs-btn) { appearance: none; min-height: var(--control-height-sm, 30px); padding: 5px 12px; color: var(--color-text, #172033); background: var(--color-surface-2, #f8fafc); border: 1px solid var(--color-border-strong, #c6d0e2); border-radius: var(--radius-sm, 6px); font: inherit; font-size: var(--text-sm, 13px); cursor: pointer; transition: background var(--duration-fast, 120ms) ease, border-color var(--duration-fast, 120ms) ease; }
:where(.ytdl-hs .hs-btn:hover:not(:disabled)) { background: var(--color-surface-hover, #eff3fb); }
:where(.ytdl-hs .hs-btn:disabled) { opacity: .55; cursor: not-allowed; }
:where(.ytdl-hs .hs-btn-primary) { color: var(--color-primary-contrast, #fff); background: var(--color-primary, #2563eb); border-color: var(--color-primary, #2563eb); }
:where(.ytdl-hs .hs-btn-primary:hover:not(:disabled)) { background: var(--color-primary-hover, #1d4ed8); }
:where(.ytdl-hs .hs-btn-danger) { color: var(--color-error, #dc2626); border-color: var(--color-error, #dc2626); background: transparent; }
:where(.ytdl-hs .hs-btn-danger:hover:not(:disabled)) { background: var(--color-error-soft, #fdeaea); }
:where(.ytdl-hs .hs-actions) { display: flex; flex-wrap: wrap; gap: var(--space-2, 8px); align-items: center; margin-top: var(--space-3, 12px); }
:where(.ytdl-hs .hs-list) { display: flex; flex-direction: column; gap: var(--space-3, 12px); }
:where(.ytdl-hs .hs-item) { display: flex; gap: var(--space-4, 16px); padding: var(--space-3, 12px); background: var(--color-surface, #fff); border: 1px solid var(--color-border, #dfe4ef); border-radius: var(--radius-md, 10px); box-shadow: var(--shadow-xs, 0 1px 1px rgba(0,0,0,.04)); }
:where(.ytdl-hs .hs-thumb) { flex: 0 0 168px; width: 168px; height: 94px; border-radius: var(--radius-sm, 6px); overflow: hidden; background: var(--color-bg-subtle, #eaedf6); }
:where(.ytdl-hs .hs-thumb img) { width: 100%; height: 100%; object-fit: cover; display: block; }
:where(.ytdl-hs .hs-thumb-fallback) { display: flex; align-items: center; justify-content: center; width: 100%; height: 100%; color: var(--color-text-faint, #8b95a7); font-size: var(--text-2xl, 28px); font-weight: 700; }
:where(.ytdl-hs .hs-item-main) { flex: 1 1 auto; min-width: 0; }
:where(.ytdl-hs .hs-item-title) { font-size: var(--text-md, 16px); overflow-wrap: anywhere; }
:where(.ytdl-hs .hs-item-title a) { color: inherit; text-decoration: none; }
:where(.ytdl-hs .hs-item-title a:hover) { color: var(--color-primary, #2563eb); text-decoration: underline; }
:where(.ytdl-hs .hs-meta) { display: flex; flex-wrap: wrap; gap: 6px 12px; margin-top: 6px; color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 13px); }
:where(.ytdl-hs .hs-chip) { display: inline-flex; align-items: center; padding: 1px 8px; background: var(--color-primary-soft, #e7efff); color: var(--color-primary, #2563eb); border-radius: var(--radius-pill, 999px); font-size: var(--text-xs, 12px); }
:where(.ytdl-hs .hs-chip.ok) { background: var(--color-success-soft, #e5f7ec); color: var(--color-success, #15803d); }
:where(.ytdl-hs .hs-chip.warn) { background: var(--color-warning-soft, #fdf1dc); color: var(--color-warning, #b45309); }
:where(.ytdl-hs .hs-path) { display: flex; flex-wrap: wrap; gap: 6px 10px; align-items: center; margin-top: 6px; font-size: var(--text-sm, 13px); }
:where(.ytdl-hs .hs-path-text) { overflow-wrap: anywhere; color: var(--color-text-muted, #58657a); font-family: var(--font-mono, monospace); font-size: var(--text-xs, 12px); }
:where(.ytdl-hs .hs-file-state) { white-space: nowrap; font-size: var(--text-xs, 12px); }
:where(.ytdl-hs .hs-file-state.ok) { color: var(--color-success, #15803d); }
:where(.ytdl-hs .hs-file-state.missing) { color: var(--color-error, #dc2626); }
:where(.ytdl-hs .hs-file-state.unknown) { color: var(--color-text-faint, #8b95a7); }
:where(.ytdl-hs .hs-empty) { padding: var(--space-8, 40px) var(--space-4, 16px); text-align: center; color: var(--color-text-muted, #58657a); background: var(--color-surface, #fff); border: 1px dashed var(--color-border-strong, #c6d0e2); border-radius: var(--radius-md, 10px); }
:where(.ytdl-hs .hs-loading) { padding: var(--space-6, 24px); text-align: center; color: var(--color-text-muted, #58657a); }
:where(.ytdl-hs .hs-error) { display: flex; flex-wrap: wrap; gap: var(--space-2, 8px); align-items: center; padding: var(--space-3, 12px); color: var(--color-error, #dc2626); background: var(--color-error-soft, #fdeaea); border: 1px solid var(--color-error, #dc2626); border-radius: var(--radius-sm, 6px); }
:where(.ytdl-hs .hs-more) { display: block; margin: var(--space-4, 16px) auto 0; }
:where(.ytdl-hs .hs-grid) { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: var(--space-4, 16px); }
:where(.ytdl-hs .hs-field) { display: flex; flex-direction: column; gap: 5px; min-width: 0; }
:where(.ytdl-hs .hs-field > label) { color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 13px); font-weight: 600; }
:where(.ytdl-hs .hs-help) { margin: 0; color: var(--color-text-faint, #8b95a7); font-size: var(--text-xs, 12px); }
:where(.ytdl-hs .hs-check) { display: flex; align-items: center; gap: 7px; font-size: var(--text-sm, 13px); }
:where(.ytdl-hs .hs-checks) { display: flex; flex-wrap: wrap; gap: var(--space-2, 8px) var(--space-4, 16px); margin: var(--space-4, 16px) 0; }
:where(.ytdl-hs .hs-status) { margin: var(--space-2, 8px) 0 0; font-size: var(--text-sm, 13px); }
:where(.ytdl-hs .hs-status.ok) { color: var(--color-success, #15803d); }
:where(.ytdl-hs .hs-status.error) { color: var(--color-error, #dc2626); }
:where(.ytdl-hs .hs-status.warn) { color: var(--color-warning, #b45309); }
:where(.ytdl-hs .hs-radio-row) { display: flex; flex-wrap: wrap; gap: var(--space-2, 8px) var(--space-5, 20px); margin-bottom: var(--space-4, 16px); }
:where(.ytdl-hs .hs-radio) { display: flex; align-items: center; gap: 6px; cursor: pointer; }
:where(.ytdl-hs .hs-cookie-file) { margin-top: var(--space-2, 8px); padding-top: var(--space-3, 12px); border-top: 1px dashed var(--color-border, #dfe4ef); }
:where(.ytdl-hs .hs-cookie-status-row) { margin-bottom: var(--space-2, 8px); }
:where(.ytdl-hs .hs-file-input) { width: 100%; font: inherit; font-size: var(--text-sm, 13px); }
:where(.ytdl-hs .hs-preset-row) { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: var(--space-3, 12px); }
:where(.ytdl-hs .hs-preset-card) { padding: var(--space-3, 12px); background: var(--color-surface-2, #f8fafc); border: 1px solid var(--color-border, #dfe4ef); border-radius: var(--radius-sm, 6px); }
:where(.ytdl-hs .hs-preset-card.builtin) { background: var(--color-surface, #fff); }
:where(.ytdl-hs .hs-preset-head) { display: flex; flex-wrap: wrap; gap: 6px 10px; align-items: center; }
:where(.ytdl-hs .hs-preset-desc) { margin: 5px 0 0; color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 13px); }
:where(.ytdl-hs .hs-preset-meta) { margin-top: 6px; color: var(--color-text-faint, #8b95a7); font-size: var(--text-xs, 12px); }
:where(.ytdl-hs .hs-badge) { padding: 1px 7px; color: var(--color-text-muted, #58657a); background: var(--color-bg-subtle, #eaedf6); border-radius: var(--radius-pill, 999px); font-size: var(--text-2xs, 11px); }
:where(.ytdl-hs .hs-badge.custom) { color: var(--color-info, #0369a1); background: var(--color-info-soft, #e3f3fd); }
:where(.ytdl-hs .hs-preset-form) { margin-top: var(--space-4, 16px); padding: var(--space-4, 16px); background: var(--color-surface-2, #f8fafc); border: 1px solid var(--color-border-strong, #c6d0e2); border-radius: var(--radius-md, 10px); }
:where(.ytdl-hs .hs-preset-form > h3) { margin-bottom: var(--space-3, 12px); }
:where(.ytdl-hs .hs-env-verdict) { margin: 0 0 var(--space-3, 12px); padding: var(--space-2, 8px) var(--space-3, 12px); background: var(--color-bg-subtle, #eaedf6); border-radius: var(--radius-sm, 6px); font-size: var(--text-sm, 13px); }
:where(.ytdl-hs .hs-env-verdict.ok) { color: var(--color-success, #15803d); background: var(--color-success-soft, #e5f7ec); }
:where(.ytdl-hs .hs-env-verdict.warn) { color: var(--color-warning, #b45309); background: var(--color-warning-soft, #fdf1dc); }
:where(.ytdl-hs .hs-env-grid) { display: grid; gap: 1px; background: var(--color-border, #dfe4ef); border: 1px solid var(--color-border, #dfe4ef); border-radius: var(--radius-sm, 6px); overflow: hidden; }
:where(.ytdl-hs .hs-env-row) { display: grid; grid-template-columns: 110px 150px minmax(0, 1fr); gap: var(--space-3, 12px); align-items: center; padding: var(--space-2, 8px) var(--space-3, 12px); background: var(--color-surface, #fff); font-size: var(--text-sm, 13px); }
:where(.ytdl-hs .hs-env-label) { font-weight: 600; }
:where(.ytdl-hs .hs-env-version.ok) { color: var(--color-success, #15803d); }
:where(.ytdl-hs .hs-env-version.warn) { color: var(--color-warning, #b45309); }
:where(.ytdl-hs .hs-env-path) { overflow-wrap: anywhere; color: var(--color-text-faint, #8b95a7); font-family: var(--font-mono, monospace); font-size: var(--text-xs, 12px); }
:where(.ytdl-hs .hs-warning-list) { margin-top: var(--space-3, 12px); }
:where(.ytdl-hs .hs-warning) { margin: 4px 0; padding: 6px 10px; color: var(--color-warning, #b45309); background: var(--color-warning-soft, #fdf1dc); border-radius: var(--radius-sm, 6px); font-size: var(--text-sm, 13px); }
.hs-dialog, .hs-preview-dialog { border: none; border-radius: var(--radius-lg, 14px); padding: 0; color: var(--color-text, #172033); background: var(--color-surface, #fff); box-shadow: var(--shadow-xl, 0 24px 56px rgba(0,0,0,.22)); }
.hs-dialog::backdrop, .hs-preview-dialog::backdrop { background: var(--color-overlay, rgba(15,23,42,.55)); }
.hs-dialog-card { min-width: min(420px, 88vw); padding: var(--space-5, 20px); }
.hs-dialog-card h3 { margin: 0 0 var(--space-2, 8px); }
.hs-dialog-card p { margin: 0 0 var(--space-3, 12px); color: var(--color-text-muted, #58657a); }
.hs-confirm-check { margin-bottom: var(--space-2, 8px); color: var(--color-error, #dc2626); }
.hs-dialog-actions { justify-content: flex-end; margin-top: var(--space-4, 16px); }
.hs-preview-dialog { width: min(900px, 92vw); }
.hs-preview-dialog #preview-content { padding: var(--space-4, 16px); }
.hs-preview-video { display: block; width: 100%; max-height: 68vh; background: #000; border-radius: var(--radius-sm, 6px); }
.hs-preview-audio { display: block; width: 100%; margin: var(--space-6, 24px) 0; }
.hs-preview-caption { display: flex; flex-direction: column; gap: 3px; margin-top: var(--space-2, 8px); color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 13px); }
.hs-preview-dialog > form { display: flex; justify-content: flex-end; padding: 0 var(--space-4, 16px) var(--space-4, 16px); }
.hs-toast { padding: 9px 14px; margin-top: var(--space-2, 8px); color: var(--color-text, #172033); background: var(--color-surface, #fff); border: 1px solid var(--color-border, #dfe4ef); border-left: 4px solid var(--color-primary, #2563eb); border-radius: var(--radius-sm, 6px); box-shadow: var(--shadow-md, 0 4px 10px rgba(0,0,0,.08)); font-size: var(--text-sm, 13px); }
.hs-toast.toast-success { border-left-color: var(--color-success, #15803d); }
.hs-toast.toast-error { border-left-color: var(--color-error, #dc2626); }
.hs-toast.toast-warning { border-left-color: var(--color-warning, #b45309); }
@media (max-width: 640px) {
  :where(.ytdl-hs .hs-item) { flex-direction: column; }
  :where(.ytdl-hs .hs-thumb) { width: 100%; flex-basis: auto; height: 160px; }
  :where(.ytdl-hs .hs-env-row) { grid-template-columns: 1fr; gap: 2px; }
}
`;
  document.head.append(style);
}
