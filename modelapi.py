"""和模型接口打交道的几件事：思考深度换成请求参数、接口报错怎么跟用户说、「测试连接」。

对话（agent.py）、写作核对（write/）、摘要和补读核对都用这一份，说法和参数口径才一致。
"""

import ipaddress
import time
from urllib.parse import urlsplit

import anthropic

import openaiapi
from store import no_key_message

# 接口格式：anthropic = /v1/messages（Claude 和国内各家的「Anthropic 兼容」地址）；openai = /chat/completions（见 openaiapi.py）
API_FORMATS = {"anthropic": "Anthropic 格式", "openai": "OpenAI 格式"}

THINKING_MODES = {"off": "关闭", "plan": "先想后做", "limited": "每步都想", "model": "不限"}
THINK_BUDGET = 4000   # 思考时每次调用最多思考多少 token


def model_limits(thinking: str, first: bool = True) -> dict:
    """思考深度 → 请求参数（max_tokens 与 thinking）。first：是不是这一轮里第一次请求模型。

    「先想后做」（默认）只在一轮的第一次请求里思考（想清楚查什么、怎么查），之后读结果、接着查、写回答都不思考。
    实测（qwen3.8-max，同样的问题，回答都带出处且全部核对通过）：要读几份文件、来回四五次的问题，
    每次都思考 64～91 秒，只在开头思考 27～28 秒，完全不思考 31～42 秒；只查一次的简单问题三种差不多（28～32 秒）。
    慢主要慢在每次请求都先想一阵；开头那一次想清楚了，后面照着做不必再想。写作辅助、核稿只请求一次，等同于「每步都想」。

    思考和正文共用 max_tokens。不限长时，模型可能把额度全用在思考上、一个字回答都写不出：
    实测 qwen3.8-max 在一次调用里思考 252 秒、1.9 万字，8000 的额度用光，回答只剩一句截断提示。
    所以思考时给它设上限，同时把总额度提到能放下思考加一篇长回答。
    「不限」不传 thinking 参数，留给不认这个参数的接口。
    """
    if thinking == "off":
        return {"max_tokens": 8000, "thinking": {"type": "disabled"}}
    if thinking == "limited" or (thinking == "plan" and first):
        return {"max_tokens": THINK_BUDGET + 12000, "thinking": {"type": "enabled", "budget_tokens": THINK_BUDGET}}
    if thinking == "plan":
        return model_limits("off")
    return {"max_tokens": 8000}


def is_local(base_url: str) -> bool:
    """接口在本机（Ollama、LM Studio 这类本地服务）：它们不校验 Key。"""
    host = urlsplit(base_url.strip()).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def missing_key(s: dict) -> str | None:
    """没有可用的 Key 时给用户的话；不缺就是 None。OpenAI 格式的本机服务不要 Key。"""
    if s["api_key"] or (s.get("api_format") == "openai" and is_local(s["base_url"])):
        return None
    return no_key_message()


def client(s: dict, timeout: float = 180, max_retries: int = 2):
    """按设置里的接口格式建客户端。两种都有 messages.create / messages.stream，返回和报错都是 anthropic 的类型。"""
    if s.get("api_format") == "openai":
        return openaiapi.Client(api_key=s["api_key"], base_url=s["base_url"], timeout=timeout, max_retries=max_retries,
                                thinking=s.get("openai_thinking", "none"))
    return anthropic.Anthropic(api_key=s["api_key"], base_url=s["base_url"] or None, timeout=timeout, max_retries=max_retries)


API_ERRORS = (anthropic.APIStatusError, anthropic.APIConnectionError)   # 鉴权、404、超时都是它们的子类


def _says_model_missing(detail: str, model: str) -> bool:
    """报错正文是不是在说「这个模型名不存在」。各家网关用的状态码不一样（Anthropic 404、百炼 400），只能看正文。"""
    d = detail.lower()
    return bool(model) and model.lower() in d and any(k in d for k in ("not exist", "not found", "notfound", "不存在"))


def explain_api_error(e: Exception, s: dict, sent_images: bool = False) -> tuple[str, str]:
    """模型接口报错 → (留在对话里的一句话, 告诉用户下一步怎么做)。对话和「测试连接」共用这一份说法。"""
    if isinstance(e, anthropic.AuthenticationError):
        return "（接口鉴权失败）", "API Key 无效或没有权限，请在「设置」里检查。"
    if not isinstance(e, anthropic.APIStatusError):
        return "（连不上模型接口）", f"连不上模型接口 {s['base_url']}：{e}"
    detail = str(getattr(e, "message", e))
    if _says_model_missing(detail, s["model"]) or (isinstance(e, anthropic.NotFoundError) and "model" in detail.lower()):
        return ("（模型名不存在）", f"这个模型名在网关里不存在（当前填的是「{s['model']}」）。"
                                "去「设置」里核对模型名，或点一下「百炼」预设恢复成可用值。")
    if isinstance(e, anthropic.NotFoundError):
        return "（接口地址或模型不存在）", f"接口地址或模型名不对（{s['model']}）：{detail[:160]}"
    if e.status_code == 400 and sent_images:
        return ("（模型接口不接受图片）",
                f"模型接口拒绝了带图片的请求（{detail[:120]}）。当前模型可能看不了图："
                "到「设置」里填一个「识图模型」（同一接口下能看图的模型），再问一次。")
    return "（模型接口报错）", f"模型接口报错 {e.status_code}：{detail}"


def test_connection(s: dict) -> dict:
    """「测试连接」：用设置里的地址、Key、模型发一句最短的话，看能不能拿到回答。只花几个 token。"""
    if why := missing_key(s):
        return {"ok": False, "message": why}
    api = client(s, timeout=60, max_retries=0)
    kwargs = dict(model=s["model"], max_tokens=64, messages=[{"role": "user", "content": "只回复两个字：好的"}])
    if s.get("thinking", "plan") != "model":
        kwargs["thinking"] = {"type": "disabled"}
    started = time.time()
    try:
        final = api.messages.create(**kwargs)
    except API_ERRORS as e:
        return {"ok": False, "message": explain_api_error(e, s)[1]}
    reply = "".join(b.text for b in final.content if b.type == "text").strip()
    return {"ok": True, "ms": int((time.time() - started) * 1000), "model": final.model or s["model"], "reply": reply[:40]}
