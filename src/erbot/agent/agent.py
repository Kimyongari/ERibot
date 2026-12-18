"""도구 호출 루프 (Claude Messages API).

질문 -> Claude가 도구 선택(tool_use) -> MCP 서버 실행 -> tool_result로 돌려줌 -> ... -> 최종 답변.
도구가 완성된 글을 '그대로 전달' 표시와 함께 주면(플레이 분석 리포트) 모델이 다시 쓰지 않고 그 글이 답이 됩니다.
Claude Haiku 5.5는 기본으로 생각(thinking)을 하므로, 도구를 부르는 동안에는 응답 블록(thinking 포함)을
손대지 않고 그대로 대화에 다시 넣습니다. 도구 정의와 시스템 프롬프트는 캐시해서 같은 내용을 반복해 내지 않습니다.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from anthropic import AsyncAnthropic

from erbot.agent.mcp_hub import McpHub
from erbot.agent.prompts import build_system_prompt
from erbot.common import DIRECT_PREFIX

log = logging.getLogger(__name__)
MAX_TOOL_RESULT_CHARS = 12_000
MAX_OUTPUT_TOKENS = 8_000   # 생각(thinking)도 이 안에서 쓰므로 넉넉히. 답 길이는 프롬프트로 정합니다
TRUNCATED_NOTE = "\n\n(답이 길어서 여기까지만 보여드렸어요. 범위를 좁혀 다시 물어봐 주세요.)"
REFUSAL_TEXT = "이 질문에는 답하기 어려워요. 이터널 리턴 패치노트나 전적에 대해 물어봐 주세요."
FOOTER_MARK = "📌"
PATCH_TOOL_PREFIXES = ("patchnotes__", "graph__")
# 이름이 무엇인지 확인만 하는 도구: 이것만 쓴 답(예: 닉네임 못 찾음)에는 기준 버전 줄을 붙이지 않음
NAME_CHECK_TOOLS = {"patchnotes__find_entities", "meta__find_entities", "graph__find_entities"}
TOOL_ERROR_PREFIX = "[도구 오류]"
# 평가에서 '일반 RAG'를 흉내 내는 도구. 운영에서는 숨기고(allowed_tools=None), 평가에서만 이름으로 켭니다
EVAL_ONLY_TOOLS = {"graph__search_patch_text", "graph__search_patch_vector"}


def ensure_version_footer(text: str, tools_used: list[str], latest: str | None) -> str:
    """패치 도구를 쓴 답인데 기준 버전 줄이 빠졌으면 최신 패치 기준이라고 붙입니다."""
    patch_used = any(t.startswith(PATCH_TOOL_PREFIXES) and t not in NAME_CHECK_TOOLS for t in tools_used)
    if FOOTER_MARK in text or not latest or not patch_used:
        return text
    return f"{text}\n{FOOTER_MARK} 기준: {latest}"


@dataclass
class AgentAnswer:
    text: str
    tools_used: list[str] = field(default_factory=list)
    prompt_tokens: int = 0          # 캐시에서 읽은 입력 포함
    completion_tokens: int = 0
    cached_tokens: int = 0


class Agent:
    def __init__(self, llm: AsyncAnthropic, model: str, hub: McpHub,
                 latest_patch: Callable[[], str | None], max_steps: int = 6,
                 allowed_tools: set[str] | None = None, effort: str = "medium",
                 question_hint: Callable[[str], Awaitable[str | None]] | None = None,
                 game_facts: Callable[[], str | None] | None = None) -> None:
        self.llm = llm
        self.game_facts = game_facts         # 게임 데이터에서 만든 한 문장(실험체 수와 최신 실험체, 없으면 None)
        self.question_hint = question_hint   # 질문 속 닉네임·게임 이름을 미리 확인한 글(agent/names.py, 없으면 None)
        self.model = model
        self.hub = hub
        self.latest_patch = latest_patch
        self.max_steps = max_steps
        self.allowed_tools = allowed_tools   # None이면 전부. 평가에서 '그래프 없는 봇'을 흉내 낼 때 씁니다
        self.effort = effort

    def _tools(self) -> list[dict]:
        if self.allowed_tools is None:
            return [t for t in self.hub.anthropic_tools() if t["name"] not in EVAL_ONLY_TOOLS]
        return [t for t in self.hub.anthropic_tools() if t["name"] in self.allowed_tools]

    async def _create(self, system: list[dict], messages: list[dict], tools: list[dict], **extra):
        return await self.llm.messages.create(
            model=self.model, max_tokens=MAX_OUTPUT_TOKENS, system=system, messages=messages, tools=tools,
            output_config={"effort": self.effort}, **extra)

    async def answer(self, question: str, history: list[dict] | None = None) -> AgentAnswer:
        # DB를 읽는 두 가지는 스레드에서 합니다. DB가 느릴 때 이벤트 루프(봇 전체)를 붙잡지 않게
        latest = await asyncio.to_thread(self.latest_patch)
        facts = await asyncio.to_thread(self._game_facts)
        # 도구 -> 시스템 순으로 캐시됩니다. 시스템 프롬프트는 날짜·최신 패치만 바뀌어 하루 안에서는 같습니다
        system = [{"type": "text", "text": build_system_prompt(latest, facts),
                   "cache_control": {"type": "ephemeral"}}]
        messages: list[dict] = [*(history or []), {"role": "user", "content": await self._user_content(question)}]
        tools = self._tools()
        result = AgentAnswer(text="")

        for _ in range(self.max_steps):
            response = await self._create(system, messages, tools)
            self._count(result, response)
            if response.stop_reason != "tool_use":
                result.text = ensure_version_footer(self._final_text(response), result.tools_used, latest)
                return result
            # thinking 블록까지 응답 그대로 돌려줘야 다음 요청에서 생각이 이어집니다
            messages.append({"role": "assistant", "content": response.content})
            calls = [b for b in response.content if b.type == "tool_use"]
            outputs = await asyncio.gather(*(self._run_tool(c.name, c.input) for c in calls))
            result.tools_used += [c.name for c in calls]
            # 이번에 부른 도구가 하나이고 그 결과가 '그대로 전달'이면 모델을 다시 부르지 않고 바로 답으로 냅니다.
            # 다른 도구와 함께 불렀으면 모델이 묶어서 답해야 하므로 표시만 떼고 평소대로 돌려줍니다
            if len(outputs) == 1 and outputs[0].startswith(DIRECT_PREFIX):
                result.text = outputs[0].removeprefix(DIRECT_PREFIX)
                return result
            outputs = [out.removeprefix(DIRECT_PREFIX) for out in outputs]
            messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": c.id, "content": out,
                 **({"is_error": True} if out.startswith(TOOL_ERROR_PREFIX) else {})}
                for c, out in zip(calls, outputs, strict=True)
            ]})

        # 도구 호출 한도에 닿으면 지금까지 결과로 마무리
        messages[-1]["content"].append({"type": "text", "text": "도구는 더 쓰지 말고 지금까지 결과로 답해 주세요."})
        response = await self._create(system, messages, tools, tool_choice={"type": "none"})
        self._count(result, response)
        result.text = ensure_version_footer(self._final_text(response), result.tools_used, latest)
        return result

    def _game_facts(self) -> str | None:
        if self.game_facts is None:
            return None
        try:
            return self.game_facts()
        except Exception:  # 게임 데이터를 못 읽어도 답은 이어 감
            log.exception("게임 기본 사실 만들기 실패")
            return None

    async def _user_content(self, question: str) -> str | list[dict]:
        hint = None
        if self.question_hint is not None:
            try:
                hint = await self.question_hint(question)
            except Exception:  # 이름 확인을 못 해도 답은 이어 감
                log.exception("질문 속 이름 확인 실패")
        if not hint:
            return question
        return [{"type": "text", "text": question}, {"type": "text", "text": hint}]

    @staticmethod
    def _final_text(response) -> str:
        if response.stop_reason == "refusal":
            return REFUSAL_TEXT
        text = "\n".join(b.text for b in response.content if b.type == "text").strip()
        if response.stop_reason == "max_tokens":
            text += TRUNCATED_NOTE
        return text or "(답을 만들지 못했어요. 다시 물어봐 주세요.)"

    async def _run_tool(self, name: str, args: dict) -> str:
        log.info("도구 호출 %s %s", name, args)
        try:
            output = await self.hub.call(name, args or {})
        except Exception as exc:  # 도구 하나가 실패해도 답변은 이어 감
            log.exception("도구 실패: %s", name)
            output = f"{TOOL_ERROR_PREFIX} {exc}"
        if len(output) > MAX_TOOL_RESULT_CHARS:
            output = output[:MAX_TOOL_RESULT_CHARS] + "\n...(길어서 잘림. 조건을 좁혀 다시 조회하세요)"
        return output

    @staticmethod
    def _count(result: AgentAnswer, response) -> None:
        usage = response.usage
        cached = (usage.cache_read_input_tokens or 0)
        result.prompt_tokens += usage.input_tokens + cached + (usage.cache_creation_input_tokens or 0)
        result.cached_tokens += cached
        result.completion_tokens += usage.output_tokens
