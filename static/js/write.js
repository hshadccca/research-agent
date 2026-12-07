// 写作：稿子列表、编辑（自动保存）、逐句核对、加上出处、导出 Word。右侧「核对」标签显示选中那句的依据。
import { $, esc, ic, api, stream, toast, state, fmtTime } from './core.js';
import { openFile, openNote } from './reader.js';
import { showSide } from './panel.js';

const VERDICT = {
  supported: { label: '有依据', cls: 'ok' },
  conflict: { label: '和资料矛盾', cls: 'bad' },
  none: { label: '找不到依据', cls: 'warn' },
  skip: { label: '不需要依据', cls: 'skip' },
};
const W = {
  name: null,      // 当前稿子名
  data: null,      // GET /api/drafts/{name}：text、sentences（含 result）
  mode: 'edit',
  sel: null,       // 选中的句子序号
  run: null,       // 正在核对：{done, total, in, out}
  error: '',
  undo: null,      // 「加上出处」「替换」之前的正文，可撤销
  assist: null,    // 找依据·改写：{start, end, original, loading, result, error}
  dirty: false,
  timer: 0,
};
const enc = encodeURIComponent;
const url = (name, tail = '') => `/api/drafts/${enc(name)}${tail}`;

// ---------- 列表 ----------
export async function loadDraftCount() {
  state.drafts = await api('/api/drafts');
  $('#draftCount').textContent = state.drafts.length || '';
}
function renderList() {
  $('#draftList').innerHTML = state.drafts.length ? state.drafts.map(d => `<a class="note-item${d.name === W.name ? ' on' : ''}" href="#/write/${enc(d.name)}">
    <div class="ni-t">${esc(d.name)}</div><div class="ni-m">${d.chars.toLocaleString()} 字 · ${fmtTime(d.updated)}</div></a>`).join('')
    : '<div class="p-empty">还没有稿子</div>';
}

export async function loadWrite(name) {
  await flushDraft();
  await loadDraftCount();
  if (name !== W.name) Object.assign(W, { mode: 'edit', sel: null, error: '', undo: null, assist: null });
  W.name = name || null;
  renderList();
  $('#writeBlank').hidden = !!name;
  $('#writeMain').hidden = !name;
  if (!name) { W.data = null; renderSide(); return; }
  try { W.data = await api(url(name)); }
  catch (e) { toast(e.message, true); location.hash = '#/write'; return; }
  $('#wTitle').value = W.data.name;
  $('#wText').value = W.data.text;
  $('#wSaved').textContent = '';
  render();
}

// ---------- 保存 ----------
// 停笔 0.7 秒自动保存；切换稿子、切换项目、核对、导出、离开页面前都先存
export async function flushDraft() {
  clearTimeout(W.timer);
  if (!W.dirty || !W.name) return;
  W.dirty = false;
  $('#wSaved').classList.remove('bad');
  $('#wSaved').textContent = '正在保存…';
  try {
    await api(url(W.name), { method: 'PUT', body: { text: $('#wText').value } });
    $('#wSaved').textContent = '已保存';
  } catch (e) {
    W.dirty = true;
    $('#wSaved').textContent = '没保存上';
    $('#wSaved').classList.add('bad');
    toast(`稿子没保存上：${e.message}`, true);
    throw e;
  }
}
$('#wText').addEventListener('input', () => {
  W.dirty = true;
  W.undo = null;
  $('#wSaved').textContent = '';
  clearTimeout(W.timer);
  W.timer = setTimeout(() => flushDraft().catch(() => {}), 700);
});
$('#wText').addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && e.key === 's') { e.preventDefault(); flushDraft().catch(() => {}); }
});
for (const ev of ['select', 'keyup', 'mouseup']) $('#wText').addEventListener(ev, syncCheckBtn);
window.addEventListener('pagehide', () => {
  if (W.dirty && W.name) fetch(url(W.name), { method: 'PUT', keepalive: true, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: $('#wText').value }) });
});

// ---------- 新建、改名、删除、导出 ----------
async function newDraft() {
  try {
    const d = await api('/api/drafts', { method: 'POST', body: {} });
    location.hash = `#/write/${enc(d.name)}`;
    setTimeout(() => $('#wTitle').select(), 300);
  } catch (e) { toast(e.message, true); }
}
$('#draftNew').addEventListener('click', newDraft);
$('#draftNew2').addEventListener('click', newDraft);
$('#wTitle').addEventListener('keydown', e => { if (e.key === 'Enter') e.target.blur(); });
$('#wTitle').addEventListener('change', async e => {
  const title = e.target.value.trim();
  if (!title || title === W.name) { e.target.value = W.name; return; }
  try {
    await flushDraft();
    const d = await api(url(W.name), { method: 'PUT', body: { title } });
    W.name = d.name;
    history.replaceState(null, '', `#/write/${enc(d.name)}`);
    e.target.value = d.name;
    await loadDraftCount();
    renderList();
  } catch (err) { e.target.value = W.name; toast(err.message, true); }
});
$('#wDel').addEventListener('click', async () => {
  if (!confirm(`删除稿子「${W.name}」？\n\n会移到这个项目数据目录的 drafts/.trash 里，需要时能找回。`)) return;
  try {
    W.dirty = false;
    await api(url(W.name), { method: 'DELETE' });
    W.name = null;
    location.hash = '#/write';
  } catch (e) { toast(e.message, true); }
});
$('#wExport').addEventListener('click', async () => {
  try { await flushDraft(); } catch (_) { return; }
  const a = Object.assign(document.createElement('a'), { href: url(W.name, '/docx'), download: `${W.name}.docx` });
  a.click();
});

// ---------- 编辑 / 核对结果 ----------
function setMode(mode) {
  W.mode = mode;
  render();
}
$('#wModes').addEventListener('click', async e => {
  const b = e.target.closest('[data-mode]');
  if (!b || b.dataset.mode === W.mode) return;
  if (b.dataset.mode === 'check') {
    try { await flushDraft(); W.data = await api(url(W.name)); } catch (err) { toast(err.message, true); return; }
  }
  setMode(b.dataset.mode);
});

function render() {
  if (W.sel != null && !W.data.sentences[W.sel]) W.sel = null;   // 改过稿子后句子可能变少
  document.querySelectorAll('#wModes [data-mode]').forEach(b => b.classList.toggle('on', b.dataset.mode === W.mode));
  $('#wText').hidden = W.mode !== 'edit';
  $('#wCheckView').hidden = W.mode !== 'check';
  if (W.mode === 'check') renderCheckView();
  renderBar();
  renderSide();
  syncCheckBtn();
}

// 编辑时选中了一段文字，「核对」就只核这一段
function selection() {
  const t = $('#wText');
  return W.mode === 'edit' && t.selectionEnd > t.selectionStart ? { start: t.selectionStart, end: t.selectionEnd } : null;
}
function syncCheckBtn() {
  const btn = $('#wCheck');
  btn.disabled = !!W.run;
  btn.querySelector('span').textContent = selection() ? '核对选中' : '核对';
  btn.title = selection() ? '只核对选中的这几句' : '核对还没核对过、或改过的句子';
  $('#wAssist').disabled = !selection() || !!W.run || !!(W.assist && W.assist.loading);
}

function counts() {
  const c = { supported: 0, conflict: 0, none: 0, skip: 0, todo: 0, citable: 0 };
  for (const s of W.data.sentences) {
    if (!s.result) c.todo++;
    else c[s.result.verdict]++;
    if (citable(s)) c.citable++;
  }
  return c;
}
const citable = s => s.result && s.result.verdict === 'supported' && s.result.evidence && !s.cites.length;

function renderBar() {
  const bar = $('#wBar');
  if (!W.data || (!W.run && !W.error && !W.undo && !W.data.sentences.some(s => s.result))) { bar.hidden = true; return; }
  bar.hidden = false;
  if (W.run) {
    const r = W.run;
    const tok = r.in + r.out ? ` · 已用 ${(r.in / 1000).toFixed(1)}k 输入、${(r.out / 1000).toFixed(1)}k 输出` : '';
    bar.innerHTML = `<span class="spin"></span><span>正在核对 ${r.done}/${r.total} 句${tok}</span><button class="btn sm ghost" data-w="stop">停止</button>`;
    return;
  }
  const c = counts();
  let html = Object.entries(VERDICT).filter(([k]) => c[k]).map(([k, v]) => `<span class="wb-n"><span class="dot ${v.cls}"></span>${v.label} ${c[k]}</span>`).join('');
  if (c.todo) html += `<span class="wb-n"><span class="dot"></span>未核对 ${c.todo}</span>`;
  html += '<span class="wb-acts">';
  if (W.undo) html += `<span class="wb-note">${esc(W.undo.msg)}</span><button class="btn sm ghost" data-w="undo">撤销</button>`;
  else if (c.citable) html += `<button class="btn sm" data-w="cite-all">给 ${c.citable} 句加上出处</button>`;
  html += '<button class="btn sm ghost" data-w="recheck" title="把每一句都重新核对一遍（会花 token）">全部重核</button></span>';
  if (W.error) html = `<span class="wb-err">${ic('alert')}${esc(W.error)}</span>` + html;
  bar.innerHTML = html;
}
$('#wBar').addEventListener('click', e => {
  const b = e.target.closest('[data-w]');
  if (!b) return;
  if (b.dataset.w === 'stop') api(url(W.name, '/stop'), { method: 'POST' }).catch(err => toast(err.message, true));
  if (b.dataset.w === 'cite-all') cite(W.data.sentences.filter(citable).map(s => s.text));
  if (b.dataset.w === 'undo') undoCite();
  if (b.dataset.w === 'recheck' && confirm('把每一句都重新核对一遍？已有的结果会被替换，会再花一次 token。')) runCheck({ mode: 'all' });
});

function renderCheckView() {
  const { text, sentences } = W.data;
  let html = '', pos = 0;
  sentences.forEach((s, i) => {
    const v = s.result ? (VERDICT[s.result.verdict] || {}).cls || 'skip' : 'todo';
    html += esc(text.slice(pos, s.start)) +
      `<span class="sn v-${v}${i === W.sel ? ' on' : ''}" data-s="${i}">${esc(text.slice(s.start, s.end))}</span>`;
    pos = s.end;
  });
  html += esc(text.slice(pos));
  $('#wCheckView').innerHTML = html || '<span class="w-empty">稿子是空的</span>';
}
$('#wCheckView').addEventListener('click', e => {
  const s = e.target.closest('[data-s]');
  if (!s) return;
  W.sel = +s.dataset.s;
  renderCheckView();
  renderSide();
  showSide();
});

// ---------- 右侧「核对」 ----------
function renderSide() {
  const box = $('#checkBody');
  if (!W.data) { box.innerHTML = '<div class="p-empty">打开一篇稿子，核对结果会显示在这里。</div>'; return; }
  if (W.assist) { box.innerHTML = assistHTML(); return; }
  const s = W.sel != null ? W.data.sentences[W.sel] : null;
  if (!s) {
    box.innerHTML = `<div class="ck-intro">
      <p>「核对」会把稿子拆成句子，逐句在<b>资料库和本项目的笔记</b>里找依据（不联网），再由模型判断：</p>
      ${Object.values(VERDICT).map(v => `<div class="ck-legend"><span class="dot ${v.cls}"></span>${v.label}</div>`).join('')}
      <p>核对完切到「核对结果」，点任意一句，这里显示它的依据和原文位置。有依据的句子可以一键加上出处。</p>
      <p>写的时候选中一段，点上方「找依据」：只查这一段的依据，并按资料给出改写建议，可以一键替换。</p>
      <p class="ck-cost">只核对没核对过、或改过的句子；一次判 5 句，几千字的稿子大约花几万 token。</p></div>`;
    return;
  }
  const r = s.result, v = r && VERDICT[r.verdict];
  let html = `<div class="ck-sent">${esc(s.text)}</div>`;
  if (!r) {
    html += '<div class="ck-row"><span class="ck-badge todo">还没核对</span></div><div class="ck-actions"><button class="btn sm" data-c="one">核对这句</button><button class="btn sm ghost" data-c="assist">找依据·改写</button></div>';
    box.innerHTML = html;
    return;
  }
  html += `<div class="ck-row"><span class="ck-badge ${v.cls}">${v.label}</span><span class="ck-time">${esc(r.checked || '')}</span></div>`;
  if (r.reason) html += `<div class="ck-reason">${esc(r.reason)}</div>`;
  if (r.evidence) {
    const e = r.evidence;
    html += `<div class="ck-ev"><div class="ck-loc">${ic(e.kind === 'note' ? 'note' : 'file')}<span>${esc(e.label)} 第 ${e.start}${e.end !== e.start ? `-${e.end}` : ''} 行</span></div>
      ${e.quote ? `<blockquote>${esc(e.quote)}</blockquote>` : '<div class="ck-noquote">模型摘的原话在原文里没找到原样文字，出处按整段给出，请看原文确认。</div>'}</div>`;
  }
  html += '<div class="ck-actions">';
  if (r.evidence) html += `<button class="btn sm" data-c="open">${ic('file')}看原文</button>`;
  if (citable(s)) html += `<button class="btn sm primary" data-c="cite">加上出处</button>`;
  html += '<button class="btn sm ghost" data-c="assist">找依据·改写</button><button class="btn sm ghost" data-c="one">重新核对这句</button></div>';
  if (s.cites.length) html += `<div class="ck-note">这句已经标了出处 ${s.cites.map(n => `[${n}]`).join('')}，核对时把它们也当作候选依据。</div>`;
  box.innerHTML = html;
}
$('#checkBody').addEventListener('click', e => {
  const b = e.target.closest('[data-c]');
  if (!b) return;
  const s = W.data.sentences[W.sel];
  if (b.dataset.c === 'open') {
    const ev = s.result.evidence, spans = [[ev.start, ev.end]];
    if (ev.kind === 'note') openNote(ev.ref, spans); else openFile(ev.ref, spans);
  }
  if (b.dataset.c === 'cite') cite([s.text]);
  if (b.dataset.c === 'one') runCheck({ mode: 'range', start: s.start, end: s.end });
  if (b.dataset.c === 'assist') askAssist(s.start, s.end);
});

// ---------- 核对与加出处 ----------
$('#wCheck').addEventListener('click', () => runCheck(selection() ? { mode: 'range', ...selection() } : { mode: 'new' }));

async function runCheck(scope) {
  if (W.run) return;
  const name = W.name;
  try { await flushDraft(); W.data = await api(url(name)); } catch (e) { toast(e.message, true); return; }
  W.run = { done: 0, total: 0, in: 0, out: 0 };
  W.error = '';
  W.undo = null;
  W.mode = 'check';
  render();
  try {
    await stream(url(name, '/check'), scope, ev => {
      if (name !== W.name) return;
      if (ev.t === 'start') W.run.total = ev.total;
      if (ev.t === 'usage') Object.assign(W.run, { in: ev.in, out: ev.out });
      if (ev.t === 'error') W.error = ev.message;
      if (ev.t === 'result') {
        W.run.done = ev.done;
        const by = new Map(ev.items.map(x => [x.text, x.result]));
        W.data.sentences.forEach(s => { if (by.has(s.text)) s.result = by.get(s.text); });
        renderCheckView();
        renderSide();
      }
      if (ev.t === 'done' && !ev.checked && !W.error) toast(W.run.total ? '已停止' : '没有要核对的句子：都核对过了。要重核就点「全部重新核对」');
      renderBar();
    });
  } catch (e) { W.error = e.message; }
  W.run = null;
  if (name === W.name) {
    try { W.data = await api(url(name)); } catch (e) { toast(e.message, true); }
    render();
  }
}

async function cite(texts) {
  const before = $('#wText').value;
  try {
    const d = await api(url(W.name, '/cite'), { method: 'POST', body: { texts } });
    W.data = d;
    $('#wText').value = d.text;
    W.undo = d.added ? { text: before, msg: `已加上 ${d.added} 处出处` } : null;
    if (!d.added) toast('这几句已经标过这处出处了');
    render();
  } catch (e) { toast(e.message, true); }
}
// ---------- 找依据·改写 ----------
// 选中一段 → 只为这一段检索资料库和笔记，模型说明哪些段落支持、哪些矛盾，并按资料给出改写（出处先标成 [P编号]）。
// 「替换」时服务端把 [P编号] 换成稿子里的 [n] 并补进「来源：」；替换前的正文留着，可撤销。
const REL_CLS = { supports: 'ok', conflicts: 'bad', related: '' };
$('#wAssist').addEventListener('click', () => { const sel = selection(); if (sel) askAssist(sel.start, sel.end); });

async function askAssist(start, end) {
  const name = W.name;
  try { await flushDraft(); } catch (_) { return; }
  const original = $('#wText').value.slice(start, end);
  W.assist = { start, end, original, loading: true };
  renderSide();
  showSide();
  syncCheckBtn();
  try {
    const r = await api(url(name, '/suggest'), { method: 'POST', body: { text: original } });
    if (W.assist && W.assist.original === original) Object.assign(W.assist, { loading: false, result: r });
  } catch (e) {
    if (W.assist && W.assist.original === original) Object.assign(W.assist, { loading: false, error: e.message });
  }
  if (name === W.name) { renderSide(); syncCheckBtn(); }
}

const evLine = e => `${esc(e.label)} 第 ${e.start}${e.end !== e.start ? `-${e.end}` : ''} 行`;
// 改写里的 [P2] 画成小角标，悬停显示出处
const rewriteHTML = (text, passages) => esc(text).replace(/\[P(\d{1,2})\]/g, (m, k) =>
  passages[k] ? `<sup class="cite" title="${evLine(passages[k])}">P${k}</sup>` : '');

function assistHTML() {
  const a = W.assist;
  let html = `<div class="ck-row"><b class="ck-h">找依据·改写</b><button class="link" data-a="close">返回</button></div>
    <div class="ck-sent">${esc(a.original)}</div>`;
  if (a.loading) return html + '<div class="ck-wait"><span class="spin"></span>正在资料库和笔记里找依据，大约十几秒…</div>';
  if (a.error) return html + `<div class="ck-err">${ic('alert')}<span>${esc(a.error)}</span></div><div class="ck-actions"><button class="btn sm" data-a="retry">再试一次</button></div>`;
  const r = a.result;
  html += '<div class="ck-sub">资料里怎么说</div>';
  html += r.findings.length ? r.findings.map((f, i) => `<div class="ck-ev"><div class="ck-row tight"><span class="ck-badge ${REL_CLS[f.relation]}">${f.label}</span>
      <button class="link" data-a="open" data-i="${i}">看原文</button></div>
      <div class="ck-loc">${ic(f.evidence.kind === 'note' ? 'note' : 'file')}<span>${evLine(f.evidence)}</span></div>
      ${f.evidence.quote ? `<blockquote>${esc(f.evidence.quote)}</blockquote>` : ''}${f.note ? `<div class="ck-reason">${esc(f.note)}</div>` : ''}</div>`).join('')
    : `<div class="ck-reason">在 ${r.searched} 段候选资料里没找到和这段相关的内容。</div>`;
  if (r.rewrite) {
    html += `<div class="ck-sub">建议改写</div><div class="ck-sent rw">${rewriteHTML(r.rewrite, r.passages)}</div>`;
    if (r.explain) html += `<div class="ck-reason">${esc(r.explain)}</div>`;
    if (r.dropped) html += `<div class="ck-noquote">改写里有 ${r.dropped} 处出处指向不存在的资料，已去掉。</div>`;
    html += '<div class="ck-actions"><button class="btn sm primary" data-a="apply">替换选中文字</button><button class="btn sm ghost" data-a="copy">复制</button></div>';
  }
  html += `<div class="ck-note">用了 ${(r.usage.in / 1000).toFixed(1)}k 输入、${(r.usage.out / 1000).toFixed(1)}k 输出 token。替换后 P 编号会变成稿子里的出处 [n]，能撤销。</div>`;
  return html;
}
$('#checkBody').addEventListener('click', async e => {
  const b = e.target.closest('[data-a]');
  if (!b || !W.assist) return;
  const a = W.assist;
  if (b.dataset.a === 'close') { W.assist = null; renderSide(); syncCheckBtn(); }
  if (b.dataset.a === 'retry') askAssist(a.start, a.end);
  if (b.dataset.a === 'open') {
    const ev = a.result.findings[+b.dataset.i].evidence, spans = [[ev.start, ev.end]];
    if (ev.kind === 'note') openNote(ev.ref, spans); else openFile(ev.ref, spans);
  }
  if (b.dataset.a === 'copy') {
    const plain = a.result.rewrite.replace(/\[P\d{1,2}\]/g, '');
    navigator.clipboard.writeText(plain).then(() => toast('已复制（不带出处）'), () => toast('复制失败', true));
  }
  if (b.dataset.a === 'apply') applyRewrite();
});

async function applyRewrite() {
  const a = W.assist;
  try { await flushDraft(); } catch (_) { return; }
  const before = $('#wText').value;
  try {
    const d = await api(url(W.name, '/apply'), { method: 'POST', body: {
      start: a.start, end: a.end, original: a.original, rewrite: a.result.rewrite, passages: a.result.passages } });
    W.data = d;
    $('#wText').value = d.text;
    W.undo = { text: before, msg: '已替换为改写' };
    W.assist = null;
    W.mode = 'edit';
    render();
    $('#wText').focus();
    $('#wText').setSelectionRange(d.selection.start, d.selection.end);
  } catch (e) { toast(e.message, true); }
}

async function undoCite() {
  $('#wText').value = W.undo.text;
  W.undo = null;
  W.dirty = true;
  try { await flushDraft(); W.data = await api(url(W.name)); } catch (_) { return; }
  render();
}
