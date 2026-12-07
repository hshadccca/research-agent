// 笔记：列表、阅读、编辑、历史版本
import { $, esc, ic, api, toast, state, hostOf } from './core.js';

export async function loadNoteCount() {
  state.notes = await api('/api/notes');
  $('#noteCount').textContent = state.notes.length || '';
}

// ---------- 笔记 ----------
export async function loadNotes(sel) {
  await loadNoteCount();
  state.noteSel = sel || null;
  state.noteEditing = false;
  state.noteHistory = null;
  renderNoteList();
  if (sel) {
    try { renderNote(await api(`/api/notes/${encodeURIComponent(sel)}`)); }
    catch (e) { $('#noteRead').innerHTML = `<div class="blank"><div>${esc(e.message)}</div></div>`; }
  } else {
    $('#noteRead').innerHTML = `<div class="blank"><div>${ic('note')}<div>${state.notes.length ? '选择左侧的一篇笔记' : '还没有笔记。把鼠标移到回答上，点下方的「存为笔记」；或者跟助手说「整理成笔记」。'}</div></div></div>`;
  }
}
function renderNoteList() {
  const q = $('#noteSearch').value.trim().toLowerCase();
  const list = state.notes.filter(n => !q || n.title.toLowerCase().includes(q) || n.excerpt.toLowerCase().includes(q) || n.tags.some(t => t.toLowerCase().includes(q)));
  $('#noteList').innerHTML = list.length ? list.map(n => `<a class="note-item${n.name === state.noteSel ? ' on' : ''}" href="#/notes/${encodeURIComponent(n.name)}">
    <div class="ni-t">${esc(n.title)}</div><div class="ni-e">${esc(n.excerpt)}</div><div class="ni-m">${esc(n.updated)}${n.tags.length ? ' · ' + n.tags.map(esc).join('、') : ''}</div></a>`).join('')
    : `<div class="p-empty">${q ? '没有匹配的笔记' : ''}</div>`;
}
$('#noteSearch').addEventListener('input', renderNoteList);
// 历史版本：覆盖、修改、删除前都会自动存一份，误操作能退回
function historyHTML() {
  const vs = state.noteHistory;
  if (!vs) return '';
  const head = `<div class="nh-head"><b>历史版本${vs.length ? `（${vs.length}）` : ''}</b>
    <span class="nh-hint">每次保存、修改、删除前都自动留一份；恢复前也会把当前内容存一份</span>
    <button class="link" data-n="hist-close">收起</button></div>`;
  if (!vs.length) return `<div class="note-hist">${head}<div class="nh-empty">还没有历史版本</div></div>`;
  const rows = vs.map(v => `<div class="nh-row"><span class="nh-time">${esc(v.saved)}</span>
    <span class="nh-size">${(v.size / 1024).toFixed(1)} KB</span>
    <button class="link" data-n="restore" data-stamp="${esc(v.stamp)}">恢复</button></div>`).join('');
  return `<div class="note-hist">${head}${rows}</div>`;
}

function renderNote(n) {
  const box = $('#noteRead');
  const meta = `<div class="note-meta"><span>更新于 ${esc(n.updated)}</span>${n.created ? `<span>创建于 ${esc(n.created)}</span>` : ''}${n.tags.map(t => `<span class="tag">${esc(t)}</span>`).join('')}${n.source ? `<a class="note-src" href="${esc(n.source)}" target="_blank" rel="noopener">原网页 ${esc(hostOf(n.source))}</a>` : ''}</div>`;
  if (state.noteEditing) {
    box.innerHTML = `<div class="note-doc"><div class="note-top"><div><h1>${esc(n.title)}</h1>${meta}</div>
      <div class="actions"><button class="btn" data-n="cancel">取消</button><button class="btn primary" data-n="save">${ic('check')}保存</button></div></div>
      <textarea class="note-edit" id="noteEditor" spellcheck="false">${esc(n.body)}</textarea></div>`;
    $('#noteEditor').focus();
  } else {
    box.innerHTML = `<div class="note-doc"><div class="note-top"><div><h1>${esc(n.title)}</h1>${meta}</div>
      <div class="actions"><button class="btn ghost" data-n="copy" title="复制 Markdown">${ic('copy')}</button>
      <button class="btn ghost" data-n="history" title="历史版本">历史</button>
      <button class="btn ghost" data-n="del" title="删除">${ic('trash')}</button><button class="btn" data-n="edit">${ic('edit')}编辑</button></div></div>
      <div class="prose">${window.renderMarkdown(n.body)}</div>${historyHTML()}</div>`;
  }
  box.onclick = async e => {
    const b = e.target.closest('[data-n]');
    if (!b) return;
    const act = b.dataset.n;
    try {
      if (act === 'edit') { state.noteEditing = true; renderNote(n); }
      else if (act === 'cancel') { state.noteEditing = false; renderNote(n); }
      else if (act === 'save') {
        const saved = await api(`/api/notes/${encodeURIComponent(n.name)}`, { method: 'PUT', body: { body: $('#noteEditor').value } });
        state.noteEditing = false; state.noteHistory = null; renderNote(saved); toast('已保存');
        await loadNoteCount(); renderNoteList();
      } else if (act === 'copy') {
        await navigator.clipboard.writeText(n.body); toast('已复制 Markdown');
      } else if (act === 'history') {
        state.noteHistory = await api(`/api/notes/${encodeURIComponent(n.name)}/versions`);
        renderNote(n);
      } else if (act === 'hist-close') {
        state.noteHistory = null; renderNote(n);
      } else if (act === 'restore') {
        const stamp = b.dataset.stamp;
        if (!confirm('恢复到这个版本？当前内容会自动存进历史。')) return;
        const back = await api(`/api/notes/${encodeURIComponent(n.name)}/restore`, { method: 'POST', body: { stamp } });
        state.noteEditing = false;
        state.noteHistory = await api(`/api/notes/${encodeURIComponent(n.name)}/versions`);
        renderNote(back); toast('已恢复到该版本');
        await loadNoteCount(); renderNoteList();
      } else if (act === 'del') {
        if (!confirm(`删除笔记「${n.title}」？`)) return;
        await api(`/api/notes/${encodeURIComponent(n.name)}`, { method: 'DELETE' });
        location.hash = '#/notes';
      }
    } catch (err) { toast(err.message, true); }
  };
}
