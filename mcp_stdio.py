"""给只会用 stdio 接 MCP 的客户端（例如 Claude 桌面版）用：把标准输入里的 JSON-RPC 消息转给正在运行的研读（POST /mcp），
回复写回标准输出。研读本身要先开着（Windows 双击 start.bat，Mac / Linux 运行 start.sh）。

    python -X utf8 mcp_stdio.py [http://127.0.0.1:8770/mcp]

只用标准库：客户端可能用任何一个 Python 来启动它。每条请求一个线程，ask 跑几分钟时 ping 和取消照样能过去。
"""

import json
import sys
import threading
import urllib.error
import urllib.request

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8770/mcp"
_out = threading.Lock()
# 研读就在本机：不走系统代理（urllib 默认读环境变量和 Windows 的代理设置，开着代理软件时请求会被转到代理上）
_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def write(msg: dict) -> None:
    line = json.dumps(msg, ensure_ascii=False) + "\n"
    with _out:
        sys.stdout.buffer.write(line.encode("utf-8"))
        sys.stdout.buffer.flush()


def forward(raw: bytes, msg) -> None:
    mid = msg.get("id") if isinstance(msg, dict) else None
    req = urllib.request.Request(URL, data=raw, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    try:
        with _open(req, timeout=None) as resp:
            if resp.status == 202:
                return
            if resp.headers.get_content_type() == "text/event-stream":
                for line in resp:
                    if line.startswith(b"data:"):
                        write(json.loads(line[5:].decode("utf-8")))
                return
            body = json.loads(resp.read().decode("utf-8"))
            for m in body if isinstance(body, list) else [body]:
                write(m)
    except urllib.error.HTTPError as e:
        if mid is not None:
            write({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"研读返回 {e.code}：{e.read()[:300].decode('utf-8', 'replace')}"}})
    except (urllib.error.URLError, ConnectionError) as e:
        if mid is not None:
            write({"jsonrpc": "2.0", "id": mid, "error": {
                "code": -32000, "message": f"连不上研读（{URL}，{getattr(e, 'reason', e)}）。先打开研读（Windows 双击 start.bat，Mac / Linux 运行 start.sh），再重试。"}})


def main() -> None:
    for raw in sys.stdin.buffer:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "不是合法的 JSON"}})
            continue
        threading.Thread(target=forward, args=(raw, msg), daemon=True).start()


if __name__ == "__main__":
    main()
