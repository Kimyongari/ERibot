"""/개선사항: 이용자가 바랐으면 하는 점을 개발자에게 보냅니다.

- 받은 글은 bot_feedback 테이블에 쌓고(`erbot feedback`으로 봄), 봇 주인(디스코드 앱 소유자)에게 DM으로도 알립니다.
- DM이 실패해도(DM 차단 등) 글은 DB에 남으므로 이용자에게는 '전달됐다'고 답합니다.
- 장난 도배를 막으려고 한 사람당 하루(한국 시간) DAILY_LIMIT건까지만 받습니다.
"""

import logging
from dataclasses import dataclass

from erbot.common.db import Database

log = logging.getLogger(__name__)
MAX_LEN = 1000
DAILY_LIMIT = 5


@dataclass
class Feedback:
    user_id: int
    user_name: str | None
    guild_id: int | None
    guild_name: str | None
    channel_id: int | None
    text: str


class FeedbackBox:
    def __init__(self, db: Database | None) -> None:
        self.db = db

    def today_count(self, user_id: int) -> int:
        if self.db is None:
            return 0
        row = self.db.execute(
            "SELECT count(*) FROM bot_feedback WHERE user_id = %s"
            " AND (at AT TIME ZONE 'Asia/Seoul')::date = (now() AT TIME ZONE 'Asia/Seoul')::date",
            (user_id,)).fetchone()
        return row[0]

    def save(self, f: Feedback) -> int | None:
        """저장하고 번호를 돌려줍니다. DB가 없으면 None."""
        if self.db is None:
            return None
        row = self.db.execute(
            "INSERT INTO bot_feedback(user_id, user_name, guild_id, guild_name, channel_id, text)"
            " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (f.user_id, f.user_name, f.guild_id, f.guild_name, f.channel_id, f.text[:MAX_LEN])).fetchone()
        return row[0]

    def mark_notified(self, feedback_id: int) -> None:
        if self.db is not None:
            self.db.execute("UPDATE bot_feedback SET notified = true WHERE id = %s", (feedback_id,))


def owner_message(feedback_id: int | None, f: Feedback) -> str:
    where = f.guild_name or "DM"
    head = f"📮 개선사항 #{feedback_id}" if feedback_id else "📮 개선사항"
    return f"{head}\n보낸 사람: {f.user_name} (서버: {where})\n\n{f.text[:MAX_LEN]}"


def report(db: Database, limit: int = 30, tz=None) -> str:
    """`erbot feedback` 출력: 최근 받은 개선사항."""
    rows = db.execute("SELECT id, at, user_name, guild_name, text, notified FROM bot_feedback"
                      " ORDER BY id DESC LIMIT %s", (limit,)).fetchall()
    if not rows:
        return "받은 개선사항이 없습니다."
    total = db.execute("SELECT count(*), count(DISTINCT user_id) FROM bot_feedback").fetchone()
    out = [f"개선사항 전체 {total[0]}건, 보낸 사람 {total[1]}명 (최근 {len(rows)}건, 시각은 한국 시간)"]
    for fid, at, name, guild, text, notified in rows:
        dm = "" if notified else " (DM 못 보냄)"
        out.append(f"\n#{fid} {at.astimezone(tz):%m-%d %H:%M} {name} [{guild or 'DM'}]{dm}\n{text}")
    return "\n".join(out)
