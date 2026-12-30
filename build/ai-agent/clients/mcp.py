from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from app.config import settings


class MCPGateway:
    """Connect to the trusted Streamable HTTP MCP servers configured for this agent."""

    def __init__(self) -> None:
        self.servers = {
            "kubernetes": settings.kubernetes_mcp_url,
            "github": settings.github_mcp_url,
        }

    async def _open_session(self, stack: AsyncExitStack, url: str) -> ClientSession:
        read_stream, write_stream, _ = await stack.enter_async_context(
            streamablehttp_client(url, timeout=settings.mcp_timeout_seconds)
        )
        session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
        await session.initialize()
        return session

    async def list_tools(self) -> tuple[list[dict], dict]:
        stack = AsyncExitStack()
        await stack.__aenter__()
        sessions: dict[str, ClientSession] = {}
        tools: list[dict] = []
        try:
            for server, url in self.servers.items():
                session = await self._open_session(stack, url)
                sessions[server] = session
                result = await session.list_tools()
                for tool in result.tools:
                    tools.append({
                        "type": "function",
                        "function": {
                            "name": f"{server}__{tool.name}",
                            "description": (tool.description or f"{server} MCP tool")[:1000],
                            "parameters": tool.inputSchema or {"type": "object", "properties": {}},
                        },
                    })
            return tools, {"__stack__": stack, **sessions}
        except Exception:
            await stack.aclose()
            raise

    async def call_tool(self, sessions: dict, qualified_name: str, arguments: dict[str, Any]) -> str:
        server, separator, tool_name = qualified_name.partition("__")
        if not separator or server not in self.servers:
            raise ValueError(f"Unknown MCP tool: {qualified_name}")
        result = await sessions[server].call_tool(tool_name, arguments)
        blocks = []
        for item in result.content:
            if getattr(item, "text", None) is not None:
                blocks.append(item.text)
            else:
                blocks.append(str(item))
        structured = getattr(result, "structuredContent", None)
        if structured is not None:
            blocks.append(str(structured))
        if getattr(result, "isError", False):
            raise RuntimeError("\n".join(blocks) or "MCP tool returned an error")
        return "\n".join(blocks)[: settings.agent_max_tool_result_chars]
