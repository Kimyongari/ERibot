"""도구 호출 루프.

질문 -> LLM이 도구 선택 -> MCP 서버 실행 -> 결과를 다시 LLM에 -> ... -> 최종 답변.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from openai import AsyncOpenAI

from erbot.agent.mcp_hub import McpHub
from erbot.agent.prompts import build_system_prompt

log = logging.getLogger(__name__)
MAX_TOOL_RESULT_CHARS = 12_000
MAX_OUTPUT_TOKENS = 4_000   # 패치 요약처럼 대상이 많은 답도 끊기지 않게
TRUNCATED_NOTE = "\n\n(답이 길어서 여기까지만 보여드렸어요. 범위를 좁혀 다시 물어봐 주세요.)"
FOOTER_MARK = "📌"
PATCH_TOOL_PREFIXES = ("patchnotes__", "graph__")


def ensure_version_footer(text: str, tools_used: list[str], latest: str | None) -> str:
    """패치 도구를 쓴 답인데 기준 버전 줄이 빠졌으면 최신 패치 기준이라고 붙입니다."""
    if FOOTER_MARK in text or not latest or not any(t.startswith(PATCH_TOOL_PREFIXES) for t in tools_used):
        return text
    return f"{text}\n{FOOTER_MARK} 기준: {latest}"


@dataclass
class AgentAnswer:
    text: str
    tools_used: list[str] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0


class Agent:
    def __init__(self, llm: AsyncOpenAI, model: str, hub: McpHub,
                 latest_patch: Callable[[], str | None], max_steps: int = 6,
                 allowed_tools: set[str] | None = None) -> None:
        self.allowed_tools = allowed_tools   # None이면 전부. 평가에서 '그래프 없는 봇'을 흉내 낼 때 씁니다
        self.llm = llm
        self.model = model
        self.hub = hub
        self.latest_patch = latest_patch
        self.max_steps = max_steps

    async def answer(self, question: str, history: list[dict] | None = None) -> AgentAnswer:
        messages: list[dict] = [{"role": "system", "content": build_system_prompt(self.latest_patch())}]
        messages += history or []
        messages.append({"role": "user", "content": question})
        result = AgentAnswer(text="")
        tools = [t for t in self.hub.openai_tools()
                 if self.allowed_tools is None or t["function"]["name"] in self.allowed_tools]

        for _ in range(self.max_steps):
            response = await self.llm.chat.completions.create(
                model=self.model, messages=messages, tools=tools, tool_choice="auto",
                temperature=0.2, max_tokens=MAX_OUTPUT_TOKENS,
            )
            self._count(result, response)
            message = response.choices[0].message
            if not message.tool_calls:
                result.text = ensure_version_footer(self._final_text(response), result.tools_used,
                                                    self.latest_patch())
                return result
            messages.append({
                "role": "assistant",
                "content": message.content or "",
                "tool_calls": [
                    {"id": c.id, "type": "function",
                     "function": {"name": c.function.name, "arguments": c.function.arguments or "{}"}}
                    for c in message.tool_calls
                ],
            })
            for call in message.tool_calls:
                output = await self._run_tool(call.function.name, call.function.arguments)
                result.tools_used.append(call.function.name)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": output})

        # 도구 호출 한도에 닿으면 지금까지 결과로 마무리
        messages.append({"role": "user", "content": "도구는 더 쓰지 말고 지금까지 결과로 답해 주세요."})
        response = await self.llm.chat.completions.create(
            model=self.model, messages=messages, temperature=0.2, max_tokens=MAX_OUTPUT_TOKENS)
        self._count(result, response)
        result.text = ensure_version_footer(self._final_text(response), result.tools_used, self.latest_patch())
        return result

    @staticmethod
    def _final_text(response) -> str:
        choice = response.choices[0]
        text = (choice.message.content or "").strip()
        if choice.finish_reason == "length":
            text += TRUNCATED_NOTE
        return text

    async def _run_tool(self, name: str, raw_args: str | None) -> str:
        try:
            args = json.loads(raw_args or "{}")
        except json.JSONDecodeError:
            return "[도구 오류] 인자가 JSON 형식이 아닙니다."
        log.info("도구 호출 %s %s", name, args)
        try:
            output = await self.hub.call(name, args)
        except Exception as exc:  # 도구 하나가 실패해도 답변은 이어 감
            log.exception("도구 실패: %s", name)
            output = f"[도구 오류] {exc}"
        if len(output) > MAX_TOOL_RESULT_CHARS:
            output = output[:MAX_TOOL_RESULT_CHARS] + "\n...(길어서 잘림. 조건을 좁혀 다시 조회하세요)"
        return output

    @staticmethod
    def _count(result: AgentAnswer, response) -> None:
        usage = getattr(response, "usage", None)
        if usage:
            result.prompt_tokens += usage.prompt_tokens or 0
            result.completion_tokens += usage.completion_tokens or 0
