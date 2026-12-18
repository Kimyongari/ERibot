"""봇의 메타 수집 순환: 5분 간격으로 랭크·일반·코발트를 번갈아 조금씩(BATCH판) 모읍니다.

- 모드마다 하루 한도(설정, 기본 랭크 30,000판·일반·코발트 10,000판)를 채우면 그날은 그 모드를 건너뜁니다.
  API 한도가 초당 10회로 오른 뒤(2026-11-26) 호출 간격을 0.2초로 줄였습니다.
  수집기는 호출 사이 0.1초를 더 쉬어 나머지는 사용자 조회에 남깁니다.
- 새 경기가 잘 안 나오면 쉽니다. 한 묶음에서 새 경기 1판에 호출이 SPARSE_CALLS번 넘게 들면(그날 치를 거의 다 모은 상태)
  그 모드는 REST_SECONDS 동안 건너뜁니다. 호출만 쓰고 얻는 게 없는 일을 막습니다.
- 일반·코발트는 각자 스키마(erbot_normal, erbot_cobalt)에 저장해 랭크 표본과 섞이지 않습니다.
- 요약표 다시 계산은 공용 DB에 부담이 커서(패치 하나에 수십 초~수 분) 모드마다 REFRESH_SECONDS에 한 번,
  또는 그날 한도를 채웠을 때 한 번만 합니다. 그 사이 모은 패치는 pending에 모아 둡니다.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field

from erbot.common.db import COBALT_SCHEMA, NORMAL_SCHEMA, Database, connect, connect_normal
from erbot.common.er_api import ErApiClient
from erbot.meta.collector import COBALT, MODE_KO, NORMAL, RANKED, CollectReport, Frontier, MetaCollector
from erbot.meta.rollup import prune_old_games, refresh_summaries

log = logging.getLogger(__name__)
BATCH = 300
MAX_CALLS = 1200     # 모드 하나가 한 번에 쓰는 API 호출 상한(코발트처럼 드문 모드가 순환을 오래 붙잡지 않게)
REFRESH_SECONDS = 3600
SPARSE_CALLS = 5     # 새 경기 1판에 이보다 많은 호출이 들면 '거의 다 모음'으로 봄(평소 1.5~2.5번)
SPARSE_MIN_CALLS = 100   # 이만큼은 불러 본 뒤에 판단
REST_SECONDS = 900
MODE_SCHEMA = {NORMAL: NORMAL_SCHEMA, COBALT: COBALT_SCHEMA}


@dataclass
class ModeState:
    mode: int
    daily: int
    db: Database | None = None
    frontier: Frontier = field(default_factory=Frontier)
    pending: set[str] = field(default_factory=set)
    refreshed_at: float | None = None
    rest_until: float = 0.0     # 새 경기가 드물어 쉬는 중이면 다시 시작할 시각(clock 기준)


class MetaRunner:
    def __init__(self, api: ErApiClient, ranked_db: Database | None, url: str | None, *, daily: dict[int, int],
                 keep_patches: int, batch: int = BATCH, refresh_seconds: float = REFRESH_SECONDS,
                 connect=connect_normal, connect_ranked=connect, clock=time.monotonic, pause: float = 0.1,
                 max_calls: int = MAX_CALLS, rest_seconds: int = REST_SECONDS) -> None:
        """ranked_db가 None이면 랭크도 다른 모드처럼 이 순환만 쓰는 연결을 엽니다. 봇은 그렇게 씁니다: 답변이 쓰는
        연결을 같이 쓰면 몇 분짜리 요약 재계산 질의가 도는 동안 답변의 DB 조회가 연결 잠금을 기다려 봇 전체가
        멈춥니다(v0.7.0에서 답이 1~5분 걸린 원인)."""
        self.api, self.url, self.connect, self.clock = api, url, connect, clock
        self.connect_ranked = connect_ranked
        self.keep_patches, self.batch, self.refresh_seconds, self.pause = keep_patches, batch, refresh_seconds, pause
        self.max_calls, self.rest_seconds = max_calls, rest_seconds
        self.states = [ModeState(m, n, ranked_db if m == RANKED else None)
                       for m, n in daily.items() if n > 0]

    async def step(self) -> list[CollectReport]:
        """모드마다 한 묶음씩. 한 모드가 실패해도 나머지는 이어 갑니다."""
        reports = []
        for st in self.states:
            if self.clock() < st.rest_until:
                continue
            try:
                reports.append(await self._one(st))
            except Exception:
                log.exception("%s 수집 실패", MODE_KO.get(st.mode, st.mode))
        return reports

    def _open(self, mode: int) -> Database:
        if mode == RANKED:
            return self.connect_ranked(self.url)
        return self.connect(self.url, schema=MODE_SCHEMA[mode])

    async def _one(self, st: ModeState) -> CollectReport:
        if st.db is None:
            st.db = await asyncio.to_thread(self._open, st.mode)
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
        if (report.status != "budget" and report.calls >= SPARSE_MIN_CALLS
                and report.calls > SPARSE_CALLS * max(report.games, 1)):
            st.rest_until = self.clock() + self.rest_seconds
            log.info("%s 수집: 새 경기가 드묾(호출 %d번에 %d판). %d분 쉼", MODE_KO.get(st.mode, st.mode),
                     report.calls, report.games, self.rest_seconds // 60)
        return report
