"""플레이 진단(랭크·일반 스쿼드): 등수와 관련이 큰 요인 순서로, 근거와 함께.

예전 성향 분석은 킬·딜·시야 평균을 실험체 평균과 그대로 견줬습니다. 그런데 이 값들은 오래 살수록 커져서,
일찍 떨어진 판이 많은 사람은 무엇이든 '부족'으로 나왔고(특히 시야), 무엇이 등수와 관련 있는지도 따지지 않았습니다.
여기서는 meta/factors.py의 원칙대로 봅니다.

1. 지표는 '정해진 시점까지의 값'(8분·12분)이나 '생존 시간이 같은 판끼리 비교한 값'만 씁니다.
2. 지표마다 실제 경기에서 잰 중요도(값이 좋은 25%와 나쁜 25%의 평균 등수 차이)를 붙이고, 그 순서로 보여 줍니다.
3. 판정은 두 조건을 모두 넘어야 합니다: 판마다 흔들리는 폭의 2배를 넘고(우연이 아님), 모집단 표준편차의 Z_FLAG배를
   넘음(실제로 의미 있는 크기). 넘으면 그 차이가 평균 등수로 얼마에 해당하는지(관련 크기)를 함께 적습니다.
4. 등수와 관련이 약한 지표(시야, 분당 딜 등)는 '참고'로만 보여 주고 약점으로 지목하지 않습니다.
5. 탈락 시점, 사망 기록(누구에게·무엇으로·어디서), 잘 풀린 판과 안 풀린 판의 차이, RP 구조를 따로 보여 줍니다.

상관관계이지 원인이 증명된 것은 아니라서, 도구 결과에도 '함께 나타난 차이'라고 적습니다.
"""

import math
from collections import Counter
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.gamedata.constants import AREA_KO, WEAPON_ENUM_KO
from erbot.gamedata.repository import GameData
from erbot.meta.factors import (
    CP8,
    FACTORS,
    MIN_SECONDS,
    Factor,
    Grid,
    Importance,
    baseline_grid,
    importance,
    rp_by_rank,
)
from erbot.records.service import MatchRecord, PlayerReport

MIN_GAMES = 5          # 지표 하나를 판정하는 데 필요한 판 수
MIN_BASE = 30          # 비교 기준으로 쓰는 최소 표본
MIN_POPULATION = 2000  # 비교 기준 전체 표본이 이보다 적으면 진단하지 않음(예전 분석으로 대신)
NOISE_Z = 2.0          # 기준과의 차이가 판마다 흔들리는 폭(표준오차)의 이 배수를 넘으면 '뚜렷함'(약 95%)
TREND_Z = 1.5          # 이 배수를 넘으면 '그런 편'(약 87%, 확실하지는 않음)
Z_FLAG = 0.25          # 그리고 모집단 표준편차의 이만큼은 벗어나야 강점·보완으로 침
IMPACT_MIN = 0.1       # '먼저 볼 것'·'강점'에 올리는 최소 관련 크기(평균 등수)
EFFECT_BIG, EFFECT_MID = 0.7, 0.45   # 등수 영향 '큼'/'보통'의 경계(좋은 25%와 나쁜 25%의 평균 등수 차이)
REFERENCE_GAP = 0.3    # 중요도(평균 등수 차이)가 이보다 작으면 '참고 지표'
# (이름, 시작 분, 끝 분): 탈락 시점 구간. 생존 분 단위라 경계는 분으로 맞춤(자동 부활 종료는 약 8분 20초)
PHASES = [("초반(9분 전: 자동 부활 구간과 그 직후)", 0, 9), ("미들 전반(9~13분)", 9, 13),
          ("미들 후반(13~20분)", 13, 20), ("엔드(20분 이후: 최종 안전지대)", 20, 99)]


@dataclass
class Finding:
    factor: Factor
    imp: Importance | None
    mine: float
    base: float
    se: float | None      # (내 값 - 그 판의 기준)의 표준오차
    games: int

    @property
    def diff(self) -> float:
        return self.mine - self.base

    def beyond(self, z: float) -> bool:
        return self.se is None or abs(self.diff) > z * self.se

    @property
    def clear(self) -> bool:
        return self.beyond(NOISE_Z)

    @property
    def z(self) -> float | None:
        """모집단 표준편차로 본 차이(양수 = 유리한 쪽)."""
        if self.imp is None or self.imp.sd <= 0:
            return None
        sign = 1 if self.factor.higher_better else -1
        return sign * self.diff / self.imp.sd

    @property
    def impact(self) -> float | None:
        """이 차이와 함께 나타난 평균 등수 차이(양수 = 등수가 좋아지는 쪽)."""
        return None if self.z is None else self.z * self.imp.rank_per_sd

    @property
    def reference(self) -> bool:
        return self.factor.group == "참고" or self.imp is None or abs(self.imp.gap) < REFERENCE_GAP

    @property
    def verdict(self) -> str:
        """강점 / 보완(뚜렷함), 강점 경향 / 보완 경향(그런 편), 비슷, 판정 불가."""
        if self.games < MIN_GAMES or self.z is None:
            return "판정 불가"
        if not self.beyond(TREND_Z) or abs(self.z) < Z_FLAG:
            return "비슷"
        side = "강점" if self.z > 0 else "보완"
        return side if self.clear else f"{side} 경향"

    @property
    def listed(self) -> bool:
        return self.verdict not in ("비슷", "판정 불가") and abs(self.impact or 0) >= IMPACT_MIN

    def fmt(self, x: float) -> str:
        return f"{x:,.{self.factor.digits}f}"


def _tb(m: MatchRecord) -> int:
    return m.play_seconds // 60


def _expected(grid: Grid, f: Factor, character: int | None, tb: int) -> float | None:
    minutes = range(tb - 1, tb + 2) if f.by_time else range(f.min_minute, 60)
    e = grid.mean(f.key, character, minutes, MIN_BASE)
    if e is None and not f.by_char:
        e = grid.mean(f.key, None, minutes, MIN_BASE)
    return e


def evaluate(grid: Grid, imps: dict[str, Importance], matches: list[MatchRecord]) -> list[Finding]:
    out = []
    for f in FACTORS:
        mine, base = [], []
        for m in matches:
            if not m.raw or (f.min_minute and _tb(m) < f.min_minute):
                continue
            v = f.value(m.raw)
            e = _expected(grid, f, m.character_code, _tb(m))
            if v is not None and e is not None:
                mine.append(v)
                base.append(e)
        if not mine:
            continue
        n = len(mine)
        diffs = [a - b for a, b in zip(mine, base, strict=True)]
        mean = sum(diffs) / n
        se = math.sqrt(sum((d - mean) ** 2 for d in diffs) / (n - 1) / n) if n >= 2 else None
        out.append(Finding(f, imps.get(f.key), sum(mine) / n, sum(base) / n, se, n))
    return out


def _effect(x: Finding) -> str:
    """등수 영향 크기를 말로. 값이 좋은 25%와 나쁜 25%의 평균 등수 차이로 나눕니다."""
    if x.imp is None:
        return "자료 없음"
    gap = abs(x.imp.gap)
    for name, floor in (("큼", EFFECT_BIG), ("보통", EFFECT_MID), ("작음", REFERENCE_GAP)):
        if gap >= floor:
            return name
    return "거의 없음"


def _standing(x: Finding) -> str:
    """같은 점수대에서 어느 쯤인지(정규분포로 어림, 5% 단위). 양수 z = 유리한 쪽."""
    p_good = 0.5 * (1 + math.erf((x.z or 0.0) / math.sqrt(2)))
    if p_good >= 0.5:
        return f"상위 약 {min(50, max(5, round((1 - p_good) * 20) * 5))}%"
    return f"하위 약 {min(50, max(5, round(p_good * 20) * 5))}%"


# 판정을 표시 하나로: 뚜렷하면 🟢/🔴, 차이는 보이지만 판마다 흔들림이 커서 덜 뚜렷하면 🟡/🟠. 말로 단서를 달지 않습니다
MARK = {"강점": "🟢 강점", "강점 경향": "🟡 좋은 편", "비슷": "⚪ 평균 수준", "보완 경향": "🟠 아쉬운 편",
        "보완": "🔴 보완", "판정 불가": "⚪ 판정 불가"}


def _status(x: Finding) -> str:
    """사용자에게 그대로 보여 줄 한마디: 표시 + 같은 점수대에서의 위치."""
    v = x.verdict
    if v == "판정 불가":
        return f"{MARK[v]}(해당 판이 {MIN_GAMES}판 미만)"
    if v == "비슷":
        return f"{MARK[v]}(같은 점수대 평균과 뚜렷한 차이 없음)"
    return f"{MARK[v]}(같은 점수대 {_standing(x)} 수준)"


def _finding_lines(x: Finding, order: int | None = None) -> list[str]:
    f = x.factor
    kind = f"{f.min_minute}분 이상 산 판끼리 비교" if f.min_minute else "생존 시간이 같은 판끼리 비교"
    head = f"{order}. " if order else "- "
    lines = [f"{head}{f.label} · 등수 영향 {_effect(x)} ({'높을수록' if f.higher_better else '낮을수록'} 좋음)"]
    if x.imp is not None:
        worse, better = (x.imp.lo_rank, x.imp.hi_rank) if f.higher_better else (x.imp.hi_rank, x.imp.lo_rank)
        t3w, t3b = (x.imp.lo_top3, x.imp.hi_top3) if f.higher_better else (x.imp.hi_top3, x.imp.lo_top3)
        lines.append(f"   근거: 이 값이 좋은 쪽 25%는 TOP3에 {t3b:.0%} 들었고(평균 {better:.1f}등), 나쁜 쪽 25%는 "
                     f"{t3w:.0%}(평균 {worse:.1f}등) · {kind}")
    lines.append(f"   이 플레이어 {x.fmt(x.mine)} · 같은 점수대 평균 {x.fmt(x.base)} ({x.games}판) → {_status(x)}")
    return lines


def _short(x: Finding) -> str:
    return f"- {x.factor.label}: {x.fmt(x.mine)} (평균 {x.fmt(x.base)}) → {_status(x)} · 등수 영향 {_effect(x)}"


def _rank_spread(matches: list[MatchRecord]) -> str:
    groups = [("1~3등", lambda r: r <= 3), ("4등", lambda r: r == 4), ("5~6등", lambda r: 5 <= r <= 6),
              ("7~8등", lambda r: r >= 7)]
    return ", ".join(f"{name} {sum(1 for m in matches if ok(m.rank))}판" for name, ok in groups)


def _phase_lines(grid: Grid, matches: list[MatchRecord]) -> list[str]:
    out_games = [m for m in matches if m.rank > 1 and (m.raw or {}).get("escapeState") != 3]
    total = grid.count("_out", range(0, 99))
    if not out_games or not total:
        return []
    lines = [f"[탈락 시점] 1등·탈출을 뺀 {len(out_games)}판이 언제 끝났나 (괄호는 같은 점수대 비율)"]
    for name, lo, hi in PHASES:
        mine = sum(1 for m in out_games if lo <= _tb(m) < hi)
        base = grid.count("_out", range(lo, hi)) / total
        n = len(out_games)
        z = (mine - n * base) / math.sqrt(n * base * (1 - base)) if 0 < base < 1 else 0.0
        note = (" ← 기준보다 뚜렷이 많음" if z > NOISE_Z else " ← 기준보다 많은 편" if z > TREND_Z
                else " ← 기준보다 뚜렷이 적음" if z < -NOISE_Z else "")
        lines.append(f"- {name}: {mine}판({mine / n:.0%}, 기준 {base:.0%}){note}")
    lines.append("  (표시가 없는 구간은 기준과 비슷한 것으로 봅니다)")
    return lines


def _rp_lines(db: Database, matches: list[MatchRecord]) -> list[str]:
    """RP는 입장료까지 뺀 순변화만 보여 줍니다(오른 판과 내린 판을 나눠서)."""
    gains = [m.raw["mmrGain"] for m in matches if m.raw and m.raw.get("mmrGain") is not None]
    if not gains:
        return []
    n = len(gains)
    up = [g for g in gains if g > 0]
    down = [g for g in gains if g < 0]
    parts = [f"오른 판 {len(up)}판(평균 {sum(up) / len(up):+.0f})" if up else "오른 판 0판",
             f"내린 판 {len(down)}판(평균 {sum(down) / len(down):+.0f})" if down else "내린 판 0판"]
    if n - len(up) - len(down):
        parts.append(f"그대로인 판 {n - len(up) - len(down)}판")
    lines = ["[RP 변화]", f"- 최근 {n}판: 판당 평균 {sum(gains) / n:+.0f} · " + ", ".join(parts)]
    table = rp_by_rank(db)
    if table:
        by = {r[0]: r for r in table}
        parts = [f"{k}등 +{by[k][4]:.1f}" for k in (1, 2, 3, 4, 6, 8) if k in by]
        plus = [f"{k}등 {by[k][5]:.0%}" for k in (3, 4, 5, 6) if k in by and by[k][5] is not None]
        lines.append(f"- 팀 킬 1번의 RP 가치는 최종 등수에 따라 다름(실제 경기 {sum(r[1] for r in table):,}건): "
                     + ", ".join(parts))
        if plus:
            lines.append("- 등수별 RP가 오른 판 비율(전체 점수대): " + ", ".join(plus))
    return lines


class _Names:
    def __init__(self, db: Database) -> None:
        self.gd = GameData(db)
        self.by_english = {(r[1] or "").lower(): r[0] for r in db.execute("SELECT code, name_en FROM gd_character")}

    def character(self, english: str | None) -> str | None:
        code = self.by_english.get((english or "").lower())
        return self.gd.character_name(code) if code else (english or None)

    @staticmethod
    def area(place: str | None) -> str | None:
        return AREA_KO.get(int(place)) if place and str(place).isdigit() else None


def _death_lines(db: Database, matches: list[MatchRecord]) -> list[str]:
    names = _Names(db)
    who, how, where = Counter(), Counter(), Counter()
    zone = recorded = 0
    for m in matches:
        g = m.raw or {}
        for suffix in ("", "2", "3"):
            killer = g.get(f"killer{suffix}")
            if not killer:
                continue
            recorded += 1
            if killer == "restrictedArea":
                zone += 1
            elif killer == "player":
                name = names.character(g.get(f"killerCharacter{suffix}"))
                weapon = WEAPON_ENUM_KO.get(g.get(f"killerWeapon{suffix}") or "", "")
                if name:
                    who[f"{name}({weapon})" if weapon else name] += 1
                cause = g.get(f"causeOfDeath{suffix}") or ""
                how["기본 공격" if cause == "basicAttack" else cause or "원인 기록 없음"] += 1
            area = names.area(g.get(f"placeOfDeath{suffix}"))
            if area:
                where[area] += 1
    with_raw = [m for m in matches if m.raw]
    n = len(with_raw) or 1
    deaths = sum(m.deaths for m in with_raw) / n
    revive = sum((m.raw.get("creditRevivalCount") or 0) + (m.raw.get("resurrectionKitUsageCount") or 0)
                 for m in with_raw) / n
    early = sum(f.value(m.raw) or 0 for m in with_raw for f in FACTORS if f.key == "early_deaths") / n
    lines = ["[사망 기록]",
             f"- 판당 데스 {deaths:.1f} = 자동 부활 구간(추정) {early:.1f} + 부활한 뒤 다시 뛴 데스 {revive:.1f} + "
             f"마지막 데스 {max(0.0, deaths - early - revive):.1f}"]
    if recorded:
        def top(c: Counter, k: int = 4) -> str:
            return ", ".join(f"{name} {cnt}" for name, cnt in c.most_common(k))

        lines.append(f"- 기록된 사망 {recorded}건(게임사 기록은 판당 최대 3건)")
        if who:
            lines.append(f"- 처치한 실험체: {top(who)}")
        if how:
            lines.append(f"- 사망 원인: {top(how)}")
        if where:
            lines.append(f"- 사망 지역: {top(where)}")
        if zone:
            lines.append(f"- 금지 구역 사망 {zone}건")
    return lines


def _contrast_lines(matches: list[MatchRecord]) -> list[str]:
    """이 플레이어 안에서 잘 풀린 판(1~3등)과 안 풀린 판(5등 이하)의 초반 상태 차이. 결과가 나오기 전의 값만 봅니다."""
    good = [m for m in matches if m.raw and m.rank <= 3 and _tb(m) >= CP8]
    bad = [m for m in matches if m.raw and m.rank >= 5 and _tb(m) >= CP8]
    if len(good) < 4 or len(bad) < 4:
        return []
    lines = [f"[잘 풀린 판 vs 안 풀린 판] 1~3등 {len(good)}판과 5등 이하 {len(bad)}판의 8분 시점"
             f"(둘 다 {CP8}분 이상 산 판)"]
    for key in ("credit_8m", "tk_8m", "early_deaths"):
        f = next(x for x in FACTORS if x.key == key)
        a = [v for v in (f.value(m.raw) for m in good) if v is not None]
        b = [v for v in (f.value(m.raw) for m in bad) if v is not None]
        if len(a) < 4 or len(b) < 4:
            continue
        ma, mb = sum(a) / len(a), sum(b) / len(b)
        se = math.sqrt(sum((v - ma) ** 2 for v in a) / (len(a) - 1) / len(a)
                       + sum((v - mb) ** 2 for v in b) / (len(b) - 1) / len(b))
        gap = abs(ma - mb)
        note = ("뚜렷한 차이" if gap > NOISE_Z * se else "차이가 있는 편" if gap > TREND_Z * se
                else "차이가 판마다 흔들리는 폭 안")
        lines.append(f"- {f.label}: {ma:,.{f.digits}f} vs {mb:,.{f.digits}f} ({note})")
    return lines if len(lines) > 1 else []


def diagnose(db: Database, report: PlayerReport, mode: str = "랭크") -> str | None:
    """진단 글. 비교 기준이나 중요도 자료가 아직 부족하면 None(부르는 쪽이 예전 분석으로 대신)."""
    matches = [m for m in report.matches if m.raw and m.play_seconds >= MIN_SECONDS]
    if len(matches) < MIN_GAMES:
        return None
    s = report.season
    rp = s.mmr if mode == "랭크" else None
    band, patch, imps = importance(db, rp)
    grid = baseline_grid(db, rp)
    population = grid.count("_all", range(0, 99))
    if not imps or population < MIN_POPULATION:
        return None
    findings = evaluate(grid, imps, matches)
    main = sorted((x for x in findings if not x.reference), key=lambda x: -abs(x.imp.gap))
    refs = [x for x in findings if x.reference]
    mode_name = f"{mode} 게임"
    rp_text = f", RP {s.mmr:,}{f' ({s.tier})' if s.tier else ''}" if rp is not None else ""
    n = len(matches)
    out = [f"{report.nickname} 플레이 진단 ({mode_name}, 이번 시즌 최근 {n}판{rp_text})", "[성적]"]
    if mode == "랭크" and s.ranked_games:
        out.append(f"- 이번 시즌 랭크 전체(게임사 집계): {s.ranked_games:,}판, 평균 등수 {s.avg_rank:.1f}, "
                   f"TOP3 {s.top3_rate:.0%}, 승률 {s.win_rate:.0%}")
    chars = Counter(m.character for m in matches).most_common(3)
    out.append(f"- 최근 {n}판: 평균 등수 {sum(m.rank for m in matches) / n:.1f} · {_rank_spread(matches)}")
    out.append(f"- 주로 한 실험체: {', '.join(f'{c} {k}판' for c, k in chars)}")
    out += _phase_lines(grid, matches)
    scope = f"RP {max(0, rp - 1000):,}~{rp + 1000:,}" if rp is not None else "모든"
    out.append(f"[등수 영향이 큰 순서] 근거: {patch} 패치 {mode_name} 실제 경기. "
               f"등수 영향은 '{band}' 구간에서 잰 값(큼 > 보통 > 작음), "
               f"비교 평균은 {scope} 구간 참가 기록 {population:,}건"
               f"(같은 실험체 표본이 {MIN_BASE}건 넘으면 같은 실험체끼리)")
    for i, x in enumerate(main, 1):
        out += _finding_lines(x, i)
    if refs:
        out.append("[참고 지표] 생존 시간이 같은 판끼리 보면 등수 영향이 거의 없음. 약점으로 지목하지 마세요")
        for x in refs:
            out += _finding_lines(x)
    weak = sorted((x for x in main if x.listed and x.z < 0), key=lambda x: (not x.clear, x.impact))
    strong = sorted((x for x in main if x.listed and x.z > 0), key=lambda x: (not x.clear, -x.impact))
    out.append("[먼저 볼 것: 뚜렷한 것부터, 그 안에서는 등수 영향이 큰 순서]")
    out += [_short(x) for x in weak] or [
        "- 없음(등수 영향이 있는 요인 중 평균보다 뒤처진 것이 없음). 억지로 약점을 만들지 마세요"]
    out.append("[강점]")
    out += [_short(x) for x in strong] or ["- 없음(평균보다 뚜렷이 좋은 요인 없음)"]
    out += _contrast_lines(matches)
    out += _death_lines(db, matches)
    if mode == "랭크":
        out += _rp_lines(db, matches)
    out.append("참고: 등수는 3인 1팀의 팀 순위입니다. '등수 영향'은 실제 경기에서 함께 나타난 차이(상관)이지 "
               "원인이 증명된 값은 아닙니다. '상위·하위 약 N%'는 어림값입니다. 판수는 판정에 이미 반영했으니 "
               "'판수가 적어 부정확하다'는 단서는 붙이지 않습니다.")
    out.append(f"📌 기준: {mode_name} · 이번 시즌 최근 {n}판 · 비교 {scope} 구간, {patch} 패치 경기")
    return "\n".join(out)
