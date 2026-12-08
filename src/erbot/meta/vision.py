"""시야 점수와 성적의 관계.

경기 단위 기록(mt_player)의 시야 점수(API viewContribution), 설치한 카메라, 게임에 있던 시간을 씁니다.
시야 점수는 오래 살아남을수록 쌓이므로 순위와 저절로 엮입니다. 그래서 '분당 시야'(생존 시간으로 나눈 값)로
한 번 더 비교해 생존 시간의 영향을 덜어 냅니다. 요약표가 아니라 경기 단위 기록이라 남아 있는 패치만 볼 수 있습니다.
"""

from erbot.gamedata.constants import ROLE_KO
from erbot.meta.stats import ROLE_NOTE, MetaStats, Scope, patch_mark, pct
from erbot.meta.tiers import TIERS

GROUPS = 5            # 5분위
MIN_ROWS = 100        # 이보다 적으면 분위 비교를 하지 않음
MIN_SECONDS = 180     # 3분도 못 있은 판(초반 탈락·이탈)은 분당 값이 튀어서 뺌


def _where(scope: Scope, character: int | None, min_seconds: int = MIN_SECONDS,
           require_vision: bool = True, characters: list[int] | None = None) -> tuple[str, list]:
    sql = " FROM mt_player p JOIN mt_game g USING (game_id) WHERE g.patch = ANY(%s)"
    params: list = [scope.patches]
    if require_vision:
        sql += " AND p.view_score >= 0"
    if min_seconds:
        sql += " AND p.play_seconds >= %s"
        params.append(min_seconds)
    if scope.min_bucket >= 0:
        sql += " AND p.mmr_before >= %s"
        params.append(scope.min_bucket)
    if scope.max_bucket is not None:
        sql += " AND p.mmr_before < %s"
        params.append(scope.max_bucket)
    if character is not None:
        sql += " AND p.character = %s"
        params.append(character)
    if characters is not None:
        sql += " AND p.character = ANY(%s)"
        params.append(characters)
    return sql, params


def _corr(value: float | None) -> str:
    return "계산 불가(값이 모두 같음)" if value is None else f"{value:+.2f}"


def _tier_case() -> str:
    parts = [f"WHEN p.mmr_before >= {rp} THEN '{name}'" for name, rp in reversed(TIERS)]
    return "CASE " + " ".join(parts) + " ELSE '모름' END"


def vision_stats(stats: MetaStats, character: str | None = None, version: str | None = None,
                 min_rp: int | None = None, tier: str | None = None, role: str | None = None) -> str:
    """role: 역할군(서포터, 탱커 ...)이면 그 역할군 실험체만(주 역할·보조 역할 모두)."""
    scope = stats.scope(version, min_rp, tier)
    if isinstance(scope, str):
        return scope
    code, cname = None, None
    if character:
        found = stats.character(character)
        if isinstance(found, str):
            return found
        code, cname = found
    rf = None if code is not None else stats.role_filter(role)
    if isinstance(rf, str):
        return rf
    db = stats.db
    where, params = _where(scope, code, characters=sorted(rf.codes) if rf else None)
    per_min = "(p.view_score * 60.0 / p.play_seconds)"
    head = db.execute(
        f"SELECT count(*), count(DISTINCT p.game_id), avg(p.view_score), avg({per_min}), avg(p.cameras),"
        f" corr(p.view_score, p.game_rank), corr({per_min}, p.game_rank)" + where, params).fetchone()
    target = f"{cname} " if cname else (f"역할군 {rf.label} " if rf else "")
    title = f"{target}시야 점수와 성적 ({scope.label}, {scope.rp_label})"
    if not head[0]:
        missing = db.execute("SELECT count(*) FROM mt_player p JOIN mt_game g USING (game_id)"
                             " WHERE g.patch = ANY(%s) AND p.view_score IS NULL", (scope.patches,)).fetchone()[0]
        note = f" 아직 시야 점수를 채우지 못한 기록이 {missing:,}개 있습니다." if missing else ""
        return f"{title}\n시야 점수가 있는 기록이 없습니다.{note}"
    out = [title] + ([rf.describe(stats.gd)] if rf else []) + [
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
    if head[0] >= MIN_ROWS:
        band = ("CASE WHEN p.play_seconds < 600 THEN 1 WHEN p.play_seconds < 900 THEN 2"
                " WHEN p.play_seconds < 1200 THEN 3 ELSE 4 END")
        rows = db.execute(
            "SELECT b, t, count(*), avg(rank), avg(win::int), avg(v) FROM (SELECT " + band + " b,"
            " ntile(3) OVER (PARTITION BY " + band + " ORDER BY p.view_score) t, p.game_rank rank, p.victory win,"
            " p.view_score v" + where + ") x WHERE t IN (1, 3) GROUP BY b, t ORDER BY b, t", params).fetchall()
        by_band: dict[int, dict[int, tuple]] = {}
        for r in rows:
            by_band.setdefault(r[0], {})[r[1]] = r
        names = {1: "10분 전 탈락", 2: "10~15분", 3: "15~20분", 4: "20분 이상"}
        lines = []
        for b, d in sorted(by_band.items()):
            if 1 in d and 3 in d and min(d[1][2], d[3][2]) >= 30:
                lo, hi = d[1], d[3]
                lines.append(f"  {names[b]}: 시야 하위 1/3(평균 {lo[5]:.0f}) {lo[3]:.2f}등·승률 {pct(lo[4])}"
                             f" vs 상위 1/3(평균 {hi[5]:.0f}) {hi[3]:.2f}등·승률 {pct(hi[4])}")
        if lines:
            out.append("[같은 생존 시간대끼리 비교: 시야 하위 1/3 vs 상위 1/3]")
            out += lines
    if not tier and not min_rp:
        rows = db.execute(
            f"SELECT {_tier_case()} t, count(*), avg(p.view_score), avg({per_min}), avg(p.cameras)" + where
            + " AND p.mmr_before IS NOT NULL GROUP BY t ORDER BY min(p.mmr_before)", params).fetchall()
        if rows:
            out.append("[티어별 평균 (경기 직전 RP 기준)]")
            for r in rows:
                note = " (표본 적음)" if r[1] < MIN_ROWS else ""
                out.append(f"  {r[0]}: 시야 점수 {r[2]:.1f} · 분당 {r[3]:.2f} · 카메라 {r[4]:.1f}개 ({r[1]:,}개){note}")
    if code is None and rf is None:
        roles = stats.gd.character_roles
        rows = db.execute(f"SELECT p.character, count(*), sum(p.view_score), sum({per_min}), sum(p.cameras)"
                          + where + " GROUP BY p.character", params).fetchall()
        by_role: dict[str, list[float]] = {}
        for r in rows:
            role = roles.get(r[0], (None, None))[0]
            if role:
                acc = by_role.setdefault(role, [0, 0.0, 0.0, 0.0])
                for i in range(4):
                    acc[i] += float(r[i + 1])
        if by_role:
            out.append("[역할군별 평균 (주 역할 기준)]")
            for role in sorted(by_role, key=lambda k: -by_role[k][2] / by_role[k][0]):
                n, v, m, c = by_role[role]
                note = " (표본 적음)" if n < MIN_ROWS else ""
                out.append(f"  {ROLE_KO[role]}: 시야 점수 {v / n:.1f} · 분당 {m / n:.2f} · 카메라 {c / n:.1f}개"
                           f" ({int(n):,}개){note}")
    if code is None:
        rows = db.execute(
            f"SELECT p.character, count(*), avg({per_min}) m" + where
            + f" GROUP BY p.character HAVING count(*) >= {MIN_ROWS} ORDER BY m DESC", params).fetchall()
        if len(rows) >= 6:
            def names(rs):
                return ", ".join(f"{stats.gd.character_name(r[0])} {r[2]:.2f}" for r in rs)
            out.append(f"- 분당 시야가 높은 실험체: {names(rows[:5])}")
            out.append(f"- 분당 시야가 낮은 실험체: {names(rows[-5:][::-1])}")
    if rf:
        out.append(ROLE_NOTE)
    out.append("주의: 시야 점수는 오래 살아남을수록 쌓여서 순위와 저절로 엮입니다. '같은 생존 시간대끼리 비교'와"
               " '분당 시야'가 시야 자체의 효과에 더 가깝고, 그래도 상관관계일 뿐 원인이라고 단정할 수는 없습니다.")
    out.append(f"📊 표본: {scope.label} {stats.mode_label}(에리봇이 모은 경기 단위 기록),"
               " 시야 점수 = API viewContribution")
    out.append(patch_mark(scope))
    return "\n".join(out)
