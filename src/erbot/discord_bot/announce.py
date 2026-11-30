"""배포 전·후 알림: 봇이 실제로 쓰이는 채널에 짧은 공지를 보냅니다.

게이트웨이에 붙지 않고 REST로 한 번 보내고 끝나서, 봇이 재시작 중이어도 보낼 수 있습니다.
채널을 주지 않으면 최근 N일 사용 기록에서 서버마다 가장 많이 쓴 채널을 고릅니다(사용이 적은 서버는 뺌).
"""

import asyncio

import discord
from discord.http import Route

from erbot.common.db import Database


def busiest_channels(db: Database, days: int = 7, min_uses: int = 5) -> list[tuple[int, str, int]]:
    """[(채널 ID, 서버 이름, 사용 수)] 서버마다 가장 많이 쓴 채널 하나."""
    rows = db.execute(
        "SELECT DISTINCT ON (guild_id) channel_id, guild_name, n FROM ("
        " SELECT guild_id, channel_id, max(guild_name) guild_name, count(*) n FROM bot_usage"
        " WHERE guild_id IS NOT NULL AND channel_id IS NOT NULL AND at > now() - make_interval(days => %s)"
        " GROUP BY guild_id, channel_id) t WHERE n >= %s ORDER BY guild_id, n DESC", (days, min_uses)).fetchall()
    return [(r[0], r[1], r[2]) for r in rows]


def with_version(text: str) -> str:
    """공지에 버전 표기: 첫 줄 끝에 '(에리봇 v0.3)'. 이미 그 버전이 적혀 있으면 그대로."""
    from erbot import __version__

    tag = f"v{__version__}"
    if tag in text:
        return text
    first, _, rest = text.partition("\n")
    return f"{first} (에리봇 {tag})" + (f"\n{rest}" if rest else "")


async def send(token: str, channel_ids: list[int], text: str) -> list[str]:
    http = discord.http.HTTPClient(asyncio.get_running_loop())
    results = []
    try:
        await http.static_login(token)
        for cid in channel_ids:
            try:
                await http.request(Route("POST", "/channels/{channel_id}/messages", channel_id=cid),
                                   json={"content": text, "allowed_mentions": {"parse": []}})
                results.append(f"{cid}: 보냄")
            except discord.HTTPException as exc:
                results.append(f"{cid}: 실패({exc.status})")
    finally:
        await http.close()
    return results
