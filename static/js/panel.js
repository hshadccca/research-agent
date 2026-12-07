// 右侧栏：标签切换、显示与宽度，以及对话页的「研究过程」（计划、用量、读过的资料）
import { $, esc, ic, hostOf, state, toast } from './core.js';
import { openFile, openNote } from './reader.js';
import { clipUrl } from './intake.js';

// ---------- 右侧栏的布局 ----------
// 右侧栏两个标签：「原文」（reader.js）和本页自己的标签——对话页是「研究过程」，写作页是「核对」（write.js）。
// 对话页、写作页：右侧栏可收起（记在 localStorage）；资料库页：只在打开了文件时出现；笔记页有自己的阅读区，不显示。
// 窄屏（≤1180）时右侧栏浮在内容上方，默认收起。
const narrow = () => matchMedia('(max-width: 1180px)').matches;
const SIDE = { chat: { tab: '#tabProc', body: '#panelBody' }, write: { tab: '#tabCheck', body: '#checkBody' } };
export const pane = { view: 'chat', open: !narrow() && !localStorage.getItem('panelOff'), tab: 'side', hasDoc: false };

export function layout() {
  const app = $('#app');
  const side = SIDE[pane.view];
  const visible = pane.view !== 'notes' && pane.open && (!!side || pane.hasDoc);
  const tab = !side || (pane.hasDoc && pane.tab === 'doc') ? 'doc' : 'side';
  app.classList.toggle('pane-hidden', !visible);
  app.classList.toggle('reading', visible && tab === 'doc');
  app.classList.toggle('pane-float', visible && narrow());
  $('#tabDoc').hidden = !pane.hasDoc;
  $('#tabDoc').classList.toggle('on', tab === 'doc');
  $('#reader').hidden = tab !== 'doc';
  for (const s of Object.values(SIDE)) {
    $(s.tab).hidden = s !== side;
    $(s.tab).classList.toggle('on', s === side && tab === 'side');
    $(s.body).hidden = !(s === side && tab === 'side');
  }
  $('#paneTabs').classList.toggle('single', !pane.hasDoc || !side);   // 只有一个标签时当标题显示，不画成切换器
  app.style.setProperty('--main-min', `${mainMin()}px`);   // 原文栏再宽也给中间留够地方（app.css 的 .app.reading）
  $('#panelBtn').classList.toggle('on', visible);
  $('#wPane').classList.toggle('on', visible);
}
export function setView(view) { pane.view = view; layout(); }
// 打开本页自己的标签（例如写作页点了一句话，要看它的核对结果）
export function showSide() { pane.tab = 'side'; setOpen(true); }
function setOpen(open) {
  pane.open = open;
  if (!narrow()) localStorage.setItem('panelOff', open ? '' : '1');
  layout();
}
for (const id of ['#panelBtn', '#wPane']) $(id).addEventListener('click', () => setOpen($('#app').classList.contains('pane-hidden')));
$('#paneClose').addEventListener('click', () => setOpen(false));
$('#tabDoc').addEventListener('click', () => { pane.tab = 'doc'; layout(); });
for (const s of Object.values(SIDE)) $(s.tab).addEventListener('click', () => { pane.tab = 'side'; layout(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape' && $('#app').classList.contains('pane-float')) setOpen(false); });
window.addEventListener('resize', layout);

// 拖动右侧栏左边缘调整原文宽度，记住用户的选择。中间至少留多宽：对话 560px；写作页还有 208px 的稿子列表，
// 编辑区的按钮一行要 440px 左右，所以留 208 + 480。默认宽度和拖动都按这个上限算，否则打开原文会把按钮挤出屏幕。
const MIN_W = 380, MAX_W = 900, LEFT = 252;
const MAIN_MIN = { write: 208 + 480 };
const mainMin = () => MAIN_MIN[pane.view] || 560;
const savedW = +localStorage.getItem('readerW');
if (savedW) $('#app').style.setProperty('--reader-w', `${savedW}px`);
$('#paneGrip').addEventListener('pointerdown', e => {
  if (!$('#app').classList.contains('reading') || narrow()) return;
  e.preventDefault();
  const grip = e.currentTarget;
  grip.setPointerCapture(e.pointerId);
  document.body.classList.add('resizing');
  const move = ev => {
    const room = Math.max(MIN_W, window.innerWidth - LEFT - mainMin());
    const w = Math.round(Math.min(MAX_W, room, Math.max(MIN_W, window.innerWidth - ev.clientX)));
    $('#app').style.setProperty('--reader-w', `${w}px`);
  };
  const up = () => {
    grip.removeEventListener('pointermove', move);
    document.body.classList.remove('resizing');
    localStorage.setItem('readerW', parseInt($('#app').style.getPropertyValue('--reader-w'), 10) || '');
  };
  grip.addEventListener('pointermove', move);
  grip.addEventListener('pointerup', up, { once: true });
});

// ---------- 右侧研究面板 ----------
const covTag = s => s.coverage == null ? '' : ` · <span class="cov${s.coverage >= 100 ? ' full' : ''}">${s.coverage >= 100 ? '已读完' : `已读 ${s.coverage}%`}</span>`;
const fmtTok = n => (n >= 10000 ? (n / 1000).toFixed(1) + 'k' : String(n));
// 花费只在填了单价时才有意义：各家价格不同且会变，代码不替用户猜。
// 输入里命中缓存的部分按「缓存命中」单价算；没填那一项就按输入单价算（偏高，不会少算）
function costOf(inTok, cached, outTok) {
  const s = state.settings || {};
  const pi = Number(s.price_in) || 0, po = Number(s.price_out) || 0, pc = Number(s.price_cached) || pi;
  if (!pi && !po) return '';
  const c = ((inTok - cached) / 1e6) * pi + (cached / 1e6) * pc + (outTok / 1e6) * po;
  return '¥' + (c > 0 && c < 0.01 ? c.toFixed(4) : c.toFixed(2));
}
function srcHTML(s) {
  const row = (ico, name, sub) => `<span class="src-ico${s.type === 'web' ? ' web' : ''}">${ic(ico)}</span><span class="src-t"><div class="src-name">${esc(name)}</div><div class="src-sub">${sub}${covTag(s)}</div></span>`;
  if (s.type === 'file') return `<button class="src" data-file="${esc(s.path)}">${row('file', s.title || s.path, esc(s.path))}</button>`;
  if (s.type === 'note') return `<button class="src" data-note="${esc(s.name)}">${row('note', s.title || s.name, '笔记')}</button>`;
  // 网页可以「剪藏」：正文存成本项目的笔记，以后检索得到、能引用
  return `<div class="src-web"><a class="src" href="${esc(s.url)}" target="_blank" rel="noopener">${row('globe', s.title || s.url, esc(hostOf(s.url)))}</a>
    <button class="src-clip" data-clip="${esc(s.url)}" title="把这个网页的正文存成本项目的笔记">剪藏</button></div>`;
}
export function renderPanel() {
  const body = $('#panelBody');
  const ds = state.cur ? state.cur.display.filter(d => d.kind === 'assistant') : [];
  let plan = null;
  const sources = [], seen = new Map(), notes = [], noteSeen = new Set();
  let tools = 0;
  ds.forEach(d => {
    if (d.plan) plan = d.plan;
    (d.sources || []).forEach(s => {
      const k = s.path || s.url || s.key;
      if (!seen.has(k)) { seen.set(k, { ...s }); sources.push(seen.get(k)); }
      else if (s.coverage != null) seen.get(k).coverage = s.coverage;  // 以最近一次的阅读进度为准
    });
    (d.notes || []).forEach(n => { if (!noteSeen.has(n.name)) { noteSeen.add(n.name); notes.push(n); } });
    tools += (d.blocks || []).filter(b => b.type === 'tool').length;
  });
  const files = sources.filter(s => s.type !== 'web'), webs = sources.filter(s => s.type === 'web');
  let html = `<div class="p-sec"><div class="p-stats">
    <div class="p-stat"><b>${files.length}</b><span>本地资料</span></div>
    <div class="p-stat"><b>${webs.length}</b><span>网页</span></div>
    <div class="p-stat"><b>${tools}</b><span>工具调用</span></div></div></div>`;
  html += `<div class="p-sec"><div class="p-title">研究计划${plan ? `<span>${plan.filter(p => p.status === 'completed').length}/${plan.length}</span>` : ''}</div><div class="p-card">`;
  html += plan && plan.length ? plan.map(p => `<div class="plan-item ${p.status}"><span class="pc">${p.status === 'completed' ? ic('check') : ''}</span><span class="pt">${esc(p.text)}</span></div>`).join('')
    : '<div class="p-empty">需要多步查证时，助手会先在这里列计划。</div>';
  html += '</div></div>';
  // 用量：每一轮的 token 记在各自的展示块里，这里按轮累加成对话总量
  let usedIn = 0, usedCached = 0, usedOut = 0, lastUsage = null;
  ds.forEach(d => {
    if (!d.usage) return;
    usedIn += d.usage.in || 0;
    usedCached += d.usage.cached || 0;
    usedOut += d.usage.out || 0;
    lastUsage = d.usage;
  });
  if (usedIn + usedOut) {
    const money = costOf(usedIn, usedCached, usedOut);
    html += `<div class="p-sec"><div class="p-title">用量</div><div class="p-card p-usage">
      <div class="u-row"><span>本对话</span><b>${fmtTok(usedIn)} 输入 · ${fmtTok(usedOut)} 输出</b></div>
      ${usedCached ? `<div class="u-row"><span>其中缓存命中</span><b>${fmtTok(usedCached)} · ${Math.round(usedCached * 100 / usedIn)}%</b></div>` : ''}
      ${lastUsage ? `<div class="u-row"><span>最后一轮</span><b>${fmtTok(lastUsage.in)} · ${fmtTok(lastUsage.out)}</b></div>` : ''}
      ${money ? `<div class="u-row"><span>估算花费</span><b>${money}</b></div>`
              : '<div class="u-hint">在设置里填「单价」后显示估算花费</div>'}
    </div></div>`;
  }
  html += '<div class="p-sec"><div class="p-title">读过的资料</div><div class="p-card">';
  html += sources.length ? sources.map(srcHTML).join('')
    : '<div class="p-empty">助手打开过的文件、笔记和网页会列在这里，点一下就在右侧看原文。</div>';
  html += '</div></div>';
  if (notes.length) {
    html += '<div class="p-sec"><div class="p-title">产出的笔记</div><div class="p-card">' +
      notes.map(n => `<a class="src" href="#/notes/${encodeURIComponent(n.name)}"><span class="src-ico">${ic('note')}</span><span class="src-t"><div class="src-name">${esc(n.title)}</div></span></a>`).join('') + '</div></div>';
  }
  body.innerHTML = html;
}
$('#panelBody').addEventListener('click', async e => {
  const c = e.target.closest('[data-clip]');
  if (c) {
    c.disabled = true;
    c.textContent = '剪藏中…';
    try {
      const { note, created } = await clipUrl(c.dataset.clip);
      c.textContent = '已剪藏';
      toast(created ? `已存为笔记《${note.title}》` : `剪藏过了：笔记《${note.title}》`);
    } catch (err) { c.disabled = false; c.textContent = '剪藏'; toast(err.message, true); }
    return;
  }
  const f = e.target.closest('[data-file]');
  if (f) openFile(f.dataset.file);
  const n = e.target.closest('[data-note]');
  if (n) openNote(n.dataset.note);
});
