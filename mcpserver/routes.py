"""MCP 的 HTTP 入口（Streamable HTTP）：POST /mcp 收 JSON-RPC。

普通请求直接回 JSON；ask、check_text 这类要跑一阵的调用，客户端带了 progressToken 又接受事件流时，
改回 text/event-stream：边跑边推进度，最后一条是结果——客户端看得到研读在读什么，也不会因为久没回音而超时断开。
客户端中途断开就停掉这次调用（例如 ask 的回答），不在后台白花钱。

和网页界面一样只接受本机 Host、拒绝别的网站发来的请求（app.only_local_host），不另设口令。
"""

import json
import queue
import sys
import threading
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response, StreamingResponse

from mcpserver import protocol

router = APIRouter()
ROOT = Path(__file__).resolve().parent.parent
NAME = "yandu"


@router.post("/mcp")
async def mcp_post(request: Request):
    try:
        msg = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(protocol._error(None, protocol.PARSE_ERROR, "不是合法的 JSON"), status_code=400)
    batch = msg if isinstance(msg, list) else [msg]
    if not any(protocol.is_request(m) for m in batch):   # 只有通知或响应
        for m in batch:
            protocol.handle(m)
        return Response(status_code=202)
    single = batch[0] if len(batch) == 1 else None
    if single is not None and single.get("method") == "tools/call" \
            and ((single.get("params") or {}).get("_meta") or {}).get("progressToken") is not None \
            and "text/event-stream" in request.headers.get("accept", ""):
        return _stream(single)
    out = [r for m in batch if (r := await run_in_threadpool(protocol.handle, m)) is not None]
    return JSONResponse(out if isinstance(msg, list) else out[0])


def _stream(msg: dict) -> StreamingResponse:
    q: queue.Queue = queue.Queue()
    ctx = protocol.Context(send=q.put)

    def work():
        try:
            q.put(protocol.handle(msg, ctx))
        finally:
            q.put(None)

    threading.Thread(target=work, daemon=True).start()

    def events():
        finished = False
        try:
            while (item := q.get()) is not None:
                yield f"event: message\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
            finished = True
        finally:
            if not finished:   # 客户端断开了：停掉这次调用
                ctx.cancel()

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@router.get("/mcp")
@router.delete("/mcp")
def mcp_other():
    """不提供服务器主动推送的事件流，也没有会话可删。"""
    return Response(status_code=405, headers={"Allow": "POST"})


@router.get("/api/mcp/setup")
def mcp_setup(request: Request):
    """设置页「接入其他 AI」里给用户复制的配置：地址按本次访问的端口算，Python 用研读自己的虚拟环境。"""
    url = f"{request.base_url}".rstrip("/") + "/mcp"
    desktop = {"mcpServers": {NAME: {"command": sys.executable,
                                     "args": ["-X", "utf8", str(ROOT / "mcp_stdio.py"), url]}}}
    return {"url": url, "name": NAME,
            "claude_code": f"claude mcp add --transport http {NAME} {url}",
            "desktop": json.dumps(desktop, ensure_ascii=False, indent=2)}
