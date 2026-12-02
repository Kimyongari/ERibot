"""플레이 진단의 근거: 어떤 지표가 등수와 관련이 큰지, 비교 기준은 무엇인지.

배경(2026-12-02, 랭크 1,500경기·참가자 34,209명 분석, docs/PLAY_DIAGNOSIS.md):
- 등수는 거의 생존 시간입니다(상관 -0.89). 딜·시야·크레딧 같은 누적 값은 오래 살수록 커지므로, 그대로 평균과
  비교하면 "일찍 떨어진 판이 많다"는 사실을 "시야가 부족하다" 같은 약점으로 잘못 읽게 됩니다.
- 그래서 지표를 두 종류로만 봅니다.
  (1) 시점 지표: 8분·12분처럼 정해진 시점까지의 값(그때 살아 있던 사람끼리 비교). 결과가 나오기 전의 상태라
      "이게 좋으면 등수도 좋았나"를 볼 수 있습니다.
  (2) 같은 시간 지표: 생존 시간이 같은(1분 단위) 사람끼리만 비교하는 값.
- 중요도는 정하지 않고 데이터로 잽니다: 지표 값 상위 25%와 하위 25%의 평균 등수 차이(같은 시간 지표는 같은
  생존 시간 안에서 나눈 뒤 평균). 이 값과 모집단 표준편차를 mt_factor에 저장해 두고 진단에서 읽습니다.

요약표
- mt_diag_summary: (패치, RP 500단위, 실험체, 생존 분) 별 지표 합계·건수. 진단의 비교 기준.
- mt_factor: (패치, RP 구간, 지표) 별 중요도. 최근 FACTOR_GAMES경기로 계산하고 FACTOR_MAX_AGE마다 갱신.
- mt_rp_rank: 등수별 판 안에서 번 RP와 팀 킬 1당 RP.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.meta.collector import _first_minutes, _tk_at, early_deaths

log = logging.getLogger(__name__)

RP_STEP = 500
MIN_SECONDS = 180            # 3분 안에 끝난 판은 뺌(탈주·오류)
CP8, CP12 = 9, 13            # 8분·12분 시점 지표를 볼 최소 생존 분(그 시점을 확실히 지난 판만)
FACTOR_GAMES = 4000          # 중요도 계산에 쓰는 최근 경기 수
FACTOR_MAX_AGE = "6 hours"
# 중요도를 따로 재는 RP 구간(이름, 하한, 상한). 일반 게임처럼 RP가 없으면 '전체'만 씁니다.
BANDS = [("전체", None, None), ("골드 이하", None, 3000), ("플래티넘~다이아몬드", 3000, 5000),
         ("다이아몬드~메테오라이트", 5000, 7000), ("미스릴 이상", 7000, None)]


@dataclass(frozen=True)
class Factor:
    key: str
    label: str
    group: str                 # 성장 / 교전 / 생존 / 장비 / 참고
    expr: str                  # mt_player(p) 기준 SQL 식. NULL이면 그 판은 뺌
    higher_better: bool
    min_minute: int            # 시점 지표: 이 분 이상 산 판만. 0이면 같은 시간 지표
    by_char: bool              # 실험체 역할에 따라 크게 달라져 같은 실험체 기준으로만 비교
    value: Callable[[dict], float | None]   # 경기 기록(API 응답 한 건)에서 같은 값을 꺼냄
    digits: int = 1

    @property
    def by_time(self) -> bool:
        return self.min_minute == 0


def _pm(key: str) -> Callable[[dict], float | None]:
    def fn(g: dict) -> float | None:
        sec = g.get("playTime") or g.get("duration") or 0
        v = g.get(key)
        return None if not sec or v is None or v < 0 else v * 60 / sec
    return fn


def _animal_pm(g: dict) -> float | None:
    sec = g.get("playTime") or g.get("duration") or 0
    return ((g.get("crGetAnimal") or 0) + (g.get("crGetMutant") or 0)) * 60 / sec if sec else None


def _trade(g: dict) -> float | None:
    taken = g.get("damageFromPlayer")
    return None if not taken else (g.get("damageToPlayer") or 0) / taken


def _credits(minutes: int) -> Callable[[dict], float | None]:
    return lambda g: None if g.get("totalVFCredits") is None else float(_first_minutes(g["totalVFCredits"], minutes))


def _tk(minute: int) -> Callable[[dict], float | None]:
    return lambda g: None if g.get("totalTKPerMin") is None else float(_tk_at(g["totalTKPerMin"], minute))


FACTORS: list[Factor] = [
    Factor("credit_8m", "초반 성장(8분까지 번 크레딧)", "성장", "p.credit_8m", True, CP8, False,
           _credits(8), 0),
    Factor("credit_12m", "초중반 성장(12분까지 번 크레딧)", "성장", "p.credit_12m", True, CP12, False,
           _credits(12), 0),
    Factor("animal_pm", "사냥 효율(분당 야생동물 크레딧)", "성장", "p.credit_animal * 60.0 / p.play_seconds",
           True, 0, False, _animal_pm),
    Factor("tk_8m", "초반 교전(8분 시점 팀 킬)", "교전", "p.tk_8m", True, CP8, False, _tk(8)),
    Factor("tk_12m", "초중반 교전(12분 시점 팀 킬)", "교전", "p.tk_12m", True, CP12, False, _tk(12)),
    Factor("trade", "교환비(준 피해 ÷ 받은 피해)", "교전", "p.damage::float8 / NULLIF(p.damage_taken, 0)", True, 0,
           True, _trade, 2),
    Factor("early_deaths", "초반 데스(자동 부활 구간, 추정)", "생존", "p.early_deaths", False, CP8, False,
           lambda g: float(early_deaths(g)) if g.get("playerDeaths") is not None else None),
    Factor("credit_revive", "미들 이후 데스(크레딧 부활 횟수)", "생존", "p.credit_revive", False, 0, False,
           lambda g: float(g.get("creditRevivalCount") or 0)),
    Factor("grade", "장비 완성도(최종 장비 등급 합)", "장비", "p.grade_sum", True, 0, False,
           lambda g: float(sum(int(v or 0) for v in (g.get("equipmentGrade") or {}).values())) or None),
    Factor("dmg_pm", "분당 딜", "참고", "p.damage * 60.0 / p.play_seconds", True, 0, True, _pm("damageToPlayer"), 0),
    Factor("view_pm", "분당 시야 점수", "참고",
           "CASE WHEN p.view_score >= 0 THEN p.view_score * 60.0 / p.play_seconds END", True, 0, False,
           _pm("viewContribution"), 2),
]
FACTOR_BY_KEY = {f.key: f for f in FACTORS}

_WHERE = f"p.credit_8m >= 0 AND p.play_seconds >= {MIN_SECONDS}"
_VALUES = ", ".join(f"('{f.key}', ({f.expr})::float8)" for f in FACTORS)
_SUMMARY_SQL = f"""
INSERT INTO mt_diag_summary(patch, rp_k, character, tb, key, n, total)
SELECT g.patch, COALESCE(p.mmr_before / {RP_STEP} * {RP_STEP}, -1), p.character, (p.play_seconds / 60)::smallint,
       v.key, count(v.x), COALESCE(sum(v.x), 0)
FROM mt_player p JOIN mt_game g USING (game_id)
CROSS JOIN LATERAL (VALUES {_VALUES}, ('_all', 1::float8),
                           ('_out', CASE WHEN p.game_rank > 1 THEN 1 END::float8)) v(key, x)
WHERE g.patch = %s AND {_WHERE}
GROUP BY 1, 2, 3, 4, 5
"""


def refresh_diag_summary(db: Database, patch: str) -> None:
    with db.transaction():
        db.execute("DELETE FROM mt_diag_summary WHERE patch = %s", (patch,))
        db.execute(_SUMMARY_SQL, (patch,))


def _band_sql(lo: int | None, hi: int | None) -> tuple[str, list]:
    sql, params = "", []
    if lo is not None:
        sql += " AND p.mmr_before >= %s"
        params.append(lo)
    if hi is not None:
        sql += " AND p.mmr_before < %s"
        params.append(hi)
    return sql, params


def _factor_row(db: Database, patch: str, f: Factor, lo: int | None, hi: int | None) -> tuple | None:
    """지표 값으로 4등분(같은 시간 지표는 생존 분마다 따로)해 아래·위 25%의 평균 등수와 TOP3 비율, 표준편차."""
    band, params = _band_sql(lo, hi)
    part = "p.play_seconds / 60" if f.by_time else "0"
    minute = f"AND p.play_seconds >= {f.min_minute * 60}" if f.min_minute else ""
    row = db.execute(f"""
        WITH s AS (
            SELECT p.game_rank AS r, ({f.expr})::float8 AS x, {part} AS tb
            FROM mt_player p
            WHERE p.game_id IN (SELECT game_id FROM mt_game WHERE patch = %s ORDER BY game_id DESC LIMIT {FACTOR_GAMES})
              AND {_WHERE} {minute} {band}
        ), t AS (
            SELECT r, x, ntile(4) OVER (PARTITION BY tb ORDER BY x) AS q, x - avg(x) OVER (PARTITION BY tb) AS d
            FROM s WHERE x IS NOT NULL
        )
        SELECT count(*), avg(r) FILTER (WHERE q = 1), avg(r) FILTER (WHERE q = 4),
               avg((r <= 3)::int) FILTER (WHERE q = 1), avg((r <= 3)::int) FILTER (WHERE q = 4), sqrt(avg(d * d))
        FROM t""", [patch, *params]).fetchone()
    if not row or not row[0] or row[1] is None or row[2] is None:
        return None
    return tuple(float(v) for v in row)


def refresh_factors(db: Database, patch: str, *, force: bool = False) -> bool:
    """중요도(mt_factor)와 등수별 RP(mt_rp_rank). 무거운 계산이라 FACTOR_MAX_AGE 안에 계산한 게 있으면 건너뜁니다."""
    fresh = db.execute("SELECT 1 FROM mt_factor WHERE patch = %s AND computed_at > now() - %s::interval LIMIT 1",
                       (patch, FACTOR_MAX_AGE)).fetchone()
    if fresh and not force:
        return False
    has_rp = db.execute(
        "SELECT 1 FROM mt_player p JOIN mt_game g USING (game_id) WHERE g.patch = %s AND p.mmr_before IS NOT NULL"
        f" AND {_WHERE} LIMIT 1", (patch,)).fetchone()
    rows = []
    for name, lo, hi in (BANDS if has_rp else BANDS[:1]):
        for f in FACTORS:
            r = _factor_row(db, patch, f, lo, hi)
            if r and r[0] >= 400:
                rows.append((patch, name, f.key, int(r[0]), *r[1:]))
    rp = db.execute(f"""
        SELECT p.game_rank, count(*), avg(p.rp_in_game), regr_intercept(p.rp_in_game, p.team_kill),
               regr_slope(p.rp_in_game, p.team_kill), avg((p.mmr_gain > 0)::int)
        FROM mt_player p
        WHERE p.game_id IN (SELECT game_id FROM mt_game WHERE patch = %s ORDER BY game_id DESC LIMIT {FACTOR_GAMES})
          AND {_WHERE} AND p.rp_in_game IS NOT NULL AND p.team_kill IS NOT NULL AND p.mmr_before IS NOT NULL
        GROUP BY 1 HAVING count(*) >= 100""", (patch,)).fetchall()
    with db.transaction():
        db.execute("DELETE FROM mt_factor WHERE patch = %s", (patch,))
        db.execute("DELETE FROM mt_rp_rank WHERE patch = %s", (patch,))
        if rows:
            db.executemany("INSERT INTO mt_factor(patch, band, key, n, lo_rank, hi_rank, lo_top3, hi_top3, sd)"
                           " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)", rows)
        if rp:
            db.executemany("INSERT INTO mt_rp_rank(patch, game_rank, n, rp_avg, base, tk_slope, plus_rate)"
                           " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                           [(patch, r[0], r[1], r[2], r[3] or 0, r[4] or 0, r[5]) for r in rp])
    log.info("메타: %s 패치 진단 중요도 %d줄, 등수별 RP %d줄 갱신", patch, len(rows), len(rp))
    return True


def band_for(rp: int | None) -> str:
    if rp is None:
        return BANDS[0][0]
    for name, lo, hi in BANDS[1:]:
        if (lo is None or rp >= lo) and (hi is None or rp < hi):
            return name
    return BANDS[0][0]


@dataclass
class Importance:
    key: str
    n: int
    lo_rank: float      # 지표 값 아래 25%의 평균 등수
    hi_rank: float      # 위 25%
    lo_top3: float
    hi_top3: float
    sd: float           # 모집단 표준편차(같은 시간 지표는 같은 생존 분 안의 흩어짐)

    @property
    def gap(self) -> float:
        """지표가 좋은 쪽 25%와 나쁜 쪽 25%의 평균 등수 차이(양수 = 좋은 쪽이 등수가 좋음)."""
        better_high = FACTOR_BY_KEY[self.key].higher_better
        return (self.lo_rank - self.hi_rank) if better_high else (self.hi_rank - self.lo_rank)

    @property
    def rank_per_sd(self) -> float:
        """지표가 1 표준편차 좋아질 때 함께 나타난 등수 차이(정규분포에서 위·아래 25% 평균은 2.54 표준편차 떨어짐)."""
        return self.gap / 2.54


def latest_patch(db: Database, table: str = "mt_factor") -> str | None:
    """그 요약표가 있는 가장 최근 패치(경기 시작 시각 기준)."""
    row = db.execute(f"SELECT t.patch FROM (SELECT DISTINCT patch FROM {table}) t JOIN mt_game g USING (patch)"
                     " GROUP BY t.patch ORDER BY max(g.started_at) DESC LIMIT 1").fetchone()
    return row[0] if row else None


def importance(db: Database, rp: int | None) -> tuple[str, str | None, dict[str, Importance]]:
    """(RP 구간 이름, 패치, 지표별 중요도). 그 구간이 비어 있으면 '전체'로 넓힙니다."""
    patch = latest_patch(db)
    if patch is None:
        return BANDS[0][0], None, {}
    for band in dict.fromkeys((band_for(rp), BANDS[0][0])):
        rows = db.execute("SELECT key, n, lo_rank, hi_rank, lo_top3, hi_top3, sd FROM mt_factor"
                          " WHERE patch = %s AND band = %s", (patch, band)).fetchall()
        if rows:
            return band, patch, {r[0]: Importance(*r) for r in rows if r[0] in FACTOR_BY_KEY}
    return BANDS[0][0], patch, {}


@dataclass
class Grid:
    """비교 기준: (실험체 또는 None=전체, 생존 분) -> 지표별 (건수, 합계)."""

    cells: dict[tuple[int | None, int], dict[str, tuple[int, float]]]

    def mean(self, key: str, character: int | None, minutes: range, min_n: int) -> float | None:
        n = total = 0.0
        for tb in minutes:
            c = self.cells.get((character, tb), {}).get(key)
            if c:
                n += c[0]
                total += c[1]
        return total / n if n >= min_n else None

    def count(self, key: str, minutes: range) -> int:
        return int(sum(self.cells.get((None, tb), {}).get(key, (0, 0.0))[0] for tb in minutes))


def baseline_grid(db: Database, rp: int | None, span: int = 1000) -> Grid:
    """RP ±span(없으면 전체)의 비교 기준. 경기 단위 기록이 남아 있는 모든 패치를 합칩니다."""
    params: list = []
    band = ""
    if rp is not None:
        band = " AND rp_k BETWEEN %s AND %s"
        params += [(rp - span) // RP_STEP * RP_STEP, (rp + span) // RP_STEP * RP_STEP]
    rows = db.execute("SELECT character, tb, key, sum(n), sum(total) FROM mt_diag_summary WHERE true" + band
                      + " GROUP BY GROUPING SETS ((character, tb, key), (tb, key))", params or None).fetchall()
    cells: dict = {}
    for character, tb, key, n, total in rows:
        cells.setdefault((character, tb), {})[key] = (int(n), float(total))
    return Grid(cells)


def rp_by_rank(db: Database) -> list[tuple]:
    patch = latest_patch(db, "mt_rp_rank")
    if patch is None:
        return []
    return db.execute("SELECT game_rank, n, rp_avg, base, tk_slope, plus_rate FROM mt_rp_rank WHERE patch = %s"
                      " ORDER BY game_rank", (patch,)).fetchall()
