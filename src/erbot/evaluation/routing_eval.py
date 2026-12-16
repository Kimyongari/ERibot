"""이름 판별·도구 고르기 평가 (문항: eval/routing.json).

닉네임 질문과 게임 질문을 제대로 가르는지 두 단계로 봅니다.

1단계: 이름 확인만 (erbot eval-routing --stage-only, 메시지마다 작은 LLM 호출 1번)
  - 게임 이름·용어: 라벨의 이름을 사전에서 찾았는지, 찾으면 안 되는 이름(not_game)을 찾지 않았는지.
  - 닉네임: 라벨의 닉네임만 '있다'고 답하는 가짜 전적 서버로 확인했을 때 최종 닉네임이 라벨과 같은지.
    지어낸 닉네임은 실제 서버에 있을 수도 없을 수도 있어서, 뽑기와 표기 순서만 따로 채점합니다.
    라벨에 없는 말을 닉네임으로 뽑으면(실제로는 흔한 낱말도 닉네임으로 있으므로) 틀린 것으로 칩니다.
2단계: 끝까지 (erbot eval-routing, 실제 에이전트와 실제 도구)
  - 도구 종류: 사람 도구(전적 도구이거나 nickname 인자가 있는 호출) / 게임 도구(통계·패치) / 없음이 라벨과 맞는지.
  - 닉네임 인자: 도구에 넣은 닉네임이 라벨과 정확히 같은지(다른 표기를 한 번이라도 넣으면 틀림).
  - 다른 종류 도구: 사람 질문에 게임 도구(find_entities 포함)를, 게임 질문에 전적 도구를 부르지 않았는지.
  문항의 닉네임은 대부분 지어낸 말이라 실제 서버에 없을 수 있습니다. 라벨의 닉네임이 실제로 없을 때는
  에이전트가 조회하지 않고 못 찾았다고 답해도, 조사를 뗀 다른 표기(실제로 있는 닉네임)로 조회해도 맞은 것으로 칩니다.

문항 형식: {"id", "q", "shape", "players": [닉네임], "game": [사전의 정식 이름], "family": 아래 다섯 가지 중 하나,
           선택: "not_game", "history"(앞 대화), "e2e_players"(앞 대화의 닉네임을 써야 할 때)}
family: player(사람 도구만) / player+(사람 도구 필수, 게임 도구도 됨) / game(게임 도구만) / none(도구 없음)
        / notplayer(사람 도구만 아니면 됨: 용어 뜻은 도구 없이 답해도 됨)
"""

import asyncio
import json
import re
import time
from collections import defaultdict
from pathlib import Path

from erbot.common.er_api import ErApiError, ErApiNotFound
from erbot.config import PROJECT_ROOT

ROUTING = PROJECT_ROOT / "eval" / "routing.json"
CONCURRENCY = 3   # ER API와 운영 봇에 부담을 주지 않도록 동시에 3문항까지만


def load_items(path: Path = ROUTING) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["items"]


def squash(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


class LabelApi:
    """라벨의 닉네임만 있다고 답하는 가짜 전적 서버(1단계 채점용)."""

    def __init__(self, names: list[str]) -> None:
        self.names = {squash(n) for n in names}

    async def user_id(self, nickname: str) -> str:
        if squash(nickname) not in self.names:
            raise ErApiNotFound("Not Found")
        return "label"


class Meter:
    """LLM 호출의 횟수·토큰·시간을 세는 얇은 포장."""

    def __init__(self, llm, stats: dict | None = None) -> None:
        self._llm = llm
        self.stats = stats if stats is not None else {"calls": 0, "input": 0, "output": 0, "seconds": []}
        self.messages = self

    def with_options(self, **options) -> "Meter":
        return Meter(self._llm.with_options(**options), self.stats)

    async def create(self, **kwargs):
        started = time.monotonic()
        response = await self._llm.messages.create(**kwargs)
        self.stats["seconds"].append(round(time.monotonic() - started, 2))
        self.stats["calls"] += 1
        usage = response.usage   # 캐시에서 읽거나 쓴 입력도 입력에 넣습니다
        self.stats["input"] += (usage.input_tokens + (getattr(usage, "cache_read_input_tokens", 0) or 0)
                                + (getattr(usage, "cache_creation_input_tokens", 0) or 0))
        self.stats["output"] += response.usage.output_tokens
        return response


# --- 1단계: 이름 확인만 ----------------------------------------------------
def judge_stage(item: dict, found_game: set[str], resolved: list[str], rejected: list[list[str]]) -> dict:
    game_ok = set(item.get("game", [])) <= found_game and not set(item.get("not_game", [])) & found_game
    players_ok = sorted(map(squash, resolved)) == sorted(map(squash, item.get("players", []))) and not rejected
    return {"game_ok": game_ok, "players_ok": players_ok}


async def run_stage(conn, llm, model: str, items: list[dict]) -> tuple[list[dict], dict]:
    from erbot.agent.names import FOUND, NameResolver, NicknameChecker, pick_players, read_message
    from erbot.gamedata.entities import lexicon

    meter = Meter(llm)
    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(item: dict) -> dict:
        async with sem:
            lex = lexicon(conn)
            hits = lex.find(item["q"])
            reading = await read_message(meter, model, item["q"])   # NameResolver.resolve와 같게
            spans = pick_players(reading, lex) if reading else None
            resolver = NameResolver(conn, meter, model, None)
            resolver.checker = NicknameChecker(LabelApi(item.get("players", [])))
            players = await resolver.verify(item["q"], spans or [])
        found_game = {e.name for h in hits for e in h.entries}
        resolved = [p.nickname for p in players if p.status == FOUND]
        rejected = [list(p.tried) for p in players if p.status != FOUND]
        return {"id": item["id"], "shape": item["shape"], "q": item["q"], "spans": spans, "resolved": resolved,
                "rejected": rejected, "game": [h.text() for h in hits],
                "asks": reading.asks if reading else None, "targets": list(reading.targets) if reading else [],
                "who": list(reading.who) if reading else [], "named": bool(reading and reading.named),
                **judge_stage(item, found_game, resolved, rejected), "extract_failed": spans is None}

    return list(await asyncio.gather(*(one(i) for i in items))), meter.stats


# --- 2단계: 끝까지 ---------------------------------------------------------
class RecordingHub:
    """도구 호출을 그대로 실행하면서 (이름, 인자)를 적어 둡니다. 문항마다 하나씩 씁니다."""

    def __init__(self, hub) -> None:
        self._hub = hub
        self.calls: list[tuple[str, dict]] = []

    def anthropic_tools(self) -> list[dict]:
        return self._hub.anthropic_tools()

    async def call(self, name: str, arguments: dict) -> str:
        self.calls.append((name, dict(arguments or {})))
        return await self._hub.call(name, arguments)


def is_player_call(name: str, args: dict) -> bool:
    return name.startswith("records__") or "nickname" in args


def expected_players(item: dict) -> list[str]:
    return item.get("e2e_players", item.get("players", []))


def judge_calls(item: dict, calls: list[tuple[str, dict]], missing: list[str] | tuple[str, ...] = ()) -> dict:
    """missing: 라벨의 닉네임 가운데 실제 전적 서버에 없는 것. 없는 닉네임은 조회하지 않고 되물어도 되고,
    조사를 뗀 다른 표기로 조회해도 됩니다(실제로 있는 닉네임만 정확히 맞아야 함)."""
    family = item["family"]
    player = [c for c in calls if is_player_call(*c)]
    game = [c for c in calls if not is_player_call(*c)]
    nicks = {squash(str(args["nickname"])) for _, args in calls if args.get("nickname")}
    real = {squash(n) for n in expected_players(item)} - {squash(n) for n in missing}
    declined = bool(missing) and not player and family in ("player", "player+")
    family_ok = declined or {
        "player": bool(player), "player+": bool(player), "game": bool(game), "none": not calls,
        "notplayer": not player}[family]
    clean = {"player": not game, "player+": True, "game": not player, "none": not calls,
             "notplayer": not player}[family]
    nick_ok = declined or (real <= nicks if missing else nicks == real)
    return {"family_ok": family_ok, "nick_ok": nick_ok, "clean": clean, "ok": family_ok and nick_ok and clean,
            "declined": declined, "missing": list(missing)}


async def missing_players(api, names: list[str]) -> list[str]:
    """라벨의 닉네임 가운데 실제 전적 서버에 없는 것(조회에 실패한 이름은 있는 것으로 봄)."""
    out = []
    for name in names if api is not None else []:
        try:
            await api.user_id(squash(name))
        except ErApiNotFound:
            out.append(name)
        except ErApiError:
            pass
    return out


async def run_end_to_end(app, items: list[dict]) -> list[dict]:
    from erbot.agent.agent import Agent

    base = app.agent
    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(item: dict) -> dict:
        hub = RecordingHub(base.hub)
        hint: dict = {}

        async def timed_hint(question: str) -> str | None:
            started = time.monotonic()
            hint["text"] = await base.question_hint(question)
            hint["seconds"] = round(time.monotonic() - started, 2)
            return hint["text"]

        agent = Agent(base.llm, base.model, hub, base.latest_patch, effort=base.effort,
                      question_hint=timed_hint if base.question_hint else None, game_facts=base.game_facts)
        async with sem:
            started = time.monotonic()
            answer = await agent.answer(item["q"], item.get("history"))
            seconds = round(time.monotonic() - started, 1)
            missing = await missing_players(app.api, expected_players(item))
        return {"id": item["id"], "shape": item["shape"], "q": item["q"], "family": item["family"],
                "calls": [[name, args] for name, args in hub.calls], **judge_calls(item, hub.calls, missing),
                "hint": hint.get("text"), "hint_seconds": hint.get("seconds"), "seconds": seconds,
                "tokens_in": answer.prompt_tokens, "tokens_out": answer.completion_tokens,
                "answer": answer.text[:200]}

    return list(await asyncio.gather(*(one(i) for i in items)))


# --- 요약 ------------------------------------------------------------------
def summarize(rows: list[dict], keys: tuple[str, ...]) -> str:
    """유형(shape)별로 맞은 문항 수를 표처럼 적습니다."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        groups[row["shape"]].append(row)
    lines = ["유형 | 문항 | " + " | ".join(keys)]
    for shape, rs in [*groups.items(), ("전체", rows)]:
        lines.append(f"{shape} | {len(rs)} | " + " | ".join(f"{sum(bool(r[k]) for r in rs)}/{len(rs)}" for k in keys))
    return "\n".join(lines)


def _median(values: list[float]) -> float:
    return sorted(values)[len(values) // 2] if values else 0.0


async def main(stage_only: bool, out: str, only: list[str] | None = None) -> None:
    from erbot.app import open_app

    items = [i for i in load_items() if not only or i["id"] in only]
    async with open_app(with_agent=not stage_only) as app:
        if stage_only:
            from erbot.agent.llm import make_client
            from erbot.config import require

            llm = make_client(require(app.settings.claude_api_key, "CLAUDE_API_KEY"))
            rows, stats = await run_stage(app.conn, llm, app.settings.claude_model, items)
            print(summarize(rows, ("game_ok", "players_ok")))
            print(f"닉네임 뽑기 호출 {stats['calls']}번: 평균 입력 {stats['input'] / max(stats['calls'], 1):.0f}토큰,"
                  f" 출력 {stats['output'] / max(stats['calls'], 1):.0f}토큰, 중앙값 {_median(stats['seconds'])}초,"
                  f" 최대 {max(stats['seconds'], default=0)}초")
            failed = [r for r in rows if not (r["game_ok"] and r["players_ok"])]
        else:
            rows = await run_end_to_end(app, items)
            print(summarize(rows, ("family_ok", "nick_ok", "clean", "ok")))
            hints = [r["hint_seconds"] for r in rows if r["hint_seconds"] is not None]
            print(f"이름 확인에 걸린 시간: 중앙값 {_median(hints)}초, 최대 {max(hints, default=0)}초 /"
                  f" 답변까지: 중앙값 {_median([r['seconds'] for r in rows])}초")
            failed = [r for r in rows if not r["ok"]]
    for r in failed:
        detail = r.get("calls") if "calls" in r else {"뽑힌 말": r["spans"], "확인": r["resolved"], "게임": r["game"]}
        print(f"틀림 {r['id']} [{r['shape']}] {r['q']} -> {json.dumps(detail, ensure_ascii=False)}")
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"자세한 결과: {path}")
