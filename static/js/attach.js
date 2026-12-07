// 拖进对话框的文件：存进当前项目资料库的「拖进来的」文件夹（服务端 intake/drop.py），
// 发送时在问题后面写明文件位置，助手用 read_document 读它，引用、核对和资料库里别的文件一样。
import { $, esc, ic, toast } from './core.js';
import { updateComposer } from './chat.js';
import { loadProjects } from './projects.js';

const files = [];   // {id, name, status: 'up'|'ok'|'bad', path?, error?}
let seq = 0;

export const attachBusy = () => files.some(f => f.status === 'up');
export function clearAttachments() { files.length = 0; render(); }
export function withAttachments(text) {
  const ok = files.filter(f => f.status === 'ok');
  if (!text || !ok.length) return text;
  return `${text}\n\n（我刚放进资料库的文件：${ok.map(f => f.path).join('、')}）`;
}

function render() {
  const box = $('#attachList');
  box.hidden = !files.length;
  box.innerHTML = files.map(f => {
    const st = f.status === 'up' ? '<span class="spin"></span>' : f.status === 'bad' ? ic('alert') : ic('check');
    const sub = f.status === 'up' ? '正在放进资料库…' : f.status === 'bad' ? f.error : f.path;
    return `<div class="attach ${f.status}" title="${esc(sub)}"><span class="a-st">${st}</span>
      <span class="a-t"><b>${esc(f.name)}</b><em>${esc(sub)}</em></span>
      <button type="button" class="a-x" data-unattach="${f.id}" title="不带上这个文件（已放进资料库的不会删）">${ic('x')}</button></div>`;
  }).join('');
  updateComposer();
}

async function upload(file) {
  const f = { id: ++seq, name: file.name, status: 'up' };
  files.push(f);
  render();
  try {
    const r = await fetch(`/api/intake/drop?name=${encodeURIComponent(file.name)}`, { method: 'POST', body: file });
    const j = await r.json().catch(() => ({ detail: r.statusText }));
    if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : `上传失败（${r.status}）`);
    Object.assign(f, { status: 'ok', path: j.path });
    loadProjects();   // 侧栏的资料库文件数、空资料库提示跟着变
  } catch (e) {
    Object.assign(f, { status: 'bad', error: e.message });
    toast(`「${file.name}」没放进去：${e.message}`, true);
  }
  render();
}
const addFiles = list => { for (const file of list) upload(file); };

$('#attachBtn').addEventListener('click', () => $('#attachInput').click());
$('#attachInput').addEventListener('change', e => { addFiles(e.target.files); e.target.value = ''; });
$('#attachList').addEventListener('click', e => {
  const b = e.target.closest('[data-unattach]');
  if (!b) return;
  files.splice(files.findIndex(f => f.id === +b.dataset.unattach), 1);
  render();
});

// 拖进整个对话区都算；只认文件，拖一段文字进输入框照常
const view = $('#view-chat');
const hasFiles = e => [...(e.dataTransfer?.types || [])].includes('Files');
let depth = 0;
view.addEventListener('dragenter', e => { if (!hasFiles(e)) return; e.preventDefault(); depth++; $('#dropMask').hidden = false; });
view.addEventListener('dragover', e => { if (hasFiles(e)) e.preventDefault(); });
view.addEventListener('dragleave', e => { if (!hasFiles(e)) return; if (--depth <= 0) { depth = 0; $('#dropMask').hidden = true; } });
view.addEventListener('drop', e => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  depth = 0;
  $('#dropMask').hidden = true;
  addFiles(e.dataTransfer.files);
  $('#input').focus();
});
