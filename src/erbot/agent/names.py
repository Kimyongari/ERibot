"""질문 속 이름 확인: 닉네임(사람)인지 게임 쪽 말인지를 에이전트가 도구를 고르기 전에 세 단계로 가립니다.

1. 게임 사전 대조(코드): gamedata/entities.py의 사전으로 실험체·장비·특성·용어를 찾습니다.
2. 메시지 읽기(작은 LLM 호출 한 번) + 판정(코드): 모델은 메시지가 무엇을 청하는지(사람에게만 있는 것 / 게임에만
   있는 것 / 둘 다에 있는 것 / 없음)와 그 대상인 이름만 읽습니다. 그 대상이 닉네임인지는 pick_players의 표가
   게임 사전으로 정합니다. 닉네임은 흔한 낱말이거나 문장 같을 수 있어 글자 모양으로는 못 가르고, 게임 낱말은
   사전에 다 있으므로, 문맥 읽기만 모델에 맡기고 사전 대조는 코드가 합니다.
3. ER API로 확인(코드): 뽑힌 말이 실제 닉네임인지 조회합니다. 메시지에 붙여 쓴 덩어리 그대로 먼저, 없으면 조사를
   뗀 것과 모델이 다듬은 것을 긴 것부터 봅니다("아드마이할게요"가 "아드마이"보다 먼저, "춘분의"는 "춘분"으로).

결과는 사용자 메시지 뒤에 붙는 [이름 확인] 글이고, 사전과 API로 확인한 사실만 적습니다.
메시지에 6자리 이상 숫자가 있으면 닉네임이 아니라 경기 번호라고 함께 적습니다.
2단계가 실패하거나 늦으면 건너뛰고, 3단계를 못 하면 '확인하지 못함'이라고 적습니다(어느 쪽이든 답은 이어 감).
"""

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass

from anthropic import AsyncAnthropic

from erbot.common.db import Database
from erbot.common.er_api import ErApiClient, ErApiError, ErApiNotFound
from erbot.gamedata.entities import MAX_WINDOW, Entry, Hit, Lexicon, lexicon, norm, strip_particle
from erbot.records.service import CANARY_KEY

log = logging.getLogger(__name__)

EXTRACT_TIMEOUT = 4.0    # 2단계 LLM 호출을 기다리는 최대 시간(초)
VERIFY_BUDGET = 6.0      # 한 메시지에서 닉네임 조회에 쓰는 최대 시간(초)
MAX_PLAYERS = 3          # 한 메시지에서 확인하는 닉네임 수
MAX_LOOKUPS = 3          # 닉네임 하나에 조회하는 표기 수
CACHE_SECONDS = 600      # 조회 결과(있음/없음)를 기억하는 시간. userId는 조회마다 바뀌므로 저장하지 않음
MIN_NICKNAME = 2
GAME_ID_DIGITS = 6       # 이 자릿수 이상의 숫자뿐인 말은 경기 번호
# 메시지 속 경기 번호: 영문자·숫자·점에 붙지 않은 6자리 이상 숫자("70011223 이판", "경기번호 70022334", "#70033445")
GAME_ID = re.compile(rf"(?<![0-9A-Za-z.])\d{{{GAME_ID_DIGITS},}}(?![0-9A-Za-z.])")
FOUND, MISSING, UNKNOWN = "found", "missing", "unknown"

READ_SYSTEM = """이터널 리턴(게임) 디스코드 봇에 온 메시지를 읽고, 무엇을 청하는지와 그 대상인 이름만 적습니다.
질문에 답하지 않습니다. 대상이 사람인지 게임 속 이름인지는 가리지 않습니다(뒤에서 게임 사전으로 확인합니다).

asks: 메시지가 청하는 것
- "사람": 사람(플레이어)에게만 있는 것. 전적, RP·점수, 실력("잘해?", "고수야?"), 최근 N판, 주캐, 누구인지.
- "게임": 게임 속 것에만 있는 것. 빌드·특성·스킬·아이템·루트, 패치(바뀐 점, 상향·하향), 추천, 하는 법,
  낱말 뜻("X가 뭐야?"), 언제 나오는지, 지금 할 수 있는지.
- "둘다": 사람에게도 실험체에게도 있는 것. 분석, 평가, 피드백, 총평, "어때", 승률·픽률·통계·순위, 티어.
  이름 하나만 보낸 메시지("소나기")도 "둘다"입니다.
- "없음": 청하는 것이 없음. 인사, 웃음(ㅋㅋㅋ), 감탄, 자기 이야기, 게임과 상관없는 잡담.

named: 메시지가 대상을 사람이라고 밝혔으면 true
- "닉네임 X", "닉 X", "X 유저", "X님", "X 이 사람", "X가 닉네임이야"처럼 적었을 때만 true입니다.

targets: 청하는 것의 대상인 이름
- 청하는 말 바로 앞이나 메시지 맨 앞에 놓인 이름입니다. 메시지에 쓰인 글자 그대로 옮깁니다.
- 이름은 어떤 말이든 될 수 있으니 뜻이 아니라 놓인 자리로 판단합니다: "소나기 전적"의 소나기, "점심 티어 몇이야"의
  점심, "먼저갈게요 전적"의 먼저갈게요, "딜러장인 분석해줘"의 딜러장인, "피오라 전적"의 피오라,
  "닉네임 파밍 평가"의 파밍.
- 여럿이면 모두 적습니다.
- 대상이 아닌 말은 적지 않습니다: 모드(일반, 랭크, 코발트, 유니온), 기간(이번 시즌, 지난 시즌, 오늘, 어제, 요즘, 최근,
  N판), 티어 구간("다이아 이상"), 대명사(나, 내, 우리, 얘, 걔), 앞 대화를 가리키는 말(그럼, 아까 그 사람),
  봇을 부르는 말(에리봇아, 루미야), 6자리 이상 숫자(경기 번호), 이름이 아니라 뜻으로 쓴 보통 말("요즘 메타 어때"의
  메타, "이 조합 어때"의 조합). 이런 말뿐이면 targets는 비웁니다.
- asks가 "없음"이고 named가 false이면 비웁니다.

who: 질문에 함께 나온 사람
- 누가 하는지("소나기가 니키 하면 승률 어때"의 소나기), 누구에게 맞출지("별무리 기준으로 패치 정리해줘",
  "별무리한테 맞는 실험체 추천"의 별무리)로 나온 이름입니다. 없으면 비웁니다.

적는 방법
- 이름만 적습니다. 이름임을 알리는 말(닉네임, 닉, 유저, 님, 이 사람)과 뒤에 붙은 조사(은/는/이/가/의/을/를/랑/
  한테/보다)는 뗍니다. "~할게요", "~예요", "~해요", "~싶다"처럼 문장 끝 같은 말은 이름의 일부이니 떼지 않습니다.
- 띄어 쓴 이름은 한 덩어리로 적습니다. 고치거나 줄이지 않습니다.

예 (메시지 -> asks / named / targets / who)
- 소나기 전적 -> 사람 / false / 소나기 /
- 잠온다요 분석해줘 -> 둘다 / false / 잠온다요 /
- 피오라 어때 -> 둘다 / false / 피오라 /
- 피오라 전적 분석해줘 -> 사람 / false / 피오라 /
- 리오 승률 -> 둘다 / false / 리오 /
- 딜러 티어 알려줘 -> 둘다 / false / 딜러 /
- 니키 빌드 추천해줘 -> 게임 / false / 니키 /
- 금구가 뭐야? -> 게임 / false / 금구 /
- 닉네임 파밍 이번 시즌 평가 -> 둘다 / true / 파밍 /
- 닉 리오 분석해줘 -> 둘다 / true / 리오 /
- 방관 유저 요즘 어때 -> 둘다 / true / 방관 /
- 여름의 끝 이 사람 고수 맞지? -> 사람 / true / 여름의 끝 /
- 소나기가 닉네임이야 -> 없음 / true / 소나기 /
- 달무리 니키만 놓고 분석해봐 -> 둘다 / false / 달무리, 니키 /
- 달빛k는 데미갓 갈 수 있을까 -> 사람 / false / 달빛k /
- maru77이랑 구름과자 중에 누가 더 잘해 -> 사람 / false / maru77, 구름과자 /
- 소나기가 니키 하면 승률 어때 -> 둘다 / false / 니키 / 소나기
- 별무리 기준으로 이번 패치 정리해줘 -> 게임 / false / / 별무리
- 일반 전적 좀 봐줘 -> 사람 / false / /
- 이번 시즌 평가해줘 -> 둘다 / false / /
- 다이아 이상 승률 높은 실험체 -> 둘다 / false / /
- 요즘 메타 어때 -> 둘다 / false / /
- 61234567 이 판 피드백해줘 -> 둘다 / false / /
- 그럼 지난 시즌은? -> 둘다 / false / /
- 에리봇아 요즘 뭐가 좋아 -> 게임 / false / /
- 별무리 보러 가고 싶다 -> 없음 / false / /
- ㅋㅋㅋㅋㅋㅋ -> 없음 / false / /"""
PERSON, GAME, BOTH, NOTHING = "사람", "게임", "둘다", "없음"
_NAMES = {"type": "array", "items": {"type": "string"}}
READ_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["asks", "named", "targets", "who"],
               "properties": {"asks": {"type": "string", "enum": [PERSON, GAME, BOTH, NOTHING]},
                              "named": {"type": "boolean"}, "targets": _NAMES, "who": _NAMES}}


@dataclass(frozen=True)
class Reading:
    """2단계에서 모델이 읽어 낸 것."""
    asks: str                      # 무엇을 청하는지: 사람 / 게임 / 둘다 / 없음
    targets: tuple[str, ...] = ()  # 그 대상인 이름
    who: tuple[str, ...] = ()      # 질문에 함께 나온 사람(누가 하는지, 누구 기준인지)
    named: bool = False            # 메시지가 대상을 사람이라고 밝혔는지("닉네임 X", "X 유저")


def game_word(lex: Lexicon, text: str) -> tuple[Entry, ...]:
    """이 말이 게임 쪽 말이면 그 사전 항목들(아니면 빈 튜플). 사전의 말이거나(조사 무시), 실험체 이름을 앞에서부터
    줄여 부른 말이거나("코렐"), 그런 말들만 이어 쓴 것("큐브워치 아오자이 슈린")이어야 합니다."""
    words, found, i = text.split(), [], 0
    while i < len(words):
        for width in range(min(MAX_WINDOW, len(words) - i), 0, -1):
            part = " ".join(words[i:i + width])
            entries = lex.lookup(part) or lex.short_for(part)
            if entries:
                found.extend(entries)
                i += width
                break
        else:
            return ()
    return tuple(found)


def pick_players(reading: Reading, lex: Lexicon) -> list[str]:
    """닉네임으로 볼 말. 모델이 읽은 '청하는 것'과 게임 사전을 아래 표로 맞춥니다.

    청하는 것        | 닉네임으로 보는 말
    사람이라고 밝힘  | 대상 전부("닉네임 루트 분석해줘"의 루트)
    사람             | 대상 전부. 게임 사전에 있는 말이어도 닉네임(실험체·아이템에는 전적이 없음)
    둘다             | 대상 가운데 게임 쪽 말이 아닌 것("슈린 승률"은 실험체, "소나기 승률"은 사람)
    게임, 없음       | 없음
    여기에 '누가 하는지·누구 기준인지'로 나온 사람 가운데 게임 쪽 말이 아닌 것을 더합니다
    ("소나기가 슈린 하면 승률 어때"의 소나기).
    """
    if reading.named or reading.asks == PERSON:
        picked = list(reading.targets)
    elif reading.asks == BOTH:
        picked = [t for t in reading.targets if not game_word(lex, t)]
    else:
        picked = []
    if reading.asks != NOTHING:
        picked += [w for w in reading.who if not game_word(lex, w)]
    return list(dict.fromkeys(picked))


def short_names(reading: Reading, lex: Lexicon) -> list[Hit]:
    """대상 가운데 실험체 이름을 줄여 부른 말("코렐 어때"의 코렐). 닉네임으로 뽑힌 말은 넣지 않습니다.
    사전 대조(1단계)는 줄임말을 모르므로 여기서 찾아 '줄여 부른 이름으로 보임'이라고 알려 줍니다."""
    players = {norm(p) for p in pick_players(reading, lex)}
    out = []
    for target in reading.targets if reading.asks in (BOTH, GAME) else ():
        entries = () if lex.lookup(target) or norm(target) in players else lex.short_for(target)
        if entries:
            out.append(Hit(strip_particle(target), entries, short=True))
    return out


@dataclass(frozen=True)
class Player:
    tried: tuple[str, ...]          # 조회해 본 표기(긴 것부터)
    status: str                     # found(있음) / missing(전부 없음) / unknown(확인하지 못함)
    nickname: str | None = None     # 확인된 닉네임
    also: tuple[Entry, ...] = ()    # 같은 말이 게임 사전에도 있으면 그 항목


@dataclass(frozen=True)
class Names:
    players: tuple[Player, ...] = ()
    game: tuple[Hit, ...] = ()
    game_ids: tuple[str, ...] = ()   # 메시지에 적힌 경기 번호

    def hint(self) -> str | None:
        """사용자 메시지 뒤에 붙일 글. 이름이 하나도 없으면 None."""
        lines = []
        found = [p for p in self.players if p.status == FOUND]
        if found:
            lines.append("- 닉네임: " + ", ".join(
                f"{p.nickname} (기록 확인됨{', 게임 이름이기도 함' if p.also else ''})" for p in found))
        for p in self.players:
            quoted = ", ".join(f"'{t}'" for t in p.tried)
            if p.status == MISSING and p.also:
                lines.append(f"- {quoted}: 닉네임으로는 찾지 못함(게임 이름)")
            elif p.status == MISSING:
                lines.append(f"- {quoted}: 닉네임으로 찾지 못했고 게임 이름도 아님")
            elif p.status == UNKNOWN:
                lines.append(f"- '{p.tried[0]}': 닉네임으로 보이나 지금은 전적 서버에서 확인하지 못함")
        for label, hits in (("게임 이름", [h for h in self.game if h.is_data]),
                            ("용어", [h for h in self.game if not h.is_data])):
            if hits:
                lines.append(f"- {label}: " + "; ".join(h.text() for h in hits))
        if self.game_ids:
            lines.append("- 경기 번호: " + ", ".join(self.game_ids))
        if not lines:
            return None
        return "[이름 확인] 에리봇이 게임 데이터와 전적 서버로 미리 확인한 사실입니다.\n" + "\n".join(lines)


async def read_message(llm: AsyncAnthropic, model: str, message: str) -> Reading | None:
    """2단계: 메시지가 무엇을 청하는지와 그 대상. 호출이 실패하거나 늦으면 None(건너뜀).
    모델에는 게임 사전을 주지 않습니다. 대상이 게임 쪽 말인지는 pick_players가 사전으로 정합니다."""
    system = [{"type": "text", "text": READ_SYSTEM, "cache_control": {"type": "ephemeral"}}]
    try:
        async with asyncio.timeout(EXTRACT_TIMEOUT):
            response = await llm.with_options(max_retries=0).messages.create(
                model=model, max_tokens=300, system=system, thinking={"type": "disabled"},
                messages=[{"role": "user", "content": f"메시지: {message}"}],
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": READ_SCHEMA}})
        data = json.loads("".join(b.text for b in response.content if b.type == "text"))

        def names(key: str) -> tuple[str, ...]:
            return tuple(n.strip() for n in data.get(key) or [] if isinstance(n, str) and n.strip())

        return Reading(data["asks"], names("targets"), names("who"), bool(data.get("named")))
    except Exception as exc:   # 시간 초과, API 오류, 깨진 응답: 이름 확인 없이 이어 감
        log.warning("메시지 읽기 실패(건너뜀): %s", type(exc).__name__)
        return None


def typed_chunk(message: str, span: str) -> tuple[str, str] | None:
    """모델이 고른 말을 메시지에서 찾아 (띄어쓰기·기호 사이에 붙여 쓴 덩어리 전체, 고른 부분)을 돌려줍니다.
    메시지에 없는 말이면 None(모델이 지어낸 말은 쓰지 않음)."""
    letters = [re.escape(ch) for ch in span if not ch.isspace()]
    found = re.search(r"\s*".join(letters), message, re.IGNORECASE) if letters else None
    if not found:
        return None
    start, end = found.span()
    while start > 0 and message[start - 1].isalnum():
        start -= 1
    while end < len(message) and message[end].isalnum():
        end += 1
    return message[start:end], found.group()


def candidates(message: str, span: str) -> list[str]:
    """3단계에서 조회할 표기: 붙여 쓴 덩어리 그대로, 그다음 조사를 뗀 것과 모델이 고른 부분을 긴 것부터.
    닉네임에는 띄어쓰기가 없으므로 공백은 뺍니다. 6자리 이상 숫자(경기 번호)와 한 글자는 닉네임으로 보지 않습니다."""
    found = typed_chunk(message, span)
    if found is None:
        return []
    typed, own = (re.sub(r"\s+", "", part) for part in found)
    out: list[str] = []
    for cand in (typed, *sorted((strip_particle(typed), own), key=len, reverse=True)):
        game_id = cand.isdigit() and len(cand) >= GAME_ID_DIGITS
        if len(cand) >= MIN_NICKNAME and not game_id and cand.lower() not in (c.lower() for c in out):
            out.append(cand)
    return out[:MAX_LOOKUPS]


class NicknameChecker:
    """닉네임이 ER API에 있는지 확인합니다. 있음/없음만 잠깐 기억합니다."""

    def __init__(self, api: ErApiClient | None, db: Database | None = None) -> None:
        self.api = api
        self.db = db
        self._seen: dict[str, tuple[bool, float]] = {}
        self._worked_at: float | None = None   # 마지막으로 '있는 닉네임'을 본 시각

    async def exists(self, nickname: str) -> bool | None:
        """있으면 True, 없으면 False, 확인하지 못했으면(API 없음·오류·점검) None."""
        if self.api is None:
            return None
        key = nickname.lower()
        cached = self._seen.get(key)
        if cached and time.monotonic() - cached[1] < CACHE_SECONDS:
            return cached[0]
        try:
            await self.api.user_id(nickname)
            found = True
            self._worked_at = time.monotonic()
        except ErApiNotFound:
            found = False
            if not await self._lookup_works(nickname):
                return None
        except ErApiError:
            return None
        self._seen[key] = (found, time.monotonic())
        return found

    async def _lookup_works(self, missing: str) -> bool:
        """'없음'을 믿어도 되는지 봅니다. 게임 점검 중에는 있는 닉네임도 없다고 나오므로, 전적 서비스가 남겨 둔
        '최근에 찾은 닉네임'(gd_meta의 records_canary)을 한 번 조회합니다. 방금 누군가를 찾았으면 생략합니다."""
        if self._worked_at is not None and time.monotonic() - self._worked_at < CACHE_SECONDS:
            return True
        if self.db is None:
            return True
        try:
            row = await asyncio.to_thread(
                lambda: self.db.execute("SELECT value FROM gd_meta WHERE key = %s", (CANARY_KEY,)).fetchone())
        except Exception:
            row = None
        canary = row[0] if row else None
        if not canary or canary.lower() == missing.lower():
            return True
        try:
            await self.api.user_id(canary)
        except ErApiError:   # 있던 닉네임도 없다고 하거나 응답이 없음
            return False
        self._worked_at = time.monotonic()
        return True


class NameResolver:
    def __init__(self, db: Database, llm: AsyncAnthropic, model: str, api: ErApiClient | None) -> None:
        self.db = db
        self.llm = llm
        self.model = model
        self.checker = NicknameChecker(api, db)

    async def hint(self, message: str) -> str | None:
        return (await self.resolve(message)).hint()

    async def resolve(self, message: str) -> Names:
        lex = await asyncio.to_thread(lexicon, self.db)   # 사전을 다시 만들 때 DB를 읽음. 봇을 붙잡지 않게 스레드에서
        hits = lex.find(message)
        reading = None
        if any(map(str.isalnum, message)):   # 글자가 하나도 없으면 물어볼 것도 없음
            reading = await read_message(self.llm, self.model, message)
        players = await self.verify(message, pick_players(reading, lex) if reading else [])
        if reading:   # 줄여 부른 실험체 이름("코렐")을 사전에서 찾은 말 뒤에 덧붙임
            known = {h.entries for h in hits}
            hits += [h for h in short_names(reading, lex) if h.entries not in known]
        found = {norm(p.nickname) for p in players if p.status == FOUND}
        # 그 말 그대로인 닉네임이 실제로 있으면 '비슷한 게임 이름' 추측은 버립니다
        hits = [h for h in hits if not (h.fuzzy and norm(h.said) in found)]
        return Names(tuple(players), tuple(hits), tuple(dict.fromkeys(GAME_ID.findall(message))))

    async def verify(self, message: str, spans: list[str]) -> list[Player]:
        """3단계. 뽑힌 말마다 표기 후보를 차례로 조회해 처음 찾은 것을 닉네임으로 삼습니다."""
        lex = await asyncio.to_thread(lexicon, self.db)
        deadline = time.monotonic() + VERIFY_BUDGET
        players: list[Player] = []
        seen: set[str] = set()
        for span in spans:
            tried = candidates(message, span)
            if not tried or tried[0].lower() in seen:
                continue
            if len(players) == MAX_PLAYERS:
                break
            seen.add(tried[0].lower())
            status, nickname = MISSING, None
            for cand in tried:
                found = await self._exists(cand, deadline)
                if found is None:
                    status = UNKNOWN
                elif found:
                    status, nickname = FOUND, cand
                if found is not False:
                    break
            also = lex.lookup(nickname or tried[-1], particles=False)
            players.append(Player(tuple(tried), status, nickname, also))
        return players

    async def _exists(self, nickname: str, deadline: float) -> bool | None:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        try:
            async with asyncio.timeout(left):
                return await self.checker.exists(nickname)
        except TimeoutError:
            return None
