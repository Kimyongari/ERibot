"""봇 사용 기록: 누가, 어디서, 무엇을 물었고, 어떻게 끝났는지(도구, 토큰, 걸린 시간).

- 기록은 bot_usage 테이블 한 곳에 쌓고, `erbot usage`로 봅니다.
- 기록이 실패해도 답장은 그대로 나가야 하므로 예외를 삼키고 로그만 남깁니다.
- KEEP_DAYS가 지난 기록은 정기 동기화 때 지웁니다(질문·답 원문과 디스코드 이름이 들어 있어서 오래 두지 않음).
"""

import logging
from dataclasses import dataclass, field

import discord

from erbot.common.db import Database

log = logging.getLogger(__name__)
KEEP_DAYS = 90
MAX_INPUT = 500
MAX_ANSWER = 3000


@dataclass
class UsageEvent:
    kind: str                       # ask(/대화) / ask_private / mention / dm / record(/전적) / record_private
    user_id: int
    user_name: str | None = None
    guild_id: int | None = None
    guild_name: str | None = None
    channel_id: int | None = None
    input: str = ""
    status: str = "ok"              # ok / error / cooldown / not_found / api_error / disabled / no_agent
    tools: list[str] = field(default_factory=list)
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    ms: int = 0
    answer_chars: int = 0
    answer: str = ""


def event_from(source: discord.Interaction | discord.Message, kind: str, text: str) -> UsageEvent:
    user = source.user if isinstance(source, discord.Interaction) else source.author
    guild = source.guild
    channel_id = source.channel_id if isinstance(source, discord.Interaction) else source.channel.id
    return UsageEvent(kind=kind, user_id=user.id, user_name=str(user), guild_id=guild.id if guild else None,
                      guild_name=guild.name if guild else None, channel_id=channel_id, input=text)


class UsageLog:
    def __init__(self, db: Database | None) -> None:
        self.db = db

    def record(self, e: UsageEvent) -> None:
        if self.db is None:
            return
        try:
            self.db.execute(
                "INSERT INTO bot_usage(kind, user_id, user_name, guild_id, guild_name, channel_id, input, status,"
                " tools, prompt_tokens, cached_tokens, completion_tokens, ms, answer_chars, answer)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (e.kind, e.user_id, e.user_name, e.guild_id, e.guild_name, e.channel_id, e.input[:MAX_INPUT],
                 e.status, e.tools, e.prompt_tokens, e.cached_tokens, e.completion_tokens, e.ms, e.answer_chars,
                 e.answer[:MAX_ANSWER] or None))
        except Exception:
            log.exception("사용 기록 저장 실패")

    def prune(self, keep_days: int = KEEP_DAYS) -> int:
        if self.db is None:
            return 0
        try:
            cur = self.db.execute("DELETE FROM bot_usage WHERE at < now() - make_interval(days => %s)", (keep_days,))
            return cur.rowcount or 0
        except Exception:
            log.exception("오래된 사용 기록 정리 실패")
            return 0


KIND_KO = {"ask": "/대화", "ask_private": "/대화-나만보기", "mention": "멘션", "dm": "DM", "record": "/전적",
           "record_private": "/전적-나만보기"}


def report(db: Database, days: int = 7, recent: int = 20, tz=None) -> str:
    """`erbot usage` 출력: 기간 합계, 날짜·서버·사용자·도구별 집계, 최근 기록."""
    since = "at >= now() - make_interval(days => %s)"
    p = (days,)
    out: list[str] = []
    total = db.execute(f"SELECT count(*), count(DISTINCT user_id), count(DISTINCT guild_id),"
                       f" COALESCE(sum(prompt_tokens), 0), COALESCE(sum(cached_tokens), 0),"
                       f" COALESCE(sum(completion_tokens), 0) FROM bot_usage WHERE {since}", p).fetchone()
    out.append(f"최근 {days}일 사용 기록 (시각은 한국 시간)")
    if not total[0]:
        out.append("기록이 없습니다.")
        return "\n".join(out)
    out.append(f"- 전체 {total[0]:,}건, 사용자 {total[1]}명, 서버 {total[2]}곳(DM 제외)")
    kinds = db.execute(f"SELECT kind, count(*), round(avg(ms)) FROM bot_usage WHERE {since}"
                       " GROUP BY kind ORDER BY count(*) DESC", p).fetchall()
    out.append("- 종류: " + ", ".join(f"{KIND_KO.get(k, k)} {n}건(평균 {ms / 1000:.1f}초)" for k, n, ms in kinds))
    statuses = db.execute(f"SELECT status, count(*) FROM bot_usage WHERE {since} GROUP BY status"
                          " ORDER BY count(*) DESC", p).fetchall()
    out.append("- 결과: " + ", ".join(f"{s} {n}" for s, n in statuses))
    if total[3]:
        out.append(f"- 토큰: 입력 {total[3]:,}(캐시 {total[4] / total[3]:.0%}), 출력 {total[5]:,}")

    out.append("\n날짜별")
    for d, n, u in db.execute(f"SELECT (at AT TIME ZONE 'Asia/Seoul')::date, count(*), count(DISTINCT user_id)"
                              f" FROM bot_usage WHERE {since} GROUP BY 1 ORDER BY 1", p).fetchall():
        out.append(f"- {d:%m-%d} {n}건, {u}명")
    out.append("\n서버별")
    # 서버 이름은 바뀔 수 있어서 ID로 묶고, 가장 최근 이름을 보여 줌
    for g, n, u in db.execute(
            f"SELECT COALESCE((array_agg(guild_name ORDER BY at DESC))[1], '(DM)'), count(*), count(DISTINCT user_id)"
            f" FROM bot_usage WHERE {since} GROUP BY guild_id ORDER BY 2 DESC", p).fetchall():
        out.append(f"- {g}: {n}건, {u}명")
    out.append("\n사용자별(상위 10)")
    for name, n, last in db.execute(
            f"SELECT (array_agg(user_name ORDER BY at DESC))[1], count(*), max(at) FROM bot_usage WHERE {since}"
            " GROUP BY user_id ORDER BY count(*) DESC LIMIT 10", p).fetchall():
        out.append(f"- {name}: {n}건 (마지막 {last.astimezone(tz):%m-%d %H:%M})")
    tools = db.execute(f"SELECT t, count(*) FROM bot_usage, unnest(tools) t WHERE {since}"
                       " GROUP BY t ORDER BY count(*) DESC", p).fetchall()
    if tools:
        out.append("\n도구별 호출")
        out.append(", ".join(f"{t} {n}" for t, n in tools))
    if recent:
        out.append(f"\n최근 {recent}건")
        for r in db.execute("SELECT at, kind, guild_name, user_name, status, ms, input FROM bot_usage"
                            " ORDER BY id DESC LIMIT %s", (recent,)).fetchall():
            text = r[6].replace("\n", " ")
            text = text if len(text) <= 60 else text[:59] + "…"
            out.append(f"- {r[0].astimezone(tz):%m-%d %H:%M} {KIND_KO.get(r[1], r[1])} [{r[2] or 'DM'}] {r[3]}"
                       f" {r[4]} {r[5] / 1000:.1f}초: {text}")
    return "\n".join(out)
