// 模型服务预设：设置页和首次使用向导共用一份。
// format：anthropic = /v1/messages（各家的「Anthropic 兼容」地址），openai = /chat/completions（见 openaiapi.py）。
// model 留空的服务模型太多、名字常变，让用户照服务商控制台里的名字填。
// thinking：OpenAI 格式的思考开关写法（见 openaiapi.THINKING_STYLES），不写就是不传。
export const PROVIDERS = [
  { name: '百炼', format: 'anthropic', base: 'https://dashscope.aliyuncs.com/api/v2/apps/claude-code-proxy', model: 'deepseek-v4-pro' },
  { name: 'DeepSeek', format: 'anthropic', base: 'https://api.deepseek.com/anthropic', model: 'deepseek-v4-pro' },
  { name: 'Kimi', format: 'anthropic', base: 'https://api.moonshot.cn/anthropic', model: 'kimi-k2.7-code' },
  { name: '智谱 GLM', format: 'anthropic', base: 'https://open.bigmodel.cn/api/anthropic', model: 'glm-5.2' },
  { name: 'MiniMax', format: 'anthropic', base: 'https://api.minimaxi.com/anthropic', model: 'MiniMax-M3' },
  { name: 'Claude', format: 'anthropic', base: 'https://api.anthropic.com', model: 'claude-sonnet-5-5' },
  { name: '百炼（OpenAI）', format: 'openai', base: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen3.8-max', thinking: 'qwen' },
  { name: '硅基流动', format: 'openai', base: 'https://api.siliconflow.cn/v1', model: '' },
  { name: 'OpenRouter', format: 'openai', base: 'https://openrouter.ai/api/v1', model: '' },
  { name: 'OpenAI', format: 'openai', base: 'https://api.openai.com/v1', model: '' },
  { name: '本机 Ollama', format: 'openai', base: 'http://127.0.0.1:11434/v1', model: '' },
];

export const FORMATS = [
  { id: 'anthropic', name: 'Anthropic 格式', note: 'Claude，以及国内各家的「Anthropic 兼容」地址（地址里多半带 anthropic）。思考深度可调。' },
  { id: 'openai', name: 'OpenAI 格式', note: '地址一般以 /v1 结尾，大多数服务和本机 Ollama、LM Studio 都支持。本机服务不用 Key。' },
];

// OpenAI 格式下思考开关怎么传：各家写法不同，传了接口不认的参数会报错，所以不认得就不传
export const THINKING_STYLES = [
  { id: 'none', name: '不传', note: '想不想、想多久由模型自己定，「思考深度」不起作用。千问这类模型默认每一步都想，会慢很多；知道写法就选上。' },
  { id: 'qwen', name: 'enable_thinking', note: '千问的写法（百炼兼容模式、硅基流动上的千问）。「思考深度」照常生效。' },
  { id: 'deepseek', name: 'thinking.type', note: 'DeepSeek、智谱 GLM 的写法。「思考深度」照常生效。' },
];

export function thinkingButtons(style) {
  return THINKING_STYLES.map(t => `<button type="button" class="preset${t.id === style ? ' on' : ''}" data-tstyle="${t.id}">${t.name}</button>`).join('');
}

export function isLocal(base) {
  try {
    const h = new URL(base).hostname;
    return h === 'localhost' || h === '[::1]' || /^127\./.test(h);
  } catch { return false; }
}

// 按钮行：当前地址和格式都对上的那个预设高亮
export function presetButtons(base, format) {
  return PROVIDERS.map((p, i) => `<button type="button" class="preset${p.base === base && p.format === format ? ' on' : ''}" data-preset="${i}">${p.name}</button>`).join('');
}

export function formatButtons(format) {
  return FORMATS.map(f => `<button type="button" class="preset${f.id === format ? ' on' : ''}" data-format="${f.id}">${f.name}</button>`).join('');
}

export function formatNote(format) {
  return FORMATS.find(f => f.id === format).note;
}

export function modelPlaceholder(base) {
  return isLocal(base) ? '本机服务里的模型名，例如 ollama list 列出的名字' : '服务商控制台里的模型名';
}
