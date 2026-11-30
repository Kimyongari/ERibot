"""플레이 성향 분석: 이번 시즌 최근 경기(모드별)를 같은 실험체·비슷한 RP의 평균과 견줘 성향과 보완점을 찾습니다.

- 표본: records.service.mode_report로 그 모드(기본 랭크)의 이번 시즌 최근 경기만 모읍니다. 다른 모드를 많이 해도
  판수가 모자라지 않게 최근 경기 목록을 넘겨 가며 찾습니다.
- 비교 기준: 플레이어가 한 실험체마다 따로 구하고(같은 실험체·무기, 랭크는 RP ±1000, 경기 단위 기록) 판수만큼
  가중 평균합니다. 탱커는 원래 맞는 피해가 많고 원거리는 딜이 높으니 실험체를 맞춰야 공정합니다.
  일반·코발트는 각자 모은 표본(erbot_normal, erbot_cobalt 스키마)과 비교합니다.
- 코발트 프로토콜은 4인 2팀이라 등수 대신 승률로 보고, RP가 없어 판당 RP도 보지 않습니다.
- 성향 이름은 규칙으로 붙이고, 강점·보완 후보는 기준 대비 차이가 큰 지표만 고릅니다(없으면 '없음'이라고 씀).
"""

from collections import Counter
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.records.service import MatchRecord, PlayerReport

RP_SPAN = 1000
MIN_BASE = 30
MIN_GAMES = 5
HIGH, LOW = 1.15, 0.85   # 기준 대비 이 비율을 넘거나 밑돌면 '높음/낮음'
EXPOSED = 1.25           # 받은 피해가 기준의 이만큼을 넘으면 '많이 노출됨'
TAKEN = "분당 받은 피해"


def _per_min(value, m: MatchRecord):
    return value * 60 / m.play_seconds if m.play_seconds and value is not None else None


# (이름, 경기 단위 기록 SQL 식, 플레이어 값 함수, 높을수록 좋은지: True/False/None=좋고 나쁨 없음)
_COMMON = [
    ("TK(팀 킬 관여)", "avg(team_kill)", lambda m: m.team_kills, True),
    ("킬", "avg(kills)", lambda m: m.kills, True),
    ("데스", "avg(deaths)", lambda m: m.deaths, False),
    ("분당 딜", "avg(damage * 60.0 / play_seconds)", lambda m: _per_min(m.damage, m), True),
    (TAKEN, "avg(damage_taken * 60.0 / play_seconds)", lambda m: _per_min(m.damage_taken, m), None),
    ("분당 시야", "avg(view_score * 60.0 / play_seconds) FILTER (WHERE view_score >= 0)",
     lambda m: _per_min(m.view_score, m), True),
    ("분당 야생동물", "avg(monster_kill * 60.0 / play_seconds)", lambda m: _per_min(m.monster_kill, m), True),
]
SQUAD_METRICS = [
    ("평균 등수", "avg(game_rank)", lambda m: m.rank, False),
    ("TOP3 비율", "avg((game_rank <= 3)::int)", lambda m: 1.0 if m.rank <= 3 else 0.0, True),
    *_COMMON,
    ("판당 RP", "avg(mmr_gain)", lambda m: m.mmr_gain, True),
]
COBALT_METRICS = [
    ("승률", "avg(victory::int)", lambda m: 1.0 if m.victory else 0.0, True),
    *_COMMON,
]
PERCENT = {"TOP3 비율", "승률"}


def metrics_for(mode: str) -> list:
    return COBALT_METRICS if mode == "코발트" else SQUAD_METRICS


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

    def fmt(self, x: float) -> str:
        return f"{x * 100:.0f}%" if self.name in PERCENT else f"{x:,.1f}"

    def line(self) -> str:
        note = " · 많으면 교전에 많이 노출됐다는 뜻(좋고 나쁨은 역할에 따라 다름)" if self.name == TAKEN else ""
        if self.base is None:
            return f"- {self.name}: {self.fmt(self.mine)} (비교 기준 없음){note}"
        if self.name == "판당 RP" or self.base <= 0:
            diff = f"{self.mine - self.base:+.1f}"
        else:
            diff = f"{(self.mine / self.base - 1) * 100:+.0f}%"
        return f"- {self.name}: {self.fmt(self.mine)} (기준 {self.fmt(self.base)}, {diff}){note}"

    def good(self) -> bool:
        if self.name == "판당 RP":
            return self.base is not None and self.mine - self.base >= 10
        r = self.ratio
        if r is None or self.higher_better is None:
            return False
        return r >= HIGH if self.higher_better else r <= LOW

    def bad(self) -> bool:
        if self.name == "판당 RP":
            return self.base is not None and self.mine - self.base <= -10
        r = self.ratio
        if r is None or self.higher_better is None:
            return False
        return r <= LOW if self.higher_better else r >= HIGH

    def gap(self) -> float:
        """기준보다 얼마나 나쁜지(클수록 나쁨). 보완 후보 정렬용."""
        if self.name == "판당 RP":   # 차이(RP)를 비율 지표와 비슷한 크기로 맞춤(20 RP ≈ 100%)
            return ((self.base or 0) - self.mine) / 20
        r = self.ratio or 1
        return 1 - r if self.higher_better else r - 1


def _baseline(db: Database, matches: list[MatchRecord], rp: int | None, mode: str) -> tuple[dict, int]:
    """실험체별 기준을 판수로 가중 평균."""
    metrics = metrics_for(mode)
    per_char = Counter((m.character_code, m.weapon_code) for m in matches if m.character_code)
    sums: dict[str, float] = Counter()
    weights: dict[str, float] = Counter()
    sample = 0
    exprs = ", ".join(e for _, e, _, _ in metrics)
    patches = [r[0] for r in db.execute("SELECT DISTINCT patch FROM mt_game").fetchall()]
    for (char, weapon), games in per_char.items():
        base_sql = (f"SELECT count(*), {exprs} FROM mt_player p JOIN mt_game g USING (game_id)"
                    " WHERE g.patch = ANY(%s) AND p.character = %s AND p.weapon = %s AND p.play_seconds >= 180")
        params: list = [patches, char, weapon]
        row = None
        if rp is not None and mode == "랭크":
            row = db.execute(base_sql + " AND p.mmr_before BETWEEN %s AND %s",
                             [*params, rp - RP_SPAN, rp + RP_SPAN]).fetchone()
        if row is None or row[0] < MIN_BASE:
            row = db.execute(base_sql, params).fetchone()
        if row[0] < MIN_BASE:
            continue
        sample += row[0]
        for (name, _, _, _), value in zip(metrics, row[1:], strict=True):
            if value is not None:
                sums[name] += float(value) * games
                weights[name] += games
    return {name: (sums[name] / weights[name] if weights[name] else None) for name, _, _, _ in metrics}, sample


def _styles(m: dict[str, Metric], mode: str = "랭크") -> list[str]:
    def r(name: str) -> float | None:
        return m[name].ratio if name in m else None

    combat = [x for x in (r("킬"), r("TK(팀 킬 관여)"), r("분당 딜")) if x is not None]
    combat_score = sum(combat) / len(combat) if combat else None
    if mode == "코발트":   # 2팀이라 등수 대신 승률로 성적을 봄
        result_good = (r("승률") or 1) >= 1.1
        result_bad = (r("승률") or 1) <= 0.9
        subj, topic, word = "승률이", "승률은", "승률"
    else:
        result_good = (r("평균 등수") or 1) < 0.95 or (r("TOP3 비율") or 1) >= HIGH   # 등수는 낮을수록 좋음
        result_bad = (r("평균 등수") or 1) > 1.05 or (r("TOP3 비율") or 1) <= LOW
        subj, topic, word = "등수가", "등수는", "등수"
    out = []
    if combat_score is not None:
        if combat_score >= HIGH and result_good:
            out.append(f"캐리형: 교전 지표와 {word} 모두 기준보다 좋음")
        elif combat_score >= HIGH:
            out.append(f"공격형: 킬·딜은 기준보다 많지만 {topic} 기준과 비슷하거나 낮음")
        elif combat_score <= LOW and result_good:
            out.append(f"안정형(운영형): 킬·딜은 적지만 {subj} 좋음")
        elif combat_score <= LOW and result_bad:
            out.append(f"고전 중: 교전 지표와 {word} 모두 기준보다 낮음")
        elif combat_score <= LOW:
            out.append(f"교전 소극형: 킬·딜이 기준보다 적고 {topic} 기준과 비슷함")
        elif result_good:
            out.append(f"운영형: 교전은 기준과 비슷한데 {subj} 기준보다 좋음(판단·생존으로 성적을 챙김)")
        elif result_bad:
            out.append(f"마무리 아쉬움: 교전은 기준과 비슷한데 {subj} 기준보다 낮음")
        else:
            out.append(f"균형형: 교전과 {word} 모두 기준과 비슷함")
    if "판당 RP" in m and m["판당 RP"].base is not None:
        if m["판당 RP"].mine - m["판당 RP"].base >= 10 and not result_good:
            out.append("점수 효율형: 등수에 비해 RP를 많이 범(킬 점수 비중이 큼)")
    if (x := r("분당 시야")) is not None:
        out.append("시야 관리가 좋음" if x >= HIGH else "시야 관리가 부족함" if x <= LOW else "")
    if (x := r("데스")) is not None and x >= HIGH:
        out.append("자주 쓰러짐(데스가 기준보다 많음)")
    if (x := r(TAKEN)) is not None and x >= EXPOSED:
        out.append("많이 노출됨(받은 피해가 기준보다 많음)")
    if (x := r("분당 야생동물")) is not None:
        out.append("파밍 위주" if x >= HIGH else "파밍이 적음" if x <= LOW else "")
    return [s for s in out if s]


def analyze_style(db: Database, report: PlayerReport, mode: str | None = None) -> str:
    """report는 mode_report(그 모드의 이번 시즌 경기만). db는 그 모드의 표본 스키마 연결."""
    mode = mode or (report.mode if report.mode != "전체" else "랭크")
    matches = [m for m in report.matches if m.play_seconds]
    s = report.season
    mode_name = "코발트 프로토콜" if mode == "코발트" else f"{mode} 게임"
    rp = f", RP {s.mmr:,}{f' ({s.tier})' if s.tier else ''}" if mode == "랭크" and s.mmr is not None else ""
    head = f"{report.nickname} 플레이 성향 분석 ({mode_name}, 이번 시즌 최근 {len(matches)}판{rp})"
    if len(matches) < MIN_GAMES:
        scanned = f"최근 경기 {report.scanned}판을 훑었지만 " if report.scanned else ""
        ranked_total = f" (이번 시즌 랭크 전체는 {s.ranked_games}판)" if mode == "랭크" and s.ranked_games else ""
        games_word = f"{mode_name.removesuffix(' 게임')} 경기"
        return head + (f"\n{scanned}이번 시즌 {games_word}가 {len(matches)}판뿐이라 성향을 판단하기 어렵습니다"
                       f"({MIN_GAMES}판 이상 필요){ranked_total}.")
    base, sample = _baseline(db, matches, s.mmr, mode)
    metrics: dict[str, Metric] = {}
    for name, _, fn, better in metrics_for(mode):
        values = [v for v in (fn(m) for m in matches) if v is not None]
        if values:
            metrics[name] = Metric(name, sum(values) / len(values), base.get(name), better)
    chars = Counter(m.character for m in matches).most_common(3)
    compare = (f"같은 실험체·무기, 비슷한 RP(±{RP_SPAN:,})" if mode == "랭크"
               else f"같은 실험체·무기의 {mode_name}")
    out = [head,
           f"- 주로 한 실험체: {', '.join(f'{c} {n}판' for c, n in chars)}",
           f"- 비교 기준: {compare} 경기 {sample:,}개를 판수만큼 섞은 평균 (3분 안에 끝난 판 제외)",
           "[지표: 이 플레이어 평균 vs 기준]"]
    out += [m.line() for m in metrics.values()]
    out.append("[성향 판정(규칙 기반)]")
    out += [f"- {x}" for x in _styles(metrics, mode)] or ["- 뚜렷한 성향 없음"]
    strong = [m for m in metrics.values() if m.good()]
    weak = sorted((m for m in metrics.values() if m.bad()), key=lambda m: -m.gap())[:4]
    out.append("[강점 후보: 기준보다 뚜렷이 좋은 지표]")
    out += [f"- {m.name}" for m in strong] or ["- 없음(기준보다 뚜렷이 좋은 지표 없음)"]
    out.append("[보완 후보: 기준보다 뚜렷이 뒤처진 지표]")
    out += [f"- {m.name}" for m in weak] or ["- 없음(모든 지표가 기준과 비슷하거나 좋음). 억지로 약점을 만들지 마세요"]
    rule = ("코발트는 4인 2팀이라 등수 대신 승률로 봅니다(기준 승률 약 50%)." if mode == "코발트"
            else "순위는 3인 1팀의 팀 순위입니다(보통 8팀, 7팀으로 시작하는 판도 있음).")
    out.append(f"참고: {len(matches)}판 기준이라 판수가 적으면 운의 영향이 큽니다. {rule}")
    out.append(f"📌 기준: {mode_name} · 이번 시즌 최근 {len(matches)}판 ({compare} 평균과 비교)")
    return "\n".join(out)
