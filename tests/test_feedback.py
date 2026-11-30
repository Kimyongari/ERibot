"""/개선사항: 저장, 하루 한도 집계, 개발자 DM 문구, `erbot feedback` 출력."""

import asyncio
from types import SimpleNamespace

from erbot.discord_bot.feedback import MAX_LEN, Feedback, FeedbackBox, owner_message, report


def _f(user_id: int = 1, text: str = "전적 카드에 10판 보기 옵션") -> Feedback:
    return Feedback(user_id, "alice", 10, "다락방", 100, text)


def test_save_count_and_report(conn):
    box = FeedbackBox(conn)
    assert "받은 개선사항이 없습니다" in report(conn)
    fid = box.save(_f())
    box.save(_f(text="x" * (MAX_LEN + 50)))
    box.save(_f(user_id=2))
    assert box.today_count(1) == 2 and box.today_count(2) == 1 and box.today_count(3) == 0
    conn.execute("UPDATE bot_feedback SET at = now() - interval '2 days' WHERE user_id = 2")
    assert box.today_count(2) == 0          # 어제 보낸 건 오늘 한도에 안 셈
    box.mark_notified(fid)
    text = report(conn)
    assert "전체 3건, 보낸 사람 2명" in text
    assert f"#{fid} " in text and "전적 카드에 10판 보기 옵션" in text
    assert text.count("(DM 못 보냄)") == 2   # 알림이 간 1건만 표시 없음
    long = conn.execute("SELECT length(text) FROM bot_feedback ORDER BY id DESC LIMIT 1 OFFSET 1").fetchone()[0]
    assert long == MAX_LEN


def test_no_db_and_owner_message():
    box = FeedbackBox(None)
    assert box.save(_f()) is None and box.today_count(1) == 0
    box.mark_notified(1)
    msg = owner_message(7, Feedback(1, "bob", None, None, None, "다크 모드"))
    assert msg.startswith("📮 개선사항 #7") and "bob (서버: DM)" in msg and msg.endswith("다크 모드")


def test_notify_owner_handles_failure(conn):
    from erbot.discord_bot.bot import ErBot

    sent = []

    class Owner:
        async def send(self, text):
            sent.append(text)

    bot = ErBot.__new__(ErBot)

    async def info_ok():
        return SimpleNamespace(team=None, owner=Owner())

    async def info_fail():
        raise RuntimeError("no network")

    bot.application_info = info_ok
    assert asyncio.run(bot.notify_owner("hi")) is True and sent == ["hi"]
    bot.application_info = info_fail
    assert asyncio.run(bot.notify_owner("hi")) is False
