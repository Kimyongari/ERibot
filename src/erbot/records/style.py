"""플레이 성향 분석: 이번 시즌 최근 랭크 경기를 같은 실험체·비슷한 RP의 평균과 견줘 성향과 보완점을 찾습니다.

비교 기준은 플레이어가 한 실험체마다 따로 구하고(같은 패치 묶음·실험체·RP ±1000, 경기 단위 기록),
판수만큼 가중 평균합니다. 탱커는 원래 맞는 피해가 많고 원거리는 딜이 높으니 실험체를 맞춰야 공정합니다.
지표마다 '기준 대비 몇 %'로 보고, 몇 가지 규칙으로 성향 이름을 붙입니다. 문장은 에이전트가 이 근거로 씁니다.
"""

from collections import Counter
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.records.service import MatchRecord, PlayerReport

RP_SPAN = 1000
MIN_BASE = 30
MIN_GAMES = 5
HIGH, LOW = 1.15, 0.85   # 기준 대비 이 비율을 넘거나 밑돌면 '높음/낮음'

# (이름, 경기 단위 기록 SQL 식, 플레이어 값 함수, 높을수록 좋은지)
METRICS = [
    ("평균 등수", "avg(game_rank)", lambda m: m.rank, False),
    ("TOP3 비율", "avg((game_rank <= 3)::int)", lambda m: 1.0 if m.rank <= 3 else 0.0, True),
    ("TK(팀 킬 관여)", "avg(team_kill)", lambda m: m.team_kills, True),
    ("킬", "avg(kills)", lambda m: m.kills, True),
    ("데스", "avg(deaths)", lambda m: m.deaths, False),
    ("분당 딜", "avg(damage * 60.0 / play_seconds)", lambda m: m.damage * 60 / m.play_seconds if m.play_seconds
     else None, True),
    ("분당 받은 피해", "avg(damage_taken * 60.0 / play_seconds)",
     lambda m: m.damage_taken * 60 / m.play_seconds if m.play_seconds and m.damage_taken is not None else None, None),
    ("분당 시야", "avg(view_score * 60.0 / play_seconds) FILTER (WHERE view_score >= 0)",
     lambda m: m.view_score * 60 / m.play_seconds if m.play_seconds and m.view_score is not None else None, True),
    ("분당 야생동물", "avg(monster_kill * 60.0 / play_seconds)",
     lambda m: m.monster_kill * 60 / m.play_seconds if m.play_seconds and m.monster_kill is not None else None, True),
    ("판당 RP", "avg(mmr_gain)", lambda m: m.mmr_gain, True),
]


@dataclass
class Metric:
    name: str
    mine: float
    base: float | None
    higher_better: bool | None

    @property
    def ratio(self) -> float | None:
        if self.base is None or self.base == 0:
            return None
        return self.mine / self.base

    def line(self) -> str:
        fmt = (lambda x: f"{x * 100:.0f}%") if self.name == "TOP3 비율" else (lambda x: f"{x:,.1f}")
        if self.base is None:
            return f"- {self.name}: {fmt(self.mine)} (비교 기준 없음)"
        if self.name == "판당 RP" or self.base <= 0:
            diff = f"{self.mine - self.base:+.1f}"
        else:
            diff = f"{(self.mine / self.base - 1) * 100:+.0f}%"
        return f"- {self.name}: {fmt(self.mine)} (기준 {fmt(self.base)}, {diff})"


def _season_ranked(report: PlayerReport) -> list[MatchRecord]:
    season_id = report.season.season_id
    return [m for m in report.matches if m.ranked and m.season_id in (None, season_id)]


def _baseline(db: Database, matches: list[MatchRecord], rp: int | None) -> tuple[dict[str, float | None], int]:
    """실험체별 기준을 판수로 가중 평균."""
    per_char = Counter((m.character_code, m.weapon_code) for m in matches if m.character_code)
    sums: dict[str, float] = Counter()
    weights: dict[str, float] = Counter()
    sample = 0
    exprs = ", ".join(e for _, e, _, _ in METRICS)
    patches = [r[0] for r in db.execute("SELECT DISTINCT patch FROM mt_game").fetchall()]
    for (char, weapon), games in per_char.items():
        base_sql = (f"SELECT count(*), {exprs} FROM mt_player p JOIN mt_game g USING (game_id)"
                    " WHERE g.patch = ANY(%s) AND p.character = %s AND p.weapon = %s AND p.play_seconds >= 180")
        params: list = [patches, char, weapon]
        row = None
        if rp is not None:
            row = db.execute(base_sql + " AND p.mmr_before BETWEEN %s AND %s",
                             [*params, rp - RP_SPAN, rp + RP_SPAN]).fetchone()
        if row is None or row[0] < MIN_BASE:
            row = db.execute(base_sql, params).fetchone()
        if row[0] < MIN_BASE:
            continue
        sample += row[0]
        for (name, _, _, _), value in zip(METRICS, row[1:], strict=True):
            if value is not None:
                sums[name] += float(value) * games
                weights[name] += games
    return {name: (sums[name] / weights[name] if weights[name] else None) for name, _, _, _ in METRICS}, sample


def _styles(m: dict[str, Metric]) -> list[str]:
    def r(name: str) -> float | None:
        return m[name].ratio if name in m else None

    combat = [x for x in (r("킬"), r("TK(팀 킬 관여)"), r("분당 딜")) if x is not None]
    combat_score = sum(combat) / len(combat) if combat else None
    rank_good = (r("평균 등수") or 1) < 0.95            # 등수는 낮을수록 좋음
    rank_bad = (r("평균 등수") or 1) > 1.05
    top3_good = (r("TOP3 비율") or 1) >= HIGH
    out = []
    if combat_score is not None:
        if combat_score >= HIGH and rank_good:
            out.append("캐리형: 교전 지표와 등수가 모두 기준보다 좋음")
        elif combat_score >= HIGH:
            out.append("공격형: 킬·딜은 기준보다 많지만 등수는 기준과 비슷하거나 낮음(교전을 자주 걸어 점수를 버는 편)")
        elif combat_score <= LOW and (rank_good or top3_good):
            out.append("안정형(운영형): 킬·딜은 적지만 오래 살아남아 등수가 좋음")
        elif combat_score <= LOW and rank_bad:
            out.append("고전 중: 교전 지표와 등수가 모두 기준보다 낮음")
        else:
            out.append("균형형: 교전과 등수가 기준과 비슷함")
    if (x := r("판당 RP")) is not None and m["판당 RP"].base is not None:
        if m["판당 RP"].mine - m["판당 RP"].base >= 10 and not rank_good:
            out.append("점수 효율형: 등수에 비해 RP를 많이 범(킬 점수 비중이 큼)")
    if (x := r("분당 시야")) is not None:
        out.append("시야 관리가 좋음" if x >= HIGH else "시야 관리가 부족함" if x <= LOW else "")
    if (x := r("데스")) is not None and x >= HIGH:
        out.append("자주 쓰러짐(데스가 기준보다 많음)")
    if (x := r("분당 받은 피해")) is not None and x >= 1.25:
        out.append("많이 노출됨(받은 피해가 기준보다 많음)")
    if (x := r("분당 야생동물")) is not None:
        out.append("파밍 위주" if x >= HIGH else "파밍이 적음" if x <= LOW else "")
    return [s for s in out if s]


def analyze_style(db: Database, report: PlayerReport) -> str:
    matches = [m for m in _season_ranked(report) if m.play_seconds]
    s = report.season
    head = (f"{report.nickname} 플레이 성향 분석 (이번 시즌 최근 랭크 {len(matches)}판, "
            f"RP {s.mmr:,}{f' ({s.tier})' if s.tier else ''})" if s.mmr is not None
            else f"{report.nickname} 플레이 성향 분석 (이번 시즌 최근 랭크 {len(matches)}판)")
    if len(matches) < MIN_GAMES:
        return head + (f"\n이번 시즌 랭크 경기가 {len(matches)}판뿐이라 성향을 판단하기 어렵습니다"
                       f"({MIN_GAMES}판 이상 필요).")
    base, sample = _baseline(db, matches, s.mmr)
    metrics: dict[str, Metric] = {}
    for name, _, fn, better in METRICS:
        values = [v for v in (fn(m) for m in matches) if v is not None]
        if values:
            metrics[name] = Metric(name, sum(values) / len(values), base.get(name), better)
    chars = Counter(m.character for m in matches).most_common(3)
    out = [head,
           f"- 주로 한 실험체: {', '.join(f'{c} {n}판' for c, n in chars)}",
           f"- 비교 기준: 같은 실험체·무기, 비슷한 RP(±{RP_SPAN:,})의 경기 {sample:,}개를 판수만큼 섞은 평균"
           " (3분 안에 끝난 판 제외)",
           "[지표: 이 플레이어 평균 vs 기준]"]
    out += [m.line() for m in metrics.values()]
    styles = _styles(metrics)
    out.append("[성향 판정(규칙 기반)]")
    out += [f"- {x}" for x in styles] or ["- 뚜렷한 성향 없음"]
    # 판당 RP는 기준이 0 근처이거나 음수일 수 있어 비율 대신 차이로 봅니다
    ratio_metrics = [m for m in metrics.values()
                     if m.ratio is not None and m.higher_better is not None and m.name != "판당 RP"]
    weak = sorted(ratio_metrics, key=lambda m: (m.ratio if m.higher_better else 2 - m.ratio))
    weak = [m for m in weak if (m.ratio < LOW if m.higher_better else m.ratio > HIGH)][:3]
    rp = metrics.get("판당 RP")
    if rp and rp.base is not None and rp.mine - rp.base <= -10:
        weak.append(rp)
    if weak:
        out.append("[보완 후보: 기준보다 가장 뒤처진 지표]")
        out += [f"- {m.name}" for m in weak]
    out.append(f"참고: {len(matches)}판 기준이라 판수가 적으면 운의 영향이 큽니다."
               " 순위는 3인 1팀의 팀 순위입니다(보통 8팀, 7팀으로 시작하는 판도 있음).")
    return "\n".join(out)
