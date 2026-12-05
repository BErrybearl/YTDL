// 解析面板：链接输入 → 媒体预览 → 按当前下载选项入队。
// 零构建 ES Module，仅依赖 DESIGN.md 中的 REST 契约；store 提供 { getState, setState, subscribe }，
// api 提供 parse / createTasks / getPresets / previewTemplate。样式统一 .pp- 前缀，避免与其他面板冲突。

const STYLE_ID = 'ytdl-parser-panel-style';
const MAX_PLAYLIST_ROWS = 300; // 大播放列表只渲染前若干条，避免一次插入上千节点
const TEMPLATE_PREVIEW_DELAY = 300; // 命名模板输入防抖，减少对接口的连续调用

const MODES = [
  ['video', '视频下载'],
  ['audio', '纯音频提取'],
  ['custom', '精确流组合'],
];
const VIDEO_RESOLUTIONS = [
  ['', '最佳'],
  ['2160', '4K'],
  ['1440', '2K'],
  ['1080', '1080p'],
  ['720', '720p'],
  ['480', '480p'],
];
const CONTAINERS = [
  ['mp4', 'MP4'],
  ['mkv', 'MKV'],
  ['webm', 'WebM'],
];
const AUDIO_FORMATS = [
  ['mp3', 'MP3'],
  ['m4a', 'M4A'],
  ['flac', 'FLAC'],
  ['opus', 'Opus'],
  ['wav', 'WAV'],
];
const AUDIO_QUALITIES = [
  ['0', '最佳'],
  ['320K', '320K'],
  ['192K', '192K'],
  ['128K', '128K'],
];
const SUBTITLE_LANGS = [
  ['zh-Hans', '简体中文'],
  ['zh-Hant', '繁体中文'],
  ['en', '英文'],
];
const SPONSOR_CATEGORIES = [
  ['sponsor', '赞助片段'],
  ['selfpromo', '自我宣传'],
  ['interaction', '互动提醒'],
  ['intro', '片头'],
  ['outro', '片尾'],
  ['preview', '预告片段'],
  ['music_offtopic', '非音乐部分'],
  ['filler', '填充内容'],
];
const CODEC_LABELS = {
  avc1: 'H.264', avc3: 'H.264', hev1: 'H.265', hvc1: 'H.265',
  vp9: 'VP9', vp09: 'VP9', av01: 'AV1', mp4a: 'AAC',
  opus: 'Opus', vorbis: 'Vorbis', flac: 'FLAC', ac3: 'AC3', 'ec-3': 'E-AC3',
};

// ---------------------------------------------------------------- 通用工具

const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[ch]));

function formatDuration(seconds) {
  const total = Number(seconds);
  if (!Number.isFinite(total) || total <= 0) return '—';
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = Math.floor(total % 60);
  const pad = n => String(n).padStart(2, '0');
  return hours ? `${hours}:${pad(minutes)}:${pad(secs)}` : `${minutes}:${pad(secs)}`;
}

function formatBytes(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value <= 0) return '未知';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let size = value;
  let index = 0;
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024;
    index += 1;
  }
  const shown = size >= 10 || index === 0 ? Math.round(size) : size.toFixed(1);
  return `${shown} ${units[index]}`;
}

function formatFormatSize(format) {
  return formatBytes(format?.filesize || format?.filesize_approx || 0);
}

function codecLabel(codec) {
  const base = String(codec || '').split('.')[0];
  if (!base || base === 'none') return '—';
  return CODEC_LABELS[base] || base;
}

function resolutionLabel(format) {
  const text = String(format?.resolution || '').trim();
  if (text && text !== 'audio only') return text;
  return format?.height ? `${format.height}p` : (format?.format_note || '—');
}

function fpsLabel(fps) {
  const value = Number(fps);
  if (!Number.isFinite(value) || value <= 0) return '';
  return `${Number.isInteger(value) ? value : value.toFixed(2)}fps`;
}

// 与后端 split_batch_urls 保持一致：按行拆分，忽略空行与 # 注释行，并去重。
function splitUrls(text) {
  const seen = new Set();
  const result = [];
  for (const line of String(text || '').split(/\r?\n/)) {
    const url = line.trim();
    if (!url || url.startsWith('#')) continue;
    if (!seen.has(url)) {
      seen.add(url);
      result.push(url);
    }
  }
  return result;
}

// 支持 "00:01:20"、"01:20" 与纯秒数；无法识别时返回 null。
function parseTimecode(text) {
  const raw = String(text ?? '').trim();
  if (!raw) return null;
  if (/^\d+(\.\d+)?$/.test(raw)) return Number(raw);
  const parts = raw.split(':');
  if (parts.length < 2 || parts.length > 3) return null;
  if (!parts.every(part => /^\d+(\.\d+)?$/.test(part))) return null;
  return parts.reduce((total, part) => total * 60 + Number(part), 0);
}

// 尝试把 YouTube 默认缩略图换成高清版本，失败时由调用处回退到原地址。
function hdThumbnail(url) {
  const text = String(url || '');
  if (!/^https?:\/\//i.test(text)) return '';
  return text.replace(/\/(hq|sd|mq|default)default\.jpg/i, '/maxresdefault.jpg');
}

function safeHttpUrl(url) {
  const text = String(url || '').trim();
  return /^https?:\/\//i.test(text) ? text : '';
}

function toast(message, kind = 'info') {
  if (!message) return;
  let holder = document.getElementById('toast-container');
  if (!holder) {
    holder = document.createElement('div');
    holder.id = 'toast-container';
    holder.setAttribute('aria-live', 'polite');
    document.body.appendChild(holder);
  }
  const node = document.createElement('div');
  node.className = `toast pp-toast pp-toast--${kind}`;
  node.setAttribute('role', kind === 'error' ? 'alert' : 'status');
  node.textContent = message;
  holder.appendChild(node);
  setTimeout(() => node.remove(), 4200);
}

function injectStyles() {
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement('style');
  style.id = STYLE_ID;
  style.textContent = `
.pp { display: flex; flex-direction: column; gap: var(--space-4, 16px); }
.pp-card {
  background: var(--color-surface, #fff);
  border: 1px solid var(--color-border, #dfe4ef);
  border-radius: var(--radius-lg, 14px);
  padding: var(--space-4, 16px);
  box-shadow: var(--shadow-sm, 0 1px 3px rgb(0 0 0 / 0.08));
}
.pp-card-head { display: flex; align-items: center; justify-content: space-between; gap: var(--space-3, 12px); flex-wrap: wrap; }
.pp-title { margin: 0; font-size: var(--text-xl, 1.375rem); }
.pp-field { margin-top: var(--space-3, 12px); }
.pp-input {
  width: 100%; box-sizing: border-box; min-height: var(--control-height, 36px);
  padding: 8px 10px; font: inherit; color: var(--color-text, #172033);
  background: var(--color-surface-2, #f8fafc);
  border: 1px solid var(--color-border-strong, #c6d0e2);
  border-radius: var(--radius-sm, 6px);
}
.pp-input:focus-visible { outline: none; border-color: var(--color-primary, #2563eb); box-shadow: var(--shadow-focus, 0 0 0 3px rgb(37 99 235 / 0.38)); }
.pp-input[placeholder] { color: var(--color-text, #172033); }
.pp-input::placeholder { color: var(--color-text-faint, #8b95a7); }
.pp-textarea { resize: vertical; min-height: 104px; font-family: var(--font-mono, monospace); font-size: var(--text-sm, 0.8125rem); }
.pp-actions { display: flex; align-items: center; gap: var(--space-2, 8px); flex-wrap: wrap; margin-top: var(--space-3, 12px); }
.pp-hint { color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 0.8125rem); }
.pp-btn, .pp-seg-btn, .pp-chip, .pp-stream-row {
  font: inherit; cursor: pointer; color: var(--color-text, #172033);
  background: var(--color-surface-2, #f8fafc);
  border: 1px solid var(--color-border, #dfe4ef);
  border-radius: var(--radius-sm, 6px);
  transition: background var(--duration-fast, 120ms) var(--ease-out, ease), border-color var(--duration-fast, 120ms) var(--ease-out, ease);
}
.pp-btn { min-height: var(--control-height, 36px); padding: 6px 14px; }
.pp-btn:disabled { opacity: 0.55; cursor: not-allowed; }
.pp-btn:hover:not(:disabled) { background: var(--color-surface-hover, #eff3fb); }
.pp-btn-primary { background: var(--color-primary, #2563eb); border-color: var(--color-primary, #2563eb); color: var(--color-primary-contrast, #fff); }
.pp-btn-primary:hover:not(:disabled) { background: var(--color-primary-hover, #1d4ed8); }
.pp-btn-ghost { background: transparent; }
.pp-seg { display: inline-flex; gap: 4px; flex-wrap: wrap; }
.pp-seg-btn { min-height: var(--control-height-sm, 30px); padding: 4px 12px; border-radius: var(--radius-pill, 999px); }
.pp-seg-btn.is-active { background: var(--color-primary-soft, #e7efff); border-color: var(--color-primary, #2563eb); color: var(--color-primary, #2563eb); font-weight: 600; }
.pp-presets { display: flex; align-items: center; gap: var(--space-2, 8px); flex-wrap: wrap; margin-top: var(--space-3, 12px); }
.pp-presets-label { font-size: var(--text-sm, 0.8125rem); color: var(--color-text-muted, #58657a); }
.pp-chip { padding: 4px 12px; border-radius: var(--radius-pill, 999px); display: inline-flex; align-items: center; gap: 6px; }
.pp-chip.is-active { background: var(--color-primary-soft, #e7efff); border-color: var(--color-primary, #2563eb); color: var(--color-primary, #2563eb); font-weight: 600; }
.pp-chip-tag { font-size: var(--text-2xs, 0.6875rem); color: var(--color-text-muted, #58657a); background: var(--color-bg-subtle, #eaedf6); border-radius: var(--radius-xs, 4px); padding: 0 4px; }
.pp-preview { display: flex; flex-direction: column; gap: var(--space-3, 12px); }
.pp-empty { margin: 0; padding: var(--space-4, 16px); text-align: center; color: var(--color-text-muted, #58657a); background: var(--color-surface-2, #f8fafc); border: 1px dashed var(--color-border-strong, #c6d0e2); border-radius: var(--radius-md, 10px); }
.pp-errors { margin: 0; padding: var(--space-3, 12px); list-style: none; background: var(--color-error-soft, #fdeaea); border: 1px solid var(--color-error, #dc2626); border-radius: var(--radius-sm, 6px); color: var(--color-error, #dc2626); font-size: var(--text-sm, 0.8125rem); }
.pp-errors li + li { margin-top: 4px; }
.pp-media { display: flex; gap: var(--space-4, 16px); align-items: flex-start; flex-wrap: wrap; }
.pp-cover { width: 280px; max-width: 100%; aspect-ratio: 16 / 9; overflow: hidden; border-radius: var(--radius-md, 10px); background: var(--color-bg-subtle, #eaedf6); }
.pp-cover img { width: 100%; height: 100%; object-fit: cover; display: block; }
.pp-media-info { flex: 1 1 320px; min-width: 240px; display: flex; flex-direction: column; gap: 6px; }
.pp-media-title { margin: 0; font-size: var(--text-lg, 1.125rem); line-height: 1.35; word-break: break-word; }
.pp-meta { display: flex; flex-wrap: wrap; gap: 4px 14px; color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 0.8125rem); }
.pp-link { color: var(--color-primary, #2563eb); font-size: var(--text-sm, 0.8125rem); }
.pp-mode-switch { display: flex; gap: 6px; flex-wrap: wrap; padding-top: var(--space-2, 8px); border-top: 1px solid var(--color-border, #dfe4ef); }
.pp-summary { margin: 0 0 var(--space-2, 8px); color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 0.8125rem); }
.pp-controls { display: flex; flex-direction: column; gap: var(--space-2, 8px); }
.pp-control-group { display: flex; align-items: center; gap: var(--space-3, 12px); flex-wrap: wrap; }
.pp-control-label { min-width: 68px; color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 0.8125rem); }
.pp-note { margin: 0; padding: 6px 10px; background: var(--color-warning-soft, #fdf1dc); color: var(--color-warning, #b45309); border-radius: var(--radius-sm, 6px); font-size: var(--text-sm, 0.8125rem); word-break: break-all; }
.pp-streams { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-3, 12px); }
@media (max-width: 900px) { .pp-streams { grid-template-columns: minmax(0, 1fr); } }
.pp-streams h4 { margin: 0 0 6px; font-size: var(--text-sm, 0.8125rem); color: var(--color-text-muted, #58657a); }
.pp-stream-list { display: flex; flex-direction: column; gap: 4px; max-height: 280px; overflow: auto; padding-right: 4px; }
.pp-stream-row { display: flex; align-items: center; justify-content: space-between; gap: var(--space-2, 8px); width: 100%; padding: 6px 10px; text-align: left; font-size: var(--text-sm, 0.8125rem); }
.pp-stream-row.is-active { background: var(--color-primary-soft, #e7efff); border-color: var(--color-primary, #2563eb); }
.pp-stream-main { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.pp-stream-main strong { font-weight: 600; }
.pp-stream-side { color: var(--color-text-muted, #58657a); text-align: right; white-space: nowrap; font-family: var(--font-mono, monospace); font-size: var(--text-xs, 0.75rem); }
.pp-stream-toolbar { display: flex; align-items: center; gap: var(--space-2, 8px); flex-wrap: wrap; }
.pp-playlist { display: flex; flex-direction: column; gap: var(--space-2, 8px); }
.pp-playlist-head { display: flex; align-items: flex-start; justify-content: space-between; gap: var(--space-3, 12px); flex-wrap: wrap; }
.pp-playlist-head h3 { margin: 0; font-size: var(--text-lg, 1.125rem); }
.pp-toolbar { display: flex; align-items: center; gap: var(--space-2, 8px); flex-wrap: wrap; }
.pp-toolbar .pp-input { flex: 1 1 200px; min-height: var(--control-height-sm, 30px); }
.pp-playlist-list { display: flex; flex-direction: column; gap: 2px; max-height: 420px; overflow: auto; border: 1px solid var(--color-border, #dfe4ef); border-radius: var(--radius-sm, 6px); padding: 4px; }
.pp-entry { display: flex; align-items: center; gap: var(--space-2, 8px); padding: 4px 6px; border-radius: var(--radius-xs, 4px); font-size: var(--text-sm, 0.8125rem); cursor: pointer; }
.pp-entry:hover { background: var(--color-surface-hover, #eff3fb); }
.pp-entry-index { min-width: 34px; color: var(--color-text-faint, #8b95a7); font-family: var(--font-mono, monospace); font-size: var(--text-xs, 0.75rem); }
.pp-entry-title { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pp-entry-dur { color: var(--color-text-muted, #58657a); font-family: var(--font-mono, monospace); font-size: var(--text-xs, 0.75rem); }
.pp-batch-list { display: flex; flex-direction: column; gap: 2px; max-height: 220px; overflow: auto; border: 1px solid var(--color-border, #dfe4ef); border-radius: var(--radius-sm, 6px); padding: 4px; }
.pp-batch-item { display: flex; align-items: center; gap: var(--space-2, 8px); padding: 6px 8px; text-align: left; background: transparent; border: 1px solid transparent; border-radius: var(--radius-xs, 4px); font-size: var(--text-sm, 0.8125rem); cursor: pointer; color: inherit; font-family: inherit; }
.pp-batch-item.is-active { background: var(--color-primary-soft, #e7efff); border-color: var(--color-primary, #2563eb); }
.pp-batch-index { color: var(--color-text-faint, #8b95a7); font-family: var(--font-mono, monospace); }
.pp-batch-title { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pp-badge { font-size: var(--text-2xs, 0.6875rem); padding: 1px 6px; border-radius: var(--radius-pill, 999px); background: var(--color-bg-subtle, #eaedf6); color: var(--color-text-muted, #58657a); }
.pp-advanced { margin-top: var(--space-3, 12px); border-top: 1px solid var(--color-border, #dfe4ef); padding-top: var(--space-3, 12px); }
.pp-advanced > summary { cursor: pointer; font-weight: 600; font-size: var(--text-md, 1rem); }
.pp-advanced-body { display: flex; flex-direction: column; gap: var(--space-3, 12px); margin-top: var(--space-3, 12px); }
.pp-group { display: flex; flex-direction: column; gap: 6px; padding: var(--space-3, 12px); background: var(--color-surface-2, #f8fafc); border: 1px solid var(--color-border, #dfe4ef); border-radius: var(--radius-md, 10px); }
.pp-group h4 { margin: 0; font-size: var(--text-sm, 0.8125rem); color: var(--color-text-muted, #58657a); }
.pp-check { display: inline-flex; align-items: center; gap: 6px; font-size: var(--text-sm, 0.8125rem); cursor: pointer; }
.pp-inline { display: flex; align-items: center; gap: var(--space-3, 12px); flex-wrap: wrap; }
.pp-inline .pp-input { flex: 1 1 180px; }
.pp-grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-2, 8px); }
@media (max-width: 720px) { .pp-grid-2 { grid-template-columns: minmax(0, 1fr); } }
.pp-label { display: flex; flex-direction: column; gap: 4px; font-size: var(--text-sm, 0.8125rem); color: var(--color-text-muted, #58657a); }
.pp-select { min-height: var(--control-height, 36px); padding: 4px 8px; font: inherit; color: var(--color-text, #172033); background: var(--color-surface, #fff); border: 1px solid var(--color-border-strong, #c6d0e2); border-radius: var(--radius-sm, 6px); }
.pp-tpl-preview { font-family: var(--font-mono, monospace); font-size: var(--text-xs, 0.75rem); color: var(--color-info, #0369a1); word-break: break-all; }
.pp-tpl-preview.is-invalid { color: var(--color-error, #dc2626); }
.pp-dialog { max-width: min(520px, 92vw); border: 1px solid var(--color-border, #dfe4ef); border-radius: var(--radius-lg, 14px); padding: var(--space-4, 16px); background: var(--color-surface, #fff); color: var(--color-text, #172033); box-shadow: var(--shadow-lg, 0 12px 28px rgb(0 0 0 / 0.14)); }
.pp-dialog::backdrop { background: var(--color-overlay, rgb(15 23 42 / 0.55)); }
.pp-dialog h3 { margin: 0 0 var(--space-2, 8px); font-size: var(--text-lg, 1.125rem); }
.pp-dialog p { margin: 0 0 var(--space-2, 8px); color: var(--color-text-muted, #58657a); font-size: var(--text-sm, 0.8125rem); }
.pp-dialog ul { margin: 0 0 var(--space-3, 12px); padding-left: 18px; max-height: 200px; overflow: auto; font-size: var(--text-sm, 0.8125rem); }
.pp-dialog-actions { display: flex; gap: var(--space-2, 8px); justify-content: flex-end; flex-wrap: wrap; }
.pp-toast { padding: 8px 14px; border-radius: var(--radius-sm, 6px); background: var(--color-surface, #fff); color: var(--color-text, #172033); border: 1px solid var(--color-border, #dfe4ef); box-shadow: var(--shadow-md, 0 4px 10px rgb(0 0 0 / 0.08)); font-size: var(--text-sm, 0.8125rem); }
.pp-toast--error { border-color: var(--color-error, #dc2626); color: var(--color-error, #dc2626); }
.pp-toast--warn { border-color: var(--color-warning, #b45309); color: var(--color-warning, #b45309); }
.pp-toast--success { border-color: var(--color-success, #15803d); color: var(--color-success, #15803d); }
`;
  document.head.appendChild(style);
}

// ---------------------------------------------------------------- 选项默认值

// 与 contracts.DownloadOptions 的字段一一对应，保证入队请求结构稳定。
function defaultOptions() {
  return {
    mode: 'video',
    preset_id: null,
    container: 'mp4',
    max_height: 1080,
    audio_format: 'mp3',
    audio_quality: '0',
    video_format_id: null,
    audio_format_id: null,
    format_expr: null,
    output_dir: null,
    output_template: null,
    subtitles: false,
    subtitle_langs: ['zh-Hans', 'zh-Hant', 'en'],
    auto_subtitles: true,
    embed_subtitles: false,
    embed_thumbnail: true,
    embed_metadata: true,
    embed_chapters: true,
    clip_start: '',
    clip_end: '',
    sponsorblock_mode: 'off',
    sponsorblock_categories: ['sponsor', 'selfpromo', 'interaction'],
    extra_args: '',
  };
}

export function mountParserPanel(container, store, api) {
  injectStyles();

  const initial = typeof store?.getState === 'function' ? store.getState() || {} : {};
  const state = {
    batch: false,
    loading: false,
    dirty: false,
    presets: Array.isArray(initial.presets) ? initial.presets : [],
    config: initial.config || null,
    results: [],
    errors: [],
    activeIndex: 0,
    options: defaultOptions(),
    playlistQuery: '',
    playlistSelection: new Set(),
    pendingDuplicates: null,
  };
  const ui = {};
  let templateTimer = null;
  let presetReady = false;

  container.innerHTML = `
    <div class="pp">
      <section class="pp-card">
        <div class="pp-card-head">
          <h2 class="pp-title">解析下载</h2>
          <div class="pp-seg" role="group" aria-label="输入方式">
            <button type="button" class="pp-seg-btn" data-action="input-mode" data-value="single" aria-pressed="true">单个链接</button>
            <button type="button" class="pp-seg-btn" data-action="input-mode" data-value="batch" aria-pressed="false">批量多链接</button>
          </div>
        </div>
        <div class="pp-field" data-role="single-field">
          <input type="url" class="pp-input" data-role="url" placeholder="粘贴 YouTube 视频或播放列表链接（粘贴后自动解析）" autocomplete="off" spellcheck="false" aria-label="视频或播放列表链接">
        </div>
        <div class="pp-field" data-role="batch-field" hidden>
          <textarea class="pp-input pp-textarea" data-role="urls" rows="5" placeholder="每行一个链接，空行与 # 开头的注释行会被忽略" aria-label="批量链接"></textarea>
        </div>
        <div class="pp-actions">
          <button type="button" class="pp-btn pp-btn-primary" data-action="parse">解析预览</button>
          <button type="button" class="pp-btn" data-action="enqueue-now">直接按当前预设入队</button>
          <button type="button" class="pp-btn pp-btn-ghost" data-action="clear">清空</button>
          <span class="pp-hint" data-role="input-hint"></span>
        </div>
        <div class="pp-presets" data-role="presets" aria-label="下载预设"></div>
      </section>

      <section class="pp-card">
        <div class="pp-preview" data-role="preview" aria-live="polite"></div>
        <details class="pp-advanced">
          <summary>增强选项</summary>
          <div class="pp-advanced-body">
            <div class="pp-group">
              <h4>字幕</h4>
              <label class="pp-check"><input type="checkbox" data-opt="subtitles"> 下载字幕（可选下载、嵌入中英字幕）</label>
              <div class="pp-inline" data-role="subtitle-langs" hidden>
                ${SUBTITLE_LANGS.map(([value, label]) =>
                  `<label class="pp-check"><input type="checkbox" data-lang="${esc(value)}"> ${esc(label)}</label>`).join('')}
                <label class="pp-check"><input type="checkbox" data-opt="auto_subtitles"> 包含自动字幕</label>
              </div>
              <label class="pp-check"><input type="checkbox" data-opt="embed_subtitles"> 嵌入字幕到容器</label>
            </div>

            <div class="pp-group">
              <h4>嵌入内容</h4>
              <div class="pp-inline">
                <label class="pp-check"><input type="checkbox" data-opt="embed_thumbnail"> 嵌入封面</label>
                <label class="pp-check"><input type="checkbox" data-opt="embed_metadata"> 嵌入元数据</label>
                <label class="pp-check"><input type="checkbox" data-opt="embed_chapters"> 嵌入章节</label>
              </div>
            </div>

            <div class="pp-group">
              <h4>片段裁剪与 SponsorBlock</h4>
              <div class="pp-grid-2">
                <label class="pp-label">开始时间
                  <input type="text" class="pp-input" data-role="clip-start" placeholder="00:01:20 或 80" autocomplete="off">
                </label>
                <label class="pp-label">结束时间
                  <input type="text" class="pp-input" data-role="clip-end" placeholder="00:03:45 或 225" autocomplete="off">
                </label>
              </div>
              <div class="pp-inline">
                <label class="pp-label">SponsorBlock
                  <select class="pp-select" data-opt="sponsorblock_mode">
                    <option value="off">关闭</option>
                    <option value="remove">移除广告片段</option>
                    <option value="mark">标记为章节</option>
                  </select>
                </label>
                <div class="pp-inline" data-role="sponsor-cats" hidden>
                  ${SPONSOR_CATEGORIES.map(([value, label]) =>
                    `<label class="pp-check"><input type="checkbox" data-cat="${esc(value)}"> ${esc(label)}</label>`).join('')}
                </div>
              </div>
            </div>

            <div class="pp-group">
              <h4>输出</h4>
              <label class="pp-label">输出目录（留空使用设置中的下载目录）
                <input type="text" class="pp-input" data-role="output-dir" placeholder="例如 D:\\Downloads\\YTDL" autocomplete="off" spellcheck="false">
              </label>
              <span class="pp-hint" data-role="output-dir-hint"></span>
              <label class="pp-label">命名模板
                <input type="text" class="pp-input" data-role="output-template" autocomplete="off" spellcheck="false">
              </label>
              <span class="pp-tpl-preview" data-role="template-preview"></span>
              <label class="pp-label">高级原生 yt-dlp 参数（原样透传，危险参数由后端拦截）
                <input type="text" class="pp-input" data-role="extra-args" placeholder="例如 --write-description --limit-rate 4M" autocomplete="off" spellcheck="false">
              </label>
            </div>
          </div>
        </details>
      </section>
    </div>
    <dialog class="pp-dialog" data-role="dup-dialog" aria-label="重复下载提示"></dialog>
  `;

  ui.url = container.querySelector('[data-role="url"]');
  ui.urls = container.querySelector('[data-role="urls"]');
  ui.presets = container.querySelector('[data-role="presets"]');
  ui.preview = container.querySelector('[data-role="preview"]');
  ui.hint = container.querySelector('[data-role="input-hint"]');
  ui.dialog = container.querySelector('[data-role="dup-dialog"]');

  // -------------------------------------------------------------- 选项与预设

  const activeMedia = () => state.results[state.activeIndex] || null;
  const presetById = id => state.presets.find(preset => preset.id === id) || null;

  function segmentButtons(entries, current, action) {
    return entries.map(([value, label]) => {
      const active = String(current) === String(value);
      return `<button type="button" class="pp-seg-btn${active ? ' is-active' : ''}" data-action="${action}" `
        + `data-value="${esc(value)}" aria-pressed="${active}">${esc(label)}</button>`;
    }).join('');
  }

  function summaryText() {
    const options = state.options;
    const base = presetById(options.preset_id);
    const head = base ? `基础预设：${base.name}${state.dirty ? '（已微调）' : ''}` : '未选择预设';
    const parts = [];
    if (options.mode === 'video') {
      parts.push(options.max_height ? `最高 ${options.max_height}p` : '最佳画质', String(options.container || 'mp4').toUpperCase());
      if (options.format_expr) parts.push(`自定义 -f ${options.format_expr}`);
    } else if (options.mode === 'audio') {
      parts.push(String(options.audio_format || 'mp3').toUpperCase());
      parts.push(!options.audio_quality || options.audio_quality === '0' ? '最佳音质' : `${options.audio_quality} 音质`);
    } else {
      parts.push(`${options.video_format_id || '—'} + ${options.audio_format_id || '—'}（格式 ID 组合）`);
    }
    if (options.subtitles) parts.push('下载字幕');
    if (options.embed_subtitles) parts.push('嵌入字幕');
    if (options.sponsorblock_mode !== 'off') parts.push(options.sponsorblock_mode === 'remove' ? '移除赞助片段' : '标记赞助片段');
    if (options.clip_start || options.clip_end) parts.push(`片段 ${options.clip_start || '开头'} ~ ${options.clip_end || '结尾'}`);
    return `${head} · ${parts.join(' · ')}`;
  }

  // refresh: 'none' 只改数据；'mode' 重绘模式区；'preview' 整块重绘；'advanced' 同步增强选项。
  function updateOptions(patch, refresh = 'none') {
    state.options = { ...state.options, ...patch };
    state.dirty = true;
    if (refresh === 'mode') refreshModeBody();
    else if (refresh === 'preview') refreshPreview();
    else if (refresh === 'advanced') refreshAdvanced();
  }

  // 预设只覆盖下载形态，保留用户填写的输出目录、命名模板、片段与原生参数。
  function applyPreset(preset, silent = false) {
    if (!preset) return;
    const options = preset.options && typeof preset.options === 'object' ? preset.options : {};
    const keep = {
      output_dir: state.options.output_dir,
      output_template: state.options.output_template,
      extra_args: state.options.extra_args,
      clip_start: state.options.clip_start,
      clip_end: state.options.clip_end,
      sponsorblock_mode: state.options.sponsorblock_mode,
      sponsorblock_categories: [...state.options.sponsorblock_categories],
    };
    state.options = {
      ...defaultOptions(),
      ...options,
      ...keep,
      preset_id: preset.id,
      // 精确流 ID 与预设无关，切换预设时清空以免指向别的视频。
      video_format_id: null,
      audio_format_id: null,
    };
    state.dirty = false;
    refreshPreview();
    refreshAdvanced();
    refreshPresets();
    if (!silent) toast(`已应用预设「${preset.name}」`, 'success');
    scheduleTemplatePreview();
  }

  function refreshPresets() {
    if (!ui.presets) return;
    if (!state.presets.length) {
      ui.presets.innerHTML = '<span class="pp-hint">暂无可用预设。</span>';
      return;
    }
    ui.presets.innerHTML = '<span class="pp-presets-label">预设</span>'
      + state.presets.map(preset => {
        const active = preset.id === state.options.preset_id;
        const tag = preset.builtin ? '' : '<span class="pp-chip-tag">自定义</span>';
        return `<button type="button" class="pp-chip${active ? ' is-active' : ''}" data-action="apply-preset" `
          + `data-preset-id="${esc(preset.id)}" title="${esc(preset.description || preset.name)}" `
          + `aria-pressed="${active}">${esc(preset.name)}${tag}</button>`;
      }).join('');
  }

  async function loadPresets() {
    let presets = state.presets;
    if (!presets.length) {
      try {
        const data = await api.getPresets();
        presets = Array.isArray(data?.presets) ? data.presets : [];
        store?.setState?.({ presets });
      } catch (error) {
        ui.presets.innerHTML = `<span class="pp-hint">预设读取失败：${esc(error.message || '未知错误')}</span>`;
        return;
      }
    }
    state.presets = presets;
    if (!presetReady) {
      presetReady = true;
      // 首次加载按设置里的默认预设初始化下载选项，用户手动选择后不再自动覆盖。
      const target = presetById(state.config?.default_preset_id) || presets[0];
      if (target) {
        applyPreset(target, true);
        return;
      }
    }
    refreshPresets();
  }

  // -------------------------------------------------------------- 输入区

  function updateInputHint() {
    if (!ui.hint) return;
    if (state.loading) {
      ui.hint.textContent = '正在向 yt-dlp 请求元数据…';
      return;
    }
    const count = splitUrls(state.batch ? ui.urls.value : ui.url.value).length;
    ui.hint.textContent = state.batch ? (count ? `已识别 ${count} 个链接` : '每行一个链接') : '';
  }

  function refreshInputMode() {
    container.querySelector('[data-role="single-field"]').hidden = state.batch;
    container.querySelector('[data-role="batch-field"]').hidden = !state.batch;
    for (const button of container.querySelectorAll('[data-action="input-mode"]')) {
      const active = (button.dataset.value === 'batch') === state.batch;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    }
    updateInputHint();
  }

  function setInputMode(mode) {
    const batch = mode === 'batch';
    if (state.batch === batch) return;
    if (batch) {
      const first = splitUrls(ui.url.value)[0];
      if (first && !ui.urls.value.trim()) ui.urls.value = `${first}\n`;
    } else {
      const first = splitUrls(ui.urls.value)[0];
      if (first) ui.url.value = first;
    }
    state.batch = batch;
    refreshInputMode();
  }

  function refreshBusy() {
    const parseButton = container.querySelector('[data-action="parse"]');
    if (parseButton) {
      parseButton.disabled = state.loading;
      parseButton.textContent = state.loading ? '解析中…' : '解析预览';
    }
    const nowButton = container.querySelector('[data-action="enqueue-now"]');
    if (nowButton) nowButton.disabled = state.loading;
    updateInputHint();
  }

  function inputUrls() {
    return splitUrls(state.batch ? ui.urls.value : ui.url.value);
  }

  function clearAll() {
    ui.url.value = '';
    ui.urls.value = '';
    state.results = [];
    state.errors = [];
    state.activeIndex = 0;
    state.playlistQuery = '';
    state.playlistSelection = new Set();
    state.pendingDuplicates = null;
    if (ui.dialog?.open) ui.dialog.close();
    store?.setState?.({ parseResult: null });
    refreshPreview();
    updateInputHint();
  }

  // -------------------------------------------------------------- 解析

  async function parseCurrent() {
    if (state.loading) return;
    const urls = inputUrls();
    if (!urls.length) {
      toast('请先粘贴至少一个链接', 'warn');
      ui.url.focus();
      return;
    }
    state.loading = true;
    state.errors = [];
    refreshBusy();
    try {
      // 单个链接传 {url}，多链接传 {urls}，与 DESIGN.md 的入参保持一致。
      const payload = urls.length === 1 ? { url: urls[0] } : { urls };
      const data = await api.parse(payload);
      state.results = Array.isArray(data?.items) ? data.items : [];
      state.errors = Array.isArray(data?.errors) ? data.errors : [];
      state.activeIndex = 0;
      state.playlistQuery = '';
      state.playlistSelection = new Set();
      store?.setState?.({ parseResult: state.results[0] || null });
      if (!state.results.length && !state.errors.length) toast('解析没有返回任何媒体。', 'warn');
    } catch (error) {
      state.results = [];
      state.errors = [{ url: urls.join('、'), message: error.message || '解析失败' }];
      toast(error.message || '解析失败', 'error');
    } finally {
      state.loading = false;
      refreshBusy();
      refreshPreview();
    }
  }

  // -------------------------------------------------------------- 预览渲染

  function activeThumbnail(media) {
    const url = safeHttpUrl(media?.thumbnail);
    if (!url) return '';
    const hd = hdThumbnail(url);
    return hd && hd !== url
      ? `<img src="${esc(hd)}" data-fallback="${esc(url)}" alt="" loading="lazy" referrerpolicy="no-referrer">`
      : `<img src="${esc(url)}" alt="" loading="lazy" referrerpolicy="no-referrer">`;
  }

  function renderErrors() {
    const rows = state.errors.map(item =>
      `<li>${esc(item?.url || '')}${item?.url ? '：' : ''}${esc(item?.message || '解析失败')}</li>`).join('');
    return `<ul class="pp-errors">${rows}</ul>`;
  }

  function renderMediaHeader(media) {
    const chapters = Array.isArray(media.chapters) ? media.chapters.length : 0;
    const subtitleCount = Array.isArray(media.subtitles) ? media.subtitles.length : 0;
    const autoCount = Array.isArray(media.auto_subtitles) ? media.auto_subtitles.length : 0;
    const pageUrl = safeHttpUrl(media.webpage_url);
    const videoCount = (media.video_formats || []).length;
    const audioCount = (media.audio_formats || []).length;
    const metas = [`<span>频道：${esc(media.uploader || '—')}</span>`];
    if (Number.isFinite(Number(media.duration)) && Number(media.duration) > 0) {
      metas.push(`<span>时长：${esc(formatDuration(media.duration))}</span>`);
    }
    if (media.kind !== 'playlist') {
      metas.push(`<span>章节：${chapters}</span>`);
      metas.push(`<span>字幕：${subtitleCount} 种${autoCount ? `（自动字幕 ${autoCount} 种）` : ''}</span>`);
      metas.push(`<span>视频流：${videoCount} · 音频流：${audioCount}</span>`);
    }
    return `
      <div class="pp-media">
        <div class="pp-cover">${activeThumbnail(media)}</div>
        <div class="pp-media-info">
          <h3 class="pp-media-title">${esc(media.title || '（无标题）')}</h3>
          <div class="pp-meta">${metas.join('')}</div>
          ${pageUrl ? `<a class="pp-link" href="${esc(pageUrl)}" target="_blank" rel="noopener noreferrer">在浏览器中打开原始页面</a>` : ''}
        </div>
      </div>`;
  }

  function renderVideoSection(media) {
    const modes = MODES.map(([value, label]) => {
      const active = state.options.mode === value;
      return `<button type="button" class="pp-seg-btn${active ? ' is-active' : ''}" data-action="set-mode" `
        + `data-value="${value}" aria-pressed="${active}">${esc(label)}</button>`;
    }).join('');
    return `
      ${renderMediaHeader(media)}
      <div class="pp-mode-switch" data-role="mode-switch" role="group" aria-label="下载模式">${modes}</div>
      <div data-role="mode-body"></div>`;
  }

  function renderVideoControls() {
    const options = state.options;
    const resolution = options.max_height == null ? '' : String(options.max_height);
    const exprNote = options.format_expr
      ? `<p class="pp-note">当前使用自定义格式表达式：<code>-f ${esc(options.format_expr)}</code>`
        + '<button type="button" class="pp-btn pp-btn-ghost" data-action="clear-format-expr">改用分辨率选择</button></p>'
      : '';
    return `
      <p class="pp-summary">${esc(summaryText())}</p>
      <div class="pp-controls">
        <div class="pp-control-group">
          <span class="pp-control-label">分辨率</span>
          <div class="pp-seg" role="group" aria-label="分辨率">${segmentButtons(VIDEO_RESOLUTIONS, resolution, 'set-height')}</div>
        </div>
        <div class="pp-control-group">
          <span class="pp-control-label">容器</span>
          <div class="pp-seg" role="group" aria-label="容器">${segmentButtons(CONTAINERS, options.container, 'set-container')}</div>
        </div>
        ${exprNote}
        <p class="pp-hint">浏览器更容易直接播放 MP4；需要保留多音轨或字幕轨时选 MKV。</p>
      </div>`;
  }

  function renderAudioControls() {
    const options = state.options;
    return `
      <p class="pp-summary">${esc(summaryText())}</p>
      <div class="pp-controls">
        <div class="pp-control-group">
          <span class="pp-control-label">音频格式</span>
          <div class="pp-seg" role="group" aria-label="音频格式">${segmentButtons(AUDIO_FORMATS, options.audio_format, 'set-audio-format')}</div>
        </div>
        <div class="pp-control-group">
          <span class="pp-control-label">音质</span>
          <div class="pp-seg" role="group" aria-label="音质">${segmentButtons(AUDIO_QUALITIES, options.audio_quality, 'set-audio-quality')}</div>
        </div>
        <p class="pp-hint">FLAC / WAV 属于无损或未压缩格式，文件会明显更大。</p>
      </div>`;
  }

  function renderStreamRow(format, action, selected, isVideo) {
    const main = isVideo
      ? `${esc(resolutionLabel(format))}${fpsLabel(format.fps) ? ` · ${esc(fpsLabel(format.fps))}` : ''} · ${esc(codecLabel(format.vcodec))}`
      : `${esc(String(format.ext || 'audio').toUpperCase())} · ${esc(codecLabel(format.acodec))}${format.abr ? ` · ${Math.round(format.abr)} kbps` : ''}`;
    const note = format.format_note ? ` · ${esc(format.format_note)}` : '';
    return `
      <button type="button" class="pp-stream-row${selected ? ' is-active' : ''}" data-action="${action}" `
        + `data-format-id="${esc(format.format_id)}" aria-pressed="${selected}">
        <span class="pp-stream-main"><strong>${main}</strong><span>${esc(format.ext ? String(format.ext).toUpperCase() : '')}${note}</span></span>
        <span class="pp-stream-side">${esc(formatFormatSize(format))}<br>id ${esc(format.format_id)}</span>
      </button>`;
  }

  function renderStreamPicker(media) {
    const options = state.options;
    const videos = Array.isArray(media?.video_formats) ? media.video_formats : [];
    const audios = Array.isArray(media?.audio_formats) ? media.audio_formats : [];
    const videoList = videos.length
      ? videos.map(format => renderStreamRow(format, 'pick-video', format.format_id === options.video_format_id, true)).join('')
      : '<p class="pp-hint">没有可分选的视频流（该来源可能只提供已合成格式）。</p>';
    const audioList = audios.length
      ? audios.map(format => renderStreamRow(format, 'pick-audio', format.format_id === options.audio_format_id, false)).join('')
      : '<p class="pp-hint">没有可分选的音频流。</p>';
    const combination = options.video_format_id || options.audio_format_id
      ? `-f "${options.video_format_id || 'bestvideo'}+${options.audio_format_id || 'bestaudio'}"`
      : '尚未选择精确流';
    return `
      <p class="pp-summary">${esc(summaryText())}</p>
      <div class="pp-streams">
        <div>
          <h4>视频流 · ${videos.length}</h4>
          <div class="pp-stream-list">${videoList}</div>
        </div>
        <div>
          <h4>音频流 · ${audios.length}</h4>
          <div class="pp-stream-list">${audioList}</div>
        </div>
      </div>
      <div class="pp-stream-toolbar">
        <span class="pp-hint">组合：<code>${esc(combination)}</code></span>
        <button type="button" class="pp-btn pp-btn-ghost" data-action="clear-streams">清除精确选择</button>
      </div>`;
  }

  function refreshModeBody() {
    for (const button of container.querySelectorAll('[data-role="mode-switch"] [data-action="set-mode"]')) {
      const active = button.dataset.value === state.options.mode;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    }
    const body = container.querySelector('[data-role="mode-body"]');
    if (!body) return;
    const media = activeMedia();
    if (state.options.mode === 'audio') body.innerHTML = renderAudioControls();
    else if (state.options.mode === 'custom') body.innerHTML = renderStreamPicker(media);
    else body.innerHTML = renderVideoControls();
  }

  // 播放列表条目的可入队链接：优先用解析出的 url，其次用 video_id 拼标准观看地址。
  function entryUrl(entry) {
    const url = safeHttpUrl(entry?.url);
    if (url) return url;
    return entry?.video_id ? `https://www.youtube.com/watch?v=${encodeURIComponent(entry.video_id)}` : '';
  }

  function filteredEntries(media) {
    const query = state.playlistQuery.trim().toLowerCase();
    const entries = Array.isArray(media?.entries) ? media.entries : [];
    if (!query) return entries;
    return entries.filter(entry =>
      `${entry.title || ''} ${entry.uploader || ''}`.toLowerCase().includes(query));
  }

  function renderPlaylistSection(media) {
    const total = Number(media.entry_count) || (media.entries || []).length;
    const customNote = state.options.mode === 'custom'
      ? '<p class="pp-note">精确流选择依赖单个视频的格式列表，播放列表入队时会回退到当前预设的视频/音频形态。</p>'
      : '';
    return `
      ${renderMediaHeader(media)}
      <div class="pp-playlist">
        <div class="pp-playlist-head">
          <div>
            <h3>${esc(media.title || '播放列表')}</h3>
            <div class="pp-meta"><span>共 ${total} 个条目</span><span>${esc(summaryText())}</span></div>
          </div>
          <div class="pp-actions">
            <button type="button" class="pp-btn pp-btn-primary" data-action="enqueue-selected">入队选中项</button>
          </div>
        </div>
        ${customNote}
        <div class="pp-toolbar">
          <input type="search" class="pp-input" data-role="playlist-search" value="${esc(state.playlistQuery)}" placeholder="搜索标题或频道" aria-label="搜索播放列表条目">
          <button type="button" class="pp-btn" data-action="playlist-all">全选</button>
          <button type="button" class="pp-btn" data-action="playlist-invert">反选</button>
          <span class="pp-hint" data-role="playlist-count"></span>
        </div>
        <div class="pp-playlist-list" data-role="playlist-list"></div>
      </div>`;
  }

  function renderPlaylistList() {
    const list = container.querySelector('[data-role="playlist-list"]');
    const media = activeMedia();
    if (!list || !media) return;
    const entries = filteredEntries(media);
    const visible = entries.slice(0, MAX_PLAYLIST_ROWS);
    list.innerHTML = visible.length
      ? visible.map(entry => {
        const url = entryUrl(entry);
        const checked = url && state.playlistSelection.has(url);
        return `<label class="pp-entry">
          <input type="checkbox" data-action="toggle-entry" data-url="${esc(url)}"${checked ? ' checked' : ''}${url ? '' : ' disabled'}>
          <span class="pp-entry-index">${esc(entry.index ?? '')}</span>
          <span class="pp-entry-title" title="${esc(entry.title || '')}">${esc(entry.title || entry.video_id || '（无标题）')}</span>
          <span class="pp-entry-dur">${esc(formatDuration(entry.duration))}</span>
        </label>`;
      }).join('')
      : '<p class="pp-empty">没有匹配的条目。</p>';
    if (entries.length > visible.length) {
      list.insertAdjacentHTML('beforeend',
        `<p class="pp-hint">匹配 ${entries.length} 条，仅渲染前 ${MAX_PLAYLIST_ROWS} 条，请用搜索缩小范围。</p>`);
    }
    const selected = filteredEntries(media)
      .filter(entry => state.playlistSelection.has(entryUrl(entry))).length;
    const countEl = container.querySelector('[data-role="playlist-count"]');
    if (countEl) countEl.textContent = `已选 ${selected} / ${entries.length}`;
    const button = container.querySelector('[data-action="enqueue-selected"]');
    if (button) {
      button.textContent = selected ? `入队选中 ${selected} 项` : '入队选中项';
      button.disabled = selected === 0;
    }
  }

  function renderBatchTabs() {
    const items = state.results.map((media, index) => {
      const active = index === state.activeIndex;
      const kindLabel = media.kind === 'playlist' ? `播放列表 ${media.entry_count || (media.entries || []).length} 项` : '单视频';
      return `<button type="button" class="pp-batch-item${active ? ' is-active' : ''}" data-action="select-parsed" `
        + `data-index="${index}" aria-pressed="${active}">
        <span class="pp-batch-index">${index + 1}.</span>
        <span class="pp-batch-title">${esc(media.title || media.url || '（无标题）')}</span>
        <span class="pp-badge">${esc(kindLabel)}</span>
      </button>`;
    }).join('');
    return `<div class="pp-batch-list" role="group" aria-label="批量解析结果">${items}</div>`;
  }

  function attachThumbnailFallbacks() {
    for (const image of ui.preview.querySelectorAll('img[data-fallback]')) {
      image.addEventListener('error', () => {
        const fallback = image.dataset.fallback;
        if (fallback) {
          image.src = fallback;
          delete image.dataset.fallback;
        }
      });
    }
  }

  function refreshPreview() {
    const parts = [];
    if (state.errors.length) parts.push(renderErrors());
    const media = activeMedia();
    if (!media) {
      parts.push('<p class="pp-empty">粘贴链接后点“解析预览”查看媒体信息，或直接用当前预设入队。</p>');
      ui.preview.innerHTML = parts.join('');
      return;
    }
    if (state.batch && state.results.length > 1) parts.push(renderBatchTabs());
    parts.push(media.kind === 'playlist' ? renderPlaylistSection(media) : renderVideoSection(media));
    ui.preview.innerHTML = parts.join('');
    attachThumbnailFallbacks();
    if (media.kind === 'playlist') renderPlaylistList();
    else refreshModeBody();
  }

  // -------------------------------------------------------------- 增强选项

  function effectiveTemplate() {
    return (state.options.output_template || '').trim()
      || state.config?.output_template
      || '%(title)s [%(id)s].%(ext)s';
  }

  function refreshAdvanced() {
    const options = state.options;
    const config = state.config || {};
    for (const input of container.querySelectorAll('[data-opt][type="checkbox"]')) {
      input.checked = Boolean(options[input.dataset.opt]);
    }
    for (const select of container.querySelectorAll('select[data-opt]')) {
      const next = String(options[select.dataset.opt] ?? 'off');
      if (select.value !== next) select.value = next;
    }
    for (const input of container.querySelectorAll('[data-lang]')) {
      input.checked = (options.subtitle_langs || []).includes(input.dataset.lang);
    }
    for (const input of container.querySelectorAll('[data-cat]')) {
      input.checked = (options.sponsorblock_categories || []).includes(input.dataset.cat);
    }
    // 只在值不同时写入，避免打断正在输入的光标位置。
    const syncValue = (role, value) => {
      const input = container.querySelector(`[data-role="${role}"]`);
      if (input && input.value !== value) input.value = value;
    };
    syncValue('output-dir', options.output_dir || '');
    syncValue('output-template', options.output_template || '');
    syncValue('extra-args', options.extra_args || '');
    syncValue('clip-start', options.clip_start || '');
    syncValue('clip-end', options.clip_end || '');

    const dirHint = container.querySelector('[data-role="output-dir-hint"]');
    if (dirHint) dirHint.textContent = config.download_dir ? `设置中的下载目录：${config.download_dir}` : '';
    const templateInput = container.querySelector('[data-role="output-template"]');
    if (templateInput) templateInput.placeholder = `留空则使用默认：${config.output_template || '%(title)s [%(id)s].%(ext)s'}`;

    const langsRow = container.querySelector('[data-role="subtitle-langs"]');
    if (langsRow) langsRow.hidden = !options.subtitles;
    const catsRow = container.querySelector('[data-role="sponsor-cats"]');
    if (catsRow) catsRow.hidden = options.sponsorblock_mode === 'off';
  }

  function scheduleTemplatePreview() {
    if (templateTimer) clearTimeout(templateTimer);
    templateTimer = setTimeout(async () => {
      templateTimer = null;
      const output = container.querySelector('[data-role="template-preview"]');
      if (!output) return;
      const template = effectiveTemplate();
      output.classList.remove('is-invalid');
      try {
        const data = await api.previewTemplate(template);
        if (data?.valid) {
          output.textContent = `文件名预览：${data.preview || ''}`;
        } else {
          output.classList.add('is-invalid');
          output.textContent = data?.message || '模板无效';
        }
      } catch (error) {
        output.classList.add('is-invalid');
        output.textContent = error.message || '模板预览失败';
      }
    }, TEMPLATE_PREVIEW_DELAY);
  }

  // -------------------------------------------------------------- 入队

  // 与 contracts.DownloadOptions 对齐的入队选项快照。
  function optionsPayload() {
    const options = state.options;
    return {
      ...options,
      subtitle_langs: [...(options.subtitle_langs || [])],
      sponsorblock_categories: [...(options.sponsorblock_categories || [])],
      output_dir: (options.output_dir || '').trim() || null,
      output_template: (options.output_template || '').trim() || null,
      clip_start: (options.clip_start || '').trim(),
      clip_end: (options.clip_end || '').trim(),
      extra_args: (options.extra_args || '').trim(),
    };
  }

  function validateOptions() {
    const options = state.options;
    if (options.mode === 'custom' && !options.video_format_id && !options.audio_format_id) {
      return '精确流组合需要先选择视频流或音频流。';
    }
    const start = parseTimecode(options.clip_start);
    const end = parseTimecode(options.clip_end);
    if ((options.clip_start || '').trim() && start === null) return '开始时间格式无效，可用 00:01:20 或 80。';
    if ((options.clip_end || '').trim() && end === null) return '结束时间格式无效，可用 00:03:45 或 225。';
    if (start !== null && end !== null && end <= start) return '结束时间必须晚于开始时间。';
    return '';
  }

  function mediaToItem(media) {
    return {
      url: safeHttpUrl(media.webpage_url) || media.url || '',
      title: media.title || '',
      thumbnail: media.thumbnail || '',
      extractor: media.extractor || '',
      video_id: media.video_id || '',
      duration: media.duration ?? null,
      options: optionsPayload(),
      allow_duplicate: false,
    };
  }

  function playlistItems(media, entries) {
    return entries.map(entry => ({
      url: entryUrl(entry),
      title: entry.title || '',
      thumbnail: entry.thumbnail || media.thumbnail || '',
      extractor: media.extractor || '',
      video_id: entry.video_id || '',
      duration: entry.duration ?? null,
      options: optionsPayload(),
      allow_duplicate: false,
    })).filter(item => item.url);
  }

  function openDuplicateDialog(duplicates, items) {
    state.pendingDuplicates = { duplicates, items };
    if (!ui.dialog) return;
    const rows = duplicates.map(entry =>
      `<li>${esc(entry?.url || '')}${entry?.existing?.title ? ` — 已有：${esc(entry.existing.title)}` : ''}</li>`).join('');
    ui.dialog.innerHTML = `
      <h3>发现 ${duplicates.length} 个重复下载</h3>
      <p>以下链接已存在于下载历史，可跳过它们，或仍然强制重复下载。</p>
      <ul>${rows}</ul>
      <div class="pp-dialog-actions">
        <button type="button" class="pp-btn" data-action="dup-skip">跳过重复</button>
        <button type="button" class="pp-btn pp-btn-primary" data-action="dup-force">仍强制重复下载</button>
      </div>`;
    if (typeof ui.dialog.showModal === 'function') {
      ui.dialog.showModal();
    } else {
      // 极旧浏览器降级为确认框，行为一致。
      const force = window.confirm(`发现 ${duplicates.length} 个重复下载，是否仍强制重复下载？`);
      state.pendingDuplicates = null;
      if (force) submitTasks(duplicates.map(entry => entry?.url), items, true);
    }
  }

  async function submitItems(items) {
    if (!items.length) {
      toast('没有可入队的条目。', 'warn');
      return;
    }
    await submitTasks(items.map(item => item.url), items, false);
  }

  async function submitTasks(urls, items, allowDuplicate) {
    const urlSet = new Set(urls.filter(Boolean));
    const matched = items.filter(item => urlSet.has(item.url));
    // 强制重复时若接口回报的 url 与请求不完全一致，退化为整批提交，避免误吞条目。
    const chosen = matched.length ? matched : (allowDuplicate ? items : []);
    const payload = chosen.map(item => ({ ...item, allow_duplicate: allowDuplicate }));
    if (!payload.length) {
      toast('没有可入队的条目。', 'warn');
      return;
    }
    try {
      const data = await api.createTasks(payload);
      const created = Array.isArray(data?.created) ? data.created : [];
      const duplicates = Array.isArray(data?.duplicates) ? data.duplicates : [];
      if (created.length) {
        toast(`已入队 ${created.length} 个任务${allowDuplicate ? '（强制重复）' : ''}。`, 'success');
      }
      if (duplicates.length) openDuplicateDialog(duplicates, items);
      else if (!created.length) toast('服务未创建任务，请检查输入链接。', 'warn');
    } catch (error) {
      toast(error.message || '入队失败', 'error');
    }
  }

  function enqueuePreviewed() {
    const media = activeMedia();
    if (!media) {
      toast('请先解析链接，或使用“直接按当前预设入队”。', 'warn');
      return;
    }
    const problem = validateOptions();
    if (problem) {
      toast(problem, 'warn');
      return;
    }
    if (media.kind === 'playlist') {
      const selected = filteredEntries(media).filter(entry => state.playlistSelection.has(entryUrl(entry)));
      const entries = selected.length ? selected : filteredEntries(media);
      submitItems(playlistItems(media, entries));
      return;
    }
    submitItems([mediaToItem(media)]);
  }

  async function enqueueFromInput() {
    const urls = inputUrls();
    if (!urls.length) {
      toast('请先粘贴至少一个链接', 'warn');
      return;
    }
    const problem = validateOptions();
    if (problem) {
      toast(problem, 'warn');
      return;
    }
    // 已解析过的链接直接复用标题、封面等信息，未解析的链接交给后端。 
    const items = [];
    for (const url of urls) {
      const media = state.results.find(item =>
        safeHttpUrl(item.webpage_url) === url || item.url === url);
      // 播放列表链接按单个任务入队；逐条目入队请在预览区勾选后使用“入队选中项”。
      items.push(media ? mediaToItem(media) : {
        url,
        title: '',
        thumbnail: '',
        extractor: '',
        video_id: '',
        duration: null,
        options: optionsPayload(),
        allow_duplicate: false,
      });
    }
    await submitItems(items);
  }

  // -------------------------------------------------------------- 事件绑定

  function toggleLang(lang, checked) {
    const current = new Set(state.options.subtitle_langs || []);
    if (checked) current.add(lang);
    else current.delete(lang);
    updateOptions({ subtitle_langs: [...current] });
  }

  function toggleCategory(category, checked) {
    const current = new Set(state.options.sponsorblock_categories || []);
    if (checked) current.add(category);
    else current.delete(category);
    updateOptions({ sponsorblock_categories: [...current] });
  }

  function toggleEntry(url, checked) {
    if (!url) return;
    if (checked) state.playlistSelection.add(url);
    else state.playlistSelection.delete(url);
    renderPlaylistList();
  }

  function onClick(event) {
    if (event.target.closest('input, select, textarea')) return;
    const actionEl = event.target.closest('[data-action]');
    if (!actionEl || !container.contains(actionEl)) return;
    switch (actionEl.dataset.action) {
      case 'input-mode':
        setInputMode(actionEl.dataset.value);
        break;
      case 'parse':
        parseCurrent();
        break;
      case 'enqueue-now':
        enqueueFromInput();
        break;
      case 'clear':
        clearAll();
        break;
      case 'apply-preset': {
        const preset = presetById(actionEl.dataset.presetId);
        if (preset) applyPreset(preset);
        break;
      }
      case 'set-mode':
        updateOptions({ mode: actionEl.dataset.value }, 'mode');
        break;
      case 'set-height':
        // 手动选择分辨率意味着放弃预设里的自定义 -f 表达式。
        updateOptions({ max_height: actionEl.dataset.value === '' ? null : Number(actionEl.dataset.value), format_expr: null }, 'mode');
        break;
      case 'set-container':
        updateOptions({ container: actionEl.dataset.value }, 'mode');
        break;
      case 'set-audio-format':
        updateOptions({ audio_format: actionEl.dataset.value }, 'mode');
        break;
      case 'set-audio-quality':
        updateOptions({ audio_quality: actionEl.dataset.value }, 'mode');
        break;
      case 'clear-format-expr':
        updateOptions({ format_expr: null }, 'mode');
        break;
      case 'pick-video': {
        const next = state.options.video_format_id === actionEl.dataset.formatId ? null : actionEl.dataset.formatId;
        updateOptions({ video_format_id: next }, 'mode');
        break;
      }
      case 'pick-audio': {
        const next = state.options.audio_format_id === actionEl.dataset.formatId ? null : actionEl.dataset.formatId;
        updateOptions({ audio_format_id: next }, 'mode');
        break;
      }
      case 'clear-streams':
        updateOptions({ video_format_id: null, audio_format_id: null }, 'mode');
        break;
      case 'select-parsed':
        state.activeIndex = Number(actionEl.dataset.index) || 0;
        state.playlistQuery = '';
        state.playlistSelection = new Set();
        refreshPreview();
        break;
      case 'playlist-all':
      case 'playlist-invert': {
        const media = activeMedia();
        if (!media) break;
        const entries = filteredEntries(media);
        if (actionEl.dataset.action === 'playlist-all') {
          for (const entry of entries) {
            const url = entryUrl(entry);
            if (url) state.playlistSelection.add(url);
          }
        } else {
          for (const entry of entries) {
            const url = entryUrl(entry);
            if (!url) continue;
            if (state.playlistSelection.has(url)) state.playlistSelection.delete(url);
            else state.playlistSelection.add(url);
          }
        }
        renderPlaylistList();
        break;
      }
      case 'enqueue-selected':
        enqueuePreviewed();
        break;
      case 'dup-skip':
        state.pendingDuplicates = null;
        if (ui.dialog?.open) ui.dialog.close();
        toast('已跳过重复项，其余任务保持入队。', 'info');
        break;
      case 'dup-force': {
        const pending = state.pendingDuplicates;
        state.pendingDuplicates = null;
        if (ui.dialog?.open) ui.dialog.close();
        if (pending) {
          const duplicateUrls = pending.duplicates.map(entry => entry?.url).filter(Boolean);
          submitTasks(duplicateUrls, pending.items, true);
        }
        break;
      }
      default:
        break;
    }
  }

  function onInput(event) {
    const target = event.target;
    const role = target?.dataset?.role;
    if (!role) return;
    if (role === 'playlist-search') {
      state.playlistQuery = target.value;
      renderPlaylistList();
      return;
    }
    if (role === 'url' || role === 'urls') {
      updateInputHint();
      return;
    }
    if (role === 'output-template') {
      updateOptions({ output_template: target.value });
      scheduleTemplatePreview();
      return;
    }
    const keyMap = {
      'output-dir': 'output_dir',
      'extra-args': 'extra_args',
      'clip-start': 'clip_start',
      'clip-end': 'clip_end',
    };
    const key = keyMap[role];
    if (key) updateOptions({ [key]: target.value });
  }

  function onChange(event) {
    const target = event.target;
    if (target?.dataset?.action === 'toggle-entry') {
      toggleEntry(target.dataset.url, target.checked);
      return;
    }
    if (target?.dataset?.lang) {
      toggleLang(target.dataset.lang, target.checked);
      return;
    }
    if (target?.dataset?.cat) {
      toggleCategory(target.dataset.cat, target.checked);
      return;
    }
    const key = target?.dataset?.opt;
    if (!key) return;
    if (target.type === 'checkbox') updateOptions({ [key]: target.checked }, 'advanced');
    else updateOptions({ [key]: target.value }, 'advanced');
  }

  function onKeydown(event) {
    if (event.key !== 'Enter') return;
    if (event.target === ui.url || event.target === ui.urls) {
      event.preventDefault();
      parseCurrent();
    }
  }

  // 单链接输入框粘贴后自动解析，省去再点一次按钮。
  function onPaste() {
    setTimeout(() => {
      if (!state.loading && splitUrls(ui.url.value).length) parseCurrent();
    }, 60);
  }

  container.addEventListener('click', onClick);
  container.addEventListener('input', onInput);
  container.addEventListener('change', onChange);
  container.addEventListener('keydown', onKeydown);
  ui.url.addEventListener('paste', onPaste);

  // -------------------------------------------------------------- 外部状态同步

  const unsubscribe = typeof store?.subscribe === 'function'
    ? store.subscribe(current => {
      if (Array.isArray(current?.presets) && current.presets !== state.presets) {
        state.presets = current.presets;
        refreshPresets();
      }
      if (current?.config && current.config !== state.config) {
        state.config = current.config;
        refreshAdvanced();
      }
    })
    : null;

  refreshInputMode();
  refreshBusy();
  refreshAdvanced();
  refreshPresets();
  refreshPreview();
  loadPresets();
  scheduleTemplatePreview();

  // 返回清理入口，便于切换标签页时解除订阅。
  return {
    refresh: () => refreshPreview(),
    destroy() {
      if (templateTimer) clearTimeout(templateTimer);
      unsubscribe?.();
      container.innerHTML = '';
    },
  };
}

export default mountParserPanel;
