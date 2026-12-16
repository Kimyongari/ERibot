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


def compact_schema(node, *, names: bool = False):
    """도구 인자 스키마에서 모델에게 뜻이 없는 부분을 뺍니다(요청마다 다시 보내는 글이라 줄일수록 가볍습니다).
    자동으로 붙는 title, '문자열 또는 null'의 null 쪽, 기본값 null을 빼고, 인자 이름·타입·고를 수 있는 값·기본값은
    그대로 둡니다.
    names=True는 properties 바로 아래(키가 인자 이름)라는 뜻이라 키를 거르지 않습니다."""
    if isinstance(node, list):
        return [compact_schema(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {k: compact_schema(v, names=k == "properties") for k, v in node.items() if names or k != "title"}
    options = out.get("anyOf")
    if not names and isinstance(options, list):
        rest = [o for o in options if o != {"type": "null"}]
        if len(rest) == 1 and len(options) == 2:
            del out["anyOf"]
            out = {**rest[0], **out}
            if "default" in out and out["default"] is None:
                del out["default"]
    return out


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
                self._tools[qualified] = _Tool(server, tool.name, tool.description or "",
                                               compact_schema(tool.input_schema))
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
