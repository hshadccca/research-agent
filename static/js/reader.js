// 右侧「原文」：点出处、读过的资料、资料库里的文件，都在这里打开，高亮引用的那几行
import { $, esc, api, toast } from './core.js';
import { askInNewChat } from './chat.js';
import { pane, layout } from './panel.js';

const IMAGE_LINE = /^\[图 (\d+)\]/;
const OCR_MARK = /^〔图 \d+ /;                        // 识别文字的首尾标记（tools/extract.py），淡色显示
const IMAGE_FILE = /\.(png|jpe?g|webp|gif|bmp)$/i;
const NOTE_REF = /^笔记\s*《(.+)》$/;
let doc = null;      // 当前打开的 {kind: 'file', path} 或 {kind: 'note', name}
let seq = 0;         // 连点两个出处时，只认最后一次请求的结果

// spans：[[起, 止], …]，行号从 1 开始；一条来源可能引了好几段
export const openFile = (path, spans) => open({ kind: 'file', path }, spans);
export const openNote = (name, spans) => open({ kind: 'note', name: name.replace(NOTE_REF, '$1') }, spans);

async function open(target, spans) {
  const my = ++seq;
  doc = target;
  pane.hasDoc = true;
  pane.tab = 'doc';
  pane.open = true;
  layout();
  const isFile = target.kind === 'file';
  $('#rdTitle').textContent = isFile ? target.path.split('/').pop() : target.name;
  $('#rdSub').textContent = '正在读取…';
  $('#rdText').innerHTML = '';
  $('#rdTeach').hidden = $('#rdOpen').hidden = !isFile;
  $('#rdNote').hidden = isFile;
  try {
    const f = isFile ? await api(`/api/library/file?path=${encodeURIComponent(target.path)}`)
      : await api(`/api/notes/${encodeURIComponent(target.name)}`);
    if (my !== seq) return;
    const text = f.text || '';
    if (isFile) {
      $('#rdSub').textContent = `${f.path} · ${f.chars.toLocaleString()} 字${f.chars > 300000 ? '（只显示前 30 万字）' : ''}`;
    } else {
      $('#rdTitle').textContent = f.title;
      $('#rdSub').textContent = `笔记 · 更新于 ${f.updated}`;
    }
    if (!text) { $('#rdText').textContent = isFile ? '（没有抽取到文字）' : '（这篇笔记是空的）'; return; }
    render(text.split('\n'), spans || [], isFile);
  } catch (e) {
    if (my === seq) $('#rdSub').textContent = e.message;
  }
}

// 按行渲染并显示行号（和 read_document / read_note 的行号一致）
function render(lines, spans, isFile) {
  const on = n => spans.some(([a, b]) => n >= a && n <= b);
  $('#rdText').innerHTML = lines.map((l, i) => {
    const img = isFile && l.match(IMAGE_LINE);
    const show = img ? ` <button type="button" class="link" data-img="${img[1]}">显示图片</button>` : '';
    const mark = isFile && OCR_MARK.test(l) ? ' ocr' : '';
    return `<span class="ln${on(i + 1) ? ' hl' : ''}${img ? ' img' : ''}${mark}" data-l="${i + 1}">${esc(l) || ' '}${show}</span>`;
  }).join('');
  // 单独的图片文件：直接把图显示出来（下面跟着识别出的文字）
  if (isFile && IMAGE_FILE.test(doc.path)) showImage($('#rdText [data-img]'));
  if (spans.length) {
    const where = spans.map(([a, b]) => (a === b ? `${a}` : `${a}-${b}`)).join('、');
    $('#rdSub').textContent += ` · 引用第 ${where} 行`;
    const first = $('#rdText .ln.hl');
    if (first) first.scrollIntoView({ block: 'center' });
  } else $('#rdText').scrollTop = 0;
}

// 文档里的「[图 n]」行：点「显示图片」在原位展开这张图（和助手用 view_image 看到的是同一张）
function showImage(btn) {
  const img = document.createElement('img');
  img.className = 'pv-img';
  img.alt = `图 ${btn.dataset.img}`;
  img.src = `/api/library/image?path=${encodeURIComponent(doc.path)}&n=${btn.dataset.img}`;
  img.onerror = () => { img.replaceWith(Object.assign(document.createElement('span'), { className: 'pv-img-err', textContent: '这张图打不开（可能是 EMF/WMF 矢量图）' })); };
  btn.replaceWith(img);
}

// 换了项目或资料库，原来打开的文件不再属于当前资料库
export function closeDoc() {
  doc = null;
  seq++;
  pane.hasDoc = false;
  pane.tab = 'side';
  layout();
}

$('#rdText').addEventListener('click', e => { const b = e.target.closest('[data-img]'); if (b) showImage(b); });
$('#rdClose').addEventListener('click', closeDoc);
$('#rdTeach').addEventListener('click', () => {
  askInNewChat(`请把「${doc.path}」讲给我听：先说它是干什么的、分几部分，再列术语表、逐部分讲清楚，图里的内容也要看过再讲，最后出几道题考考我。`);
});
$('#rdOpen').addEventListener('click', () => api('/api/library/open', { method: 'POST', body: { path: doc.path } }).catch(err => toast(err.message, true)));
$('#rdNote').addEventListener('click', () => { location.hash = `#/notes/${encodeURIComponent(doc.name)}`; });
