"""수집 한 번 = 경기 모으기 -> 요약표 갱신 -> 오래된 경기 정리. 봇의 주기 작업과 CLI가 함께 씁니다."""

import asyncio
import logging

from erbot.common.db import Database
from erbot.common.er_api import ErApiClient
from erbot.meta.collector import RANKED, CollectReport, Frontier, MetaCollector
from erbot.meta.rollup import prune_old_games, refresh_summaries

log = logging.getLogger(__name__)


async def collect_once(api: ErApiClient, db: Database, *, max_games: int, daily_games: int,
                       keep_patches: int, frontier: Frontier | None = None, mode: int = RANKED) -> CollectReport:
    """frontier를 넘기면 실행 사이에 출발점을 이어 씁니다(봇은 하나를 계속 들고 있음).
    mode=NORMAL이면 db는 일반 게임 스키마 연결(connect_normal)이어야 합니다."""
    report = await MetaCollector(api, db, daily_games=daily_games, frontier=frontier, mode=mode).run(max_games)
    if report.games:
        # 요약 계산은 SQL 몇 개지만 수십 초 걸릴 수 있어 이벤트 루프를 막지 않게 스레드에서
        await asyncio.to_thread(refresh_summaries, db, sorted(report.patches))
        await asyncio.to_thread(prune_old_games, db, keep_patches)
    log.info(report.summary())
    return report
