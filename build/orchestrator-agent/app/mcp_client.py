import json
from contextlib import AsyncExitStack
from typing import Any
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from app.config import settings

class MCPConnection:
    def __init__(self):
        self.stack = AsyncExitStack()
        self.session = None
        self.tools = []

    async def __aenter__(self):
        await self.stack.__aenter__()
        read_stream, write_stream, _ = await self.stack.enter_async_context(
            streamablehttp_client(settings.kubernetes_mcp_url, timeout=settings.mcp_timeout_seconds)
        )
        self.session = await self.stack.enter_async_context(ClientSession(read_stream, write_stream))
        await self.session.initialize()
        discovered = await self.session.list_tools()
        self.tools = [{
            "type": "function",
            "function": {
                "name": tool.name,
                "description": (tool.description or "Kubernetes operation")[:1200],
                "parameters": tool.inputSchema or {"type": "object", "properties": {}},
            },
        } for tool in discovered.tools]
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.stack.aclose()

    async def call(self, name: str, arguments: dict[str, Any]) -> str:
        if name not in {t["function"]["name"] for t in self.tools}:
            raise ValueError(f"Tool '{name}' was not discovered from the connected MCP server")
        result = await self.session.call_tool(name, arguments)
        structured = getattr(result, "structuredContent", None)
        if structured is not None:
            payload = structured
        else:
            payload = [getattr(item, "text", str(item)) for item in result.content]
        rendered = json.dumps(payload, ensure_ascii=False, default=str)
        if getattr(result, "isError", False):
            return json.dumps({"ok": False, "error": rendered}, ensure_ascii=False)
        return rendered[:settings.max_tool_result_chars]
