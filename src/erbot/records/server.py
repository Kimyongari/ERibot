"""전적 MCP 서버.

단독 실행: python -m erbot.records.server   (stdio)
ER Open API 개인 키 한도(초당 1회)를 다른 프로세스와 파일 잠금으로 나눠 씁니다.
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
from erbot.records.service import API_DOWN, PlayerNotFound, RecordsService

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
        return f"'{nickname}' 닉네임을 찾지 못했습니다. 게임 안 표기와 똑같은지 확인해 달라고 안내하세요."
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


@mcp.tool()
async def get_recent_matches(nickname: str, count: int = 20) -> str:
    """닉네임의 모드 무관 최근 경기(최대 20판) 요약과 목록(실험체, TK/K/A, 딜, RP, 경기 번호)."""
    try:
        return views.render_report(await _service().report(nickname, count))
    except PlayerNotFound:
        return f"'{nickname}' 닉네임을 찾지 못했습니다. 게임 안 표기와 똑같은지 확인해 달라고 안내하세요."
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


Mode = Literal["랭크", "일반", "코발트"]
DIAGNOSIS_GAMES = 100   # 진단은 판수가 많을수록 뚜렷한 차이를 가려내기 쉬움
DIAGNOSIS_PAGES = 20    # 다른 모드를 섞어 해도 100판을 채우도록 최대 200판까지 훑음(API 20번)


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
        return f"'{nickname}' 닉네임을 찾지 못했습니다. 게임 안 표기와 똑같은지 확인해 달라고 안내하세요."
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


@mcp.tool()
async def get_ranked_matches(nickname: str, count: int = 20) -> str:
    """닉네임의 이번 시즌 최근 랭크 경기(최대 20판): 시즌 요약, 평균 순위·TOP3·TK·딜·RP 합계, 순위 흐름,
    많이 한 실험체, 칸별 첫 장비, 경기 목록(경기 번호 포함). 'OO 최근 전적'."""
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
async def analyze_player_style(nickname: str, mode: Mode = "랭크") -> str:
    """닉네임의 이번 시즌 최근 경기(최대 100판) 플레이 진단: 최근 흐름, 실험체별 성적과 궁합, 주 실험체 빌드를
    같은 점수대 정석·성적 1위와 비교, 킬 관여율, 등수 영향이 큰 요인별 내 위치(강점·먼저 고칠 것), 탈락 시점,
    죽는 패턴, RP 구조. 'OO 분석해줘', 'OO 객관적 평가', 'OO 뭐가 부족해?'. mode는 일반·코발트를 요청할 때만
    (코발트는 승률 기준 성향 분석)."""
    from erbot.records.diagnosis import diagnose
    from erbot.records.style import analyze_style

    try:
        service = _service()
        if mode == "코발트":
            report = await service.mode_report(nickname, mode, 20)
        else:
            report = await service.mode_report(nickname, mode, DIAGNOSIS_GAMES, max_pages=DIAGNOSIS_PAGES)
        db = _mode_db(mode)
        text = diagnose(db, report, mode) if mode != "코발트" else None
        return text or analyze_style(db, report, mode)
    except PlayerNotFound:
        return f"'{nickname}' 닉네임을 찾지 못했습니다. 게임 안 표기와 똑같은지 확인해 달라고 안내하세요."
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
