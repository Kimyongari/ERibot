"""시야 점수와 성적의 관계.

경기 단위 기록(mt_player)의 시야 점수(API viewContribution), 설치한 카메라, 게임에 있던 시간을 씁니다.
시야 점수는 오래 살아남을수록 쌓이므로 순위와 저절로 엮입니다. 그래서 '분당 시야'(생존 시간으로 나눈 값)로
한 번 더 비교해 생존 시간의 영향을 덜어 냅니다. 요약표가 아니라 경기 단위 기록이라 남아 있는 패치만 볼 수 있습니다.
"""

from erbot.meta.stats import MetaStats, Scope, pct
from erbot.meta.tiers import TIERS

GROUPS = 5            # 5분위
MIN_ROWS = 100        # 이보다 적으면 분위 비교를 하지 않음
MIN_SECONDS = 180     # 3분도 못 있은 판(초반 탈락·이탈)은 분당 값이 튀어서 뺌


def _where(scope: Scope, character: int | None) -> tuple[str, list]:
    sql = (" FROM mt_player p JOIN mt_game g USING (game_id) WHERE g.patch = ANY(%s) AND p.view_score >= 0"
           " AND p.play_seconds >= %s")
    params: list = [scope.patches, MIN_SECONDS]
    if scope.min_bucket >= 0:
        sql += " AND p.mmr_before >= %s"
        params.append(scope.min_bucket)
    if scope.max_bucket is not None:
        sql += " AND p.mmr_before < %s"
        params.append(scope.max_bucket)
    if character is not None:
        sql += " AND p.character = %s"
        params.append(character)
    return sql, params


def _corr(value: float | None) -> str:
    return "계산 불가(값이 모두 같음)" if value is None else f"{value:+.2f}"


def _tier_case() -> str:
    parts = [f"WHEN p.mmr_before >= {rp} THEN '{name}'" for name, rp in reversed(TIERS)]
    return "CASE " + " ".join(parts) + " ELSE '모름' END"


def vision_stats(stats: MetaStats, character: str | None = None, version: str | None = None,
                 min_rp: int | None = None, tier: str | None = None) -> str:
    scope = stats.scope(version, min_rp, tier)
    if isinstance(scope, str):
        return scope
    code, cname = None, None
    if character:
        found = stats.character(character)
        if isinstance(found, str):
            return found
        code, cname = found
    db = stats.db
    where, params = _where(scope, code)
    per_min = "(p.view_score * 60.0 / p.play_seconds)"
    head = db.execute(
        f"SELECT count(*), count(DISTINCT p.game_id), avg(p.view_score), avg({per_min}), avg(p.cameras),"
        f" corr(p.view_score, p.game_rank), corr({per_min}, p.game_rank)" + where, params).fetchone()
    target = f"{cname} " if cname else ""
    title = f"{target}시야 점수와 성적 ({scope.label}, {scope.rp_label})"
    if not head[0]:
        missing = db.execute("SELECT count(*) FROM mt_player p JOIN mt_game g USING (game_id)"
                             " WHERE g.patch = ANY(%s) AND p.view_score IS NULL", (scope.patches,)).fetchone()[0]
        note = f" 아직 시야 점수를 채우지 못한 기록이 {missing:,}개 있습니다." if missing else ""
        return f"{title}\n시야 점수가 있는 기록이 없습니다.{note}"
    out = [title,
           f"- 표본: 플레이어 기록 {head[0]:,}개(경기 {head[1]:,}판, {MIN_SECONDS // 60}분 안에 끝난 기록 제외)",
           f"- 평균: 시야 점수 {head[2]:.1f}, 분당 시야 {head[3]:.2f}, 설치한 카메라 {head[4]:.1f}개",
           f"- 순위와의 상관계수: 시야 점수 {_corr(head[5])}, 분당 시야 {_corr(head[6])}"
           " (−1에 가까울수록 시야가 높을 때 순위가 좋음, 0 근처면 관계가 약함)"]
    if head[0] < MIN_ROWS:
        out.append(f"- 표본이 {head[0]}개뿐이라 구간별 비교는 하지 않습니다.")
    else:
        for label, expr in (("시야 점수", "p.view_score"), ("분당 시야", per_min)):
            rows = db.execute(
                "SELECT q, min(v), max(v), avg(v), avg(rank), avg(win::int), avg((rank <= 3)::int),"
                " avg(gain), count(*)"
                f" FROM (SELECT {expr} v, p.game_rank rank, p.victory win, p.mmr_gain gain,"
                f" ntile({GROUPS}) OVER (ORDER BY {expr}) q" + where + ") t GROUP BY q ORDER BY q",
                params).fetchall()
            out.append(f"[{label} 5분위: 낮은 20% → 높은 20%]")
            for r in rows:
                fmt = (lambda x: f"{x:.0f}") if label == "시야 점수" else (lambda x: f"{x:.2f}")
                gain = f" · 평균 RP {r[7]:+.1f}" if r[7] is not None else ""
                out.append(f"  {r[0]}. {fmt(r[1])}~{fmt(r[2])}: 평균 순위 #{r[4]:.2f} · 승률 {pct(r[5])}"
                           f" · TOP3 {pct(r[6])}{gain} ({r[8]:,}개)")
    if not tier and not min_rp:
        rows = db.execute(
            f"SELECT {_tier_case()} t, count(*), avg(p.view_score), avg({per_min}), avg(p.cameras)" + where
            + " AND p.mmr_before IS NOT NULL GROUP BY t ORDER BY min(p.mmr_before)", params).fetchall()
        if rows:
            out.append("[티어별 평균 (경기 직전 RP 기준)]")
            for r in rows:
                note = " (표본 적음)" if r[1] < MIN_ROWS else ""
                out.append(f"  {r[0]}: 시야 점수 {r[2]:.1f} · 분당 {r[3]:.2f} · 카메라 {r[4]:.1f}개 ({r[1]:,}개){note}")
    if code is None:
        rows = db.execute(
            f"SELECT p.character, count(*), avg({per_min}) m" + where
            + f" GROUP BY p.character HAVING count(*) >= {MIN_ROWS} ORDER BY m DESC", params).fetchall()
        if len(rows) >= 6:
            def names(rs):
                return ", ".join(f"{stats.gd.character_name(r[0])} {r[2]:.2f}" for r in rs)
            out.append(f"- 분당 시야가 높은 실험체: {names(rows[:5])}")
            out.append(f"- 분당 시야가 낮은 실험체: {names(rows[-5:][::-1])}")
    out.append("주의: 시야 점수는 오래 살아남을수록 쌓여서 순위와 저절로 엮입니다. 생존 시간을 덜어 낸 '분당 시야'"
               " 쪽이 시야 자체의 효과에 더 가깝고, 그래도 상관관계일 뿐 원인이라고 단정할 수는 없습니다.")
    out.append(f"📊 표본: {scope.label} 랭크 스쿼드(에리봇이 모은 경기 단위 기록), 시야 점수 = API viewContribution")
    return "\n".join(out)
