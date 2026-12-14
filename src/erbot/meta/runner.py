"""봇의 메타 수집 순환: 5분 간격으로 랭크·일반·코발트를 번갈아 조금씩(BATCH판) 모읍니다.

- 모드마다 하루 한도(설정, 기본 랭크 15,000판·일반·코발트 5,000판)를 채우면 그날은 그 모드를 건너뜁니다.
  세 모드를 합쳐 하루 약 16시간 수집하고, 나머지 시간은 사용자 조회에 API를 남깁니다.
- 일반·코발트는 각자 스키마(erbot_normal, erbot_cobalt)에 저장해 랭크 표본과 섞이지 않습니다.
- 요약표 다시 계산은 공용 DB에 부담이 커서(패치 하나에 수십 초~수 분) 모드마다 REFRESH_SECONDS에 한 번,
  또는 그날 한도를 채웠을 때 한 번만 합니다. 그 사이 모은 패치는 pending에 모아 둡니다.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field

from erbot.common.db import COBALT_SCHEMA, NORMAL_SCHEMA, Database, connect_normal
from erbot.common.er_api import ErApiClient
from erbot.meta.collector import COBALT, MODE_KO, NORMAL, RANKED, CollectReport, Frontier, MetaCollector
from erbot.meta.rollup import prune_old_games, refresh_summaries

log = logging.getLogger(__name__)
BATCH = 100
MAX_CALLS = 300      # 모드 하나가 한 번에 쓰는 API 호출 상한(코발트처럼 드문 모드가 순환을 오래 붙잡지 않게)
REFRESH_SECONDS = 3600
MODE_SCHEMA = {NORMAL: NORMAL_SCHEMA, COBALT: COBALT_SCHEMA}


@dataclass
class ModeState:
    mode: int
    daily: int
    db: Database | None = None
    frontier: Frontier = field(default_factory=Frontier)
    pending: set[str] = field(default_factory=set)
    refreshed_at: float | None = None


class MetaRunner:
    def __init__(self, api: ErApiClient, ranked_db: Database, url: str | None, *, daily: dict[int, int],
                 keep_patches: int, batch: int = BATCH, refresh_seconds: float = REFRESH_SECONDS,
                 connect=connect_normal, clock=time.monotonic, pause: float = 0.4, max_calls: int = MAX_CALLS) -> None:
        self.api, self.url, self.connect, self.clock = api, url, connect, clock
        self.keep_patches, self.batch, self.refresh_seconds, self.pause = keep_patches, batch, refresh_seconds, pause
        self.max_calls = max_calls
        self.states = [ModeState(m, n, ranked_db if m == RANKED else None)
                       for m, n in daily.items() if n > 0]

    async def step(self) -> list[CollectReport]:
        """모드마다 한 묶음씩. 한 모드가 실패해도 나머지는 이어 갑니다."""
        reports = []
        for st in self.states:
            try:
                reports.append(await self._one(st))
            except Exception:
                log.exception("%s 수집 실패", MODE_KO.get(st.mode, st.mode))
        return reports

    async def _one(self, st: ModeState) -> CollectReport:
        if st.db is None:
            st.db = await asyncio.to_thread(self.connect, self.url, schema=MODE_SCHEMA[st.mode])
        report = await MetaCollector(self.api, st.db, daily_games=st.daily, frontier=st.frontier, mode=st.mode,
                                     pause=self.pause).run(self.batch, self.max_calls)
        st.pending |= report.patches
        due = st.refreshed_at is None or self.clock() - st.refreshed_at >= self.refresh_seconds
        if st.pending and (due or report.status == "budget"):
            await asyncio.to_thread(refresh_summaries, st.db, sorted(st.pending))
            await asyncio.to_thread(prune_old_games, st.db, self.keep_patches)
            st.pending.clear()
            st.refreshed_at = self.clock()
        if report.games:
            log.info(report.summary())
        return report
