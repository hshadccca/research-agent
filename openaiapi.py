"""OpenAI 格式的模型接口（/chat/completions）：把研读发出的 Anthropic 格式请求转过去，回答再转回 Anthropic 格式。

研读的循环、核对、补读、压缩都按 Anthropic 的消息格式写（content 是一串块：text、tool_use、tool_result、image、thinking）。
很多服务只给 OpenAI 格式（硅基流动、OpenRouter、本机 Ollama 等），所以在这里做一层转换，别处一行不改：
`Client` 和 anthropic.Anthropic 一样有 `messages.create(**kw)` 和 `messages.stream(**kw)`，
返回的是 anthropic.types.Message，报错也抛 anthropic 的异常——`modelapi.explain_api_error` 照常给出说法。

两种格式对不上的地方：
- 思考开关各家写法不同，严格的接口遇到不认识的参数直接报 400，所以按设置 `openai_thinking` 选写法（`THINKING_STYLES`）：
  qwen = enable_thinking + thinking_budget（百炼兼容模式、硅基流动上的千问），deepseek = thinking.type（DeepSeek、智谱）。
  不认得写法（none）就不传，想不想由模型自己定，为思考预留的额度（budget_tokens）也从 max_tokens 扣掉——
  有的接口输出上限就是 8192，多报了会被拒。实测百炼 qwen3.8-max 走兼容模式不传开关时每一步都思考、不设上限，
  示例题每题 80～105 秒；所以能传就要传。
  回答里带的思考（reasoning_content / reasoning）照样收成 thinking 块，
  下次请求原样带回 reasoning_content：DeepSeek 的思考模式在调工具的回合里要求带回。
- 工具结果在 OpenAI 格式里是单独的 tool 消息，只能放文字；工具结果里的图和同一条消息里的其他文字，
  放进紧跟其后的一条 user 消息。
- 用量：prompt_tokens 含缓存命中（cached_tokens / prompt_cache_hit_tokens），换成 Anthropic 的口径
  （input_tokens 不含命中，命中单独报），`context.usage_of` 才算得对。
"""

import json
import time
import uuid
from types import SimpleNamespace

import anthropic
import httpx
from anthropic.types import Message, TextBlock, ThinkingBlock, ToolUseBlock, Usage

THINKING_STYLES = ("none", "qwen", "deepseek")
RETRY_STATUS = (408, 409, 429, 500, 502, 503, 504)
STOP_REASONS = {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use", "function_call": "tool_use"}


def endpoint(base_url: str) -> str:
    """填的地址 → /chat/completions 的完整地址。大多数服务给的是以 /v1 结尾的地址，也有人直接贴完整地址。"""
    base = base_url.strip().rstrip("/")
    return base if base.endswith("/chat/completions") else base + "/chat/completions"


# ---------- 请求：Anthropic → OpenAI ----------

def _image_part(block: dict) -> dict:
    src = block["source"]
    return {"type": "image_url", "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"}}


def _user_message(parts: list[dict]) -> dict:
    """只有文字时合成一个字符串（不认 content 数组的接口也能用）；带图才用数组。"""
    if all(p["type"] == "text" for p in parts):
        return {"role": "user", "content": "\n\n".join(p["text"] for p in parts)}
    return {"role": "user", "content": parts}


def _from_user(content) -> list[dict]:
    if isinstance(content, str):
        return [{"role": "user", "content": content}]
    out, rest = [], []
    for b in content:
        if b["type"] == "tool_result":
            inner = b.get("content") or ""
            blocks = [{"type": "text", "text": inner}] if isinstance(inner, str) else inner
            text = "\n".join(x["text"] for x in blocks if x["type"] == "text")
            out.append({"role": "tool", "tool_call_id": b["tool_use_id"], "content": text})
            rest += [_image_part(x) for x in blocks if x["type"] == "image"]
        elif b["type"] == "text":
            rest.append({"type": "text", "text": b["text"]})
        elif b["type"] == "image":
            rest.append(_image_part(b))
    if rest:
        out.append(_user_message(rest))
    return out


def _from_assistant(content) -> dict:
    if isinstance(content, str):
        return {"role": "assistant", "content": content}
    text = "".join(b["text"] for b in content if b["type"] == "text")
    calls = [{"id": b["id"], "type": "function",
              "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}}
             for b in content if b["type"] == "tool_use"]
    reasoning = "".join(b.get("thinking", "") for b in content if b["type"] == "thinking")
    msg = {"role": "assistant", "content": text or (None if calls else "")}
    if calls:
        msg["tool_calls"] = calls
    if reasoning:
        msg["reasoning_content"] = reasoning
    return msg


def _tool_choice(choice: dict):
    kind = choice.get("type")
    if kind == "tool":
        return {"type": "function", "function": {"name": choice["name"]}}
    return {"any": "required"}.get(kind, kind)   # auto、none 两边同名


def _thinking(thinking: dict, style: str) -> dict:
    """Anthropic 的 thinking 参数 → 这家接口的思考开关。没给 thinking（思考深度「不限」）就什么都不传。"""
    if not thinking or style == "none":
        return {}
    on = thinking.get("type") == "enabled"
    if style == "qwen":
        return {"enable_thinking": True, "thinking_budget": thinking["budget_tokens"]} if on else {"enable_thinking": False}
    return {"thinking": {"type": "enabled" if on else "disabled"}}


def to_openai(kw: dict, style: str = "none") -> dict:
    """Anthropic 格式的请求参数 → OpenAI /chat/completions 的请求体。style：思考开关的写法，见 THINKING_STYLES。"""
    messages = [{"role": "system", "content": kw["system"]}] if kw.get("system") else []
    for m in kw["messages"]:
        messages += _from_user(m["content"]) if m["role"] == "user" else [_from_assistant(m["content"])]
    thinking = kw.get("thinking") or {}
    unsent = style == "none" and thinking.get("type") == "enabled"    # 开不了思考：为它留的额度也不报
    body = {"model": kw["model"], "messages": messages,
            "max_tokens": kw["max_tokens"] - (thinking["budget_tokens"] if unsent else 0), **_thinking(thinking, style)}
    if kw.get("tools"):
        body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                            "parameters": t["input_schema"]}} for t in kw["tools"]]
    if kw.get("tool_choice"):
        body["tool_choice"] = _tool_choice(kw["tool_choice"])
    return body


# ---------- 回答：OpenAI → Anthropic ----------

def _usage(u: dict | None) -> Usage:
    u = u or {}
    cached = int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or u.get("prompt_cache_hit_tokens") or 0)
    return Usage(input_tokens=max(0, int(u.get("prompt_tokens") or 0) - cached),
                 output_tokens=int(u.get("completion_tokens") or 0), cache_read_input_tokens=cached)


def _arguments(raw: str) -> dict:
    """工具参数是 JSON 字符串。坏了不猜：原样交给工具，报错会告诉模型参数不对，它下一步自己改。"""
    if not raw.strip():
        return {}
    try:
        args = json.loads(raw)
    except json.JSONDecodeError:
        return {"参数不是合法的 JSON": raw[:500]}
    return args if isinstance(args, dict) else {"参数不是 JSON 对象": raw[:500]}


def _message(model: str, reasoning: str, text: str, calls: list[dict], finish: str | None, usage: dict | None) -> Message:
    content = []
    if reasoning:
        content.append(ThinkingBlock(type="thinking", thinking=reasoning, signature=""))
    if text:
        content.append(TextBlock(type="text", text=text))
    for c in calls:
        content.append(ToolUseBlock(type="tool_use", id=c.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                                    name=c["name"], input=_arguments(c.get("arguments") or "")))
    stop = "tool_use" if calls else STOP_REASONS.get(finish or "stop", "end_turn")
    return Message(id=f"msg_{uuid.uuid4().hex[:12]}", type="message", role="assistant", model=model,
                   content=content, stop_reason=stop, stop_sequence=None, usage=_usage(usage))


def from_openai(data: dict, model: str) -> Message:
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    calls = [{"id": c.get("id"), "name": c["function"]["name"], "arguments": c["function"].get("arguments") or ""}
             for c in msg.get("tool_calls") or []]
    return _message(data.get("model") or model, msg.get("reasoning_content") or msg.get("reasoning") or "",
                    msg.get("content") or "", calls, choice.get("finish_reason"), data.get("usage"))


# ---------- 传输 ----------

def _status_error(resp: httpx.Response) -> anthropic.APIStatusError:
    """HTTP 报错 → anthropic 的同名异常。正文里的 error.message 才是给人看的原因。"""
    try:
        body = resp.json()
    except ValueError:
        body = resp.text
    err = body.get("error") if isinstance(body, dict) else None
    message = (err.get("message") if isinstance(err, dict) else err) or (body.get("message") if isinstance(body, dict) else None)
    message = str(message or body or resp.reason_phrase)[:500]
    cls = {400: anthropic.BadRequestError, 401: anthropic.AuthenticationError, 403: anthropic.PermissionDeniedError,
           404: anthropic.NotFoundError, 422: anthropic.UnprocessableEntityError, 429: anthropic.RateLimitError,
           }.get(resp.status_code, anthropic.InternalServerError if resp.status_code >= 500 else anthropic.APIStatusError)
    return cls(message, response=resp, body=body)


def _not_json(resp: httpx.Response) -> anthropic.APIStatusError:
    return anthropic.APIStatusError(
        f"接口返回的不是模型回答（{resp.headers.get('content-type') or '没有内容类型'}）。"
        "地址可能填错了：OpenAI 格式的地址一般以 /v1 结尾，例如 https://api.example.com/v1", response=resp, body=resp.text[:300])


class _Stream:
    """`with client.messages.stream(**kw) as s: for ev in s: …; s.get_final_message()`，和 anthropic 的用法一样。

    只产出循环用得到的事件：type="text"（.text 是新的一段字）、type="content_block_start"
    （.content_block.type 是 thinking 或 tool_use，tool_use 带 .name）。
    """

    def __init__(self, client: "Client", body: dict):
        self._client, self._body = client, body
        self._final: Message | None = None

    def __enter__(self):
        self._resp = self._client._open({**self._body, "stream": True, "stream_options": {"include_usage": True}})
        return self

    def __exit__(self, *exc):
        self._resp.close()

    def __iter__(self):
        model, reasoning, text, calls, finish, usage = self._body["model"], [], [], {}, None, None
        try:
            for line in self._resp.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if chunk.get("error"):
                    raise anthropic.APIStatusError(str(chunk["error"].get("message") or chunk["error"])[:500],
                                                   response=self._resp, body=chunk)
                model = chunk.get("model") or model
                usage = chunk.get("usage") or usage
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    finish = choice.get("finish_reason") or finish
                    if think := delta.get("reasoning_content") or delta.get("reasoning"):
                        if not reasoning:
                            yield SimpleNamespace(type="content_block_start", content_block=SimpleNamespace(type="thinking"))
                        reasoning.append(think)
                    if piece := delta.get("content"):
                        text.append(piece)
                        yield SimpleNamespace(type="text", text=piece)
                    for tc in delta.get("tool_calls") or []:
                        call = calls.setdefault(tc.get("index", len(calls)), {"id": None, "name": "", "arguments": ""})
                        fn = tc.get("function") or {}
                        call["id"] = tc.get("id") or call["id"]
                        call["arguments"] += fn.get("arguments") or ""
                        if fn.get("name") and not call["name"]:
                            call["name"] = fn["name"]
                            yield SimpleNamespace(type="content_block_start",
                                                  content_block=SimpleNamespace(type="tool_use", name=call["name"]))
        except httpx.HTTPError as e:
            raise anthropic.APIConnectionError(message=f"回答传到一半断了：{e}", request=self._resp.request) from e
        except json.JSONDecodeError as e:
            raise _not_json(self._resp) from e
        self._final = _message(model, "".join(reasoning), "".join(text),
                               [calls[i] for i in sorted(calls)], finish, usage)

    def get_final_message(self) -> Message:
        if self._final is None:     # 调用方没把事件读完（例如中途停止），剩下的照样收完
            for _ in self:
                pass
        return self._final


class _Messages:
    def __init__(self, client: "Client"):
        self._client = client

    def create(self, **kw) -> Message:
        resp = self._client._open(to_openai(kw, self._client.thinking))
        try:
            data = json.loads(resp.read())
        except json.JSONDecodeError as e:
            raise _not_json(resp) from e
        finally:
            resp.close()
        return from_openai(data, kw["model"])

    def stream(self, **kw) -> _Stream:
        return _Stream(self._client, to_openai(kw, self._client.thinking))


class Client:
    def __init__(self, api_key: str, base_url: str, timeout: float = 180, max_retries: int = 2,
                 thinking: str = "none", transport: httpx.BaseTransport | None = None):
        self.url = endpoint(base_url)
        self.thinking = thinking
        self.max_retries = max_retries
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._http = httpx.Client(timeout=httpx.Timeout(timeout, connect=15), headers=headers, transport=transport)
        self.messages = _Messages(self)

    def _open(self, body: dict) -> httpx.Response:
        """发请求、拿到响应头就返回（流式和非流式共用）。连不上、限流、服务端错误按 anthropic 客户端的做法退避重试。"""
        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            try:
                resp = self._http.send(self._http.build_request("POST", self.url, json=body), stream=True)
            except httpx.TimeoutException as e:
                if last:
                    raise anthropic.APITimeoutError(request=e.request) from e
            except httpx.HTTPError as e:
                if last:
                    raise anthropic.APIConnectionError(message=str(e), request=e.request) from e
            else:
                if resp.status_code < 400:
                    return resp
                resp.read()
                resp.close()
                if last or resp.status_code not in RETRY_STATUS:
                    raise _status_error(resp)
            time.sleep(0.5 * 2 ** attempt)
        raise AssertionError("最后一次尝试要么返回、要么抛出")
