import asyncio
import json
from types import SimpleNamespace

from erbot.agent.agent import Agent
from erbot.agent.names import (
    FOUND,
    MISSING,
    UNKNOWN,
    NameResolver,
    NicknameChecker,
    Reading,
    candidates,
    pick_players,
    typed_chunk,
)
from erbot.common.er_api import ErApiError, ErApiNotFound
from erbot.gamedata.entities import lexicon
from erbot.records.service import CANARY_KEY
from tests.kg_fixture import seed


class FakeApi:
    """닉네임 조회만 흉내 냅니다. names에 있는 닉네임만 '있음'."""

    def __init__(self, names=(), error: Exception | None = None) -> None:
        self.names = {n.lower() for n in names}
        self.error = error
        self.calls: list[str] = []

    async def user_id(self, nickname: str) -> str:
        self.calls.append(nickname)
        if self.error:
            raise self.error
        if nickname.lower() not in self.names:
            raise ErApiNotFound("Not Found")
        return "uid"


class FakeLlm:
    """메시지 읽기 호출만 흉내 냅니다. players를 대상(targets)으로 돌려주거나 error를 냅니다."""

    def __init__(self, players=(), error: Exception | None = None, asks: str = "사람", who=(), named=False) -> None:
        self.players = list(players)
        self.asks = asks
        self.who = list(who)
        self.named = named
        self.error = error
        self.requests: list[dict] = []
        self.messages = self

    def with_options(self, **_):
        return self

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        if self.error:
            raise self.error
        text = json.dumps({"asks": self.asks, "named": self.named, "targets": self.players, "who": self.who},
                          ensure_ascii=False)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)])


def _resolve(conn, message, players, names=(), asks="사람", who=(), named=False, **api):
    fake_api = FakeApi(names, **api)
    llm = FakeLlm(players, asks=asks, who=who, named=named)
    result = asyncio.run(NameResolver(conn, llm, "model", fake_api).resolve(message))
    return result, fake_api, llm


def test_candidates_try_the_typed_chunk_first():
    # 붙여 쓴 덩어리 그대로가 먼저: 모델이 닉네임 끝을 잘라도 온전한 표기를 먼저 조회함
    assert candidates("밥먹을게요 전적", "밥먹") == ["밥먹을게요", "밥먹을게", "밥먹"]
    assert candidates("가을의 전적을 분석해줘", "가을") == ["가을의", "가을"]
    assert candidates("달빛K는 데미갓 갈 수 있나", "달빛k") == ["달빛K는", "달빛K"]      # 대소문자는 메시지대로
    assert candidates("달빛K는 데미갓 갈 수 있나", "달") == ["달빛K는", "달빛K"]         # 한 글자는 닉네임이 아님
    assert candidates("노을이보다 잘해?", "노을") == ["노을이보다", "노을이", "노을"]      # 긴 것부터
    assert candidates("겨울의 끝 이 사람 고수 맞지?", "겨울의 끝") == ["겨울의끝"]         # 닉네임에는 띄어쓰기가 없음
    assert candidates("'달빛'이랑'ぎゅっ'중에 누가 더 잘해?", "ぎゅっ") == ["ぎゅっ"]      # 따옴표에서 끊음
    assert candidates("https://example.gg/players/maru77%20 평가해줘", "maru77") == ["maru77"]
    assert candidates("61234567 이판 분석해줘", "61234567") == []                      # 경기 번호
    assert candidates("가을 전적", "겨울") == []                                        # 메시지에 없는 말은 버림
    assert typed_chunk("닉네임 Maru 전적", "maru") == ("Maru", "Maru")


def test_checker_caches_and_does_not_trust_not_found_during_maintenance(conn):
    api = FakeApi(["코깜기니"])
    checker = NicknameChecker(api, conn)
    assert asyncio.run(checker.exists("코깜기니")) is True
    assert asyncio.run(checker.exists("없는닉")) is False       # 방금 다른 닉네임을 찾았으니 '없음'을 믿음
    assert asyncio.run(checker.exists("코깜기니")) is True and asyncio.run(checker.exists("없는닉")) is False
    assert api.calls == ["코깜기니", "없는닉"]                   # 같은 닉네임은 다시 조회하지 않음

    # 점검 중: 최근에 찾았던 닉네임(records_canary)도 없다고 나오면 '없음'이 아니라 '확인 못 함'
    conn.execute("INSERT INTO gd_meta(key, value) VALUES (%s, '용가링가')", (CANARY_KEY,))
    down = FakeApi([])
    assert asyncio.run(NicknameChecker(down, conn).exists("코깜기니")) is None
    assert down.calls == ["코깜기니", "용가링가"]
    up = FakeApi(["용가링가"])
    assert asyncio.run(NicknameChecker(up, conn).exists("없는닉")) is False
    assert asyncio.run(NicknameChecker(FakeApi(error=ErApiError("HTTP 500")), conn).exists("코깜기니")) is None
    assert asyncio.run(NicknameChecker(None, conn).exists("코깜기니")) is None


def test_resolver_verifies_nicknames_and_writes_the_hint(conn):
    seed(conn)
    # 문장 같은 닉네임: 모델이 줄여도 붙여 쓴 그대로를 먼저 찾음
    names, api, llm = _resolve(conn, "밥먹을게요 전적", ["밥먹"], ["밥먹을게요", "밥먹"])
    assert [(p.status, p.nickname) for p in names.players] == [(FOUND, "밥먹을게요")] and api.calls == ["밥먹을게요"]
    assert names.hint().splitlines()[1] == "- 닉네임: 밥먹을게요 (기록 확인됨)"
    request = llm.requests[0]
    assert request["messages"][0]["content"] == "메시지: 밥먹을게요 전적"      # 모델에는 게임 사전을 주지 않음
    assert request["thinking"] == {"type": "disabled"}
    # 조사가 붙은 닉네임: 없으면 조사를 떼고 다시
    names, api, _ = _resolve(conn, "가을의 전적을 분석해줘", ["가을"], ["가을"])
    assert names.players[0].nickname == "가을" and api.calls == ["가을의", "가을"]
    # 없는 닉네임: 조회한 표기를 그대로 밝힘
    names, _, _ = _resolve(conn, "키유이는 어때", ["키유이"], ["다른사람"])
    assert names.players[0].status == MISSING
    assert names.hint().splitlines()[1] == "- '키유이는', '키유이': 닉네임으로 찾지 못했고 게임 이름도 아님"
    # 게임 이름과 닉네임이 함께 있는 질문
    # 둘 다에 청할 수 있는 말("어때"): 대상 가운데 게임 사전에 없는 말만 닉네임으로 조회
    names, api, _ = _resolve(conn, "코깜기니 시험투척기 테스트맨 어때", ["코깜기니", "시험투척기", "테스트맨"],
                             ["코깜기니", "테스트맨"], asks="둘다")
    assert api.calls == ["코깜기니"]
    assert names.hint().splitlines() == [
        "[이름 확인] 에리봇이 게임 데이터와 전적 서버로 미리 확인한 사실입니다.",
        "- 닉네임: 코깜기니 (기록 확인됨)",
        "- 게임 이름: 시험투척기 → 시험 투척기 = 장비(무기 투척, 영웅);"
        " 테스트맨 = 실험체(스킬 딜러, 보조 지원가(서포터), 무기 투척)"]


def test_resolver_says_both_when_a_game_name_is_also_a_nickname(conn):
    seed(conn)
    names, _, _ = _resolve(conn, "테스트맨 전적", ["테스트맨"], ["테스트맨"])
    assert names.hint().splitlines()[1:] == [
        "- 닉네임: 테스트맨 (기록 확인됨, 게임 이름이기도 함)",
        "- 게임 이름: 테스트맨 = 실험체(스킬 딜러, 보조 지원가(서포터), 무기 투척)"]
    names, _, _ = _resolve(conn, "닉네임 루트 전적", ["루트"], [])
    assert names.hint().splitlines()[1] == "- '루트': 닉네임으로는 찾지 못함(게임 이름)"
    # 모델이 닉네임이라고 하지 않으면 게임 이름·용어만 알려 줌
    names, api, _ = _resolve(conn, "스증 캐릭터 추천해줘", [], ["스증"])
    assert names.players == () and api.calls == []
    assert names.hint().splitlines()[1].startswith("- 용어: 스증 = 스킬 증폭(")


def test_resolver_limits_lookups_and_fails_open(conn):
    seed(conn)
    # 경기 번호와 메시지에 없는 말은 조회하지 않음, 닉네임은 최대 3개
    spans = ["61234567", "없는말", "a1", "b2", "c3", "d4"]
    names, api, _ = _resolve(conn, "61234567 판에서 a1 b2 c3 d4 누가 잘했어", spans)
    assert [p.tried for p in names.players] == [("a1",), ("b2",), ("c3",)] and api.calls == ["a1", "b2", "c3"]
    # 전적 서버가 응답하지 않으면 '확인하지 못함'
    names, _, _ = _resolve(conn, "가을 전적", ["가을"], error=ErApiError("응답 없음"))
    assert names.players[0].status == UNKNOWN
    assert names.hint().splitlines()[1] == "- '가을': 닉네임으로 보이나 지금은 전적 서버에서 확인하지 못함"
    # 닉네임 뽑기가 실패해도 게임 이름은 알려 주고, 이름이 없으면 아무것도 붙이지 않음
    resolver = NameResolver(conn, FakeLlm(error=RuntimeError("시간 초과")), "model", FakeApi(["가을"]))
    assert asyncio.run(resolver.hint("가을 전적")) is None
    assert asyncio.run(resolver.hint("테스트맨 승률")).splitlines()[1].startswith("- 게임 이름: 테스트맨 = 실험체")
    silent = FakeLlm([])
    assert asyncio.run(NameResolver(conn, silent, "model", None).hint("ㅋㅋㅋㅋ")) is None
    assert asyncio.run(NameResolver(conn, silent, "model", None).hint("...?!")) is None and len(silent.requests) == 1
    # 6자리 이상 숫자는 경기 번호라고 알려 줌(닉네임에 붙은 숫자, RP 같은 짧은 숫자는 아님)
    numbers = NameResolver(conn, FakeLlm([]), "model", None)
    assert asyncio.run(numbers.hint("70011223 이판 피드백 해봐")).splitlines()[1:] == ["- 경기 번호: 70011223"]
    assert asyncio.run(numbers.hint("경기번호70022334랑 #70033445")).endswith("- 경기 번호: 70022334, 70033445")
    assert asyncio.run(numbers.hint("abc1234567 7600점 13.3 패치")) is None


def test_agent_appends_the_hint_and_survives_a_broken_one():
    async def hint(question: str) -> str | None:
        return "[이름 확인] ..." if "전적" in question else None

    async def broken(question: str) -> str | None:
        raise RuntimeError("DB 끊김")

    agent = Agent(None, "model", None, latest_patch=lambda: None, question_hint=hint)
    assert asyncio.run(agent._user_content("안녕")) == "안녕"
    assert asyncio.run(agent._user_content("가을 전적")) == [
        {"type": "text", "text": "가을 전적"}, {"type": "text", "text": "[이름 확인] ..."}]
    agent.question_hint = broken
    assert asyncio.run(agent._user_content("가을 전적")) == "가을 전적"


def test_routing_judge_handles_made_up_nicknames():
    from erbot.evaluation.routing_eval import judge_calls

    item = {"family": "player", "players": ["고양이예요"]}
    call = ("records__analyze_player_style", {"nickname": "고양이"})
    assert not judge_calls(item, [call])["ok"]               # 실제로 있는 닉네임이면 정확히 맞아야 함
    assert judge_calls(item, [call], ["고양이예요"])["ok"]    # 서버에 없는 닉네임: 조사를 뗀 표기로 조회해도 됨
    assert judge_calls(item, [], ["고양이예요"])["declined"]   # 서버에 없는 닉네임: 조회하지 않고 되물어도 됨
    assert not judge_calls(item, [("meta__get_character_stats", {"character": "고양이"})], ["고양이예요"])["ok"]
    two = {"family": "player", "players": ["가을", "겨울"]}
    assert not judge_calls(two, [("records__get_player_summary", {"nickname": "겨울"})], ["겨울"])["ok"]
    assert judge_calls(two, [("records__get_player_summary", {"nickname": "가을"})], ["겨울"])["ok"]
    assert judge_calls({"family": "none", "players": []}, [])["ok"]


def test_pick_players_decides_with_the_lexicon(conn):
    seed(conn)
    lex = lexicon(conn)

    def pick(asks, targets=(), who=(), named=False):
        return pick_players(Reading(asks, tuple(targets), tuple(who), named), lex)

    # 사람에게만 있는 것(전적): 게임 사전에 있는 말이어도 닉네임
    assert pick("사람", ["테스트맨"]) == ["테스트맨"]
    # 둘 다에 있는 것(승률, 어때): 사전에 있으면 게임, 없으면 닉네임
    assert pick("둘다", ["테스트맨"]) == [] and pick("둘다", ["소나기"]) == ["소나기"]
    assert pick("둘다", ["테스트맨은"]) == [] and pick("둘다", ["스증"]) == []          # 조사, 용어
    assert pick("둘다", ["시험투척기 테스트맨"]) == []                                  # 게임 말만 이어 쓴 것
    assert pick("둘다", ["테스"]) == []                                                # 실험체 이름을 줄여 부른 말
    assert pick("둘다", ["달무리", "테스트맨"]) == ["달무리"]
    # 사람이라고 밝혔으면("닉네임 X") 사전에 있어도 닉네임
    assert pick("둘다", ["루트"], named=True) == ["루트"] and pick("없음", ["달무리"], named=True) == ["달무리"]
    # 게임 질문: 대상은 닉네임이 아니고, 함께 나온 사람만
    assert pick("게임", ["테스트맨"]) == [] and pick("게임", ["소나기"]) == []
    assert pick("게임", [], who=["소나기", "테스트맨"]) == ["소나기"]
    assert pick("둘다", ["테스트맨"], who=["소나기"]) == ["소나기"]
    assert pick("없음", ["소나기"], who=["소나기"]) == []


def test_short_character_name_is_reported_as_a_guess(conn):
    seed(conn)
    names, api, _ = _resolve(conn, "테스 어때", ["테스"], ["테스"], asks="둘다")
    assert names.players == () and api.calls == []      # 닉네임 '테스'가 있어도 조회하지 않음
    line = names.hint().splitlines()[1]
    assert line.startswith("- 게임 이름: 테스 → 테스트맨 = 실험체(") and line.endswith("(줄여 부른 이름으로 보임)")
    # 전적을 청하면 줄임말이 아니라 그 닉네임
    names, api, _ = _resolve(conn, "테스 전적", ["테스"], ["테스"], asks="사람")
    assert [p.nickname for p in names.players] == ["테스"]
