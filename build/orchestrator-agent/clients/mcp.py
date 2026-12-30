import json
from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from app.config import settings


class MCPGateway:
    """Connect only to the trusted Streamable HTTP MCP servers enabled for this agent."""

    def __init__(self) -> None:
        configured_servers = {
            "kubernetes": settings.kubernetes_mcp_url,
            "github": settings.github_mcp_url,
        }
        active_servers = settings.active_mcp_servers

        unknown_servers = sorted(set(active_servers) - set(configured_servers))
        if unknown_servers:
            raise ValueError(
                "Unknown active MCP server(s): "
                + ", ".join(unknown_servers)
                + ". Supported servers: "
                + ", ".join(sorted(configured_servers))
            )
        if not active_servers:
            raise ValueError("At least one MCP server must be listed in ACTIVE_MCP_SERVERS.")
        if len(active_servers) != len(set(active_servers)):
            raise ValueError("ACTIVE_MCP_SERVERS must not contain duplicate names.")

        self.servers = {
            name: configured_servers[name]
            for name in active_servers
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
        structured = getattr(result, "structuredContent", None)
        if structured is not None:
            # Prefer the structured result instead of appending it to its text
            # rendering, which can duplicate the same payload in the LLM context.
            content = json.dumps(structured, ensure_ascii=False, default=str)
        else:
            blocks = []
            for item in result.content:
                if getattr(item, "text", None) is not None:
                    blocks.append(item.text)
                else:
                    blocks.append(str(item))
            content = "\n".join(blocks)
        if getattr(result, "isError", False):
            raise RuntimeError(content or "MCP tool returned an error")
        return content[: settings.agent_max_tool_result_chars]
