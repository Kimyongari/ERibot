"""메타 통계 MCP 서버: 실험체 성적, 빌드, 순위.

단독 실행: python -m erbot.meta.server   (stdio)
에리봇이 모은 랭크 스쿼드 경기 표본(요약표)으로 답합니다. API는 부르지 않습니다.
"""

from functools import cache
from typing import Literal

from mcp.server.mcpserver import MCPServer

from erbot.common.db import Database, DatabaseUnavailable, connect
from erbot.config import get_settings
from erbot.meta.stats import MetaStats

mcp = MCPServer(
    "erbot-meta",
    instructions=(
        "이터널 리턴 랭크 스쿼드 경기 표본으로 만든 전체 통계(실험체 승률·픽률·평균 순위, 첫템·최종 장비·증강 채택률,"
        " 실험체 순위)를 조회합니다. 결과 끝의 표본 크기와 기간을 답에 꼭 밝히세요."
    ),
)
Version = str | None


@cache
def _db() -> Database:
    return connect(get_settings().graph_db_url)


def _stats() -> MetaStats:
    return MetaStats(_db())


def _guard(fn, *args, **kwargs) -> str:
    try:
        return fn(*args, **kwargs)
    except DatabaseUnavailable as exc:
        return f"통계 DB에 연결하지 못했습니다({exc})."


@mcp.tool()
def get_character_stats(name: str, version: Version = None, min_rp: int | None = None) -> str:
    """실험체 하나의 전체 성적: 판수, 승률, TOP3, 평균 순위, 평균 TK·딜, 평균 RP 변화, 픽률, 승률·픽 순위,
    무기군별 성적, 직전 패치와 비교. '이번 시즌 루치아 어때?', '피오라 요즘 승률 어때?'에 씁니다.
    version: 비우면 최신 패치(패치 날 이후), 'season'이면 이번 시즌 전체, '13.0'처럼 특정 패치.
    min_rp: 그 RP 이상 플레이어만(예: 6000)."""
    return _guard(_stats().character_stats, name, version, min_rp)


@mcp.tool()
def get_character_builds(name: str, kind: Literal["first", "final", "trait"] = "first", slot: str | None = "무기",
                         version: Version = None, min_rp: int | None = None, weapon: str | None = None,
                         limit: int = 8) -> str:
    """실험체의 빌드 채택률과 그때 성적. kind: first(칸별로 처음 낀 에픽 이상 장비 = '첫템'),
    final(최종 장비), trait(핵심 증강). slot: 무기/옷/머리/팔/다리 또는 '전체'(칸마다 상위 3개).
    '루치아 첫템 보통 뭐 가?' -> kind='first', slot='무기'. weapon으로 무기군(예: 저격총)을 좁힐 수 있습니다."""
    return _guard(_stats().builds, name, kind, slot, version, min_rp, weapon, max(1, min(limit, 15)))


@mcp.tool()
def get_meta_ranking(sort: Literal["win", "pick", "top3", "rank", "rp"] = "win", weapon: str | None = None,
                     version: Version = None, min_rp: int | None = None, by_weapon: bool = True,
                     min_games: int = 30, limit: int = 15) -> str:
    """실험체(기본: 실험체+무기군 조합) 순위. sort: win(승률), pick(픽), top3, rank(평균 순위), rp(평균 RP 변화).
    '요즘 승률 높은 실험체?', '투척 중에 뭐가 좋아?'(weapon='투척'), '고RP 메타'(min_rp=6000)에 씁니다."""
    return _guard(_stats().ranking, sort, weapon, version, min_rp, by_weapon, max(5, min_games),
                  max(3, min(limit, 30)))


if __name__ == "__main__":
    mcp.run()
