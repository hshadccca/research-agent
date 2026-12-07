// 设置：模型、思考深度、联网搜索、检索
import { $, api, toast, state } from './core.js';
import { renderEmpty } from './chat.js';
import { loadLibrary } from './library.js';
import { PROVIDERS, THINKING_STYLES, presetButtons, formatButtons, formatNote, thinkingButtons, isLocal, modelPlaceholder } from './providers.js';

export async function loadSettings() {
  state.settings = await api('/api/settings');
  renderEmpty();
}

// ---------- 设置 ----------
let formatChoice = 'anthropic', styleChoice = 'none';
function syncPresets() {
  const base = $('#fBase').value.trim(), s = state.settings;
  $('#presets').innerHTML = presetButtons(base, formatChoice);
  $('#formatPresets').innerHTML = formatButtons(formatChoice);
  $('#formatNote').textContent = formatNote(formatChoice);
  $('#tstyleRow').hidden = $('#tstyleNote').hidden = formatChoice !== 'openai';
  $('#tstylePresets').innerHTML = thinkingButtons(styleChoice);
  $('#tstyleNote').textContent = THINKING_STYLES.find(t => t.id === styleChoice).note;
  $('#fModel').placeholder = modelPlaceholder(base);
  if (!s.key_errors.api_key && !s.has_key)
    $('#fKey').placeholder = formatChoice === 'openai' && isLocal(base) ? '本机服务不用 Key，可以留空' : '粘贴你的 API Key';
  syncThink();
}
$('#presets').addEventListener('click', e => {
  const b = e.target.closest('[data-preset]');
  if (!b) return;
  const p = PROVIDERS[+b.dataset.preset];
  $('#fBase').value = p.base;
  $('#fModel').value = p.model;
  formatChoice = p.format;
  styleChoice = p.thinking || 'none';
  syncPresets();
  if (!p.model) $('#fModel').focus();
});
$('#tstylePresets').addEventListener('click', e => {
  const b = e.target.closest('[data-tstyle]');
  if (!b) return;
  styleChoice = b.dataset.tstyle;
  syncPresets();
});
$('#formatPresets').addEventListener('click', e => {
  const b = e.target.closest('[data-format]');
  if (!b) return;
  formatChoice = b.dataset.format;
  syncPresets();
  testNote(TEST_HINT);
});
$('#fBase').addEventListener('input', syncPresets);

const SEARCH = [
  { id: 'bing', name: '必应（免费）', note: '不用注册。多个词一起搜时常常只认第一个词，结果容易跑偏。' },
  { id: 'bocha', name: '博查', note: '国内的搜索 API，中文结果准，按次计费（约几分钱一次）。到 open.bochaai.com 注册后获取 Key。' },
  { id: 'tavily', name: 'Tavily', note: '海外的搜索 API，英文资料多，每月有免费额度。到 tavily.com 注册后获取 Key。' },
];
const search = { choice: 'bing', typed: {} };   // typed：本次打开设置后各服务输入框里填的内容
function syncSearch() {
  const s = state.settings, c = search.choice;
  $('#searchPresets').innerHTML = SEARCH.map(p => `<button type="button" class="preset${p.id === c ? ' on' : ''}" data-search="${p.id}">${p.name}</button>`).join('');
  $('#searchNote').textContent = SEARCH.find(p => p.id === c).note;
  $('#searchKeyRow').hidden = c === 'bing';
  if (c === 'bing') return;
  const saved = (s.search_keys || {})[c] || {};
  $('#fSearchKey').value = search.typed[c] || '';
  $('#fSearchKey').placeholder = (s.key_errors || {})[`${c}_key`] ? '之前保存的 Key 在这台电脑上解不开，请重新粘贴'
    : saved.has ? `已保存（${saved.hint || '已填写'}），留空表示不修改` : '粘贴 Key';
}
$('#searchPresets').addEventListener('click', e => {
  const b = e.target.closest('[data-search]');
  if (!b) return;
  search.choice = b.dataset.search;
  syncSearch();
});
$('#fSearchKey').addEventListener('input', () => { search.typed[search.choice] = $('#fSearchKey').value.trim(); });

// 思考和回答共用输出额度：不限长时，模型可能把额度全花在思考上、写不出回答
const THINK = [
  { id: 'off', name: '关闭', note: '最快。不先想再答，适合查找、汇总这类问题。' },
  { id: 'plan', name: '先想后做', note: '每轮开头想清楚查什么，之后照着查、直接写，不再每步都想。比「每步都想」快一倍左右，推荐。' },
  { id: 'limited', name: '每步都想', note: '每读完一份资料都再想一会儿（思考有上限，回答不会被挤掉）。最慢，难题可以试试。' },
  { id: 'model', name: '不限', note: '交给模型自己决定。百炼的千问可能一想就是几分钟；接口不认思考参数时选这个。' },
];
let thinkChoice = 'plan';
// OpenAI 格式不传思考参数（各家写法不同，严格的接口遇到不认识的参数直接报错），这里的选择只对 Anthropic 格式生效
function syncThink() {
  const off = formatChoice === 'openai' && styleChoice === 'none';
  $('#thinkPresets').innerHTML = THINK.map(p => `<button type="button" class="preset${p.id === thinkChoice ? ' on' : ''}" data-think="${p.id}"${off ? ' disabled' : ''}>${p.name}</button>`).join('');
  $('#thinkNote').textContent = off ? '上面「思考开关」选了不传，这里不起作用。' : THINK.find(p => p.id === thinkChoice).note;
}
$('#thinkPresets').addEventListener('click', e => {
  const b = e.target.closest('[data-think]');
  if (!b || b.disabled) return;
  thinkChoice = b.dataset.think;
  syncThink();
});

// 安全与隐私：管的是「交给模型的那一份」，原文与引用核对不受影响
const GUARD = [
  { id: 'off', name: '关闭', note: '不检查用户请求，也不拦输出。' },
  { id: 'warn', name: '只提示', note: '命中风险只记日志、在回答前提示，不改变内容；适合先观察误杀。' },
  { id: 'enforce', name: '强制拦截', note: '命中就拒答、不调用模型、不花钱；检索到的违规内容会被隔离。' },
];
const PII = [
  { id: 'off', name: '不处理', note: '把原文交给模型。' },
  { id: 'mask', name: '掩码', note: '110105********002X、138******00；不可逆，引用核对不受影响。' },
  { id: 'token', name: '占位符', note: '换成 [PHONE_1]，回答在本机换回原文；适合需要精确引用号码的场景。' },
];
let guardMode = 'enforce', piiMode = 'mask';
function syncGuard() {
  $('#guardModePresets').innerHTML = GUARD.map(p => `<button type="button" class="preset${p.id === guardMode ? ' on' : ''}" data-guard="${p.id}">${p.name}</button>`).join('');
  $('#guardModeNote').textContent = GUARD.find(p => p.id === guardMode).note;
  $('#piiModePresets').innerHTML = PII.map(p => `<button type="button" class="preset${p.id === piiMode ? ' on' : ''}" data-pii="${p.id}">${p.name}</button>`).join('');
  $('#piiModeNote').textContent = PII.find(p => p.id === piiMode).note;
}
$('#guardModePresets').addEventListener('click', e => {
  const b = e.target.closest('[data-guard]');
  if (!b) return;
  guardMode = b.dataset.guard;
  syncGuard();
});
$('#piiModePresets').addEventListener('click', e => {
  const b = e.target.closest('[data-pii]');
  if (!b) return;
  piiMode = b.dataset.pii;
  syncGuard();
});

export function openSettings() {
  const s = state.settings;
  $('#fBase').value = s.base_url;
  $('#fModel').value = s.model;
  $('#fVision').value = s.vision_model || '';
  $('#fRounds').value = s.max_rounds;
  $('#fPriceIn').value = s.price_in || '';
  $('#fPriceCached').value = s.price_cached || '';
  $('#fPriceOut').value = s.price_out || '';
  $('#fSem').checked = s.semantic !== false;
  $('#fAutoFix').checked = s.auto_fix !== false;
  $('#fMcpModel').checked = s.mcp_model !== false;
  loadMcpSetup();
  $('#fBackupDir').value = s.backup_dir || '';
  loadBackups();
  $('#fOcr').checked = s.ocr !== false && s.ocr_available;
  $('#fOcr').disabled = !s.ocr_available;
  if (!s.ocr_available) $('#ocrNote').textContent = `这台电脑用不了：${s.ocr_reason}。图片里的内容仍可让助手看图。`;
  guardMode = s.guard_mode || 'enforce';
  piiMode = s.guard_pii || 'mask';
  syncGuard();
  $('#fExportRedact').checked = s.export_redact !== false;
  $('#fIdem').checked = s.idem !== false;
  $('#fSupportMin').value = s.support_min ?? 0.30;
  $('#fBackupEncrypt').checked = s.backup_encrypt !== false;
  $('#fKey').value = '';
  $('#fKey').placeholder = s.key_errors.api_key ? '之前保存的 Key 在这台电脑上解不开，请重新粘贴'
    : s.has_key ? `已保存（${s.key_hint || '已填写'}），留空表示不修改` : '粘贴你的 API Key';
  $('#keyNote').textContent = s.keys_encrypted ? 'Key 用 Windows 系统加密后保存在本机 data/settings.json，只有你这个 Windows 账号能解开。'
    : 'Key 保存在本机 data/settings.json（这台电脑没有系统加密，文件只给你本人读）。';
  $('#settingsErr').hidden = true;
  testNote(TEST_HINT);
  search.choice = s.search_provider || 'bing';
  search.typed = {};
  thinkChoice = s.thinking || 'plan';
  formatChoice = s.api_format || 'anthropic';
  styleChoice = s.openai_thinking || 'none';
  syncPresets();
  syncSearch();
  $('#settingsDlg').showModal();
}
$('#settingsBtn').addEventListener('click', openSettings);

// 测试连接：按设置框里正在填的值试（Key 留空用已保存的），不保存
const TEST_HINT = '用上面填的地址、Key 和模型发一句话试试，只花几个 token，不会保存。';
function testNote(text, cls = '') { const el = $('#testNote'); el.textContent = text; el.className = `test-note ${cls}`; }
['#fBase', '#fKey', '#fModel'].forEach(sel => $(sel).addEventListener('input', () => testNote(TEST_HINT)));
$('#testConn').addEventListener('click', async () => {
  const btn = $('#testConn');
  btn.disabled = true;
  testNote('正在连接…');
  try {
    const r = await api('/api/settings/test', { method: 'POST', body: {
      api_format: formatChoice, openai_thinking: styleChoice, base_url: $('#fBase').value.trim(), model: $('#fModel').value.trim(), api_key: $('#fKey').value.trim(), thinking: thinkChoice } });
    if (r.ok) testNote(`连上了：${r.model} 回答「${r.reply || '（空）'}」，用时 ${(r.ms / 1000).toFixed(1)} 秒。`, 'ok');
    else testNote(r.message, 'bad');
  } catch (e) {
    testNote(e.message, 'bad');
  } finally {
    btn.disabled = false;
  }
});

// 接入其他 AI：地址和配置由服务端按本次的端口、研读自己的 Python 生成，用户照抄即可
let mcpSetup = null;
async function loadMcpSetup() {
  try { mcpSetup = await api('/api/mcp/setup'); } catch (e) { $('#mcpUrl').textContent = e.message; return; }
  $('#mcpUrl').textContent = mcpSetup.url;
}
$('#settingsDlg').addEventListener('click', e => {
  const b = e.target.closest('[data-mcp]');
  if (!b || !mcpSetup) return;
  navigator.clipboard.writeText(mcpSetup[b.dataset.mcp]).then(() => toast('已复制'), () => toast('复制失败', true));
});
// 数据备份：服务端每天自动打一份；这里只显示最近一份，并能立刻再打一份
function sizeText(n) { return n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`; }
function backupText(b, count) {
  const d = new Date(b.at * 1000), pad = x => String(x).padStart(2, '0');
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日 ${pad(d.getHours())}:${pad(d.getMinutes())} · ${sizeText(b.size)} · 共 ${count} 份`;
}
async function loadBackups() {
  try {
    const r = await api('/api/backups');
    $('#backupNote').textContent = r.items.length ? backupText(r.items[0], r.items.length) : '还没有备份';
  } catch (e) { $('#backupNote').textContent = e.message; }
}
$('#backupNow').addEventListener('click', async () => {
  const btn = $('#backupNow');
  btn.disabled = true;
  try {
    await api('/api/backups', { method: 'POST' });
    await loadBackups();
    toast('已备份');
  } catch (e) { toast(e.message, true); } finally { btn.disabled = false; }
});
$('#backupPick').addEventListener('click', async () => {
  try {
    const { path } = await api('/api/pick-folder', { method: 'POST', body: { for: 'backup' } });
    if (path) $('#fBackupDir').value = path;
  } catch (e) { toast(e.message, true); }
});
$('#backupOpen').addEventListener('click', () => api('/api/backups/open', { method: 'POST' }).catch(e => toast(e.message, true)));
$('#diagBtn').addEventListener('click', () => {
  // 直接走浏览器下载：包里是日志和状态，不含资料原文，也不含 API Key
  const a = document.createElement('a');
  a.href = '/api/diagnostics';
  a.download = 'yandu-diagnostics.zip';
  document.body.appendChild(a);
  a.click();
  a.remove();
  toast('诊断包已开始下载（不含资料原文）');
});
$('#settingsForm').addEventListener('submit', async e => {
  if (!e.submitter || e.submitter.value !== 'default') return;
  e.preventDefault();
  const body = { api_format: formatChoice, openai_thinking: styleChoice, base_url: $('#fBase').value.trim(),
    model: $('#fModel').value.trim(), vision_model: $('#fVision').value.trim(), max_rounds: +$('#fRounds').value || 30, api_key: $('#fKey').value.trim(),
    semantic: $('#fSem').checked, mcp_model: $('#fMcpModel').checked, auto_fix: $('#fAutoFix').checked, ...($('#fOcr').disabled ? {} : { ocr: $('#fOcr').checked }), thinking: thinkChoice,
    guard_mode: guardMode, guard_pii: piiMode, export_redact: $('#fExportRedact').checked,
    idem: $('#fIdem').checked, support_min: +$('#fSupportMin').value || 0.3,
    backup_encrypt: $('#fBackupEncrypt').checked,
    price_in: +$('#fPriceIn').value || 0, price_cached: +$('#fPriceCached').value || 0, price_out: +$('#fPriceOut').value || 0,
    search_provider: search.choice, backup_dir: $('#fBackupDir').value.trim(),
    bocha_key: search.typed.bocha || '', tavily_key: search.typed.tavily || '' };
  try {
    await api('/api/settings', { method: 'PUT', body });
    $('#settingsDlg').close();
    await loadSettings();
    if (!$('#view-library').hidden) loadLibrary();
    toast('设置已保存');
  } catch (err) {
    $('#settingsErr').textContent = err.message;
    $('#settingsErr').hidden = false;
  }
});
