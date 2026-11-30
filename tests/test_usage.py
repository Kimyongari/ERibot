"""봇 사용 기록: 저장, 집계 출력, 오래된 기록 정리, 에이전트 답변과 함께 남는지."""

import asyncio
from types import SimpleNamespace

from erbot.agent.agent import AgentAnswer
from erbot.discord_bot.usage import UsageEvent, UsageLog, report


def test_record_and_report(conn):
    log = UsageLog(conn)
    log.record(UsageEvent("ask", 1, "alice", 10, "투기장", 100, "루치아 승률", tools=["meta__get_character_stats"],
                          prompt_tokens=1000, cached_tokens=900, completion_tokens=100, ms=2500))
    log.record(UsageEvent("record", 2, "bob", 10, "투기장", 100, "닉네임", status="not_found", ms=300))
    log.record(UsageEvent("dm", 1, "alice", input="긴 질문 " * 40))
    conn.execute("UPDATE bot_usage SET at = now() - interval '1 hour'")
    log.record(UsageEvent("ask", 3, "carol", 10, "다락방", 100, "이름 바뀐 뒤"))   # 같은 서버, 새 이름
    text = report(conn, days=7, recent=5)
    assert "전체 4건, 사용자 3명, 서버 1곳" in text
    assert "/대화 2건" in text and "/전적 1건" in text and "not_found 1" in text
    assert "캐시 90%" in text and "meta__get_character_stats 1" in text
    assert "- 다락방: 3건, 3명" in text and "투기장:" not in text and "- (DM): 1건, 1명" in text
    assert "- alice: 2건" in text and "…" in text


def test_prune_and_empty(conn):
    log = UsageLog(conn)
    log.record(UsageEvent("ask", 1, input="old"))
    conn.execute("UPDATE bot_usage SET at = now() - interval '100 days'")
    log.record(UsageEvent("ask", 1, input="new"))
    assert log.prune(90) == 1
    assert conn.execute("SELECT input FROM bot_usage").fetchall()[0][0] == "new"
    conn.execute("DELETE FROM bot_usage")
    assert "기록이 없습니다" in report(conn)
    UsageLog(None).record(UsageEvent("ask", 1))   # DB가 없어도 조용히 넘어감


def test_bot_ask_records_usage(conn):
    from erbot.discord_bot.bot import ErBot

    class FakeAgent:
        async def answer(self, question, history):
            return AgentAnswer(text="답", tools_used=["records__get_player_summary"], prompt_tokens=50,
                               completion_tokens=5, cached_tokens=40)

    async def run():
        bot = ErBot(SimpleNamespace(conn=conn, agent=FakeAgent()))
        first = await bot.ask(("c", 1), UsageEvent("mention", 1, "alice", input="용가링가 전적"))
        second = await bot.ask(("c", 1), UsageEvent("mention", 1, "alice", input="또"))   # 쿨다운
        await bot.close()
        return first, second

    first, second = asyncio.run(run())
    assert first == "답" and "천천히" in second
    rows = conn.execute("SELECT status, tools, prompt_tokens, cached_tokens FROM bot_usage ORDER BY id").fetchall()
    assert [r[0] for r in rows] == ["ok", "cooldown"]
    assert rows[0][1] == ["records__get_player_summary"] and rows[0][2] == 50 and rows[0][3] == 40


def test_announcement_gets_version_tag():
    from erbot import __version__
    from erbot.discord_bot.announce import with_version

    text = with_version("📢 에리봇 업데이트 소식이에요!\n- 내용")
    assert text.splitlines()[0] == f"📢 에리봇 업데이트 소식이에요! (에리봇 v{__version__})"
    assert with_version(text) == text                       # 이미 있으면 다시 붙이지 않음
