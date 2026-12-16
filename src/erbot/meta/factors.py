"""플레이 진단의 근거: 어떤 지표가 등수와 관련이 큰지, 비교 기준은 무엇인지.

배경(2026-12-02, 랭크 1,500경기·참가자 34,209명 분석, docs/PLAY_DIAGNOSIS.md):
- 등수는 거의 생존 시간입니다(상관 -0.89). 딜·시야·크레딧 같은 누적 값은 오래 살수록 커지므로, 그대로 평균과
  비교하면 "일찍 떨어진 판이 많다"는 사실을 "시야가 부족하다" 같은 약점으로 잘못 읽게 됩니다.
- 그래서 지표를 두 종류로만 봅니다.
  (1) 시점 지표: 8분·12분처럼 정해진 시점까지의 값(그때 살아 있던 사람끼리 비교). 결과가 나오기 전의 상태라
      "이게 좋으면 등수도 좋았나"를 볼 수 있습니다.
  (2) 같은 시간 지표: 생존 시간이 같은(1분 단위) 사람끼리만 비교하는 값.
- 중요도는 정하지 않고 데이터로 잽니다: 지표 값 상위 25%와 하위 25%가 판 안에서 번 RP의 차이(랭크), 그리고
  평균 등수 차이(같은 시간 지표는 같은 생존 시간 안에서 나눈 뒤 평균). 이 값과 모집단 표준편차를 mt_factor에
  저장해 두고 진단에서 읽습니다. 랭크는 RP 차이가 큰 순서로, RP가 없는 일반 게임은 등수 차이가 큰 순서로 봅니다.
- RP 기준(2026-12-15, 13.3 랭크 12,000경기): 12분 팀 킬 63 > 12분 크레딧 48 > 8분 팀 킬 43 > 8분 크레딧 36 >
  분당 딜 31 > 장비 등급 22 > 교환비 19 > 초반 데스 15. 등수 기준으로는 크레딧이 가장 컸지만, RP는 처치 점수가
  약 3/4이라 교전 지표가 앞섭니다(gamedata/rank_rules.py).

요약표
- mt_diag_summary: (패치, RP 500단위, 실험체, 생존 분) 별 지표 합계·건수. 진단의 비교 기준.
  지표 말고도 RP 구조(생존 점수·처치 점수·순변화)와 스타일 비교 값(팀 킬, 킬 관여, 사냥 크레딧)을 함께 넣습니다.
- mt_factor: (패치, RP 구간, 지표) 별 중요도. 최근 FACTOR_GAMES경기로 계산하고 FACTOR_MAX_AGE마다 갱신.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.gamedata.rank_rules import SURVIVAL_SQL
from erbot.meta.collector import _first_minutes, _tk_at, early_deaths

log = logging.getLogger(__name__)

RP_STEP = 500
MIN_SECONDS = 180            # 3분 안에 끝난 판은 뺌(탈주·오류)
CP8, CP12 = 9, 13            # 8분·12분 시점 지표를 볼 최소 생존 분(그 시점을 확실히 지난 판만)
FACTOR_GAMES = 4000          # 중요도 계산에 쓰는 최근 경기 수
FACTOR_MAX_AGE = "6 hours"
TRADE_CAP = 5.0              # 교환비 상한(받은 피해가 거의 없는 판이 평균과 표준편차를 흔들지 않게)
LATE_MINUTE = 12             # '후반 교전'을 재기 시작하는 분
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
    short: str = ""            # 리포트에 쓰는 짧은 이름
    tip: str = ""              # 이 지표가 뒤처질 때 권하는 행동(게임 안에서 할 수 있는 것으로)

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
    return None if not taken else min(TRADE_CAP, (g.get("damageToPlayer") or 0) / taken)


def _tk_late(g: dict) -> float | None:
    """12분 이후 분당 팀 킬. 13분 넘게 산 판만."""
    sec = g.get("playTime") or g.get("duration") or 0
    if sec < (LATE_MINUTE + 1) * 60 or g.get("totalTKPerMin") is None or g.get("teamKill") is None:
        return None
    return max(0, g["teamKill"] - _tk_at(g["totalTKPerMin"], LATE_MINUTE)) * 60 / (sec - LATE_MINUTE * 60)


def _credits(minutes: int) -> Callable[[dict], float | None]:
    return lambda g: None if g.get("totalVFCredits") is None else float(_first_minutes(g["totalVFCredits"], minutes))


def _tk(minute: int) -> Callable[[dict], float | None]:
    return lambda g: None if g.get("totalTKPerMin") is None else float(_tk_at(g["totalTKPerMin"], minute))


FACTORS: list[Factor] = [
    Factor("credit_8m", "초반 성장(8분까지 번 크레딧)", "성장", "p.credit_8m", True, CP8, False,
           _credits(8), 0, short="8분 크레딧",
           tip="초반 동선에서 상자와 동물 사냥이 끊기지 않게 해서 8분까지 크레딧을 더 채우세요"),
    Factor("credit_12m", "초중반 성장(12분까지 번 크레딧)", "성장", "p.credit_12m", True, CP12, False,
           _credits(12), 0, short="12분 크레딧",
           tip="8~12분에 사냥과 오브젝트(운석·생명의 나무·알파)를 더 챙겨 크레딧 격차를 줄이세요"),
    Factor("animal_pm", "사냥 효율(분당 야생동물 크레딧)", "성장", "p.credit_animal * 60.0 / p.play_seconds",
           True, 0, False, _animal_pm, short="분당 사냥 크레딧",
           tip="이동 중에도 동물을 잡아 사냥 크레딧을 늘리세요"),
    Factor("tk_8m", "초반 교전(8분 시점 팀 킬)", "교전", "p.tk_8m", True, CP8, False, _tk(8), short="8분 팀 킬",
           tip="초반에 이길 수 있는 교전(인원·장비가 앞설 때)에 더 합류해 흐름을 먼저 잡으세요"),
    Factor("tk_12m", "초중반 교전(12분 시점 팀 킬)", "교전", "p.tk_12m", True, CP12, False, _tk(12),
           short="12분 팀 킬",
           tip="8~12분 교전에 더 합류하세요. 이때부터 적을 끝까지 잡으면 제거 점수(최종 등수에 따라 4~10점)가 붙어요"),
    Factor("tk_late", "후반 교전(12분 이후 분당 팀 킬)", "교전",
           f"CASE WHEN p.play_seconds >= {(LATE_MINUTE + 1) * 60} THEN GREATEST(p.team_kill - p.tk_12m, 0) * 60.0"
           f" / (p.play_seconds - {LATE_MINUTE * 60}) END", True, 0, False, _tk_late, 2,
           short="12분 이후 분당 팀 킬",
           tip="후반 교전에서 마무리를 더 가져가세요. 제거 1회가 1등 팀 10점, 4등 팀 7점이에요"),
    Factor("trade", "교환비(준 피해 ÷ 받은 피해)", "교전",
           f"LEAST(p.damage::float8 / NULLIF(p.damage_taken, 0), {TRADE_CAP})", True, 0, True, _trade, 2,
           short="교환비(준 피해÷받은 피해)",
           tip="먼저 맞고 시작하는 교전을 줄이고, 스킬을 맞힌 뒤 들어가 준 피해가 더 많게 싸우세요"),
    Factor("early_deaths", "초반 데스(자동 부활 구간, 추정)", "생존", "p.early_deaths", False, CP8, False,
           lambda g: float(early_deaths(g)) if g.get("playerDeaths") is not None else None,
           short="초반 데스(약 8분 전)",
           tip="자동 부활 구간에는 장비·인원이 밀리는 교전을 피하세요. 죽는 동안 성장이 멈춰요"),
    Factor("credit_revive", "미들 이후 데스(크레딧 부활 횟수)", "생존", "p.credit_revive", False, 0, False,
           lambda g: float(g.get("creditRevivalCount") or 0), short="크레딧 부활 횟수",
           tip="8분 이후에는 혼자 끊기지 않게 팀과 붙어 다니세요. 부활에 200 크레딧이 들어요"),
    Factor("grade", "장비 완성도(최종 장비 등급 합)", "장비", "p.grade_sum", True, 0, False,
           lambda g: float(sum(int(v or 0) for v in (g.get("equipmentGrade") or {}).values())) or None,
           short="장비 등급 합", tip="모은 크레딧을 전설·초월 장비 재료에 더 빨리 쓰세요"),
    Factor("dmg_pm", "분당 딜", "참고", "p.damage * 60.0 / p.play_seconds", True, 0, True, _pm("damageToPlayer"), 0,
           short="분당 딜", tip="교전에서 스킬을 아끼지 말고 딜을 더 넣으세요. 같은 실험체 평균보다 분당 딜이 낮아요"),
    Factor("view_pm", "분당 시야 점수", "참고",
           "CASE WHEN p.view_score >= 0 THEN p.view_score * 60.0 / p.play_seconds END", True, 0, False,
           _pm("viewContribution"), 2, short="분당 시야 점수",
           tip="이동 경로에 카메라를 설치해 시야를 더 확보하세요"),
]
FACTOR_BY_KEY = {f.key: f for f in FACTORS}

# 지표는 아니지만 같은 점수대 평균이 필요한 값(mt_player p 기준 SQL 식). NULL이면 그 판은 뺍니다.
# RP 구조: 생존 점수(등수로 정해짐), 처치 점수(판 안에서 번 RP - 생존 점수), 순변화와 그 제곱(기복).
# 일반 게임은 RP 칸이 0으로 와서, 경기 전 RP(mmr_before)가 있는 판만 랭크로 보고 나머지는 비웁니다.
_RANKED = "p.mmr_before IS NOT NULL AND p.rp_in_game IS NOT NULL"
STRUCTURE: dict[str, str] = {
    "surv_pts": f"CASE WHEN {_RANKED} THEN {SURVIVAL_SQL} END",
    "kill_pts": f"CASE WHEN {_RANKED} THEN p.rp_in_game - {SURVIVAL_SQL} END",
    "rp_net": f"CASE WHEN {_RANKED} THEN p.mmr_gain END",
    "rp_sq": f"CASE WHEN {_RANKED} THEN p.mmr_gain::float8 * p.mmr_gain END",
    "rank": "p.game_rank",
    "tk": "p.team_kill",
    "tk_8m_of": "CASE WHEN p.tk_8m IS NOT NULL THEN p.team_kill END",   # 교전 시점(8분 전 팀 킬 비중)의 분모
    "ka": "CASE WHEN p.team_kill > 0 THEN p.kills + p.assists END",
    "tk_ka": "CASE WHEN p.team_kill > 0 THEN p.team_kill END",     # 킬 관여율의 분모
    "cr_gain": "CASE WHEN p.credit_gain > 0 THEN p.credit_gain END",
    "cr_animal": "CASE WHEN p.credit_gain > 0 THEN p.credit_animal END",
}

_WHERE = f"p.credit_8m >= 0 AND p.play_seconds >= {MIN_SECONDS}"
_VALUES = ", ".join([f"('{f.key}', ({f.expr})::float8)" for f in FACTORS]
                    + [f"('{k}', ({expr})::float8)" for k, expr in STRUCTURE.items()])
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
    """지표 값으로 4등분(같은 시간 지표는 생존 분마다 따로)해 아래·위 25%의 평균 등수, TOP3 비율, 표준편차,
    그리고 판 안에서 번 RP 평균(RP가 없는 일반 게임은 None)."""
    band, params = _band_sql(lo, hi)
    part = "p.play_seconds / 60" if f.by_time else "0"
    minute = f"AND p.play_seconds >= {f.min_minute * 60}" if f.min_minute else ""
    row = db.execute(f"""
        WITH s AS (
            SELECT p.game_rank AS r, CASE WHEN {_RANKED} THEN p.rp_in_game END::float8 AS rp,
                   ({f.expr})::float8 AS x, {part} AS tb
            FROM mt_player p
            WHERE p.game_id IN (SELECT game_id FROM mt_game WHERE patch = %s ORDER BY game_id DESC LIMIT {FACTOR_GAMES})
              AND {_WHERE} {minute} {band}
        ), t AS (
            SELECT r, rp, x, ntile(4) OVER (PARTITION BY tb ORDER BY x) AS q,
                   x - avg(x) OVER (PARTITION BY tb) AS d
            FROM s WHERE x IS NOT NULL
        )
        SELECT count(*), avg(r) FILTER (WHERE q = 1), avg(r) FILTER (WHERE q = 4),
               avg((r <= 3)::int) FILTER (WHERE q = 1), avg((r <= 3)::int) FILTER (WHERE q = 4), sqrt(avg(d * d)),
               avg(rp) FILTER (WHERE q = 1), avg(rp) FILTER (WHERE q = 4)
        FROM t""", [patch, *params]).fetchone()
    if not row or not row[0] or row[1] is None or row[2] is None:
        return None
    return tuple(None if v is None else float(v) for v in row)


def refresh_factors(db: Database, patch: str, *, force: bool = False) -> bool:
    """중요도(mt_factor). 무거운 계산이라 FACTOR_MAX_AGE 안에 계산한 게 있으면 건너뜁니다."""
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
    with db.transaction():
        db.execute("DELETE FROM mt_factor WHERE patch = %s", (patch,))
        if rows:
            db.executemany("INSERT INTO mt_factor(patch, band, key, n, lo_rank, hi_rank, lo_top3, hi_top3, sd,"
                           " lo_rp, hi_rp) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", rows)
    log.info("메타: %s 패치 진단 중요도 %d줄 갱신", patch, len(rows))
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
    lo_rp: float | None = None   # 지표 값 아래 25%가 판 안에서 번 RP 평균(일반 게임은 None)
    hi_rp: float | None = None

    @property
    def rp_gap(self) -> float | None:
        """지표가 좋은 쪽 25%와 나쁜 쪽 25%가 판 안에서 번 RP의 차이(양수 = 좋은 쪽이 더 범)."""
        if self.lo_rp is None or self.hi_rp is None:
            return None
        better_high = FACTOR_BY_KEY[self.key].higher_better
        return (self.hi_rp - self.lo_rp) if better_high else (self.lo_rp - self.hi_rp)

    @property
    def rp_per_sd(self) -> float | None:
        """지표가 1 표준편차 좋아질 때 함께 나타난 판당 RP 차이."""
        return None if self.rp_gap is None else self.rp_gap / 2.54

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
        rows = db.execute("SELECT key, n, lo_rank, hi_rank, lo_top3, hi_top3, sd, lo_rp, hi_rp FROM mt_factor"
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

    def total(self, key: str, character: int | None, minutes: range) -> tuple[int, float]:
        """(건수, 합계). 비율(킬 관여율, 사냥 비중)을 합계끼리 나눠 구할 때 씁니다."""
        n = total = 0.0
        for tb in minutes:
            c = self.cells.get((character, tb), {}).get(key)
            if c:
                n += c[0]
                total += c[1]
        return int(n), total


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
