"""전적 MCP 서버.

단독 실행: python -m erbot.records.server   (stdio)
ER Open API 개인 키 한도(초당 10회)를 다른 프로세스와 파일 잠금으로 나눠 씁니다.
"""

import logging
from functools import cache
from typing import Literal

from mcp.server.mcpserver import MCPServer

from erbot.common.db import COBALT_SCHEMA, NORMAL_SCHEMA, Database, connect, connect_normal
from erbot.common.er_api import ErApiClient, ErApiError
from erbot.common.ratelimit import FileRateLimiter
from erbot.config import get_settings, require
from erbot.records import views
from erbot.records.service import API_DOWN, PlayerNotFound, RecordsService, not_found_text

log = logging.getLogger(__name__)
mcp = MCPServer(
    "erbot-records",
    instructions=("이터널 리턴 유저 전적(현재 시즌 랭크 요약, 최근 경기, 모드별 최근 20판)을 조회하고, 성향을 분석하고,"
                  " 경기 번호 한 판을 분석합니다. 닉네임이 꼭 필요합니다. 따로 말이 없으면 랭크 기준입니다."),
)


@cache
def _service() -> RecordsService:
    settings = get_settings()
    api = ErApiClient(require(settings.er_api_key, "ER_API_KEY"), FileRateLimiter(settings.rate_limit_file))
    return RecordsService(api, connect(settings.graph_db_url))


@mcp.tool()
async def get_player_summary(nickname: str) -> str:
    """닉네임의 이번 시즌 랭크 요약: RP, 티어, 순위, 판수, 승률, TOP3, 평균 순위, 많이 한 실험체.
    닉네임은 게임 안 표기 그대로."""
    try:
        return views.render_summary(await _service().summary(nickname))
    except PlayerNotFound:
        return not_found_text(_service().conn, nickname)
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


@mcp.tool()
async def get_recent_matches(nickname: str, count: int = 20) -> str:
    """닉네임의 모드 무관 최근 경기(최대 20판) 요약과 목록(실험체, TK/K/A, 딜, RP, 경기 번호)."""
    try:
        return views.render_report(await _service().report(nickname, count))
    except PlayerNotFound:
        return not_found_text(_service().conn, nickname)
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


Mode = Literal["랭크", "일반", "코발트"]
View = Literal["리포트", "자료"]
DIAGNOSIS_GAMES = 40


@cache
def _mode_db(mode: str) -> Database:
    """성향 분석 비교 기준을 읽을 표본 스키마. 랭크는 공용, 일반·코발트는 각자 스키마."""
    if mode == "랭크":
        return _service().conn
    return connect_normal(get_settings().graph_db_url, schema=NORMAL_SCHEMA if mode == "일반" else COBALT_SCHEMA)


async def _mode_matches(nickname: str, mode: str, count: int) -> str:
    try:
        count = max(1, min(count, 20))
        return views.render_mode_report(await _service().mode_report(nickname, mode, count), count)
    except PlayerNotFound:
        return not_found_text(_service().conn, nickname)
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


@mcp.tool()
async def get_ranked_matches(nickname: str, count: int = 20) -> str:
    """닉네임의 이번 시즌 최근 랭크 경기(최대 20판): 시즌 요약, 평균 순위·TOP3·TK·딜·RP 합계, 순위 흐름,
    많이 한 실험체(3명까지)의 칸별 첫 장비·최종 장비, 경기 목록(경기 번호 포함). 'OO 최근 전적'."""
    return await _mode_matches(nickname, "랭크", count)


@mcp.tool()
async def get_normal_matches(nickname: str, count: int = 20) -> str:
    """닉네임의 이번 시즌 최근 일반 게임(최대 20판). 일반 게임을 물을 때만."""
    return await _mode_matches(nickname, "일반", count)


@mcp.tool()
async def get_cobalt_matches(nickname: str, count: int = 20) -> str:
    """닉네임의 이번 시즌 최근 코발트 프로토콜(최대 20판): 승패·승률·TK·킬·딜, 경기 목록. 코발트를 물을 때만."""
    return await _mode_matches(nickname, "코발트", count)


@mcp.tool()
async def analyze_player_style(nickname: str, mode: Mode = "랭크", view: View = "리포트",
                               character: str | None = None) -> str:
    """닉네임의 이번 시즌 최근 경기(최대 40판) 플레이 분석. 'OO 분석해줘', 'OO 평가해줘', 'OO 피드백',
    'OO 플레이스타일'.
    내용: RP가 벌리고 새는 곳(생존 점수 + 처치 점수 - 입장료를 같은 점수대 평균과 비교), 플레이스타일, RP와 관련 큰
    요인별 내 위치, RP 올리는 방법, 실험체 궁합, 주 실험체 빌드, 죽는 패턴.
    view: '리포트'(기본)는 완성된 분석 글이라 그대로 전달됩니다. '자료'는 한 부분만 물을 때(약점만, 빌드만, 왜 점수가
    안 오르는지)나 두 사람을 견줄 때 고르고, 필요한 줄만 골라 답합니다.
    character: 빌드 점검을 그 실험체로 합니다(없으면 가장 많이 한 실험체). 'OO 피오라 빌드 괜찮아'처럼 실험체를 짚어
    빌드를 물을 때 view='자료'와 함께 씁니다. 자료의 [실험체 빌드] 절에 내 선택과 같은 점수대 선택·성적,
    내 최종 장비가 나옵니다.
    mode는 일반·코발트를 요청할 때만(코발트는 승률 기준 성향 분석)."""
    from erbot.common import DIRECT_PREFIX
    from erbot.records.diagnosis import diagnose
    from erbot.records.style import analyze_style

    try:
        service = _service()
        report = await service.mode_report(nickname, mode, 20 if mode == "코발트" else DIAGNOSIS_GAMES)
        db = _mode_db(mode)
        result = diagnose(db, report, mode, character) if mode != "코발트" else None
        if result is None:
            return analyze_style(db, report, mode)
        if view == "자료":
            return f"{result.report}\n\n{result.details}"
        return DIRECT_PREFIX + result.report
    except PlayerNotFound:
        return not_found_text(_service().conn, nickname)
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


@mcp.tool()
async def get_game_feedback(game_id: int, nickname: str | None = None) -> str:
    """경기 번호 한 판을 닉네임 기준으로 분석: 순위·RP, TK/K/A/데스·딜·받은 피해, 크레딧·사냥, 쓰러진 원인,
    같은 판 딜 순위·팀 내 비중, 같은 실험체·비슷한 RP 평균과 비교, 첫 장비·주 특성의 흔함과 승률, 최종 장비.
    경기 번호는 최근 경기 목록의 '경기 #번호'. nickname이 없으면 개요와 함께 닉네임이 필요하다고 돌려줌."""
    try:
        return await _service().game_feedback(game_id, nickname, _mode_db)
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


if __name__ == "__main__":
    mcp.run()
