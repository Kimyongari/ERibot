"""메타 통계 MCP 서버: 실험체 성적, 빌드, 순위.

단독 실행: python -m erbot.meta.server   (stdio)
에리봇이 모은 랭크 스쿼드 경기 표본(요약표)으로 답합니다. API는 부르지 않습니다.
mode='일반'이면 따로 모은 일반 스쿼드 표본(erbot_normal 스키마)으로 답합니다.
"""

from functools import cache
from typing import Literal

from mcp.server.mcpserver import MCPServer

from erbot.common.db import COBALT_SCHEMA, Database, DatabaseUnavailable, connect, connect_normal
from erbot.config import get_settings
from erbot.meta.stats import MetaStats

mcp = MCPServer(
    "erbot-meta",
    instructions=(
        "이터널 리턴 랭크 스쿼드 경기 표본으로 만든 전체 통계(실험체 승률·픽률·평균 순위, 첫템·최종 장비·증강 채택률,"
        " 실험체 순위)를 조회합니다. 결과 끝의 표본 크기와 기간을 답에 꼭 밝히세요."
        " 랭크는 따로 정하지 않으면 다이아몬드 이상(dak.gg 기본값) 기준이고, tier='전체'면 모든 점수대입니다."
        " 티어 경계·컷 점수는 get_tier_cutoffs."
        " mode='일반'·'코발트'면 일반 게임·코발트 프로토콜 표본(RP·티어 구분 없음)으로 봅니다."
    ),
)
Version = str | None
Mode = Literal["랭크", "일반", "코발트"]
MODE_DOC = ("공통 인자: version(비우면 최신 패치, 'season' 이번 시즌, '13.2' 특정 패치), tier('다이아몬드' 그 티어만,"
            " '다이아몬드 이상', '골드 이하', '전체' 모든 점수대. 비우면 다이아몬드 이상), min_rp(그 RP 이상),"
            " mode('랭크' 기본, 그 모드를 물을 때만 '일반'·'코발트').")


@cache
def _db() -> Database:
    return connect(get_settings().graph_db_url)


@cache
def _normal_db() -> Database:
    return connect_normal(get_settings().graph_db_url)


@cache
def _cobalt_db() -> Database:
    return connect_normal(get_settings().graph_db_url, schema=COBALT_SCHEMA)


def _stats(mode: str = "랭크") -> MetaStats:
    if mode == "일반":
        return MetaStats(_normal_db(), "일반")
    if mode == "코발트":
        return MetaStats(_cobalt_db(), "코발트")
    return MetaStats(_db())


def _guard(fn, *args, **kwargs) -> str:
    try:
        return fn(*args, **kwargs)
    except DatabaseUnavailable as exc:
        return f"통계 DB에 연결하지 못했습니다({exc})."


FALLBACK_NOTE = ("랭크 게임 기록이 0판이라 일반 게임 기준으로 보여 줍니다{extra}."
                 " 답의 첫 문장에서 랭크 기록이 없어 일반 게임 기준이라고 밝히세요."
                 " 지금은 랭크로 다시 물어도 볼 수 있는 기록이 없으니 '랭크로 물어봐 달라'고 안내하지 말고,"
                 " 필요하면 '랭크 경기가 쌓이면 랭크 기준으로 볼 수 있다'고만 하세요.\n")


def _ranked_or_normal(mode: str, name: str, version, min_rp, tier, run) -> str:
    """기본은 랭크. 랭크에 그 실험체가 0판이면 일반 게임으로 바꿔 보여 줌. run(stats, version, min_rp, tier) -> str."""
    if mode != "랭크":
        stats = _stats(mode)
        return run(stats, stats.pick_version(name, version), min_rp, tier)
    ranked = _stats("랭크")
    ranked_version = ranked.pick_version(name, version)
    scope = ranked.scope(ranked_version, min_rp, tier)
    if isinstance(scope, str) and ranked.patches():   # 티어·버전 조건이 틀림: 랭크 쪽 안내를 그대로
        return run(ranked, ranked_version, min_rp, tier)
    if not ranked.games_for(name, ranked_version, min_rp, tier):   # 0판(또는 랭크 표본 자체가 없음)
        try:
            normal = _stats("일반")
            normal_version = normal.pick_version(name, version)
            if normal.games_for(name, normal_version):
                extra = "(일반 게임은 점수대로 나눌 수 없어 모든 판 기준)" if (tier or min_rp) else ""
                return FALLBACK_NOTE.format(extra=extra) + run(normal, normal_version, None, None)
        except DatabaseUnavailable:
            pass
    return run(ranked, ranked_version, min_rp, tier)


def _doc(fn):
    fn.__doc__ = (fn.__doc__ or "") + "\n    " + MODE_DOC
    return fn


@mcp.tool()
@_doc
def get_character_stats(name: str, version: Version = None, min_rp: int | None = None,
                        tier: str | None = None, mode: Mode = "랭크") -> str:
    """실험체 하나의 성적: 판수, 승률, TOP3, 평균 순위, 평균 TK·딜·RP 변화, 픽률, 승률·픽 순위, 역할군 안 순위,
    무기군별 성적, 직전 패치와 비교. '피오라 요즘 어때?', '다이아 루치아 승률'(tier='다이아몬드')."""
    return _guard(_ranked_or_normal, mode, name, version, min_rp, tier,
                  lambda st, v, rp, t: st.character_stats(name, v, rp, t))


@mcp.tool()
@_doc
def get_character_builds(name: str, kind: Literal["first", "final", "trait", "sub"] = "first",
                         slot: str | None = "무기",
                         version: Version = None, min_rp: int | None = None, weapon: str | None = None,
                         limit: int = 8, tier: str | None = None, mode: Mode = "랭크",
                         material: str | None = None) -> str:
    """실험체 빌드 채택률과 성적. kind: first(칸별 처음 낀 영웅 이상 = 첫템), final(최종 전설 이상 장비),
    trait(주 특성: 와류·증폭 드론 등), sub(부특성: 서큘러 시스템·철갑탄 등, 묶음별 2개).
    slot: 무기/옷/머리/팔/다리/'전체'(first·final만). weapon으로 무기군을 좁힘.
    material: 그 재료가 들어간 완성 장비만 추림('혈템'(= VF 혈액 샘플)·'운석'·'미스릴'·'포스 코어'·'생명의 나무').
    최종 장비 줄에는 어느 후반 재료가 들어가는지 적혀 있습니다([후반 재료 장비: 혈템 ...]).
    '루치아 첫템' -> kind='first', slot='무기'. '이바 혈무기' -> material='혈템', slot='무기'.
    '피오라 혈장비(혈템) 뭐가 좋아' -> material='혈템', slot='전체'."""
    return _guard(_ranked_or_normal, mode, name, version, min_rp, tier,
                  lambda st, v, rp, t: st.builds(name, kind, slot, v, rp, weapon, max(1, min(limit, 15)), t,
                                                 material))


@mcp.tool()
@_doc
def get_meta_ranking(sort: Literal["win", "pick", "top3", "rank", "rp"] = "win", weapon: str | None = None,
                     version: Version = None, min_rp: int | None = None, by_weapon: bool = True,
                     min_games: int = 100, limit: int = 15, tier: str | None = None, mode: Mode = "랭크",
                     order: Literal["high", "low"] = "high", role: str | None = None) -> str:
    """실험체(기본: 실험체+무기군) 순위. sort: win 승률, pick 픽, top3, rank 평균 순위, rp 평균 RP 변화.
    order='low'면 아래부터('승률 낮은 실험체'). weapon='투척'처럼 무기군만, '요즘 많이 하는 실험체'는 sort='pick',
    by_weapon=False. role로 그 역할군만('서포터 중 승률 높은').
    role: 탱커/전사(브루저)/암살자/스킬 딜러/원거리 딜러/지원가(서포터)/딜러(스킬+원거리)."""
    return _guard(lambda: _stats(mode).ranking(sort, weapon, version, min_rp, by_weapon, max(5, min_games),
                                               max(3, min(limit, 30)), tier, order, role))


@mcp.tool()
@_doc
def get_vision_stats(character: str | None = None, version: Version = None, min_rp: int | None = None,
                     tier: str | None = None, mode: Mode = "랭크", role: str | None = None) -> str:
    """시야 점수와 성적의 관계: 평균 시야·분당 시야·카메라, 순위와의 상관, 시야 5분위별 성적, 티어별 평균,
    같은 생존 시간대 비교, 역할군별 평균. character로 실험체 하나, role로 역할군 하나.
    role: 탱커/전사(브루저)/암살자/스킬 딜러/원거리 딜러/지원가(서포터)/딜러(스킬+원거리)."""
    from erbot.meta.vision import vision_stats

    return _guard(lambda: vision_stats(_stats(mode), character, version, min_rp, tier, role))


@mcp.tool()
@_doc
def get_skill_order(character: str, weapon: str | None = None, version: Version = None, min_rp: int | None = None,
                    tier: str | None = None, mode: Mode = "랭크") -> str:
    """스킬 찍는 순서 통계: 1~3레벨 시작, 11레벨까지 Q/W/E 우선순위(선마), 흔한 전체 순서와 승률·평균 등수.
    '루치아 선마 뭐야?'. weapon으로 무기군을 좁힘."""
    from erbot.meta.skills import skill_order_stats

    return _guard(_ranked_or_normal, mode, character, version, min_rp, tier,
                  lambda st, v, rp, t: skill_order_stats(st, character, v, rp, t, weapon))


@mcp.tool()
@_doc
def compare_build_options(character: str, options: list[str], weapon: str | None = None, version: Version = None,
                          min_rp: int | None = None, tier: str | None = None, mode: Mode = "랭크") -> str:
    """한 실험체에서 장비·특성 조합끼리 성적(판수, 승률, TOP3, 평균 등수, RP)을 비교하고 판정합니다.
    options 1~4개, 조합 안은 '+'로 잇고 장비·주 특성·부특성을 섞어 씀.
    '아비게일 앙가르드+서큘러 vs 앙가르드+철갑탄' -> options=['앙 가르드 + 서큘러 시스템', '앙 가르드 + 철갑탄'].
    '아오자이 vs 오메르타'처럼 장비 하나씩도 됨. 최근 패치만."""
    from erbot.meta.combos import compare_builds

    return _guard(lambda: compare_builds(_stats(mode), character, options, weapon, version, min_rp, tier))


@mcp.tool()
@_doc
def get_role_stats(version: Version = None, min_rp: int | None = None, tier: str | None = None,
                   mode: Mode = "랭크") -> str:
    """역할군별 성적(탱커/전사/암살자/스킬 딜러/원거리 딜러/지원가): 판수, 픽 비중, 승률, TOP3, 평균 순위,
    TK·딜·RP, 많이 한 실험체. '요즘 어떤 역할군이 세?'. 역할군 안 실험체 순위는 get_meta_ranking(role)."""
    return _guard(lambda: _stats(mode).role_stats(version, min_rp, tier))


@mcp.tool()
def list_characters() -> str:
    """실험체 전체 이름 목록. 질문 속 이름이 실험체인지 헷갈릴 때만 봅니다."""
    return _guard(_stats().character_list)


@mcp.tool()
def get_tier_cutoffs() -> str:
    """티어별 최소 RP와 데미갓·이터니티 컷, 1위·100위 RP. '이터니티 컷 몇 점?', '다이아 몇 점부터?'."""
    return _guard(_stats().tier_cutoffs)


if __name__ == "__main__":
    mcp.run()
