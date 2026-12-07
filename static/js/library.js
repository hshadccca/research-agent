// 资料库：文件列表、索引状态（点文件在右侧「原文」里打开，见 reader.js）
import { $, esc, api, toast, state, fmtTime } from './core.js';
import { loadProjects } from './projects.js';
import { openFile, closeDoc } from './reader.js';
import { loadIntake } from './intake.js';

// ---------- 资料库 ----------
export async function loadLibrary() {
  try { state.lib = await api('/api/library'); }
  catch (e) { toast(e.message, true); return; }
  $('#libRoot').textContent = state.lib.root;
  $('#libCount').textContent = state.lib.files.length;
  renderLibrary();
  loadIndex(true);
  loadIntake();
}

// 检索范围：资料库文件 + 本项目的笔记（笔记也参与检索）
const scope = st => `${st.files - st.notes} 个文件${st.notes ? ` + ${st.notes} 篇笔记` : ''}`;
// 语义索引状态：下载模型或建索引时每 1.5 秒刷新一次
let idxTimer = 0;
async function loadIndex(kick) {
  clearTimeout(idxTimer);
  let st;
  try { st = await api('/api/index', { method: kick ? 'POST' : 'GET' }); } catch (e) { return; }
  const box = $('#idxStatus');
  // 关键词索引现在也在后台建，所以「indexing」不只代表语义那一路
  const busy = st.phase === 'downloading' || st.phase === 'indexing';
  const kwDone = st.kw_indexed === st.kw_files;
  let html;
  if (st.phase === 'downloading') {
    const pct = st.total ? Math.floor(st.done * 100 / st.total) : 0;
    html = `<span class="dot busy"></span>正在下载语义模型 ${pct}% · ${(st.done / 1048576).toFixed(0)}/${(st.total / 1048576).toFixed(0)} MB`;
  } else if (st.phase === 'indexing') {
    html = `<span class="dot busy"></span>正在建立检索索引 ${st.done}/${st.total}${st.current ? ` · ${esc(st.current)}` : ''}`;
  } else if (st.phase === 'error') {
    html = `<span class="dot bad"></span><span class="idx-err" title="${esc(st.error)}">索引出错：${esc(st.error)}</span><button class="link" data-idx-retry>重试</button>`;
  } else if (!st.enabled) {
    html = `<span class="dot ok"></span>关键词索引已就绪 · ${scope(st)} · 语义检索已关闭 <button class="link" data-open-settings>开启</button>`;
  } else if (kwDone && st.indexed === st.files) {
    html = `<span class="dot ok"></span>检索索引已就绪 · ${scope(st)} · ${st.chunks} 段`;
  } else {
    html = `<span class="dot"></span>关键词 ${st.kw_indexed}/${st.kw_files} 个文件 · 语义 ${st.indexed}/${st.files}`;
    if (st.error) html += ` · <span class="idx-err" title="${esc(st.error)}">语义未就绪</span><button class="link" data-idx-retry>重试</button>`;
  }
  box.innerHTML = html;
  if (busy && !$('#view-library').hidden) idxTimer = setTimeout(() => loadIndex(false), 1500);
}
$('#idxStatus').addEventListener('click', e => { if (e.target.closest('[data-idx-retry]')) loadIndex(true); });
function renderLibrary() {
  const lib = state.lib;
  const box = $('#libTable');
  if (!lib.exists) { box.innerHTML = '<div class="lib-empty"><b>文件夹不存在</b>点右上角「更换文件夹」重新选择。</div>'; return; }
  if (!lib.files.length) { box.innerHTML = '<div class="lib-empty"><b>资料库是空的</b>把 PDF、Word、Markdown、TXT、网页文件放进这个文件夹即可，子文件夹也会被检索。</div>'; return; }
  const q = $('#libSearch').value.trim().toLowerCase();
  const files = lib.files.filter(f => !q || f.path.toLowerCase().includes(q));
  box.innerHTML = `<div class="f-row head"><span>名称（${files.length}）</span><span>大小</span><span>修改时间</span></div>` +
    (files.length ? files.map(f => {
      const dir = f.path.includes('/') ? f.path.slice(0, f.path.lastIndexOf('/')) : '';
      return `<button class="f-row" data-file="${esc(f.path)}"><span class="f-name"><span class="ft ${esc(f.ext)}">${esc(f.ext.slice(0, 4))}</span>
        <span class="fn"><div>${esc(f.name)}</div>${dir ? `<div>${esc(dir)}</div>` : ''}</span></span>
        <span class="f-size">${esc(f.size)}</span><span class="f-date">${fmtTime(f.mtime)}</span></button>`;
    }).join('') : '<div class="lib-empty">没有匹配的文件</div>');
}
$('#libSearch').addEventListener('input', () => state.lib && renderLibrary());
$('#libTable').addEventListener('click', e => { const f = e.target.closest('[data-file]'); if (f) openFile(f.dataset.file); });
$('#libOpen').addEventListener('click', () => api('/api/library/open', { method: 'POST', body: { path: '' } }).catch(err => toast(err.message, true)));
$('#libChange').addEventListener('click', async () => {
  try {
    const { path } = await api('/api/pick-folder', { method: 'POST' });
    if (!path) return;
    await api(`/api/projects/${state.projects.active}`, { method: 'PUT', body: { library_dir: path } });
    closeDoc();
    await loadProjects();
    await loadLibrary();
    toast('已更换这个项目的资料库');
  } catch (err) { toast(err.message, true); }
});
