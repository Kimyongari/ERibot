"""GraphRAG MCP 서버: 맞춤 패치 브리핑, 파급 효과, 의미 검색.

단독 실행: python -m erbot.graph.server   (stdio)
지식그래프(PostgreSQL + Apache AGE)와 문서 임베딩(pgvector)을 씁니다. 그래프가 아직 없으면 안내 문구를 돌려줍니다.
"""

import logging
from functools import cache
from typing import Literal

from mcp.server.mcpserver import MCPServer

from erbot.common.db import connect
from erbot.common.er_api import ErApiClient, ErApiError
from erbot.common.ratelimit import FileRateLimiter
from erbot.config import get_settings, require
from erbot.graph.embeddings import Embedder
from erbot.graph.queries import GraphQueries
from erbot.graph.service import GraphService
from erbot.graph.store import GraphStore, GraphUnavailable
from erbot.records.service import API_DOWN, PlayerNotFound, RecordsService

EntityType = Literal["character", "item", "trait", "item_skill", "area", "system"]
UNAVAILABLE = "지식그래프가 아직 준비되지 않았습니다({reason}). 다른 도구(patchnotes__)로 답하세요."

log = logging.getLogger(__name__)
mcp = MCPServer(
    "erbot-graph",
    instructions=(
        "이터널 리턴 패치노트 지식그래프(실험체-스킬-무기군-아이템-재료-고유 효과-특성-패치)로 "
        "내 전적 맞춤 브리핑, 여러 단계 파급 효과, 의미 기반 검색을 합니다."
    ),
)


@cache
def _service() -> GraphService:
    settings = get_settings()
    store = GraphStore(settings.graph_db_url)
    embedder = Embedder(settings.openrouter_key, settings.embedding_model) if settings.openrouter_key else None
    return GraphService(connect(settings.graph_db_url), GraphQueries(store), embedder)


@cache
def _records() -> RecordsService:
    settings = get_settings()
    api = ErApiClient(require(settings.er_api_key, "ER_API_KEY"), FileRateLimiter(settings.rate_limit_file))
    return RecordsService(api, connect(settings.graph_db_url))


def _guard(fn, *args, **kwargs) -> str:
    try:
        return fn(*args, **kwargs)
    except GraphUnavailable as exc:
        return UNAVAILABLE.format(reason=exc)


@mcp.tool()
async def get_my_patch_briefing(nickname: str, version: str | None = None) -> str:
    """닉네임의 최근 20게임(많이 한 실험체, 무기군, 자주 맞춘 장비, 핵심 증강, 플레이한 모드)을 출발점으로
    지식그래프를 따라가 '이번 패치에서 나와 관련 있는 변경'을 영향이 큰 순서로, 왜 관련 있는지 경로와 함께 보여줍니다.
    경로 예: 내 장비 → 재료 하향, 내 무기군 → 무기 스킬 변경. version을 비우면 최신 패치(딸린 핫픽스 포함).
    '이번 패치 나한테 뭐 바뀌었어?', '내 전적 기준 패치 브리핑' 같은 질문에 씁니다. 닉네임이 꼭 필요합니다."""
    try:
        report = await _records().report(nickname, 20)
    except PlayerNotFound:
        return f"'{nickname}' 닉네임을 찾지 못했습니다. 게임 안 표기와 똑같은지 확인해 달라고 안내하세요."
    except ErApiError as exc:
        log.warning("ER API 응답 없음: %s", exc)
        return API_DOWN
    return _guard(_service().briefing, report, version)


@mcp.tool()
def get_patch_impact(version: str | None = None, target: str | None = None) -> str:
    """파급 효과(멀티홉). target이 없으면: 그 패치에서 바뀐 무기 아이템·재료·고유 효과·무기 스킬이
    무기군을 거쳐 어떤 실험체에 간접 영향을 주는지 실험체별로 모아 보여줍니다(직접 조정과 구분).
    target(아이템·재료·고유 효과·무기군·실험체 이름)을 주면: 그 대상이 바뀔 때 영향이 퍼지는 범위
    (상위 완성 장비, 같은 효과 아이템, 그 무기군을 쓰는 실험체)와 최근 변경을 보여줍니다.
    '이번 아이템 너프로 간접 영향 받는 실험체는?', '이 재료 바뀌면 어떤 템이 달라져?'에 씁니다. version 기본은 최신."""
    if target:
        return _guard(_service().target_impact, target, version)
    return _guard(_service().patch_impact, version)


@mcp.tool()
def search_patch_semantics(query: str, since_version: str | None = None, entity_type: EntityType | None = None,
                           direction: Literal["buff", "nerf"] | None = None, include_modes: bool = False,
                           limit: int = 8) -> str:
    """뜻으로 찾는 하이브리드 검색: 개발자 코멘트와 변경 줄을 벡터(의미)+키워드로 찾고, 찾은 대상에서 그래프로
    같은 패치의 연결 대상 변경과 이전·이후 변경까지 붙입니다. 이름을 모르는 서술형 질문에 씁니다.
    예) '교전 능력을 보완하려고 상향된 실험체', '탱커 너프 흐름', '생존력 줄인 조정'.
    since_version으로 기간을, direction(buff/nerf)으로 상향·하향만 고를 수 있습니다.
    '최근'이면 since_version을 주세요."""
    return _guard(_service().semantic_search, query, since_version, entity_type, direction, include_modes, limit)


# --- 평가 전용(일반 RAG 비교군). 운영 에이전트에는 보이지 않습니다(agent.EVAL_ONLY_TOOLS) ---------------
@mcp.tool()
def search_patch_text(query: str, limit: int = 8) -> str:
    """패치노트 문서(대상×패치 단위, 개발자 코멘트+변경 줄)를 BM25 키워드 + 벡터(의미) 하이브리드로 찾아
    관련도 순으로 보여 줍니다. 패치노트에 관한 모든 질문에 씁니다."""
    return _guard(_service().text_search, query, "hybrid", limit)


@mcp.tool()
def search_patch_vector(query: str, limit: int = 8) -> str:
    """패치노트 문서(대상×패치 단위, 개발자 코멘트+변경 줄)를 벡터(의미) 검색으로 찾아 관련도 순으로 보여 줍니다.
    패치노트에 관한 모든 질문에 씁니다."""
    return _guard(_service().text_search, query, "vector", limit)


if __name__ == "__main__":
    mcp.run()
