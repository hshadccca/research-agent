// 对话：消息渲染、引用核对、输入与流式接收
import { $, esc, ic, api, stream, toast, state, TOOL_ICON, currentProject } from './core.js';
import { loadThreads } from './main.js';
import { loadNoteCount } from './notes.js';
import { openSettings } from './settings.js';
import { openFile, openNote } from './reader.js';
import { renderPanel } from './panel.js';
import { attachBusy, clearAttachments, withAttachments } from './attach.js';

// ---------- 对话 ----------
const CHIPS = [
  { b: '盘点资料库', t: '资料库里都有哪些资料？按主题分类列给我，每类说一两句内容概要。' },
  { b: '讲懂一份文件', t: '把「」讲给我听：先说它是干什么的、分几部分，再列术语表、逐部分讲清楚，图里的内容也要讲，最后出几道题考考我。' },
  { b: '带出处的综述', t: '根据资料库，总结关于「」的主要观点，每条标注出处。' },
  { b: '调研并存笔记', t: '帮我调研「」的最新进展，整理成一篇笔记保存。' },
];
// 示例资料（示例资料/ 文件夹）配的问题：每个都要合着几份文件读，答案里有能核对的数字
export const SAMPLE_QUESTIONS = [
  '三个分馆里，哪个 2025 年借阅量增长最快？可能是什么原因？',
  '读者最不满意的是什么？图书馆打算怎么改？',
  '西桥馆 2025 年的借阅量为什么下降了？2026 年有什么补救？',
];
export const START_QUESTIONS = [CHIPS[0].t];
export function renderEmpty() {
  const s = state.settings, pj = state.projects, cur = currentProject();
  const banner = $('#setupBanner');
  if (s && !s.model_ready) {
    banner.innerHTML = `${ic('alert')}<span>还没有连上模型。跟着向导走三步，就能问出第一个带出处的回答。</span><button class="btn" data-open-welcome>开始设置</button>`;
    banner.hidden = false;
  } else if (cur && !cur.library_exists) {
    banner.innerHTML = `${ic('alert')}<span>「${esc(cur.name)}」的资料库文件夹不存在，请重新选择。</span><button class="btn" data-open-project>项目设置</button>`;
    banner.hidden = false;
  } else if (pj && pj.library_files === 0) {
    banner.innerHTML = `${ic('folder')}<span>资料库还是空的。把资料放进去，或换成你已有的资料文件夹。</span><button class="btn" data-go-lib>看看资料库</button>`;
    banner.hidden = false;
  } else banner.hidden = true;
  $('#chips').innerHTML = chips().map((c, i) => `<button class="chip" data-chip="${i}"><b>${c.b}</b>${esc(c.t)}</button>`).join('');
}
const chips = () => currentProject()?.sample ? SAMPLE_QUESTIONS.map(t => ({ b: '试试示例', t })) : CHIPS;
$('#chips').addEventListener('click', e => {
  const b = e.target.closest('[data-chip]');
  if (!b) return;
  const t = chips()[+b.dataset.chip].t;
  const input = $('#input');
  input.value = t;
  autosize();
  input.focus();
  const at = t.indexOf('」');
  if (at > 0) input.setSelectionRange(at, at);
  updateComposer();
});
document.addEventListener('click', e => {
  if (e.target.closest('[data-open-settings]')) openSettings();
  if (e.target.closest('[data-go-lib]')) location.hash = '#/library';
});

export function newChat() {
  state.cur = null;
  editing = null;
  $('#chatTitle').textContent = '';
  renderConv();
  renderPanel();
  updateComposer();
  setTimeout(() => $('#input').focus(), 0);
}

let pollTimer = null;
export async function openThread(id) {
  clearTimeout(pollTimer);
  editing = null;
  if (state.live && state.live.id === id) {
    state.cur = state.live;
  } else {
    try { state.cur = await api(`/api/threads/${id}`); }
    catch (e) { toast(e.message, true); location.hash = '#/'; return; }
    if (state.cur.running) pollTimer = setTimeout(() => { if (state.cur && state.cur.id === id) openThread(id); }, 2000);
  }
  $('#chatTitle').textContent = state.cur.title;
  renderConv();
  renderPanel();
  updateComposer();
  scrollBottom(true);
}

const elFor = new WeakMap();
function renderConv() {
  const conv = $('#conv');
  const items = state.cur ? state.cur.display : [];
  $('#empty').hidden = items.length > 0;
  $('#exportWrap').hidden = !(state.cur && state.cur.id && items.length);
  conv.innerHTML = '';
  items.forEach((it, idx) => {
    const el = document.createElement('div');
    if (it.kind === 'user') {
      el.className = 'msg-user';
      el.dataset.idx = idx;
      el.innerHTML = editing === idx ? editHTML(it.text) : userHTML(it.text, idx);
    } else {
      el.className = 'msg-ai';
      el.dataset.idx = idx;
      elFor.set(it, el);
      el.innerHTML = assistantHTML(it, idx);
    }
    conv.appendChild(el);
  });
}

// ---------- 改了再发、重新生成 ----------
let editing = null;   // 正在改的那句用户的话（界面记录里的位置）
function userHTML(text, idx) {
  return `<div class="bubble">${esc(text)}</div>
    <div class="msg-tools user-tools"><button class="icon-btn" data-copy-q="${idx}" title="复制">${ic('copy')}</button>
    <button class="icon-btn" data-edit="${idx}" title="改了再发">${ic('edit')}</button></div>`;
}
function editHTML(text) {
  return `<div class="bubble editing"><textarea class="edit-box" spellcheck="false">${esc(text)}</textarea>
    <div class="edit-foot"><button class="btn sm" data-edit-cancel>取消</button><button class="btn sm primary" data-edit-send>发送</button></div></div>`;
}
const laterTurns = idx => state.cur.display.slice(idx + 1).filter(d => d.kind === 'user').length;
function startEdit(idx) {
  if (state.streaming) { toast('正在回答，等它结束或先停止', true); return; }
  editing = idx;
  renderConv();
  const box = $(`.msg-user[data-idx="${idx}"] .edit-box`);
  box.style.height = Math.min(box.scrollHeight + 2, 320) + 'px';
  box.focus();
  box.setSelectionRange(box.value.length, box.value.length);
}
function finishEdit(idx, text) {
  const n = laterTurns(idx);
  if (n && !confirm(`从这句重新问，后面的 ${n} 轮对话会删掉（存过的笔记不受影响）。确定吗？`)) return;
  editing = null;
  send(text, idx);
}
function regenerate(idx) {
  if (state.streaming) return;
  send(state.cur.display[idx - 1].text, idx - 1);
}

const raf = new Map();
function paint(disp) {
  if (raf.has(disp)) return;
  raf.set(disp, requestAnimationFrame(() => {
    raf.delete(disp);
    const el = elFor.get(disp);
    if (!el || !el.isConnected) return;
    const stick = nearBottom();
    el.innerHTML = assistantHTML(disp, +el.dataset.idx);
    if (stick) scrollBottom();
  }));
}

function groupSummary(tools) {
  const running = tools.find(t => t.status === 'running');
  if (running) return `<span class="spin"></span><span>${esc(running.label)}${running.detail ? ' · ' + esc(running.detail) : ''}</span>`;
  const counts = {};
  tools.forEach(t => { counts[t.label] = (counts[t.label] || 0) + 1; });
  const errs = tools.filter(t => t.status === 'error').length;
  const txt = Object.entries(counts).map(([k, n]) => n > 1 ? `${k} ${n} 次` : k).join(' · ');
  return `${ic('check')}<span>${esc(txt)}${errs ? ` · <span style="color:var(--danger)">${errs} 个出错</span>` : ''}</span>`;
}
function stepHTML(t) {
  let detail = esc(t.detail || '');
  if (t.name === 'fetch_webpage' && t.detail) detail = `<a href="${esc(t.detail)}" target="_blank" rel="noopener">${esc(t.detail)}</a>`;
  if ((t.name === 'read_document' || t.name === 'view_image') && t.detail) detail = `<a href="#" data-file="${esc(t.detail.split(' · ')[0])}">${esc(t.detail)}</a>`;
  if (t.name === 'read_note' && t.detail) detail = `<a href="#" data-note="${esc(t.detail)}">${esc(t.detail)}</a>`;
  if ((t.name === 'save_note' || t.name === 'edit_note') && t.detail) detail = `<a href="#/notes/${encodeURIComponent(t.detail)}">${esc(t.detail)}</a>`;
  const status = t.status === 'running' ? '<span class="spin"></span>'
    : t.status === 'error' ? `${esc(t.summary || '出错')}` : esc(t.summary || '');
  return `<div class="step ${t.status}"><span class="s-ico">${ic(TOOL_ICON[t.name] || 'file')}</span>
    <span class="s-label">${esc(t.label)}</span><span class="s-detail">${detail}</span><span class="s-sum">${status}</span></div>`;
}
// ---------- 引用核对 ----------
const CITE_BAD = { weak: '关联较弱', partial: '只读过一部分', unread: '没读过原文', nolines: '没写行号', missing: '找不到', orphan: '来源里没有' };
function decorateCites(html, cites) {
  if (!cites) return html;
  const map = new Map(cites.map(c => [String(c.n), c]));
  return html.replace(/<sup class="cite">(\d+)<\/sup>/g, (m, n) => {
    const c = map.get(n);
    if (!c) return m;
    const lines = c.start ? ` 第 ${c.start}-${c.end} 行` : '';
    const where = c.type === 'file' ? c.path + lines : c.type === 'note' ? `笔记《${c.name}》${lines}` : (c.title || c.url || '');
    return `<sup class="cite s-${c.status}" data-cite="${n}" title="${esc(where ? `${where}\n${c.note}` : c.note)}">${n}</sup>`;
  });
}
function citeCheckHTML(cites, idx) {
  const bad = cites.filter(c => c.status !== 'verified');
  const unlinked = cites.filter(c => c.unlinked).length;
  const hint = unlinked ? `（其中 ${unlinked} 条正文没标角标，无法判断支持哪句结论）` : '';
  if (!bad.length) return `<div class="cite-check ok">${ic('check')}<span>${cites.length} 条引用都已读过对应原文${hint}</span></div>`;
  const list = bad.map(c => `<span class="cc-item"><sup class="cite s-${c.status}" data-cite="${c.n}">${c.n}</sup>${esc(CITE_BAD[c.status] || c.note)}</span>`).join('');
  return `<div class="cite-check">${ic('alert')}<span>引用核对：${cites.length - bad.length}/${cites.length} 条已读过原文${hint}</span>${list}
    <button class="btn ghost sm" data-fix-cites="${idx}">让助手修正</button></div>`;
}
function openCite(d, n) {
  const c = (d.citations || []).find(x => String(x.n) === String(n));
  if (!c) return;
  const spans = c.spans || (c.start ? [[c.start, c.end]] : []);
  if (c.type === 'web' && c.url) window.open(c.url, '_blank', 'noopener');
  else if (c.type === 'file' && c.path) openFile(c.path, spans);
  else if (c.type === 'note' && c.status !== 'missing') openNote(c.name, spans);
  else toast(c.note, true);
}

function assistantHTML(d, idx) {
  const live = !!d._live;
  let html = '';
  const blocks = d.blocks || [];
  let g = 0;
  for (let i = 0; i < blocks.length; i++) {
    const b = blocks[i];
    if (b.type === 'notice' || b.type === 'check') {
      html += `<div class="notice">${esc(b.text)}</div>`;
      continue;
    }
    if (b.type === 'text') {
      if (!b.text.trim()) continue;
      const last = live && i === blocks.length - 1;
      html += `<div class="prose${last ? ' caret-host' : ''}">${decorateCites(window.renderMarkdown(b.text), d.citations)}</div>`;
      continue;
    }
    const tools = [];
    while (i < blocks.length && blocks[i].type === 'tool') tools.push(blocks[i++]);
    i--;
    const key = `${idx}:${g++}`;
    const isLast = i === blocks.length - 1;
    const open = state.groupOpen.has(key) ? state.groupOpen.get(key) : (live && isLast);
    html += `<div class="steps${open ? ' open' : ''}" data-key="${key}">
      <button class="steps-head" data-toggle="${key}">${groupSummary(tools)}<span class="chev">${ic('chev')}</span></button>
      <div class="steps-body">${tools.map(stepHTML).join('')}</div></div>`;
  }
  const lastBlock = blocks[blocks.length - 1];
  const toolRunning = blocks.some(b => b.type === 'tool' && b.status === 'running');
  const waiting = live && (d._pending || !lastBlock || (lastBlock.type === 'tool' && !toolRunning));
  if (waiting) {
    const secs = d._t0 ? `<span class="elapsed" data-since="${d._t0}">${elapsed(d._t0)}</span>` : '';
    html += `<div class="thinking"><span class="dots"><span></span><span></span><span></span></span>${esc(d._pending || '正在思考')}${secs}</div>`;
  }
  (d.notes || []).forEach(n => {
    html += `<a class="note-card" href="#/notes/${encodeURIComponent(n.name)}">${ic('note')}已保存笔记「${esc(n.title)}」</a>`;
  });
  if (d.error) {
    const fix = /Key|鉴权|接口|模型/.test(d.error) ? '<button class="btn" data-open-settings>打开设置</button>' : '';
    html += `<div class="ai-error">${ic('alert')}<span>${esc(d.error)}</span>${fix}</div>`;
  }
  if (d.stopped) html += '<div class="ai-note">已停止</div>';
  if (!live && d.citations && d.citations.length) html += citeCheckHTML(d.citations, idx);
  if (!live && d.answer) {
    const saveBtn = d.saved_note
      ? `<a class="icon-btn on" href="#/notes/${encodeURIComponent(d.saved_note.name)}" title="已存为笔记「${esc(d.saved_note.title)}」，点击打开">${ic('check')}</a>`
      : `<button class="icon-btn" data-save-note="${idx}" title="存为笔记（直接保存这条回答，不花额度）">${ic('save')}</button>`;
    const last = state.cur && idx === state.cur.display.length - 1;
    const regen = last ? `<button class="icon-btn" data-regen="${idx}" title="重新生成这条回答">${ic('redo')}</button>` : '';
    html += `<div class="msg-tools"><button class="icon-btn" data-copy="${idx}" title="复制回答">${ic('copy')}</button>${saveBtn}${regen}</div>`;
  } else if (!live && state.cur && idx === state.cur.display.length - 1) {
    // 出错、停止、没写出回答的最后一轮也能重来
    html += `<div class="msg-tools"><button class="icon-btn" data-regen="${idx}" title="重新生成这条回答">${ic('redo')}</button></div>`;
  }
  return html;
}

$('#conv').addEventListener('click', e => {
  const t = e.target.closest('[data-toggle]');
  if (t) {
    const box = t.closest('.steps');
    const open = !box.classList.contains('open');
    box.classList.toggle('open', open);
    state.groupOpen.set(t.dataset.toggle, open);
    return;
  }
  const f = e.target.closest('[data-file]');
  if (f) { e.preventDefault(); openFile(f.dataset.file); return; }
  const nt = e.target.closest('[data-note]');
  if (nt) { e.preventDefault(); openNote(nt.dataset.note); return; }
  const ct = e.target.closest('[data-cite]');
  if (ct) { openCite(state.cur.display[+ct.closest('.msg-ai').dataset.idx], ct.dataset.cite); return; }
  const fx = e.target.closest('[data-fix-cites]');
  if (fx) {
    const d = state.cur.display[+fx.dataset.fixCites];
    const bad = d.citations.filter(c => c.status !== 'verified');
    send(`请核对这几条引用：${bad.map(c => `[${c.n}]（${CITE_BAD[c.status] || c.note}）`).join('、')}。先阅读对应的原文位置，再修正回答；查不到依据的结论请删掉或说明。`);
    return;
  }
  const ed = e.target.closest('[data-edit]');
  if (ed) { startEdit(+ed.dataset.edit); return; }
  if (e.target.closest('[data-edit-cancel]')) { editing = null; renderConv(); return; }
  if (e.target.closest('[data-edit-send]')) {
    const text = e.target.closest('.msg-user').querySelector('.edit-box').value.trim();
    if (text) finishEdit(editing, text);
    return;
  }
  const rg = e.target.closest('[data-regen]');
  if (rg) { regenerate(+rg.dataset.regen); return; }
  const cq = e.target.closest('[data-copy-q]');
  if (cq) {
    navigator.clipboard.writeText(state.cur.display[+cq.dataset.copyQ].text).then(() => toast('已复制'), () => toast('复制失败', true));
    return;
  }
  const sv = e.target.closest('[data-save-note]');
  if (sv) { saveAnswerNote(+sv.dataset.saveNote, sv); return; }
  const c = e.target.closest('[data-copy]');
  if (c) {
    const text = state.cur.display[+c.dataset.copy].answer;
    navigator.clipboard.writeText(text).then(() => toast('已复制'), () => toast('复制失败', true));
  }
});

$('#conv').addEventListener('keydown', e => {
  if (!e.target.classList.contains('edit-box')) return;
  if (e.key === 'Escape') { editing = null; renderConv(); }
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    const text = e.target.value.trim();
    if (text) finishEdit(editing, text);
  }
});

async function saveAnswerNote(idx, btn) {
  const thread = state.cur;
  btn.disabled = true;
  try {
    const note = await api(`/api/threads/${thread.id}/note`, { method: 'POST', body: { index: idx } });
    const d = thread.display[idx];
    d.saved_note = note;
    d.notes = d.notes || [];
    if (!d.notes.some(n => n.name === note.name)) d.notes.push(note);
    toast(`已存为笔记「${note.title}」`);
    loadNoteCount();
    if (state.cur === thread) { renderConv(); renderPanel(); }
  } catch (err) {
    btn.disabled = false;
    toast(err.message, true);
  }
}

// ---------- 输入与发送 ----------
const input = $('#input');
function autosize() { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 220) + 'px'; }
export function updateComposer() {
  const mine = state.streaming && state.cur && state.cur === state.live;
  $('#stopBtn').hidden = !mine;
  $('#sendBtn').hidden = mine;
  $('#sendBtn').disabled = state.streaming || !input.value.trim() || attachBusy();
  $('#sendBtn').title = state.streaming && !mine ? '另一项研究正在进行，完成后再发' : '发送 (Enter)';
}
input.addEventListener('input', () => { autosize(); updateComposer(); });
input.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); $('#composer').requestSubmit(); }
});
$('#composer').addEventListener('submit', e => {
  e.preventDefault();
  if (state.streaming || attachBusy()) return;
  const text = withAttachments(input.value.trim());
  if (!text) return;
  input.value = '';
  clearAttachments();
  autosize();
  send(text);
});
$('#stopBtn').addEventListener('click', () => {
  if (state.live && state.live.id) api(`/api/threads/${state.live.id}/stop`, { method: 'POST' }).catch(err => toast(err.message, true));
});

const nearBottom = () => { const s = $('#scroll'); return s.scrollHeight - s.scrollTop - s.clientHeight < 120; };
const scrollBottom = () => { const s = $('#scroll'); s.scrollTop = s.scrollHeight; };

// 等待时显示这一轮已经用了多久：一轮常要几十秒，看着秒数走心里有数，也能看出是不是卡住了
const elapsed = t0 => `已用 ${Math.round((Date.now() - t0) / 1000)} 秒`;
setInterval(() => document.querySelectorAll('.elapsed[data-since]').forEach(el => { el.textContent = elapsed(+el.dataset.since); }), 1000);

// rewind：从界面记录里这一句用户的话重来（它和之后的都换掉），见服务端 history.rewind
async function send(text, rewind = null) {
  if (!state.cur) state.cur = { id: null, title: text.slice(0, 40), display: [] };
  const t = state.cur;
  const kept = rewind === null ? null : t.display.splice(rewind);   // 服务端拒绝时放回去
  const disp = { kind: 'assistant', blocks: [], plan: null, sources: [], notes: [], _live: true, _t0: Date.now() };
  t.display.push({ kind: 'user', text }, disp);
  state.live = t;
  state.streaming = true;
  renderConv();
  updateComposer();
  scrollBottom();
  let started = false, restored = false;
  try {
    // client_msg_id：同一句话重发时服务端只执行一次（见 app.chat 的幂等）；重新生成用新 id
    await stream('/api/chat', { thread_id: t.id, message: text, rewind, client_msg_id: crypto.randomUUID() }, ev => { started = true; handle(t, disp, ev); });
  } catch (e) {
    if (!started && kept) {
      t.display.splice(rewind, 2, ...kept);
      restored = true;
      toast(e.message, true);
    } else disp.error = disp.error || `连接中断：${e.message}`;
  } finally {
    disp._live = false;
    delete disp._pending;
    state.streaming = false;
    if (state.cur === t) { if (restored) renderConv(); else paint(disp); renderPanel(); }
    updateComposer();
    loadThreads();
  }
}

function handle(t, d, ev) {
  const blocks = d.blocks;
  switch (ev.t) {
    case 'thread':
      t.id = ev.id; t.title = ev.title;
      if (state.cur === t) { history.replaceState(null, '', `#/t/${ev.id}`); $('#chatTitle').textContent = ev.title; }
      loadThreads();
      break;
    case 'delta': {
      const last = blocks[blocks.length - 1];
      if (last && last.type === 'text') last.text += ev.text; else blocks.push({ type: 'text', text: ev.text });
      d._pending = null;
      break;
    }
    case 'thinking': d._pending = '正在思考'; break;
    case 'tool_pending': d._pending = `准备${ev.label}`; break;
    case 'tool_start': blocks.push({ type: 'tool', id: ev.id, name: ev.name, label: ev.label, detail: ev.detail, status: 'running' }); d._pending = null; break;
    case 'tool_end': { const b = blocks.find(x => x.id === ev.id); if (b) { b.status = ev.status; b.summary = ev.summary; } break; }
    case 'plan': d.plan = ev.items; break;
    case 'source': d.sources.push({ type: ev.type, path: ev.path, url: ev.url, key: ev.key, name: ev.name, title: ev.title }); break;
    case 'coverage': d.sources.forEach(s => { if ((s.path || s.url || s.key) === ev.key) s.coverage = ev.pct; }); break;
    case 'note':
      if (!d.notes.some(n => n.name === ev.name)) d.notes.push({ name: ev.name, title: ev.title });
      loadNoteCount();
      break;
    case 'notice': blocks.push({ type: 'notice', text: ev.text }); break;
    case 'check': blocks.push({ type: 'check', text: ev.text }); break;
    case 'blocks': d.blocks = ev.blocks; break;   // 补读核对改了回答里的句子：整份换成服务端的这一版
    case 'citations': d.citations = ev.items; break;
    case 'answer': d.answer = ev.text; break;
    case 'usage': d.usage = { in: ev.in, out: ev.out, cached: ev.cached }; break;
    case 'error': d.error = ev.message; break;
    default: break;
  }
  if (state.cur === t) {
    paint(d);
    if (['plan', 'source', 'coverage', 'note', 'tool_start', 'usage'].includes(ev.t)) renderPanel();
  }
}

// 从别处（例如原文预览里的「讲给我听」）发起一个新研究
export function askInNewChat(text) {
  if (state.streaming) { toast('另一项研究正在进行，完成后再试', true); return; }
  const go = () => { newChat(); send(text); };
  if (!location.hash || location.hash === '#/') go();
  else { window.addEventListener('hashchange', go, { once: true }); location.hash = '#/'; }
}

// ---------- 导出对话 ----------
$('#exportBtn').addEventListener('click', e => {
  e.stopPropagation();
  $('#exportMenu').hidden = !$('#exportMenu').hidden;
});
document.addEventListener('click', () => { $('#exportMenu').hidden = true; });
$('#exportMenu').addEventListener('click', async e => {
  const b = e.target.closest('[data-export]');
  if (!b || !state.cur || !state.cur.id) return;
  const fmt = b.dataset.export, t = state.cur;
  const r = await fetch(`/api/threads/${t.id}/export?fmt=${fmt}`);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail; } catch (_) { /* 非 JSON 错误体，用状态文字 */ }
    toast(msg, true);
    return;
  }
  const a = document.createElement('a');
  a.href = URL.createObjectURL(await r.blob());
  a.download = `${t.title.replace(/[\\/:*?"<>|]/g, '').trim() || '研究记录'}.${fmt}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  toast(fmt === 'docx' ? '已导出 Word，出处在脚注里' : '已导出 Markdown');
});
