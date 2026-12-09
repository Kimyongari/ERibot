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
MODE_DOC = ("mode: '랭크'(기본), '일반'(일반 게임), '코발트'(코발트 프로토콜 4인 2팀, 기준 승률 50%)."
            " 일반·코발트는 티어·RP로 나눌 수 없습니다. 사용자가 그 모드를 물을 때만 씁니다."
            " 실험체 성적·빌드·스킬 순서는 랭크에 그 실험체가 0판이면 알아서 일반 게임으로 보여 줍니다.")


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
    """실험체 하나의 전체 성적: 판수, 승률, TOP3, 평균 순위, 평균 TK·딜, 평균 RP 변화, 픽률, 승률·픽 순위,
    무기군별 성적, 직전 패치와 비교. '이번 시즌 루치아 어때?', '피오라 요즘 승률 어때?'에 씁니다.
    version: 비우면 최신 패치(패치 날 이후), 'season'이면 이번 시즌 전체, '13.0'처럼 특정 패치.
    min_rp: 그 RP 이상 플레이어만(예: 6000).
    tier: 티어 구간. 아이언/브론즈/실버/골드/플래티넘/다이아몬드/메테오라이트/미스릴/데미갓/이터니티
    ('다이아'·'플레'·'메테오' 같은 줄임말도 됨). 그 티어만이면 '다이아몬드',
    그 위 전부면 '다이아몬드 이상', 그 아래 전부면 '골드 이하'. 경기 직전 RP로 나눕니다.
    tier·min_rp를 비우면 다이아몬드 이상(dak.gg 기본값과 같음), 모든 점수대를 원하면 tier='전체'.
    예) '다이아 피오라 승률' -> tier='다이아몬드'."""
    return _guard(_ranked_or_normal, mode, name, version, min_rp, tier,
                  lambda st, v, rp, t: st.character_stats(name, v, rp, t))


@mcp.tool()
@_doc
def get_character_builds(name: str, kind: Literal["first", "final", "trait", "sub"] = "first",
                         slot: str | None = "무기",
                         version: Version = None, min_rp: int | None = None, weapon: str | None = None,
                         limit: int = 8, tier: str | None = None, mode: Mode = "랭크") -> str:
    """실험체의 빌드 채택률과 그때 성적. kind: first(칸별로 처음 낀 에픽 이상 장비 = '첫템'),
    final(최종 장비), trait(핵심 증강 = 주 특성, 예: 와류·증폭 드론), sub(부특성, 예: 서큘러 시스템·오버워치·철갑탄.
    첫 번째·두 번째 묶음마다 2개씩). slot: 무기/옷/머리/팔/다리 또는 '전체'(칸마다 상위 3개).
    trait·sub는 slot을 무시합니다.
    '루치아 첫템 보통 뭐 가?' -> kind='first', slot='무기'. weapon으로 무기군(예: 저격총)을 좁힐 수 있습니다.
    final은 전설 이상 완성 장비만 셉니다(일찍 탈락한 판의 중간 장비는 빠짐).
    tier: 티어 구간. 아이언/브론즈/실버/골드/플래티넘/다이아몬드/메테오라이트/미스릴/데미갓/이터니티
    ('다이아'·'플레'·'메테오' 같은 줄임말도 됨). 그 티어만이면 '다이아몬드',
    그 위 전부면 '다이아몬드 이상', 그 아래 전부면 '골드 이하'. 경기 직전 RP로 나눕니다.
    tier·min_rp를 비우면 다이아몬드 이상(dak.gg 기본값과 같음), 모든 점수대를 원하면 tier='전체'."""
    return _guard(_ranked_or_normal, mode, name, version, min_rp, tier,
                  lambda st, v, rp, t: st.builds(name, kind, slot, v, rp, weapon, max(1, min(limit, 15)), t))


@mcp.tool()
@_doc
def get_meta_ranking(sort: Literal["win", "pick", "top3", "rank", "rp"] = "win", weapon: str | None = None,
                     version: Version = None, min_rp: int | None = None, by_weapon: bool = True,
                     min_games: int = 100, limit: int = 15, tier: str | None = None, mode: Mode = "랭크",
                     order: Literal["high", "low"] = "high", role: str | None = None) -> str:
    """실험체(기본: 실험체+무기군 조합) 순위. sort: win(승률), pick(픽), top3, rank(평균 순위), rp(평균 RP 변화).
    '요즘 승률 높은 실험체?', '투척 중에 뭐가 좋아?'(weapon='투척'), '고RP 메타'(min_rp=6000),
    닉네임 없이 '요즘 많이 하는 실험체'(sort='pick', by_weapon=False),
    '미스릴 이상 메타'(tier='미스릴 이상')에 씁니다.
    order='low'면 아래에서부터: '안 좋은 실험체', '쓰레기 실험체', '승률 낮은 실험체'(sort='win', order='low').
    역할군 안에서만 비교: '서포터 중에 승률 높은 실험체', '요즘 탱커 메타'(role='지원가', role='탱커').
    role: 역할군. 탱커/전사(브루저)/암살자/스킬 딜러/원거리 딜러/지원가(서포터), '딜러'는 스킬 딜러+원거리 딜러.
    게임 공식 분류이고, 보조 역할로 그 역할군인 실험체도 [보조 역할] 표시와 함께 들어갑니다.
    tier: 티어 구간. 아이언/브론즈/실버/골드/플래티넘/다이아몬드/메테오라이트/미스릴/데미갓/이터니티
    ('다이아'·'플레'·'메테오' 같은 줄임말도 됨). 그 티어만이면 '다이아몬드',
    그 위 전부면 '다이아몬드 이상', 그 아래 전부면 '골드 이하'. 경기 직전 RP로 나눕니다.
    tier·min_rp를 비우면 다이아몬드 이상(dak.gg 기본값과 같음), 모든 점수대를 원하면 tier='전체'."""
    return _guard(lambda: _stats(mode).ranking(sort, weapon, version, min_rp, by_weapon, max(5, min_games),
                                               max(3, min(limit, 30)), tier, order, role))


@mcp.tool()
@_doc
def get_vision_stats(character: str | None = None, version: Version = None, min_rp: int | None = None,
                     tier: str | None = None, mode: Mode = "랭크", role: str | None = None) -> str:
    """시야 점수와 성적(순위·승률·TOP3·RP)의 관계: 평균 시야 점수, 분당 시야, 카메라 수, 순위와의 상관계수,
    시야 점수·분당 시야 5분위별 성적, 티어별 평균 시야, 분당 시야가 높은/낮은 실험체.
    '시야 점수 높으면 순위도 좋아?', '다이아는 시야 점수 보통 몇이야?', '루치아 시야 점수 평균'에 씁니다.
    character로 실험체 하나만, tier·min_rp로 구간을 좁힐 수 있습니다(값은 get_character_stats와 같음).
    역할군마다 시야 역할이 달라서 전체 결과에는 역할군별 평균도 붙고, role로 그 역할군만 볼 수 있습니다
    ('서포터 시야 점수 평균' -> role='지원가').
    role: 역할군. 탱커/전사(브루저)/암살자/스킬 딜러/원거리 딜러/지원가(서포터), '딜러'는 스킬 딜러+원거리 딜러.
    게임 공식 분류이고, 보조 역할로 그 역할군인 실험체도 [보조 역할] 표시와 함께 들어갑니다.
    경기 단위 기록으로 계산해서 오래된 패치는 없을 수 있습니다."""
    from erbot.meta.vision import vision_stats

    return _guard(lambda: vision_stats(_stats(mode), character, version, min_rp, tier, role))


@mcp.tool()
@_doc
def get_skill_order(character: str, weapon: str | None = None, version: Version = None, min_rp: int | None = None,
                    tier: str | None = None, mode: Mode = "랭크") -> str:
    """실험체 스킬 찍는 순서 통계: 1~3레벨 시작 순서, 11레벨까지 Q/W/E 투자 우선순위(선마 순서), 가장 흔한 전체 순서와
    각각의 승률(범위)·평균 등수. '크레이버 스킬 찍는 순서', '루치아 선마 뭐야?'에 씁니다. weapon으로 무기군을 좁힘."""
    from erbot.meta.skills import skill_order_stats

    return _guard(_ranked_or_normal, mode, character, version, min_rp, tier,
                  lambda st, v, rp, t: skill_order_stats(st, character, v, rp, t, weapon))


@mcp.tool()
@_doc
def compare_build_options(character: str, options: list[str], weapon: str | None = None, version: Version = None,
                          min_rp: int | None = None, tier: str | None = None, mode: Mode = "랭크") -> str:
    """한 실험체에서 장비·특성 조합마다 성적(판수, 승률, TOP3, 평균 등수, 평균 RP)을 나란히 비교합니다.
    options: 조합 1~4개. 조합 안은 '+'로 잇습니다. 장비·주 특성·부특성 이름을 섞어 쓸 수 있습니다.
    '아비게일 앙가르드 + 서큘러 시스템이 나아, 앙가르드 + 철갑탄이 나아?'
    -> character='아비게일', options=['앙가르드 + 서큘러 시스템', '앙가르드 + 철갑탄'].
    '서큘러 시스템이랑 철갑탄 중 뭐가 좋아?' -> options=['서큘러 시스템', '철갑탄'].
    경기 단위 기록으로 계산해서 최근 패치만 됩니다. tier·min_rp는 get_character_builds와 같습니다."""
    from erbot.meta.combos import compare_builds

    return _guard(lambda: compare_builds(_stats(mode), character, options, weapon, version, min_rp, tier))


@mcp.tool()
@_doc
def get_role_stats(version: Version = None, min_rp: int | None = None, tier: str | None = None,
                   mode: Mode = "랭크") -> str:
    """역할군별 성적 비교: 탱커/전사(브루저)/암살자/스킬 딜러/원거리 딜러/지원가(서포터)마다 판수, 픽 비중, 승률,
    TOP3, 평균 순위, 평균 TK·딜, 평균 RP 변화, 많이 한 실험체. 실험체마다 주 역할 하나로 셉니다(게임 공식 분류).
    '요즘 어떤 역할군이 세?', '서포터 승률 어때?', '탱커가 딜러보다 좋아?'에 씁니다.
    한 역할군 안의 실험체 순위는 get_meta_ranking(role=...).
    tier·min_rp는 get_character_stats와 같습니다(비우면 다이아몬드 이상, 모든 점수대는 tier='전체')."""
    return _guard(lambda: _stats(mode).role_stats(version, min_rp, tier))


@mcp.tool()
def list_characters() -> str:
    """지금 게임의 실험체 전체 이름 목록. 질문에 나온 이름이 실험체인지 플레이어 닉네임인지 헷갈릴 때 먼저 봅니다.
    이름 전체가 목록에 없으면(예: '페이블', '코렐라인 좋아') 닉네임으로 보고 records__ 도구로 찾습니다."""
    return _guard(_stats().character_list)


@mcp.tool()
def get_tier_cutoffs() -> str:
    """랭크 티어 경계: 티어별 최소 RP(아이언~미스릴)와 데미갓(상위 1000위)·이터니티(상위 300위)의 지금 컷 RP,
    1위·100위 RP. '이터니티 컷 몇 점이야?', '데미갓 컷', '다이아 몇 점부터야?', '지금 1위 몇 점?'에 씁니다."""
    return _guard(_stats().tier_cutoffs)


if __name__ == "__main__":
    mcp.run()
