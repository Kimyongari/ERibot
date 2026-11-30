"""/개선사항: 저장, 하루 한도 집계, `erbot feedback` 출력. 개발자에게 DM은 보내지 않음."""

from erbot.discord_bot.feedback import MAX_LEN, Feedback, FeedbackBox, report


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
    text = report(conn)
    assert "전체 3건, 보낸 사람 2명" in text
    assert f"#{fid} " in text and "전적 카드에 10판 보기 옵션" in text
    long = conn.execute("SELECT length(text) FROM bot_feedback ORDER BY id DESC LIMIT 1 OFFSET 1").fetchone()[0]
    assert long == MAX_LEN


def test_no_db():
    box = FeedbackBox(None)
    assert box.save(_f()) is None and box.today_count(1) == 0


def test_command_sends_no_dm():
    import inspect

    from erbot.discord_bot import bot, commands, feedback

    for mod in (bot, commands, feedback):
        src = inspect.getsource(mod)
        assert "notify_owner" not in src and "application_info" not in src
