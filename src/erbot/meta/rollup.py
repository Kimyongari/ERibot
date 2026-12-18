"""경기 표본 -> 요약표, 오래된 경기 정리.

통계 조회는 늘 요약표만 읽습니다. 수집할 때마다 '경기 단위로 남아 있는 패치'의 요약을 다시 계산하고,
최근 keep_patches개 패치보다 오래된 경기는 요약이 끝난 뒤 지웁니다(요약표는 남김).
용량: 경기 단위는 1경기 약 7KB, 요약표는 패치당 수십 MB.
RP는 100 단위(rp_bucket)로 묶어서 티어 경계(600, 1400, ... 7600)와 'RP 6000 이상' 조건을 모두 걸 수 있습니다.
"""

import logging

from erbot.common.db import Database
from erbot.meta.tiers import RP_BUCKET

log = logging.getLogger(__name__)

_CHAR_SQL = f"""
INSERT INTO mt_char_summary(patch, character, weapon, rp_bucket, games, wins, top3, rank_sum, tk_sum, damage_sum,
                            rp_gain_sum, rp_gain_n)
SELECT g.patch, p.character, p.weapon, COALESCE(p.mmr_before / {RP_BUCKET} * {RP_BUCKET}, -1),
       count(*), count(*) FILTER (WHERE p.victory), count(*) FILTER (WHERE p.game_rank <= 3),
       sum(p.game_rank), COALESCE(sum(p.team_kill), 0), COALESCE(sum(p.damage), 0),
       COALESCE(sum(p.mmr_gain), 0), count(p.mmr_gain)
FROM mt_player p JOIN mt_game g USING (game_id)
WHERE g.patch = %s
GROUP BY 1, 2, 3, 4
"""

_BUILD_SQL = f"""
INSERT INTO mt_build_summary(patch, character, weapon, rp_bucket, kind, slot, code, games, wins, top3, rank_sum)
SELECT g.patch, p.character, p.weapon, COALESCE(p.mmr_before / {RP_BUCKET} * {RP_BUCKET}, -1), b.kind, b.slot, b.code,
       count(*), count(*) FILTER (WHERE p.victory), count(*) FILTER (WHERE p.game_rank <= 3), sum(p.game_rank)
FROM mt_player p JOIN mt_game g USING (game_id)
CROSS JOIN LATERAL (
    SELECT 'first'::text AS kind, (s.i - 1)::smallint AS slot, s.code
    FROM unnest(p.first_items) WITH ORDINALITY s(code, i)
    UNION ALL
    SELECT 'final', (s.i - 1)::smallint, s.code
    FROM unnest(p.final_items) WITH ORDINALITY s(code, i)
    UNION ALL
    SELECT 'trait', 0::smallint, p.core_trait
    UNION ALL
    -- 부특성: slot 0 = 첫 번째 묶음(배열 1~2번), slot 1 = 두 번째 묶음(3~4번)
    SELECT 'sub', ((s.i - 1) / 2)::smallint, s.code
    FROM unnest(p.sub_traits) WITH ORDINALITY s(code, i)
    UNION ALL
    -- 부특성이 기록된 판 수(채택률의 분모). 2026-12-09 전에 모은 판은 채우기 전까지 기록이 없음
    SELECT 'sub_games', 0::smallint, CASE WHEN cardinality(p.sub_traits) > 0 THEN 1 END
) b
WHERE g.patch = %s AND b.code IS NOT NULL AND b.code > 0
GROUP BY 1, 2, 3, 4, 5, 6, 7
"""


def raw_patches(db: Database) -> list[str]:
    """경기 단위 기록이 남아 있는 패치, 오래된 순."""
    rows = db.execute("SELECT patch, min(started_at) FROM mt_game GROUP BY patch ORDER BY 2").fetchall()
    return [r[0] for r in rows]


def refresh_summaries(db: Database, patches: list[str] | None = None, *, force_factors: bool = False) -> int:
    """패치별 요약을 경기 단위 기록에서 다시 계산합니다(지우고 다시 넣기, 한 트랜잭션).
    플레이 진단 요약도 함께 맞추고, 지표 중요도는 무거워서 일정 시간마다만(force_factors면 바로) 다시 계산합니다."""
    from erbot.meta.factors import refresh_diag_summary, refresh_factors

    patches = patches if patches is not None else raw_patches(db)
    for patch in patches:
        with db.transaction():
            db.execute("DELETE FROM mt_char_summary WHERE patch = %s", (patch,))
            db.execute("DELETE FROM mt_build_summary WHERE patch = %s", (patch,))
            db.execute(_CHAR_SQL, (patch,))
            db.execute(_BUILD_SQL, (patch,))
        refresh_diag_summary(db, patch)
        refresh_factors(db, patch, force=force_factors)
    return len(patches)


def prune_old_games(db: Database, keep_patches: int = 2) -> int:
    """최근 keep_patches개 패치보다 오래된 경기를 지웁니다. 지우기 전에 그 패치 요약을 한 번 더 맞춥니다."""
    patches = raw_patches(db)
    old = patches[:-keep_patches] if keep_patches > 0 else patches
    if not old:
        return 0
    refresh_summaries(db, old)
    with db.transaction():
        deleted = db.execute("DELETE FROM mt_game WHERE patch = ANY(%s)", (old,)).rowcount
        for table in ("mt_diag_summary", "mt_factor", "mt_role_factor"):   # 진단 기준은 경기 단위 기록이 남은 패치만
            db.execute(f"DELETE FROM {table} WHERE patch = ANY(%s)", (old,))
    log.info("메타: 오래된 패치 %s의 경기 %d건 정리(요약표는 남김)", old, deleted)
    return deleted
