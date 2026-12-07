// 研读 · 前端入口：路由、侧栏对话列表、启动
import { $, esc, ic, api, toast, state, hydrate } from './core.js';
import { newChat, openThread } from './chat.js';
import { setView } from './panel.js';
import { loadNotes, loadNoteCount } from './notes.js';
import { loadLibrary } from './library.js';
import { loadWrite, loadDraftCount } from './write.js';
import { loadSettings } from './settings.js';
import { loadProjects } from './projects.js';
import { pollIntake } from './intake.js';
import { maybeWelcome } from './welcome.js';

// ---------- 路由 ----------
function show(view) {
  for (const v of ['chat', 'notes', 'write', 'library']) $(`#view-${v}`).hidden = v !== view;
  document.querySelectorAll('[data-nav]').forEach(a => a.classList.toggle('on', a.dataset.nav === view));
  setView(view);
}
export function route() {
  const h = location.hash || '#/';
  let m;
  if (h.startsWith('#/notes')) { show('notes'); loadNotes(decodeURIComponent(h.slice(8))); }
  else if (h.startsWith('#/write')) { show('write'); loadWrite(decodeURIComponent(h.slice(8))).catch(e => toast(e.message, true)); }
  else if (h === '#/library') { show('library'); loadLibrary(); }
  else if ((m = h.match(/^#\/t\/([0-9a-f]{12})$/))) { show('chat'); openThread(m[1]); }
  else { show('chat'); newChat(); }
  renderThreads();
}

// ---------- 侧栏 ----------
export async function loadThreads() {
  state.threads = await api('/api/threads');
  renderThreads();
}
export function renderThreads() {
  const box = $('#threads');
  if (!state.threads.length) { box.innerHTML = '<div class="none">还没有研究记录</div>'; return; }
  box.innerHTML = state.threads.map(t => {
    const running = t.running || (state.streaming && state.live && state.live.id === t.id);
    const on = state.cur && state.cur.id === t.id && !$('#view-chat').hidden;
    return `<a class="thread${on ? ' on' : ''}" href="#/t/${t.id}" title="${esc(t.title)}">
      ${running ? '<span class="dot"></span>' : ''}<span class="t-name">${esc(t.title)}</span>
      <button class="del" data-del="${t.id}" title="删除">${ic('trash')}</button></a>`;
  }).join('');
}
$('#threads').addEventListener('click', async e => {
  const b = e.target.closest('[data-del]');
  if (!b) return;
  e.preventDefault(); e.stopPropagation();
  const t = state.threads.find(x => x.id === b.dataset.del);
  if (!confirm(`删除「${t ? t.title : ''}」这条研究记录？`)) return;
  try {
    await api(`/api/threads/${b.dataset.del}`, { method: 'DELETE' });
    if (state.cur && state.cur.id === b.dataset.del) location.hash = '#/';
    loadThreads();
  } catch (err) { toast(err.message, true); }
});

// ---------- 启动 ----------
$('#newBtn').addEventListener('click', () => { if (location.hash === '#/' || !location.hash) newChat(); else location.hash = '#/'; });
window.addEventListener('hashchange', route);
hydrate();
Promise.all([loadSettings(), loadProjects(), loadThreads(), loadNoteCount(), loadDraftCount(), pollIntake()]).then(maybeWelcome).catch(e => toast(e.message, true)).finally(route);
