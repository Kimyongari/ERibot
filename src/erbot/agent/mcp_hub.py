"""여러 MCP 서버(stdio)를 한 번에 띄우고, 도구를 '서버__도구' 이름으로 모아 줍니다."""

import logging
import os
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

log = logging.getLogger(__name__)
SEPARATOR = "__"

# 기능 하나 = MCP 서버 하나. 기능을 추가하면 여기에 한 줄을 더합니다.
DEFAULT_SERVERS = {
    "patchnotes": "erbot.patchnotes.server",
    "records": "erbot.records.server",
    "graph": "erbot.graph.server",
    "meta": "erbot.meta.server",
}


@dataclass
class _Tool:
    server: str
    name: str
    description: str
    schema: dict


class McpHub:
    def __init__(self, servers: dict[str, str] | None = None) -> None:
        self._servers = servers or DEFAULT_SERVERS
        self._stack = AsyncExitStack()
        self._sessions: dict[str, ClientSession] = {}
        self._tools: dict[str, _Tool] = {}

    async def __aenter__(self) -> "McpHub":
        for server, module in self._servers.items():
            params = StdioServerParameters(command=sys.executable, args=["-m", module], env=dict(os.environ))
            read, write = await self._stack.enter_async_context(stdio_client(params))
            session = await self._stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            self._sessions[server] = session
            for tool in (await session.list_tools()).tools:
                qualified = f"{server}{SEPARATOR}{tool.name}"
                self._tools[qualified] = _Tool(server, tool.name, tool.description or "", tool.input_schema)
            log.info("MCP 서버 연결: %s", server)
        return self

    async def __aexit__(self, *exc) -> None:
        await self._stack.aclose()

    def anthropic_tools(self) -> list[dict]:
        """Claude Messages API의 tools 형식."""
        return [{"name": name, "description": t.description, "input_schema": t.schema}
                for name, t in self._tools.items()]

    @property
    def tool_names(self) -> list[str]:
        return list(self._tools)

    async def call(self, qualified_name: str, arguments: dict) -> str:
        tool = self._tools.get(qualified_name)
        if tool is None:
            return f"알 수 없는 도구: {qualified_name}"
        result = await self._sessions[tool.server].call_tool(tool.name, arguments)
        text = "\n".join(getattr(c, "text", "") for c in result.content).strip()
        return f"[도구 오류] {text}" if result.is_error else (text or "(결과 없음)")
