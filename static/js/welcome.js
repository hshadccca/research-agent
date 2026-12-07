// 首次使用向导：连上模型 → 选资料（示例资料或自己的文件夹）→ 问第一个问题。
// 还没配好模型时打开一次（之后靠空白页的提示条再打开），走完就能看到一个带出处的回答。
import { $, esc, api, toast, state, currentProject } from './core.js';
import { PROVIDERS, presetButtons, formatButtons, formatNote, isLocal, modelPlaceholder } from './providers.js';
import { loadSettings } from './settings.js';
import { loadProjects, afterSwitch } from './projects.js';
import { askInNewChat, SAMPLE_QUESTIONS, START_QUESTIONS } from './chat.js';

const SEEN = 'yandu.welcome.seen';
const dlg = $('#welcomeDlg');
let format = 'anthropic', style = 'none';   // style：OpenAI 格式的思考开关写法，跟着预设走

function go(step) {
  const order = ['model', 'library', 'ask'];
  dlg.querySelectorAll('.w-step').forEach(s => { s.hidden = s.dataset.step !== step; });
  [...$('#wSteps').children].forEach((li, i) => {
    li.className = i < order.indexOf(step) ? 'done' : i === order.indexOf(step) ? 'on' : '';
  });
}

export function openWelcome() {
  localStorage.setItem(SEEN, '1');
  const s = state.settings;
  format = s.api_format || 'anthropic';
  style = s.openai_thinking || 'none';
  $('#wBase').value = s.base_url;
  $('#wModel').value = s.model;
  $('#wKey').value = '';
  syncModel();
  testNote('');
  go(s.model_ready ? 'library' : 'model');
  dlg.showModal();
}

// 还没配好模型、这个浏览器又没看过向导时自动打开
export function maybeWelcome() {
  if (!state.settings.model_ready && !localStorage.getItem(SEEN)) openWelcome();
}

document.addEventListener('click', e => {
  if (e.target.closest('[data-open-welcome]')) openWelcome();
});
dlg.addEventListener('click', e => {
  if (e.target.closest('[data-w-later]')) dlg.close();
  const back = e.target.closest('[data-w-go]');
  if (back) go(back.dataset.wGo);
});

// ---------- 第一步：连上模型 ----------
function syncModel() {
  const base = $('#wBase').value.trim(), s = state.settings;
  $('#wPresets').innerHTML = presetButtons(base, format);
  $('#wFormats').innerHTML = formatButtons(format);
  $('#wFormats').title = formatNote(format);
  $('#wModel').placeholder = modelPlaceholder(base);
  $('#wKey').placeholder = s.has_key ? `已保存（${s.key_hint || '已填写'}），留空表示不修改`
    : format === 'openai' && isLocal(base) ? '本机服务不用 Key，可以留空' : '粘贴你的 API Key';
}
function testNote(text, cls = '') {
  const el = $('#wTestNote');
  el.textContent = text || '先点「测试连接」，连上了再保存。只花几个 token。';
  el.className = `test-note ${cls}`;
  $('#wSave').disabled = cls !== 'ok';
}
function form() {
  return { api_format: format, openai_thinking: style, base_url: $('#wBase').value.trim(), model: $('#wModel').value.trim(), api_key: $('#wKey').value.trim() };
}

$('#wPresets').addEventListener('click', e => {
  const b = e.target.closest('[data-preset]');
  if (!b) return;
  const p = PROVIDERS[+b.dataset.preset];
  $('#wBase').value = p.base;
  $('#wModel').value = p.model;
  format = p.format;
  style = p.thinking || 'none';
  syncModel();
  testNote('');
  (p.model ? $('#wKey') : $('#wModel')).focus();
});
$('#wFormats').addEventListener('click', e => {
  const b = e.target.closest('[data-format]');
  if (!b) return;
  format = b.dataset.format;
  syncModel();
  testNote('');
});
['#wBase', '#wKey', '#wModel'].forEach(sel => $(sel).addEventListener('input', () => { syncModel(); testNote(''); }));

$('#wTest').addEventListener('click', async () => {
  const btn = $('#wTest');
  btn.disabled = true;
  testNote('正在连接…');
  try {
    const r = await api('/api/settings/test', { method: 'POST', body: { ...form(), thinking: state.settings.thinking } });
    if (r.ok) testNote(`连上了：${r.model} 回答「${r.reply || '（空）'}」，用时 ${(r.ms / 1000).toFixed(1)} 秒。`, 'ok');
    else testNote(r.message, 'bad');
  } catch (err) {
    testNote(err.message, 'bad');
  } finally {
    btn.disabled = false;
  }
});

$('#wSave').addEventListener('click', async () => {
  try {
    await api('/api/settings', { method: 'PUT', body: form() });
    await loadSettings();
    go('library');
  } catch (err) { testNote(err.message, 'bad'); }
});

// ---------- 第二步：选资料 ----------
function libError(text) { $('#wErr').textContent = text; $('#wErr').hidden = !text; }

$('#wSample').addEventListener('click', async () => {
  libError('');
  try {
    await api('/api/projects/sample', { method: 'POST' });
    await afterSwitch();
    showQuestions(true);
  } catch (err) { libError(err.message); }
});

// 当前项目还什么都没有（刚装好时的那个），就让它直接用这个文件夹；否则另建一个项目，不动已有项目的资料库
$('#wMine').addEventListener('click', async () => {
  libError('');
  try {
    const { path } = await api('/api/pick-folder', { method: 'POST' });
    if (!path) return;
    const cur = currentProject(), name = path.split(/[\\/]/).filter(Boolean).pop() || '我的资料';
    if (cur && !cur.sample && !cur.threads && !cur.notes) {
      await api(`/api/projects/${cur.id}`, { method: 'PUT', body: { name, library_dir: path } });
      await loadProjects();
    } else {
      await api('/api/projects', { method: 'POST', body: { name, library_dir: path } });
      await afterSwitch();
    }
    showQuestions(false);
  } catch (err) { libError(err.message); }
});

// ---------- 第三步：问第一个问题 ----------
let questions = [];
function showQuestions(sample) {
  questions = sample ? SAMPLE_QUESTIONS : START_QUESTIONS;
  $('#wAskLead').textContent = sample
    ? '挑一个问题试试。研读会去翻这几份资料，读完原文再回答，结论后面的 [1][2] 点开就是原文。'
    : '资料库正在建索引，文件多时要等一会儿。可以先让研读盘点一下有哪些资料。';
  $('#wQuestions').innerHTML = questions.map((q, i) => `<button type="button" class="w-choice" data-q="${i}"><span>${esc(q)}</span></button>`).join('');
  go('ask');
}
$('#wQuestions').addEventListener('click', e => {
  const b = e.target.closest('[data-q]');
  if (!b) return;
  dlg.close();
  askInNewChat(questions[+b.dataset.q]);
  toast('开始研究了，右边能看到它在读什么');
});
