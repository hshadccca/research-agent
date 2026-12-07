"""MCP 的 JSON-RPC 部分：initialize、ping、tools/list、tools/call、取消通知。不管消息怎么传进来（HTTP 或 stdio 转发）。

无状态：不发会话号，每个请求自己说清楚要干什么。研读只在本机，没有多个客户端要区分的会话状态。
"""

import threading
import time
import traceback
from collections.abc import Callable

import trace
from mcpserver import tools

VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")   # 认得的协议版本，新的在前
SERVER = {"name": "yandu", "title": "研读", "version": "4.0"}

PARSE_ERROR, INVALID_REQUEST, NO_METHOD, INVALID_PARAMS, INTERNAL = -32700, -32600, -32601, -32602, -32603

_cancel: dict[str, threading.Event] = {}   # 进行中的请求号 → 停止信号（客户端发 notifications/cancelled 时用）
_cancel_lock = threading.Lock()


class Context:
    """一次工具调用的上下文：往客户端报进度、登记停止信号。send 为 None 时（不支持流式返回）进度直接丢掉。"""

    def __init__(self, send: Callable[[dict], None] | None = None):
        self.send = send
        self.token = None
        self.request_id: str | None = None
        self.count = 0
        self.stop = threading.Event()

    def progress(self, message: str) -> None:
        if self.send is None or self.token is None:
            return
        self.count += 1
        self.send({"jsonrpc": "2.0", "method": "notifications/progress",
                   "params": {"progressToken": self.token, "progress": self.count, "message": message}})

    def bind(self, stop: threading.Event) -> None:
        """把工具自己的停止信号接到这次请求上：客户端取消或断开时，研读里的回答也跟着停。"""
        self.stop = stop
        if self.request_id is not None:
            with _cancel_lock:
                _cancel[self.request_id] = stop

    def cancel(self) -> None:
        self.stop.set()

    def done(self) -> None:
        if self.request_id is not None:
            with _cancel_lock:
                _cancel.pop(self.request_id, None)


def _error(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def is_request(msg) -> bool:
    return isinstance(msg, dict) and "method" in msg and "id" in msg


def handle(msg, ctx: Context | None = None) -> dict | None:
    """处理一条消息。请求返回响应；通知（和客户端发来的响应）返回 None。"""
    ctx = ctx or Context()
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _error(msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST, "不是 JSON-RPC 2.0 消息")
    method, params = msg.get("method"), msg.get("params") or {}
    if "id" not in msg:
        if method == "notifications/cancelled":
            with _cancel_lock:
                ev = _cancel.get(str(params.get("requestId")))
            if ev:
                ev.set()
        return None
    mid = msg["id"]
    if method == "initialize":
        asked = params.get("protocolVersion")
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER,
            "instructions": tools.INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": tools.LIST}}
    if method == "tools/call":
        return _call(mid, params, ctx)
    return _error(mid, NO_METHOD, f"研读不支持 {method}")


def _call(mid, params: dict, ctx: Context) -> dict:
    name, args = params.get("name"), params.get("arguments") or {}
    tool = tools.BY_NAME.get(name)
    if tool is None:
        return _error(mid, INVALID_PARAMS, f"没有这个工具：{name}")
    if not isinstance(args, dict):
        return _error(mid, INVALID_PARAMS, "arguments 要是对象")
    ctx.token = (params.get("_meta") or {}).get("progressToken")
    ctx.request_id = str(mid)
    started = time.time()
    try:
        result = tool(args, ctx)
        status = "error" if result.get("isError") else "ok"
    except tools.ToolError as e:
        # 参数不对、没配 Key、文件不存在这类：原因交给对方的模型，让它自己改了再调
        result, status = tools.text(str(e), error=True), "error"
    except Exception as e:  # 工具里没预料到的错：记进诊断日志，告诉对方是研读内部出错，而不是让请求没有回音
        trace.write("crash", where=f"mcp:{name}", error=f"{type(e).__name__}: {e}"[:300], tb=traceback.format_exc()[-1200:])
        result, status = tools.text(f"研读内部出错（已记入诊断日志）：{type(e).__name__}: {e}", error=True), "error"
    finally:
        ctx.done()
    trace.write("mcp_call", tool=name, args=trace.brief_args(args), status=status, ms=int((time.time() - started) * 1000))
    return {"jsonrpc": "2.0", "id": mid, "result": result}
