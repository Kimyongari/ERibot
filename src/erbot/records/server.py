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
    """닉네임의 현재 시즌 랭크 스쿼드 요약: RP, 순위, 판수, 승률, TOP3 비율, 평균 순위, 많이 한 실험체.
    닉네임은 대소문자와 띄어쓰기까지 게임 안 표기 그대로 넣어야 합니다."""
    try:
        return views.render_summary(await _service().summary(nickname))
    except PlayerNotFound:
        return f"'{nickname}' 닉네임을 찾지 못했습니다. 게임 안 표기와 똑같은지 확인해 달라고 안내하세요."
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


@mcp.tool()
async def get_recent_matches(nickname: str, count: int = 20) -> str:
    """닉네임의 이번 시즌 요약 + 최근 경기(최대 20개, 90일) 요약과 목록.
    최근 N게임 평균 순위·승리·TOP3·평균 TK·평균 딜, 순위 흐름, 많이 한 실험체, 경기별 실험체·TK/K/A·딜량·RP 변화."""
    try:
        return views.render_report(await _service().report(nickname, count))
    except PlayerNotFound:
        return f"'{nickname}' 닉네임을 찾지 못했습니다. 게임 안 표기와 똑같은지 확인해 달라고 안내하세요."
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


Mode = Literal["랭크", "일반", "코발트"]


@cache
def _mode_db(mode: str) -> Database:
    """성향 분석 비교 기준을 읽을 표본 스키마. 랭크는 공용, 일반·코발트는 각자 스키마."""
    if mode == "랭크":
        return _service().conn
    return connect_normal(get_settings().graph_db_url, schema=NORMAL_SCHEMA if mode == "일반" else COBALT_SCHEMA)


async def _mode_matches(nickname: str, mode: str, count: int) -> str:
    try:
        return views.render_mode_report(await _service().mode_report(nickname, mode, count), max(1, min(count, 20)))
    except PlayerNotFound:
        return f"'{nickname}' 닉네임을 찾지 못했습니다. 게임 안 표기와 똑같은지 확인해 달라고 안내하세요."
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


@mcp.tool()
async def get_ranked_matches(nickname: str, count: int = 20) -> str:
    """닉네임의 이번 시즌 최근 랭크 경기만 최대 20판: 시즌 랭크 요약(RP·티어·순위) + 최근 랭크 N판 평균 순위·승리·TOP3·
    TK·딜·RP 합계, 순위 흐름, 많이 한 실험체, 칸별 첫 장비, 경기 목록(경기 번호 포함). 최근 경기 목록을 넘겨 가며
    랭크만 골라서, 일반·코발트를 섞어 한 사람도 랭크 판수가 모자라지 않습니다. 'OO 랭크 최근 전적'에 씁니다."""
    return await _mode_matches(nickname, "랭크", count)


@mcp.tool()
async def get_normal_matches(nickname: str, count: int = 20) -> str:
    """닉네임의 이번 시즌 최근 일반 게임만 최대 20판: 평균 순위·승리·TOP3·TK·딜, 순위 흐름, 많이 한 실험체, 경기 목록.
    RP 변화는 없습니다. 사용자가 일반 게임 전적을 물을 때만 씁니다."""
    return await _mode_matches(nickname, "일반", count)


@mcp.tool()
async def get_cobalt_matches(nickname: str, count: int = 20) -> str:
    """닉네임의 이번 시즌 최근 코발트 프로토콜(4인 2팀)만 최대 20판: 승패·승률(기준 50%), 평균 TK·킬·어시·딜,
    많이 한 실험체, 경기 목록. 코발트는 순위 대신 승패로 봅니다. 사용자가 코발트를 물을 때만 씁니다."""
    return await _mode_matches(nickname, "코발트", count)


@mcp.tool()
async def analyze_player_style(nickname: str, mode: Mode = "랭크") -> str:
    """닉네임의 이번 시즌 최근 경기(기본 랭크 20판)로 플레이 성향을 분석합니다. 같은 실험체·무기(랭크는 비슷한 RP)
    평균과 견준 지표와 규칙으로 정한 성향(캐리형/공격형/운영형/안정형/교전 소극형/마무리 아쉬움/고전 중/균형형,
    점수 효율형, 시야, 노출, 파밍), 강점 후보·보완 후보를 돌려줍니다.
    'OO 객관적 평가', 'OO 분석해줘', 'OO 어떤 스타일이야?', 'OO 뭐가 부족해?'에 씁니다.
    mode: 따로 말이 없으면 '랭크'. 사용자가 일반 게임이나 코발트 분석을 요청할 때만 '일반'·'코발트'.
    코발트는 4인 2팀이라 등수 대신 승률로 보고 판당 RP는 보지 않습니다."""
    from erbot.records.style import analyze_style

    try:
        service = _service()
        report = await service.mode_report(nickname, mode, 20)
        return analyze_style(_mode_db(mode), report, mode)
    except PlayerNotFound:
        return f"'{nickname}' 닉네임을 찾지 못했습니다. 게임 안 표기와 똑같은지 확인해 달라고 안내하세요."
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


@mcp.tool()
async def get_game_feedback(game_id: int, nickname: str | None = None) -> str:
    """경기 번호(gameId) 한 판을 닉네임 기준으로 분석할 근거: 순위·RP 변화, TK/K/A/데스·딜·받은 피해·CC,
    야생동물·크레딧·제작, 쓰러진 원인, 같은 판 안 딜 순위·팀 안 비중·우승 팀과 차이,
    같은 실험체·무기·비슷한 RP 평균과의 비교, 첫 장비·핵심 증강이 흔한 선택인지와 그 승률, 최종 장비.
    '68159308 판 피드백해줘', '이 경기 뭐가 문제였어?'에 씁니다. 경기 번호는 get_recent_matches 목록의 '경기 #번호'로도
    알 수 있습니다. nickname이 없으면 경기 개요와 함께 닉네임이 필요하다고 돌려줍니다."""
    try:
        return await _service().game_feedback(game_id, nickname, _mode_db)
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN


if __name__ == "__main__":
    mcp.run()
