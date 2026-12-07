// 项目：每个项目有自己的资料库文件夹、对话和笔记。侧栏顶部切换，弹窗里新建和修改。
import { $, esc, ic, api, toast, state, currentProject } from './core.js';
import { renderEmpty } from './chat.js';
import { loadThreads, route } from './main.js';
import { loadNoteCount } from './notes.js';
import { closeDoc } from './reader.js';
import { flushDraft, loadDraftCount } from './write.js';

export async function loadProjects() {
  state.projects = await api('/api/projects');
  const n = state.projects.library_files;
  $('#libCount').textContent = n == null ? '' : n;
  renderSwitcher();
  renderEmpty();
}

// ---------- 侧栏切换器 ----------
function renderSwitcher() {
  const cur = currentProject();
  $('#projName').textContent = cur ? cur.name : '';
  $('#projBtn').title = cur ? cur.library_dir : '';
  $('#projMenu').innerHTML = state.projects.items.map(p => `
    <button class="pm-item${p.id === state.projects.active ? ' on' : ''}" data-proj="${p.id}" title="${esc(p.library_dir)}">
      <span class="pm-check">${p.id === state.projects.active ? ic('check') : ''}</span>
      <span class="pm-t"><span class="pm-name">${esc(p.name)}</span><span class="pm-sub">${p.threads} 条研究 · ${p.notes} 篇笔记</span></span>
    </button>`).join('') + `<div class="pm-sep"></div>
    <button class="pm-item" data-proj-new><span class="pm-check">${ic('plus')}</span><span class="pm-t"><span class="pm-name">新建项目…</span></span></button>
    <button class="pm-item" data-open-project><span class="pm-check">${ic('gear')}</span><span class="pm-t"><span class="pm-name">项目设置…</span></span></button>`;
}
const menu = () => $('#projMenu');
function closeMenu() { menu().hidden = true; $('#projBtn').classList.remove('on'); }
$('#projBtn').addEventListener('click', e => {
  e.stopPropagation();
  const open = menu().hidden;
  menu().hidden = !open;
  $('#projBtn').classList.toggle('on', open);
});
document.addEventListener('click', e => { if (!e.target.closest('#proj')) closeMenu(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeMenu(); });
menu().addEventListener('click', async e => {
  const b = e.target.closest('[data-proj]');
  if (!b) return;
  closeMenu();
  if (b.dataset.proj !== state.projects.active) switchTo(b.dataset.proj);
});

async function switchTo(pid) {
  // 没保存的稿子先存进它所属的项目：切换后再存就存到新项目里去了
  try { await flushDraft(); await api(`/api/projects/${pid}/activate`, { method: 'POST' }); }
  catch (err) { toast(err.message, true); return; }
  await afterSwitch();
  toast(`已切换到「${currentProject().name}」`);
}
// 换了项目，对话列表、笔记、资料库都换成另一套；当前打开的对话属于旧项目，回到新研究页
export async function afterSwitch() {
  state.cur = null;
  state.lib = null;
  closeDoc();
  await Promise.all([loadProjects(), loadThreads(), loadNoteCount(), loadDraftCount()]);
  const h = location.hash;
  const target = h.startsWith('#/notes') ? '#/notes' : h.startsWith('#/write') ? '#/write' : h === '#/library' ? '#/library' : '#/';
  if (h === target) route(); else location.hash = target;
}

// ---------- 新建 / 设置弹窗 ----------
let editing = null;   // null = 新建；否则是正在修改的项目
function openDialog(project) {
  editing = project;
  closeMenu();
  $('#pjTitle').textContent = project ? '项目设置' : '新建项目';
  $('#pjName').value = project ? project.name : '';
  $('#pjLib').value = project ? project.library_dir : '';
  $('#pjStats').textContent = project ? `${project.threads} 条研究 · ${project.notes} 篇笔记` : '';
  $('#pjDel').hidden = !project;
  $('#pjErr').hidden = true;
  $('#pjSave').textContent = project ? '保存' : '新建并切换';
  $('#projectDlg').showModal();
  $('#pjName').focus();
}
document.addEventListener('click', e => {
  if (e.target.closest('[data-proj-new]')) openDialog(null);
  else if (e.target.closest('[data-open-project]')) openDialog(currentProject());
});
$('#pjPick').addEventListener('click', async () => {
  try {
    const { path } = await api('/api/pick-folder', { method: 'POST' });
    if (!path) return;
    $('#pjLib').value = path;
    // 新建时名字没填，就用文件夹名：多数人的项目名就是资料文件夹的名字
    if (!$('#pjName').value.trim()) $('#pjName').value = path.split(/[\\/]/).filter(Boolean).pop() || '';
  } catch (err) { toast(err.message, true); }
});
for (const id of ['#pjCancel', '#pjCancelX']) $(id).addEventListener('click', () => $('#projectDlg').close());
$('#projectForm').addEventListener('submit', async e => {
  e.preventDefault();
  const body = { name: $('#pjName').value.trim(), library_dir: $('#pjLib').value.trim() };
  try {
    if (editing) {
      await api(`/api/projects/${editing.id}`, { method: 'PUT', body });
      if (editing.id === state.projects.active && body.library_dir !== editing.library_dir) closeDoc();   // 打开的文件属于原来的资料库
      $('#projectDlg').close();
      await loadProjects();
      if (!$('#view-library').hidden) route();
      toast('项目已保存');
    } else {
      await flushDraft();
      await api('/api/projects', { method: 'POST', body });
      $('#projectDlg').close();
      await afterSwitch();
      toast(`已新建项目「${body.name}」`);
    }
  } catch (err) {
    $('#pjErr').textContent = err.message;
    $('#pjErr').hidden = false;
  }
});
$('#pjDel').addEventListener('click', async () => {
  const p = editing;
  if (!confirm(`删除项目「${p.name}」？\n\n它的 ${p.threads} 条研究和 ${p.notes} 篇笔记会移到研读数据目录的 trash 文件夹，需要时能找回。资料库文件夹里的文件不会动。`)) return;
  try {
    await api(`/api/projects/${p.id}`, { method: 'DELETE' });
    $('#projectDlg').close();
    await afterSwitch();
    toast(`已删除项目「${p.name}」`);
  } catch (err) {
    $('#pjErr').textContent = err.message;
    $('#pjErr').hidden = false;
  }
});
