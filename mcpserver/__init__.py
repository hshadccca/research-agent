"""把研读开放给其他 AI（MCP）：Claude Code、Claude 桌面版、Cursor 等能接 MCP 的客户端都能用研读的资料库。

protocol.py 处理 JSON-RPC（与传输方式无关），tools.py 是开放出去的工具，routes.py 是 HTTP 入口（POST /mcp）。
只会说 stdio 的客户端用项目根目录的 mcp_stdio.py 转到 HTTP 入口——同一份实现，研读要先开着。
"""
