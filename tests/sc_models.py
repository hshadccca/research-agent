"""自检：模型接口（OpenAI 格式的转换与整轮研究、本机服务不要 Key）和首次使用（示例资料项目）。

由 selfcheck.py 在设好临时数据目录之后导入，store 已经指向临时目录。
"""

import json
import os
import threading
from pathlib import Path

import anthropic
import httpx

import agent
import modelapi
import openaiapi
import store

LIB = Path(os.environ["RESEARCH_DATA_DIR"]).parent / "library"     # selfcheck 建的样例资料库


def openai_requests():
    """Anthropic 格式的请求换成 OpenAI 格式：工具结果是单独的 tool 消息，图和同条消息里的其他文字放进紧跟的 user 消息；
    思考不传、为思考留的额度扣掉；回答里的用量换回「输入不含缓存命中」的口径。"""
    tool_use = {"type": "tool_use", "id": "c1", "name": "read_document", "input": {"path": "样例.md"}}
    body = openaiapi.to_openai({
        "model": "m", "system": "系统提示", "max_tokens": 16000, "thinking": {"type": "enabled", "budget_tokens": 4000},
        "tools": [{"name": "read_document", "description": "读", "input_schema": {"type": "object"}}],
        "tool_choice": {"type": "none"},
        "messages": [{"role": "user", "content": "问题"},
                     {"role": "assistant", "content": [{"type": "thinking", "thinking": "想一想", "signature": ""},
                                                       {"type": "text", "text": "先读一下"}, tool_use]},
                     {"role": "user", "content": [
                         {"type": "tool_result", "tool_use_id": "c1", "content": [
                             {"type": "text", "text": "1: 原文"},
                             {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}]},
                         {"type": "text", "text": "已读位置"}]}]})
    m = body["messages"]
    assert [x["role"] for x in m] == ["system", "user", "assistant", "tool", "user"], m
    assert m[2]["tool_calls"][0]["function"] == {"name": "read_document", "arguments": '{"path": "样例.md"}'}, m[2]
    assert m[2]["content"] == "先读一下" and m[2]["reasoning_content"] == "想一想", "思考要带回（DeepSeek 调工具的回合要求）"
    assert m[3] == {"role": "tool", "tool_call_id": "c1", "content": "1: 原文"}, m[3]
    assert m[4]["content"][0]["image_url"]["url"] == "data:image/png;base64,QUJD" and m[4]["content"][1]["text"] == "已读位置"
    assert body["max_tokens"] == 12000 and "thinking" not in body and body["tool_choice"] == "none", body
    assert body["tools"][0]["function"]["parameters"] == {"type": "object"}
    assert openaiapi.to_openai({"model": "m", "max_tokens": 8000, "thinking": {"type": "disabled"},
                                "messages": [{"role": "user", "content": "q"}]})["max_tokens"] == 8000
    on = {"model": "m", "max_tokens": 16000, "thinking": {"type": "enabled", "budget_tokens": 4000}, "messages": [{"role": "user", "content": "q"}]}
    off = {**on, "max_tokens": 8000, "thinking": {"type": "disabled"}}
    q = openaiapi.to_openai(on, "qwen")
    assert q["enable_thinking"] is True and q["thinking_budget"] == 4000 and q["max_tokens"] == 16000, q
    assert openaiapi.to_openai(off, "qwen")["enable_thinking"] is False
    assert openaiapi.to_openai(on, "deepseek")["thinking"] == {"type": "enabled"}
    assert openaiapi.to_openai(off, "deepseek")["thinking"] == {"type": "disabled"}
    free = openaiapi.to_openai({**on, "thinking": None}, "qwen")     # 思考深度「不限」：什么开关都不传
    assert "enable_thinking" not in free and free["max_tokens"] == 16000, free
    assert modelapi.client({**store.load_settings(), "api_format": "openai", "openai_thinking": "qwen"}).thinking == "qwen"
    assert openaiapi.endpoint("https://api.x.cn/v1/") == "https://api.x.cn/v1/chat/completions"
    assert openaiapi.endpoint("https://api.x.cn/v1/chat/completions") == "https://api.x.cn/v1/chat/completions"

    msg = openaiapi.from_openai({"choices": [{"finish_reason": "length", "message": {"content": "截断了"}}],
                                 "usage": {"prompt_tokens": 1000, "completion_tokens": 50,
                                           "prompt_tokens_details": {"cached_tokens": 600}}}, "m")
    assert msg.stop_reason == "max_tokens" and msg.content[0].text == "截断了"
    import context
    assert context.usage_of(msg.usage) == {"in": 1000, "out": 50, "cached": 600}, "输入要含命中，命中单独记"
    ds = openaiapi.from_openai({"choices": [{"message": {"content": "", "tool_calls": [
        {"id": "x", "function": {"name": "f", "arguments": "{坏的"}}]}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 1, "prompt_cache_hit_tokens": 4}}, "m")   # DeepSeek 的写法
    assert context.usage_of(ds.usage)["cached"] == 4 and ds.stop_reason == "tool_use"
    assert "参数不是合法的 JSON" in ds.content[0].input, "坏参数原样交给工具，让模型看到报错自己改"


def _sse(*chunks) -> bytes:
    return "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks).encode() + b"data: [DONE]\n\n"


def openai_turn():
    """OpenAI 格式跑完整一轮：流式收工具调用（参数分几段到）、执行工具、再收回答；出处照常核对；
    用量算上缓存命中；503 会重试；Key 不对和对话里同一套说法。全程用假的 HTTP 服务，不联网。"""
    store.update_project(store.active_project()["id"], {"library_dir": str(LIB)})
    bodies, fail_first = [], [True]

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if fail_first[0]:
            fail_first[0] = False
            return httpx.Response(503, json={"error": {"message": "忙"}})
        bodies.append(body)
        assert req.headers["authorization"] == "Bearer selfcheck" and req.url.path == "/v1/chat/completions"
        if len(bodies) == 1:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(
                {"choices": [{"delta": {"reasoning_content": "先读样例"}}]},
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "read_document", "arguments": '{"pa'}}]}}]},
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'th": "样例.md"}'}}]}, "finish_reason": "tool_calls"}]},
                {"choices": [], "usage": {"prompt_tokens": 900, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 0}}}))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(
            {"choices": [{"delta": {"content": "锚定效应是一种认知偏差 [1]。"}}]},
            {"choices": [{"delta": {"content": "\n\n来源：\n[1] 样例.md 第 3 行"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 1200, "completion_tokens": 30, "prompt_tokens_details": {"cached_tokens": 800}}}))

    real = openaiapi.Client
    openaiapi.Client = lambda **kw: real(**kw, transport=httpx.MockTransport(handler))
    store.save_settings({"api_format": "openai", "base_url": "https://api.example.cn/v1", "semantic": False})
    try:
        t = store.new_thread("什么是锚定效应")
        events = []
        agent.Turn(t, "什么是锚定效应", events.append, threading.Event()).run()
        d = t["display"][-1]
        assert not d.get("error"), d.get("error")
        assert [c["status"] for c in d["citations"]] == ["verified"], d["citations"]
        assert "锚定效应" in d["answer"] and any(e["t"] == "thinking" for e in events)
        assert d["usage"] == {"in": 2100, "out": 50, "cached": 800}, d["usage"]
        second = bodies[1]["messages"]
        assert second[-2]["role"] == "tool" and second[-2]["tool_call_id"] == "call_1" and "锚定效应" in second[-2]["content"]
        assert second[-3]["tool_calls"][0]["function"]["arguments"] == '{"path": "样例.md"}', "参数分几段到要拼完整"
        assert bodies[0]["stream"] and bodies[0]["stream_options"] == {"include_usage": True}

        def denied(req):
            return httpx.Response(401, json={"error": {"message": "Incorrect API key"}})
        openaiapi.Client = lambda **kw: real(**kw, transport=httpx.MockTransport(denied))
        r = modelapi.test_connection(store.load_settings())
        assert not r["ok"] and "API Key 无效" in r["message"], r

        def html(req):
            return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>login</html>")
        openaiapi.Client = lambda **kw: real(**kw, transport=httpx.MockTransport(html))
        r = modelapi.test_connection(store.load_settings())
        assert not r["ok"] and "/v1" in r["message"], r
    finally:
        openaiapi.Client = real
        store.save_settings({"api_format": "anthropic", "base_url": store.DEFAULTS["base_url"], "semantic": True})


def local_needs_no_key():
    """OpenAI 格式的本机服务（Ollama、LM Studio）不要 Key；别的情况没 Key 照常提示去填。"""
    s = {**store.load_settings(), "api_key": ""}
    assert modelapi.missing_key({**s, "api_format": "openai", "base_url": "http://127.0.0.1:11434/v1"}) is None
    assert modelapi.missing_key({**s, "api_format": "openai", "base_url": "http://localhost:1234/v1"}) is None
    assert modelapi.missing_key({**s, "api_format": "openai", "base_url": "https://api.openai.com/v1"})
    assert modelapi.missing_key({**s, "api_format": "anthropic", "base_url": "http://127.0.0.1:8080"}), "Anthropic 格式照常要 Key"
    assert modelapi.missing_key({**s, "api_key": "k"}) is None
    c = modelapi.client({**s, "api_format": "openai", "base_url": "http://127.0.0.1:11434/v1"})
    assert isinstance(c, openaiapi.Client) and "authorization" not in c._http.headers, "没有 Key 就不发 Authorization"
    assert isinstance(modelapi.client({**s, "api_key": "k"}), anthropic.Anthropic)


def sample_project():
    """首次使用：「先用示例资料试试」切到示例项目（没有就建，再点一次不重复建），资料能检索、能读；接口格式要认得。"""
    from fastapi.testclient import TestClient

    import app
    c = TestClient(app.app, base_url="http://127.0.0.1:8770")
    before = store.active_project()["id"]
    r = c.post("/api/projects/sample")
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["sample"] and p["name"] == store.SAMPLE_NAME and store.active_project()["id"] == p["id"]
    assert c.post("/api/projects/sample").json()["id"] == p["id"], "再点一次不该再建一个"
    listed = c.get("/api/projects").json()
    assert listed["library_files"] >= 4 and sum(x["sample"] for x in listed["items"]) == 1, listed
    names = {f["path"] for f in c.get("/api/library").json()["files"]}
    assert {"2025年度运营报告.md", "读者满意度调查.md", "分馆季度借阅统计.csv", "馆务会议纪要-2026年1月.docx"} <= names, names
    from tools import library
    text, _ = library.read_document("馆务会议纪要-2026年1月.docx")
    assert "21:00" in text and "60 个" in text, text[:300]
    assert c.put("/api/settings", json={"api_format": "gemini"}).status_code == 400
    assert c.put("/api/settings", json={"openai_thinking": "reasoning_effort"}).status_code == 400
    assert c.get("/api/settings").json()["model_ready"] is True
    c.post(f"/api/projects/{before}/activate")
    assert c.delete(f"/api/projects/{p['id']}").status_code == 200   # 后面的检查按「只有一个项目」开始
