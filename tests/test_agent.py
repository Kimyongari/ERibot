import asyncio
from types import SimpleNamespace

from erbot.agent.agent import Agent
from erbot.agent.mcp_hub import compact_schema
from erbot.agent.prompts import NO_CHARACTER_FACTS
from erbot.common import DIRECT_PREFIX


def test_compact_schema_drops_noise_but_keeps_meaning():
    schema = {
        "type": "object", "title": "get_meta_rankingArguments", "required": ["sort"],
        "properties": {
            "sort": {"title": "Sort", "type": "string", "enum": ["win", "pick"]},
            "weapon": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None, "title": "Weapon"},
            "limit": {"default": 15, "title": "Limit", "type": "integer"},
            # 이름이 title인 인자는 남아야 함
            "title": {"anyOf": [{"type": "integer"}, {"type": "string"}], "title": "Title"},
            "options": {"type": "array", "title": "Options",
                        "items": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
        },
    }
    assert compact_schema(schema) == {
        "type": "object", "required": ["sort"],
        "properties": {
            "sort": {"type": "string", "enum": ["win", "pick"]},
            "weapon": {"type": "string"},
            "limit": {"default": 15, "type": "integer"},
            "title": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
            "options": {"type": "array", "items": {"type": "string"}},
        },
    }


class ScriptedLlm:
    """정해 둔 응답을 차례로 돌려주는 가짜 모델. 받은 요청은 requests에 남깁니다."""

    def __init__(self, *responses) -> None:
        self.responses = list(responses)
        self.requests: list[dict] = []
        self.messages = self

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        return self.responses.pop(0)


class FakeHub:
    def __init__(self, outputs: dict[str, str]) -> None:
        self.outputs = outputs

    def anthropic_tools(self) -> list[dict]:
        return [{"name": name, "description": "", "input_schema": {"type": "object"}} for name in self.outputs]

    async def call(self, name: str, arguments: dict) -> str:
        return self.outputs[name]


def _response(stop_reason: str, *blocks):
    usage = SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return SimpleNamespace(stop_reason=stop_reason, content=list(blocks), usage=usage)


def _call(name: str, call_id: str = "t1"):
    return SimpleNamespace(type="tool_use", name=name, input={"nickname": "가을"}, id=call_id)


def test_direct_tool_output_becomes_the_answer_without_another_model_call():
    report = "**가을** 분석\n🧭 한 줄 요약"
    hub = FakeHub({"records__analyze_player_style": DIRECT_PREFIX + report, "records__get_player_summary": "요약"})

    # 도구 하나만 불렀고 결과가 '그대로 전달'이면: 모델을 다시 부르지 않고 표시를 뗀 글이 답
    llm = ScriptedLlm(_response("tool_use", _call("records__analyze_player_style")))
    answer = asyncio.run(Agent(llm, "model", hub, latest_patch=lambda: "13.3").answer("가을 분석해줘"))
    assert answer.text == report and len(llm.requests) == 1
    assert answer.tools_used == ["records__analyze_player_style"] and answer.prompt_tokens == 10

    # 다른 도구와 함께 불렀으면: 표시만 떼고 모델에게 돌려줘 묶어서 답하게 함
    llm = ScriptedLlm(
        _response("tool_use", _call("records__analyze_player_style"), _call("records__get_player_summary", "t2")),
        _response("end_turn", SimpleNamespace(type="text", text="묶은 답")))
    answer = asyncio.run(Agent(llm, "model", hub, latest_patch=lambda: "13.3").answer("가을 요약이랑 분석"))
    assert answer.text == "묶은 답" and len(llm.requests) == 2
    returned = [block["content"] for block in llm.requests[1]["messages"][-1]["content"]]
    assert returned == [report, "요약"]

    # 앞서 다른 도구를 쓴 뒤라도, 마지막에 리포트 하나만 청했으면 그대로 전달
    llm = ScriptedLlm(_response("tool_use", _call("records__get_player_summary")),
                      _response("tool_use", _call("records__analyze_player_style", "t2")))
    answer = asyncio.run(Agent(llm, "model", hub, latest_patch=lambda: "13.3").answer("가을 어때"))
    assert answer.text == report and len(llm.requests) == 2


def test_game_facts_go_into_the_system_prompt_and_failures_are_ignored():
    def broken() -> str:
        raise RuntimeError("DB 끊김")

    llm = ScriptedLlm(_response("end_turn", SimpleNamespace(type="text", text="안녕하세요")),
                      _response("end_turn", SimpleNamespace(type="text", text="안녕하세요")))
    hub = FakeHub({})
    agent = Agent(llm, "model", hub, latest_patch=lambda: "13.3", game_facts=lambda: "모두 3명입니다.")
    asyncio.run(agent.answer("안녕"))
    assert "- 실험체: 모두 3명입니다." in llm.requests[0]["system"][0]["text"]
    agent.game_facts = broken
    asyncio.run(agent.answer("안녕"))
    assert NO_CHARACTER_FACTS in llm.requests[1]["system"][0]["text"]


def test_database_reads_run_off_the_event_loop():
    """최신 패치와 게임 기본 사실은 DB를 읽습니다. DB가 느려도 봇 전체가 멈추지 않게 스레드에서 읽습니다."""
    import threading

    seen = {}

    def latest():
        seen["latest"] = threading.current_thread()
        return "13.3"

    def facts():
        seen["facts"] = threading.current_thread()
        return "모두 3명"

    async def run():
        llm = ScriptedLlm(_response("end_turn", SimpleNamespace(type="text", text="답")))
        await Agent(llm, "model", FakeHub({}), latest_patch=latest, game_facts=facts).answer("안녕")
        return threading.current_thread()

    loop_thread = asyncio.run(run())
    assert seen["latest"] is not loop_thread and seen["facts"] is not loop_thread
