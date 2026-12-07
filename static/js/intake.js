// 资料自动进来：资料库文件夹的「最近进来」、左侧的「新」字数、网页剪藏（存成本项目的笔记）
import { $, esc, api, toast, fmtTime } from './core.js';
import { openFile } from './reader.js';
import { loadNoteCount } from './notes.js';

let info = null;

// 左侧「资料库」旁的「新 3」：后台每 10 秒看一遍文件夹，这里 30 秒问一次就够
export async function pollIntake() {
  try { info = await api('/api/intake'); } catch (_) { return; }
  const n = $('#view-library').hidden ? info.unread : 0;
  $('#libNew').hidden = !n;
  $('#libNew').textContent = `新 ${n}`;
}
setInterval(pollIntake, 30000);

// 资料库页打开时：马上看一遍文件夹，列出最近进来的文件，并把「新」清零
export async function loadIntake() {
  try {
    await api('/api/intake/scan', { method: 'POST' });
    info = await api('/api/intake');
    if (info.unread) await api('/api/intake/read', { method: 'POST' });
  } catch (e) { toast(e.message, true); return; }
  $('#libNew').hidden = true;
  const ocr = info.ocr;
  $('#libWatch').textContent = '放进文件夹的文件自动建索引 · 图里的字：'
    + (!ocr.available ? `识别不了（${ocr.reason}）` : ocr.enabled ? '自动识别' : '不识别（设置里可打开）');
  $('#libWatch').title = `每 ${info.interval} 秒看一遍文件夹；研读关着时放进来的文件，打开后也会列在「最近进来」`;
  renderRecent(info.recent);
}

function renderRecent(items) {
  const box = $('#libRecent');
  box.hidden = !items.length;
  if (!items.length) return;
  const shown = items.slice(0, 8);
  box.innerHTML = `<div class="rc-head"><b>最近进来</b><span>${items.length > shown.length ? `共 ${items.length} 个，显示最近 ${shown.length} 个` : ''}</span></div>` +
    shown.map(r => `<button class="rc-row" data-file="${esc(r.path)}"><span class="rc-kind${r.kind === 'new' ? ' new' : ''}">${r.kind === 'new' ? '新' : '改过'}</span>
      <span class="rc-name">${esc(r.path)}</span><span class="rc-time">${fmtTime(r.at)}</span></button>`).join('');
}
$('#libRecent').addEventListener('click', e => { const b = e.target.closest('[data-file]'); if (b) openFile(b.dataset.file); });

// ---------- 网页剪藏 ----------
// 存成本项目的笔记（资料库文件夹只读不写），同一网址剪过就直接给出原来那篇
export async function clipUrl(url) {
  const r = await api('/api/intake/clip', { method: 'POST', body: { url } });
  loadNoteCount();
  return r;
}

$('#clipForm').addEventListener('submit', async e => {
  e.preventDefault();
  const url = $('#clipUrl').value.trim();
  if (!url) return;
  const btn = $('#clipBtn'), msg = $('#clipMsg');
  btn.disabled = true;
  btn.textContent = '正在剪藏…';
  msg.hidden = true;
  try {
    const { note, created } = await clipUrl(url);
    $('#clipUrl').value = '';
    msg.className = 'clip-msg';
    msg.innerHTML = `${created ? '已剪藏为笔记' : '这个网址剪藏过了'}<a href="#/notes/${encodeURIComponent(note.name)}">《${esc(note.title)}》</a>，现在就能检索和引用。`;
  } catch (err) {
    msg.className = 'clip-msg bad';
    msg.textContent = err.message;
  }
  msg.hidden = false;
  btn.disabled = false;
  btn.textContent = '剪藏';
});
