"""플레이 분석(랭크·일반 스쿼드): RP가 어디서 벌리고 새는지, 어떤 스타일인지, RP와 관련 큰 요인에서 어디쯤인지.

리포트는 이 파일이 완성된 글로 만듭니다(모델이 다시 쓰지 않음). 숫자와 판정이 답마다 달라지지 않게 하려는 것입니다.

1. RP 구조: 한 판의 RP = 생존 점수 + 처치 점수 - 입장료(gamedata/rank_rules.py, 공식 표). 판마다 이 셋으로 나눠
   같은 점수대 평균과 견줍니다. 상관이 아니라 점수 규칙 그대로의 산수입니다.
2. 플레이스타일: 번 점수 중 처치 점수의 비중(킬형·순위형·균형형)과 번 점수의 크기, 판별 RP의 기복으로 이름을 붙이고,
   교전 타이밍·성장 방식·킬 관여 같은 꼬리표에는 근거 숫자를 함께 적습니다.
3. 요인별 위치: meta/factors.py의 지표(8분·12분 시점 값, 생존 시간이 같은 판끼리 비교한 값)를 RP와 관련이 큰
   순서로 보여 줍니다. 판정은 두 조건을 모두 넘어야 합니다: 판마다 흔들리는 폭의 TREND_Z배를 넘고, 모집단
   표준편차의 Z_FLAG배를 넘음. RP와 관련이 약한 지표는 '참고'로만 두고 약점으로 지목하지 않습니다.
   - 비교 평균은 판마다 '그 판에 한 실험체, 같은 점수대, 같은 생존 시간'의 평균입니다(지원가의 딜은 같은 지원가와 비교).
   - 지표의 무게(RP와 관련이 큰 정도)는 역할군마다 다릅니다(mt_role_factor). 여러 역할군을 하면 판 수대로 섞습니다.
   - 군중 제어·받은 피해·보호막·아군 회복은 탱커·전사·지원가의 판에서만 재고, 그 역할군에서 무게가 확인될 때만 싣습니다.
   - 지원가를 주로 한 사람의 분당 딜·교환비는 참고 지표로만 둡니다(같은 지원가끼리 비교해도 약점으로 지목하지 않음).
4. 실험체 궁합, 주 실험체 빌드, 죽는 패턴, 탈락 시점은 한 줄씩. 자세한 줄은 근거 자료(details)에 둡니다.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass, field

from erbot.common.db import Database
from erbot.gamedata.constants import AREA_KO, ROLE_KO, WEAPON_ENUM_KO
from erbot.gamedata.rank_rules import (
    DOWN_POINTS,
    DOWN_POINTS_EARLY,
    ELIMINATION_POINTS,
    SURVIVAL_POINTS,
    survival_points,
)
from erbot.gamedata.repository import GameData
from erbot.meta.collector import _tk_at
from erbot.meta.factors import (
    CP8,
    FACTORS,
    MIN_SECONDS,
    Factor,
    Grid,
    Importance,
    Weights,
    baseline_grid,
    importance,
)
from erbot.records.insights import (
    FIT_MIN_GAMES,
    CharacterFit,
    build_review,
    character_brief,
    character_fits,
    character_lines,
    trend,
    trend_lines,
)
from erbot.records.service import MatchRecord, PlayerReport

MIN_GAMES = 5          # 지표 하나를 판정하는 데 필요한 판 수
MIN_BASE = 30          # 비교 기준으로 쓰는 최소 표본
MIN_POPULATION = 2000  # 비교 기준 전체 표본이 이보다 적으면 진단하지 않음(예전 분석으로 대신)
NOISE_Z = 2.0          # 기준과의 차이가 판마다 흔들리는 폭(표준오차)의 이 배수를 넘으면 '뚜렷함'(약 95%)
TREND_Z = 1.5          # 이 배수를 넘으면 '그런 편'(약 87%)
Z_FLAG = 0.25          # 그리고 모집단 표준편차의 이만큼은 벗어나야 강점·보완으로 침
RP_REFERENCE = 12.0    # 상·하위 25%의 판당 RP 차이가 이보다 작으면 '참고 지표'(랭크)
SCORE_MAX = 100        # 영향률 점수의 만점. 랭크는 그 판당 RP 차이가 곧 점수(100 넘으면 100점)
SCORE_HIGH, SCORE_MID = 50, 25       # 점수가 이 이상이면 영향률 '높음' / '보통', 아니면 '낮음'
ROLE_SHARE = 0.25      # 판의 이 비율 넘게 한 역할군은 '기준 역할군'으로 리포트에 적음
RANK_REFERENCE = 0.3   # RP가 없는 일반 게임은 평균 등수 차이로 같은 판단
RANK_SCORE = 70.0      # 일반 게임의 영향률 점수: 평균 등수 차이 1등을 70점으로(0.72등 차이부터 '높음')
SHARE_GAP = 0.05       # 처치 점수 비중이 같은 점수대보다 이만큼(40판 기준) 다르면 킬형·순위형
LEVEL_GAP = 0.08       # 번 점수가 같은 점수대보다 이 비율 넘게 다르면 '크게 버는'·'덜 버는'
SWING_HIGH, SWING_LOW = 1.2, 0.8     # 판별 RP 흔들림이 같은 점수대의 이 배수면 기복 큼·꾸준함
SWING_MIN_GAMES = 15
LOW_RANK = 6           # 이 등수부터 하위권으로 묶어 손실을 따로 셈
EARLY_OUT_GAP = 0.08   # 초반 탈락 비율이 같은 점수대보다 이만큼(8%p)은 높아야 첫 조언으로 올림
LOBBY_LOW = 3 / 8      # 8팀 중 6~8등은 늘 세 팀이라, 하위권으로 끝날 비율의 로비 평균은 고정값
REPORT_FACTORS = 6     # 리포트에 싣는 요인 줄 수(표시가 붙은 요인은 넘어도 모두 실음)
ALL_MINUTES = range(0, 99)
# (이름, 시작 분, 끝 분): 탈락 시점 구간. 생존 분 단위라 경계는 분으로 맞춤(자동 부활 종료는 약 8분 20초)
PHASES = [("초반(9분 전)", 0, 9), ("미들 전반(9~13분)", 9, 13), ("미들 후반(13~20분)", 13, 20),
          ("엔드(20분 이후)", 20, 99)]
MARK = {"강점": "🟢", "강점 경향": "🟡", "비슷": "⚪", "보완 경향": "🟠", "보완": "🔴", "판정 불가": "⚪"}
LEGEND = "🟢 강점 · 🟡 좋은 편 · ⚪ 평균 · 🟠 아쉬운 편 · 🔴 보완"


@dataclass
class Diagnosis:
    report: str       # 디스코드에 그대로 보낼 완성된 글
    details: str      # 특정 부분만 물을 때 쓰는 근거 자료


@dataclass
class Finding:
    factor: Factor
    imp: Importance | None
    mine: float
    base: float
    se: float | None      # (내 값 - 그 판의 기준)의 표준오차
    games: int
    role: str | None = None   # 이 지표를 잰 판에서 가장 많이 한 역할군(조언 문구를 고를 때)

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
    def rp_gap(self) -> float | None:
        return None if self.imp is None else self.imp.rp_gap

    @property
    def weight(self) -> float:
        """요인을 늘어놓는 순서: 랭크는 RP 차이, RP가 없으면 평균 등수 차이(단위가 달라 한 판 안에서는 섞이지 않음)."""
        if self.imp is None:
            return 0.0
        return abs(self.imp.rp_gap) if self.imp.rp_gap is not None else abs(self.imp.gap)

    @property
    def rp_effect(self) -> float | None:
        """이 차이와 함께 나타난 판당 RP 차이(양수 = 더 버는 쪽)."""
        if self.z is None or self.imp.rp_per_sd is None:
            return None
        return self.z * self.imp.rp_per_sd

    @property
    def score(self) -> int | None:
        """영향률 점수(SCORE_MAX점 만점): 랭크는 지표가 좋은 25%와 나쁜 25%의 판당 RP 차이, 일반 게임은 평균 등수
        차이에 RANK_SCORE를 곱한 값."""
        if self.imp is None:
            return None
        raw = self.imp.rp_gap if self.imp.rp_gap is not None else self.imp.gap * RANK_SCORE
        return max(0, min(SCORE_MAX, round(raw)))

    @property
    def minor(self) -> bool:
        """영향률이 '낮음'인 지표. 차이가 뚜렷해도 🟢·🔴까지는 주지 않고 🟡·🟠에서 멈춥니다(23.8 대 24.2인
        장비 등급에 🔴가 붙어, RP에 별 영향이 없는 차이가 큰 약점처럼 읽혔음)."""
        return self.score is not None and self.score < SCORE_MID

    @property
    def reference(self) -> bool:
        """강점·약점으로 말하지 않는 참고 지표: 좋은 쪽이 RP(등수)를 더 버는 관계가 약하거나 거꾸로인 지표,
        그리고 그 역할군의 일이 아닌 지표(지원가의 딜·교환비)."""
        if self.imp is None or self.role in self.factor.aside:
            return True
        if self.imp.rp_gap is not None:
            return self.imp.rp_gap < RP_REFERENCE
        return self.factor.group == "참고" or self.imp.gap < RANK_REFERENCE

    @property
    def verdict(self) -> str:
        """강점 / 보완(뚜렷하고 영향률 보통 이상), 강점 경향 / 보완 경향(그런 편이거나 영향률 낮음), 비슷, 판정 불가."""
        if self.games < MIN_GAMES or self.z is None:
            return "판정 불가"
        if not self.beyond(TREND_Z) or abs(self.z) < Z_FLAG:
            return "비슷"
        side = "강점" if self.z > 0 else "보완"
        return side if self.clear and not self.minor else f"{side} 경향"

    @property
    def listed(self) -> bool:
        """표시(🟢🟡🟠🔴)가 붙은 요인."""
        return self.verdict not in ("비슷", "판정 불가")

    def fmt(self, x: float) -> str:
        return f"{x:,.{self.factor.digits}f}"


def _tb(m: MatchRecord) -> int:
    return m.play_seconds // 60


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def _se(xs: list[float]) -> float | None:
    """평균의 표준오차."""
    n = len(xs)
    if n < 2:
        return None
    mean = _mean(xs)
    return math.sqrt(sum((x - mean) ** 2 for x in xs) / (n - 1) / n)


def _expected(grid: Grid, f: Factor, character: int | None, tb: int) -> float | None:
    minutes = range(tb - 1, tb + 2) if f.by_time else range(f.min_minute, 60)
    e = grid.mean(f.key, character, minutes, MIN_BASE)
    if e is None and not f.by_char:
        e = grid.mean(f.key, None, minutes, MIN_BASE)
    return e


def evaluate(grid: Grid, weights: Weights, matches: list[MatchRecord],
             roles: dict[int, str | None] | None = None) -> list[Finding]:
    """지표마다 (내 평균, 비교 평균, 무게). 판마다 그 판에 한 실험체의 평균과 비교하고, 무게는 그 지표를 잰 판들의
    역할군 구성대로 섞습니다. 역할군 전용 지표(f.roles)는 그 역할군의 판만 재고, 그 실험체에게 없는 능력이거나
    (f.floor) 판 수·무게 자료가 모자라면 아예 싣지 않습니다."""
    roles = roles or {}
    out = []
    for f in FACTORS:
        mine, base = [], []
        played: Counter = Counter()
        for m in matches:
            if not m.raw or (f.min_minute and _tb(m) < f.min_minute):
                continue
            role = roles.get(m.character_code)
            if f.roles and role not in f.roles:
                continue
            v = f.value(m.raw)
            e = _expected(grid, f, m.character_code, _tb(m))
            if v is not None and e is not None and e >= f.floor:
                mine.append(v)
                base.append(e)
                played[role] += 1
        if not mine:
            continue
        imp = weights.blend(f.key, played)
        if f.roles and (imp is None or len(mine) < MIN_GAMES):
            continue
        diffs = [a - b for a, b in zip(mine, base, strict=True)]
        out.append(Finding(f, imp, _mean(mine), _mean(base), _se(diffs), len(mine), played.most_common(1)[0][0]))
    return out


def role_basis(matches: list[MatchRecord], roles: dict[int, str | None]) -> str:
    """리포트에 적는 기준 역할군: 판의 ROLE_SHARE 넘게 한 역할군(없으면 가장 많이 한 하나)."""
    played = Counter(roles.get(m.character_code) for m in matches)
    played.pop(None, None)
    if not played:
        return ""
    total = sum(played.values())
    main = [r for r, n in played.most_common() if n / total > ROLE_SHARE] or [played.most_common(1)[0][0]]
    return "·".join(ROLE_KO.get(r, r).split("(")[0] for r in main)


def _standing(x: Finding) -> str:
    """같은 점수대에서 어느 쯤인지(정규분포로 어림, 5% 단위). 양수 z = 유리한 쪽."""
    p_good = 0.5 * (1 + math.erf((x.z or 0.0) / math.sqrt(2)))
    if p_good >= 0.5:
        return f"상위 약 {min(50, max(5, round((1 - p_good) * 20) * 5))}%"
    return f"하위 약 {min(50, max(5, round(p_good * 20) * 5))}%"


def _position(x: Finding) -> str:
    """같은 점수대에서의 위치. 색 표시와 어긋나지 않게, ⚪(판마다 흔들리는 폭을 넘지 못한 차이)는 '평균 수준'으로
    적습니다(전에는 ⚪인데 '상위 약 35%'라고 나와 같은 글의 🟢 '상위 약 35%'와 뜻이 엇갈렸음)."""
    if x.verdict == "판정 불가":
        return f"판정 불가({MIN_GAMES}판 미만)"
    return "평균 수준" if x.verdict == "비슷" or abs(x.z or 0.0) < Z_FLAG else _standing(x)


def _signed(x: float) -> str:
    """반올림하면 0인 값에 부호가 붙지 않게(-0, +0)."""
    return "0" if round(x) == 0 else f"{x:+.0f}"


def _effect(x: Finding, what: str = "RP") -> str:
    """요인의 무게를 말로: 'RP 영향률 높음 (65점)'. 점수는 Finding.score(100점 만점), 일반 게임은 '등수 영향률'.
    ('영향 72 RP'는 뜻이 안 읽혔고, '영향 큼'만으로는 기준이 안 보였음.)"""
    if x.score is None:
        return "자료 없음"
    word = "높음" if x.score >= SCORE_HIGH else "보통" if x.score >= SCORE_MID else "낮음"
    return f"{what} 영향률 {word} ({x.score}점)"


def _factor_line(x: Finding, order: int | None = None, *, what: str = "RP", detail: bool = False) -> str:
    """'1. 🟢 12분 팀 킬 **6.3** (5.0) · 상위 약 20% · RP 영향률 높음 (63점)'."""
    head = f"{order}. " if order else "- "
    name = x.factor.label if detail else (x.factor.short or x.factor.label)
    line = (f"{head}{MARK[x.verdict]} {name} **{x.fmt(x.mine)}** ({x.fmt(x.base)}) · {_position(x)}"
            f" · {_effect(x, what)}")
    if detail:
        line += f" ({x.games}판, {'높을수록' if x.factor.higher_better else '낮을수록'} 좋음)"
    return line


# --- RP 구조 -----------------------------------------------------------------
@dataclass
class Structure:
    """판당 RP를 생존 점수, 처치 점수, 입장료로 나눈 값과 같은 점수대 평균."""

    games: int
    surv: float
    kill: float
    entry: float            # 음수
    net: float              # 실제 순변화(승급·강등 보정, 갬빗 포함)
    base_surv: float
    base_kill: float
    base_net: float | None
    tk: float
    base_tk: float | None
    se_total: float | None  # 번 점수(생존 + 처치)의 표준오차
    swing: float | None     # 판별 RP 표준편차 ÷ 같은 점수대 표준편차
    low_games: int          # 하위권(6등 이하) 판 수
    low_rp: int             # 그 판들의 RP 합
    firsts: int
    elim: float             # 판당 제거(팀)
    down: float             # 판당 빈사(팀, 전멸 방지 기간 뒤)
    down_early: float       # 판당 빈사(팀, 전멸 방지 기간)
    low_elim: float = 0.0   # 하위권 판의 판당 제거·빈사
    low_down: float = 0.0
    low_down_early: float = 0.0

    @property
    def total(self) -> float:
        return self.surv + self.kill

    @property
    def base_total(self) -> float:
        return self.base_surv + self.base_kill

    @property
    def share(self) -> float:
        return self.kill / self.total if self.total > 0 else 0.0

    @property
    def base_share(self) -> float:
        return self.base_kill / self.base_total if self.base_total > 0 else 0.0


def structure(grid: Grid, matches: list[MatchRecord]) -> Structure | None:
    rows = [m for m in matches if m.raw and m.raw.get("mmrGainInGame") is not None and m.mmr_gain is not None]
    base_surv = grid.mean("surv_pts", None, ALL_MINUTES, MIN_BASE)
    base_kill = grid.mean("kill_pts", None, ALL_MINUTES, MIN_BASE)
    if len(rows) < MIN_GAMES or base_surv is None or base_kill is None:
        return None
    n = len(rows)
    surv = [float(survival_points(m.rank)) for m in rows]
    earned = [float(m.raw["mmrGainInGame"]) for m in rows]
    gains = [float(m.mmr_gain) for m in rows]
    base_net = grid.mean("rp_net", None, ALL_MINUTES, MIN_BASE)
    base_sq = grid.mean("rp_sq", None, ALL_MINUTES, MIN_BASE)
    swing = None
    if n >= SWING_MIN_GAMES and base_net is not None and base_sq is not None and base_sq > base_net ** 2:
        mean = _mean(gains)
        mine_sd = math.sqrt(sum((g - mean) ** 2 for g in gains) / (n - 1))
        swing = mine_sd / math.sqrt(base_sq - base_net ** 2)
    low = [m for m in rows if m.rank >= LOW_RANK]

    def per_game(key: str, ms: list[MatchRecord]) -> float:
        return sum(m.raw.get(key) or 0 for m in ms) / len(ms) if ms else 0.0

    return Structure(
        games=n, surv=_mean(surv), kill=_mean(earned) - _mean(surv),
        entry=_mean([float(m.raw.get("mmrLossEntryCost") or 0) for m in rows]), net=_mean(gains),
        base_surv=base_surv, base_kill=base_kill, base_net=base_net,
        tk=_mean([float(m.team_kills) for m in rows]), base_tk=grid.mean("tk", None, ALL_MINUTES, MIN_BASE),
        se_total=_se(earned), swing=swing, low_games=len(low), low_rp=int(sum(m.mmr_gain for m in low)),
        firsts=sum(1 for m in rows if m.rank == 1),
        elim=per_game("teamElimination", rows), down=per_game("teamDownCanEliminate", rows),
        down_early=per_game("teamDownCanNotEliminate", rows), low_elim=per_game("teamElimination", low),
        low_down=per_game("teamDownCanEliminate", low), low_down_early=per_game("teamDownCanNotEliminate", low))


SURV_GAP, KILL_GAP = 1.5, 4.0     # 생존·처치 점수가 같은 점수대와 이만큼 다르면 '높다·낮다'로 침(판당 점수)
NET_FLAT = 5.0                    # 판당 순변화가 이 안이면 '제자리'
BOTH = "생존 점수와 처치 점수 모두"


def _verdict(s: Structure) -> str:
    """한 줄 요약: 어디서 벌고 어디서 새서 RP가 어떻게 되고 있는지.
    까닭과 결과의 방향이 같으면 '~해서', 어긋나면 '~하지만'으로 잇습니다(입장료가 싼 낮은 티어는 점수를 평균보다
    적게 벌어도 RP가 오르고, 입장료가 비싼 높은 티어는 평균만큼 벌어도 내려갈 수 있음)."""
    surv, kill = s.surv - s.base_surv, s.kill - s.base_kill
    # (까닭의 방향, '~해서' 꼴, '~하지만' 꼴)
    if surv <= -SURV_GAP and kill <= -KILL_GAP:
        cause = (-1, f"{BOTH} 같은 점수대보다 낮아", f"{BOTH} 같은 점수대보다 낮지만")
    elif surv <= -SURV_GAP:
        head = "킬은 내는데 " if s.tk >= (s.base_tk or 0) else ""
        cause = (-1, f"{head}하위권 마감이 잦아", f"{head}하위권 마감이 잦지만")
    elif kill <= -KILL_GAP:
        head = "등수는 지키는데 " if surv >= SURV_GAP else ""
        cause = (-1, f"{head}처치 점수가 부족해", f"{head}처치 점수가 부족하지만")
    elif surv >= SURV_GAP and kill >= KILL_GAP:
        cause = (1, f"{BOTH} 같은 점수대보다 높아", f"{BOTH} 같은 점수대보다 높지만")
    elif kill >= KILL_GAP:
        cause = (1, "처치 점수를 같은 점수대보다 많이 벌어", "처치 점수를 같은 점수대보다 많이 벌지만")
    elif surv >= SURV_GAP:
        cause = (1, "등수를 같은 점수대보다 잘 지켜", "등수를 같은 점수대보다 잘 지키지만")
    else:
        cause = (0, f"{BOTH} 같은 점수대 평균 수준이라", f"{BOTH} 같은 점수대 평균 수준이고")
    way = 1 if s.net >= NET_FLAT else -1 if s.net <= -NET_FLAT else 0
    result = {1: "오르는 중", -1: "내려가는 중", 0: "제자리"}[way]
    side, because, though = cause
    # 나쁜 까닭에 제자리("하위권 마감이 잦아 RP가 제자리")는 그대로 이어지고, 좋은 까닭에 제자리는 어긋남
    if side == way or (side < 0 and way == 0):
        return f"{because} RP가 {result}"
    return f"{though} RP는 {result}"


def _arrow(mine: float, base: float, tolerance: float) -> str:
    return " ▲" if mine - base > tolerance else " ▼" if base - mine > tolerance else ""


def _rp_lines(s: Structure) -> list[str]:
    lines = ["**💰 RP가 벌리는 곳, 새는 곳** (판당 · 괄호는 같은 점수대 평균)",
             f"- 생존 점수 **{_signed(s.surv)}** ({_signed(s.base_surv)}){_arrow(s.surv, s.base_surv, SURV_GAP)}"]
    kill = f"- 처치 점수 **{_signed(s.kill)}** ({_signed(s.base_kill)}){_arrow(s.kill, s.base_kill, KILL_GAP)}"
    worth = base_worth = None
    if s.tk > 0 and s.base_tk:
        worth, base_worth = s.kill / s.tk, s.base_kill / s.base_tk
        kill += f" = 팀 킬 {s.tk:.1f}회 × {worth:.1f}점 (평균 {s.base_tk:.1f}회 × {base_worth:.1f}점)"
    lines.append(kill)
    net = f"- 입장료 **{_signed(s.entry)}** → 순 **{_signed(s.net)}**"
    if s.base_net is not None:
        net += f" ({_signed(s.base_net)})"
    bonus = s.net - (s.surv + s.kill + s.entry)
    if abs(bonus) >= 2:
        net += f" · 승급·강등·갬빗 보정 {_signed(bonus)} 포함"
    lines.append(net)
    if worth is not None and s.tk >= s.base_tk and worth <= base_worth * 0.93:
        lines.append("- 킬은 평균보다 많은데 끝 등수가 낮아 킬 한 번의 값이 깎여요")
    elif worth is not None and s.tk <= s.base_tk * 0.93 and worth >= base_worth * 1.05:
        lines.append("- 킬은 평균보다 적지만 끝 등수가 높아 킬 한 번의 값이 커요")
    if s.low_games >= 3 and s.low_rp < 0:
        lines.append(f"- {LOW_RANK}~8등 {s.low_games}판에서만 **{s.low_rp:+,} RP**")
    return lines


# --- 플레이스타일 --------------------------------------------------------------
@dataclass
class Style:
    name: str                       # '킬로 버는 교전형'
    source: str                     # 킬형 / 순위형 / 균형형
    swing: str | None               # 기복 큼 / 꾸준함 / None
    tags: list[str] = field(default_factory=list)


STYLE_NAMES = {
    ("킬형", 1): "킬로 크게 버는 교전형", ("킬형", 0): "킬로 버는 교전형",
    ("킬형", -1): "킬은 내지만 덜 버는 교전형",
    ("순위형", 1): "등수로 크게 버는 운영형", ("순위형", 0): "등수로 버는 운영형",
    ("순위형", -1): "버티지만 덜 버는 운영형",
    ("균형형", 1): "고르게 잘 버는 올라운더", ("균형형", 0): "고른 균형형",
    ("균형형", -1): "고르게 덜 버는 균형형",
}


def _ratio(grid: Grid, top: str, bottom: str, character: int | None, minutes: range) -> float | None:
    n, total = grid.total(bottom, character, minutes)
    if n < MIN_BASE or total <= 0:
        return None
    return grid.total(top, character, minutes)[1] / total


def _share_flag(mine: float, base: float, trials: float, floor: float) -> int:
    """비율 차이가 뚜렷한지(+1/0/-1). 킬은 서로 독립이 아니라 흔들리는 폭을 1.5배로 넉넉히 잡습니다."""
    se = 1.5 * math.sqrt(max(base * (1 - base), 1e-9) / max(trials, 1.0))
    gap = mine - base
    return 0 if abs(gap) < max(floor, NOISE_Z * se) else (1 if gap > 0 else -1)


def _timing_line(grid: Grid, matches: list[MatchRecord]) -> str | None:
    """교전 시점: 팀 킬 중 8분 전에 나온 비중(8분을 넘긴 판만)."""
    ms = [m for m in matches if m.raw and _tb(m) >= CP8 and m.raw.get("totalTKPerMin") is not None and m.team_kills]
    base = _ratio(grid, "tk_8m", "tk_8m_of", None, range(CP8, 60))
    total = sum(m.team_kills for m in ms)
    if len(ms) < MIN_GAMES or base is None or not total:
        return None
    mine = min(1.0, sum(_tk_at(m.raw["totalTKPerMin"], 8) for m in ms) / total)
    flag = _share_flag(mine, base, total, 0.06)
    label = "초반형" if flag > 0 else "후반형" if flag < 0 else "평균 수준"
    return f"교전 시점: **{label}** · 팀 킬의 {mine:.0%}가 8분 전 (평균 {base:.0%})"


def _involvement(grid: Grid, matches: list[MatchRecord]) -> tuple[float, float, float] | None:
    """(내 킬 관여율, 같은 실험체 평균, 팀 킬 합). 평균은 내가 한 실험체 구성에 맞춰 섞습니다."""
    ms = [m for m in matches if m.team_kills]
    total = sum(m.team_kills for m in ms)
    if len(ms) < MIN_GAMES or not total:
        return None
    overall = _ratio(grid, "ka", "tk_ka", None, ALL_MINUTES)
    weighted = 0.0
    for m in ms:
        r = _ratio(grid, "ka", "tk_ka", m.character_code, ALL_MINUTES) or overall
        if r is None:
            return None
        weighted += r * m.team_kills
    return sum(m.kills + m.assists for m in ms) / total, weighted / total, float(total)


def _involvement_line(grid: Grid, matches: list[MatchRecord]) -> str | None:
    inv = _involvement(grid, matches)
    if inv is None:
        return None
    mine, base, total = inv
    flag = _share_flag(mine, base, total, 0.05)
    label = "높음" if flag > 0 else "낮음" if flag < 0 else "평균 수준"
    return f"킬 관여: **{label}** · 팀 킬의 {mine:.0%}에 관여 (같은 실험체 평균 {base:.0%})"


def _growth_line(findings: list[Finding]) -> str | None:
    """사냥으로 크는지: 같은 생존 시간끼리 견준 분당 사냥 크레딧. 뚜렷할 때만."""
    x = next((f for f in findings if f.factor.key == "animal_pm"), None)
    if x is None or not x.listed or not x.clear:
        return None
    label = "사냥 많음" if x.z > 0 else "사냥 적음"
    return f"성장: **{label}** · 분당 사냥 크레딧 {x.fmt(x.mine)} (평균 {x.fmt(x.base)})"


def play_style(s: Structure, grid: Grid, matches: list[MatchRecord], findings: list[Finding]) -> Style:
    gap = s.share - s.base_share
    need = SHARE_GAP * max(1.0, math.sqrt(40 / s.games))     # 판수가 적으면 더 큰 차이를 요구
    source = "킬형" if gap >= need else "순위형" if gap <= -need else "균형형"
    diff = s.total - s.base_total
    big = abs(diff) >= LEVEL_GAP * s.base_total and (s.se_total is None or abs(diff) > TREND_Z * s.se_total)
    level = (1 if diff > 0 else -1) if big else 0
    swing = None
    lines = [f"점수 출처: **{source}** · 번 점수의 {s.share:.0%}가 처치 점수 (평균 {s.base_share:.0%})"]
    if s.swing is not None:
        swing = "기복 큼" if s.swing >= SWING_HIGH else "꾸준함" if s.swing <= SWING_LOW else None
        lines.append(f"기복: **{swing or '보통'}** · 판별 RP 흔들림이 같은 점수대의 {s.swing:.1f}배")
    lines += [t for t in (_timing_line(grid, matches), _involvement_line(grid, matches), _growth_line(findings)) if t]
    return Style(STYLE_NAMES[(source, level)], source, swing, lines)


# --- 올리는 방법 ----------------------------------------------------------------
def _rank_up_gain(s: Structure, to_rank: int = 4) -> float | None:
    """하위권 한 판을 같은 처치 수로 to_rank등에서 끝냈을 때 더 받는 점수(7~8등 기준, 공식 표로 계산)."""
    if not s.low_games:
        return None
    gain = SURVIVAL_POINTS[to_rank] - SURVIVAL_POINTS[7]
    gain += s.low_elim * (ELIMINATION_POINTS[to_rank] - ELIMINATION_POINTS[7])
    gain += s.low_down * (DOWN_POINTS[to_rank] - DOWN_POINTS[7])
    gain += s.low_down_early * (DOWN_POINTS_EARLY[to_rank] - DOWN_POINTS_EARLY[7])
    return gain


def _character_tip(fits: list[CharacterFit]) -> str | None:
    """안 맞는 실험체를 많이 하고 있고, 성적이 더 좋은 실험체가 있을 때."""
    played = [c for c in fits if c.games >= FIT_MIN_GAMES and c.rp_sum is not None]
    bad = next((c for c in played if c.fit == "안 맞음"), None)
    good = max((c for c in played if c.fit != "안 맞음"), key=lambda c: c.rp_sum / c.games, default=None)
    if bad is None or good is None or good.rp_sum / good.games - bad.rp_sum / bad.games < 10:
        return None
    return (f"{bad.name}(판당 {_signed(bad.rp_sum / bad.games)})보다 {good.name}(판당 "
            f"{_signed(good.rp_sum / good.games)}) 성적이 좋아요. 점수를 올릴 때는 {good.name} 비중을 늘려 보세요")


def _early_out(phases: list[tuple[str, int, int, float, float]]) -> tuple[int, int, float] | None:
    """초반(PHASES의 첫 구간)에 끝난 판이 같은 점수대보다 많으면 (내 판수, 탈락한 판수, 기준 비율).
    '죽는 패턴' 줄이 초반 탈락을 싣는 기준(TREND_Z)과 같게 해서, 리포트에 보이는 숫자와 조언이 어긋나지 않게 합니다."""
    if not phases:
        return None
    _, mine, n, base, z = phases[0]
    return (mine, n, base) if z > TREND_Z and mine / n - base >= EARLY_OUT_GAP else None


def _tips(s: Structure | None, weak: list[Finding], strong: list[Finding], fits: list[CharacterFit],
          phases: list[tuple[str, int, int, float, float]] = ()) -> list[str]:
    tips = []
    early = _early_out(list(phases))
    if early:
        # 일찍 전멸하는 판이 많은 사람에게 "교전에 더 합류하세요"라고 하면 거꾸로 가는 조언이 됩니다.
        # 이럴 때는 생존·처치 점수 조언보다 이것을 먼저, 그 둘 대신 싣습니다.
        mine, n, base = early
        tips.append(f"{PHASES[0][2]}분 전에 끝나는 판부터 줄이세요. 탈락한 {n}판 중 {mine}판({mine / n:.0%})이 "
                    f"{PHASES[0][2]}분 전이에요(같은 점수대 평균 {base:.0%}). 자동 부활이 끝나는 8분 무렵에는 "
                    "팀이 모였을 때만 싸우세요")
    if s is not None and not early:
        surv_gap, kill_gap = s.surv - s.base_surv, s.kill - s.base_kill
        gain = _rank_up_gain(s)
        # 생존 쪽이 더 아쉬운지: 생존 점수는 처치 점수보다 단위가 작아(평균 14 대 48) 3배로 견줍니다
        if surv_gap <= -SURV_GAP and surv_gap * 3 <= kill_gap and gain:
            tips.append(f"하위권으로 끝나는 판부터 줄이세요. 지금 10판 중 {s.low_games * 10 / s.games:.1f}판이 "
                        f"{LOW_RANK}등 이하예요(로비 평균 {LOBBY_LOW * 10:.1f}판). 7~8등 한 판을 같은 킬로 4등에서 "
                        f"끝내면 약 +{gain:.0f} RP")
        elif kill_gap <= -KILL_GAP:
            tips.append(f"처치 점수가 같은 점수대보다 판당 {-kill_gap:.0f}점 적어요. 번 점수의 {s.base_share:.0%}가 "
                        "처치에서 나오니, 이기는 교전에 더 합류하는 쪽이 이득이에요")
    for x in weak:
        if len(tips) >= 3:
            break
        if tip := x.factor.tip_for(x.role):
            tips.append(f"{x.factor.short or x.factor.label}: {tip}")
    pick = _character_tip(fits)
    if pick and len(tips) < 3:
        tips.append(pick)
    if not tips:
        best = ", ".join(x.factor.short or x.factor.label for x in strong[:2])
        tips.append("뚜렷하게 뒤처지는 요인이 없어요." + (f" 강점({best})을 그대로 살리세요" if best else ""))
    return tips


# --- 탈락 시점, 사망 기록 --------------------------------------------------------
def _phases(grid: Grid, matches: list[MatchRecord]) -> list[tuple[str, int, int, float, float]]:
    """(구간, 내 판수, 전체 판수, 기준 비율, z). 1등·탈출을 뺀 판이 언제 끝났나."""
    out_games = [m for m in matches if m.rank > 1 and (m.raw or {}).get("escapeState") != 3]
    total = grid.count("_out", ALL_MINUTES)
    if not out_games or not total:
        return []
    n = len(out_games)
    rows = []
    for name, lo, hi in PHASES:
        mine = sum(1 for m in out_games if lo <= _tb(m) < hi)
        base = grid.count("_out", range(lo, hi)) / total
        z = (mine - n * base) / math.sqrt(n * base * (1 - base)) if 0 < base < 1 else 0.0
        rows.append((name, mine, n, base, z))
    return rows


def _phase_lines(phases: list[tuple[str, int, int, float, float]]) -> list[str]:
    if not phases:
        return []
    lines = [f"[탈락 시점] 1등·탈출을 뺀 {phases[0][2]}판이 언제 끝났나 (괄호는 같은 점수대 비율)"]
    for name, mine, n, base, z in phases:
        note = (" ← 기준보다 뚜렷이 많음" if z > NOISE_Z else " ← 기준보다 많은 편" if z > TREND_Z
                else " ← 기준보다 뚜렷이 적음" if z < -NOISE_Z else "")
        lines.append(f"- {name}: {mine}판({mine / n:.0%}, 기준 {base:.0%}){note}")
    return lines


class _Names:
    def __init__(self, db: Database, gd: GameData) -> None:
        self.gd = gd
        self.by_english = {(r[1] or "").lower(): r[0] for r in db.execute("SELECT code, name_en FROM gd_character")}

    def character(self, english: str | None) -> str | None:
        code = self.by_english.get((english or "").lower())
        return self.gd.character_name(code) if code else (english or None)

    @staticmethod
    def area(place: str | None) -> str | None:
        return AREA_KO.get(int(place)) if place and str(place).isdigit() else None


@dataclass
class Deaths:
    per_game: float
    early: float
    revive: float
    who: Counter
    where: Counter
    zone: int


def death_stats(db: Database, gd: GameData, matches: list[MatchRecord]) -> Deaths:
    names = _Names(db, gd)
    who, where = Counter(), Counter()
    zone = 0
    for m in matches:
        g = m.raw or {}
        for suffix in ("", "2", "3"):
            killer = g.get(f"killer{suffix}")
            if not killer:
                continue
            if killer == "restrictedArea":
                zone += 1
            elif killer == "player":
                name = names.character(g.get(f"killerCharacter{suffix}"))
                weapon = WEAPON_ENUM_KO.get(g.get(f"killerWeapon{suffix}") or "", "")
                if name:
                    who[f"{name}({weapon})" if weapon else name] += 1
            area = names.area(g.get(f"placeOfDeath{suffix}"))
            if area:
                where[area] += 1
    with_raw = [m for m in matches if m.raw]
    n = len(with_raw) or 1
    early_factor = next(f for f in FACTORS if f.key == "early_deaths")
    return Deaths(
        per_game=sum(m.deaths for m in with_raw) / n,
        early=sum(early_factor.value(m.raw) or 0 for m in with_raw) / n,
        revive=sum((m.raw.get("creditRevivalCount") or 0) + (m.raw.get("resurrectionKitUsageCount") or 0)
                   for m in with_raw) / n,
        who=who, where=where, zone=zone)


def _death_lines(d: Deaths) -> list[str]:
    lines = ["[사망 기록]",
             f"- 판당 데스 {d.per_game:.1f} = 자동 부활 구간(추정) {d.early:.1f}"
             f" + 부활한 뒤 다시 뛴 데스 {d.revive:.1f}"
             f" + 마지막 데스 {max(0.0, d.per_game - d.early - d.revive):.1f}"]

    def top(c: Counter, k: int = 4) -> str:
        return ", ".join(f"{name} {cnt}" for name, cnt in c.most_common(k))

    if d.who:
        lines.append(f"- 나를 처치한 실험체(최대 판당 3건 기록): {top(d.who)}")
    if d.where:
        lines.append(f"- 사망 지역: {top(d.where)}")
    if d.zone:
        lines.append(f"- 금지 구역 사망 {d.zone}건")
    return lines


def _death_brief(d: Deaths, phases: list[tuple[str, int, int, float, float]], findings: list[Finding]) -> str:
    early = next((x for x in findings if x.factor.key == "early_deaths"), None)
    base = f", 평균 {early.base:.1f}" if early is not None else ""
    parts = [f"판당 데스 {d.per_game:.1f}(그중 8분 전 {d.early:.1f}{base})"]
    if d.who:
        name, cnt = d.who.most_common(1)[0]
        if cnt >= 3:
            parts.append(f"자주 잡힌 상대 {name} {cnt}번")
    if d.where:
        name, cnt = d.where.most_common(1)[0]
        if cnt >= 3:
            parts.append(f"자주 죽는 곳 {name} {cnt}번")
    for name, mine, n, base, z in phases:
        if z > TREND_Z:
            parts.append(f"{name} 탈락 {mine / n:.0%}(평균 {base:.0%})")
            break
    return " · ".join(parts)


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
        se_a, se_b = _se(a), _se(b)
        if abs(_mean(a) - _mean(b)) > TREND_Z * math.sqrt(se_a ** 2 + se_b ** 2):   # 흔들리는 폭 안의 차이는 뺌
            lines.append(f"- {f.label}: {_mean(a):,.{f.digits}f} vs {_mean(b):,.{f.digits}f}")
    return lines if len(lines) > 1 else []


# --- 글 만들기 ------------------------------------------------------------------
def _pick_factors(main: list[Finding]) -> list[Finding]:
    """리포트에 실을 요인: 무게 순서 그대로, 표시가 붙은 것은 모두, 나머지는 REPORT_FACTORS줄을 채울 만큼만."""
    shown: list[Finding] = []
    for x in main:
        if x.listed or len(shown) < REPORT_FACTORS:
            shown.append(x)
    return shown


def _header(report: PlayerReport, matches: list[MatchRecord], mode: str, s: Structure | None,
            style: Style | None) -> list[str]:
    season = report.season
    n = len(matches)
    where = f" · {season.tier} ({season.mmr:,} RP)" if mode == "랭크" and season.mmr is not None else ""
    lines = [f"**{report.nickname} · {mode} 최근 {n}판{where}**"]
    avg = _mean([float(m.rank) for m in matches])
    top3 = sum(1 for m in matches if m.rank <= 3) / n
    wins = sum(1 for m in matches if m.rank == 1)
    if s is not None:
        lines.append(f"**🧭 {_verdict(s)}** (1등 {wins}번 · {LOW_RANK}등 이하 {s.low_games}번)")
    rp = f"RP **{sum(m.mmr_gain or 0 for m in matches):+,}** (판당 {_signed(s.net)}) · " if s is not None else ""
    numbers = f"{rp}평균 **{avg:.1f}등** · TOP3 **{top3:.0%}** · 1등 **{wins / n:.0%}**"
    if mode == "랭크" and season.ranked_games:
        numbers += f" (시즌 {season.ranked_games:,}판 · 평균 {season.avg_rank:.1f}등 · TOP3 {season.top3_rate:.0%})"
    lines.append(numbers)
    t = trend(matches)
    if t and t[0] != "비슷하게 유지":
        icon = "📈" if t[0] == "좋아지는 중" else "📉"
        lines.append(f"{icon} {t[0]}: 최근 {t[1]}판 평균 {t[2]:.1f}등 ← 그 전 {t[3]}판 {t[4]:.1f}등")
    return lines


def _character_code(gd: GameData, name: str | None) -> int | None:
    q = re.sub(r"\s+", "", name or "")
    return next((c for c, n in gd.character_names.items() if q and re.sub(r"\s+", "", n) == q), None)


def diagnose(db: Database, report: PlayerReport, mode: str = "랭크",
             character: str | None = None) -> Diagnosis | None:
    """분석 글. 비교 기준이나 중요도 자료가 아직 부족하면 None(부르는 쪽이 예전 분석으로 대신).
    character를 주면 빌드 점검을 가장 많이 한 실험체 대신 그 실험체로 합니다('OO 피오라 빌드 괜찮아')."""
    matches = [m for m in report.matches if m.raw and m.play_seconds >= MIN_SECONDS]
    if len(matches) < MIN_GAMES:
        return None
    season = report.season
    rp = season.mmr if mode == "랭크" else None
    band, patch, weights = importance(db, rp)
    grid = baseline_grid(db, rp)
    population = grid.count("_all", ALL_MINUTES)
    if not weights or population < MIN_POPULATION:
        return None
    gd = GameData(db)
    n = len(matches)
    roles = {code: pair[0] for code, pair in gd.character_roles.items()}
    basis = role_basis(matches, roles)
    findings = evaluate(grid, weights, matches, roles)
    main = sorted((x for x in findings if not x.reference), key=lambda x: -x.weight)
    refs = [x for x in findings if x.reference]
    weak = sorted((x for x in main if x.listed and x.z < 0), key=lambda x: (x.verdict.endswith("경향"), -x.weight))
    strong = sorted((x for x in main if x.listed and x.z > 0), key=lambda x: (x.verdict.endswith("경향"), -x.weight))
    s = structure(grid, matches) if mode == "랭크" else None
    style = play_style(s, grid, matches, findings) if s is not None else None
    fits = character_fits(db, gd, matches, patch, rp)
    want = _character_code(gd, character)
    main_char, build_detail, build_changes = build_review(db, gd, matches, patch, rp, want)
    if want and not main_char:
        played = sum(1 for m in matches if m.character_code == want)
        build_detail = [f"[실험체 빌드: {gd.character_name(want)}] 최근 {n}판 가운데 {played}판뿐이라(3판 미만이거나"
                        " 같은 점수대 비교 자료 없음) 빌드를 점검하지 않았습니다."]
    deaths = death_stats(db, gd, matches)
    phases = _phases(grid, matches)
    scope = f"RP {max(0, rp - 1000):,}~{rp + 1000:,}" if rp is not None else "모든"
    what = "RP" if s is not None else "등수"
    unit = f"{what} 영향률이 높은 순서"
    whose = f"{basis} 기준 · " if basis else ""

    out = _header(report, matches, mode, s, style)
    if s is not None:
        out += ["", *_rp_lines(s)]
    if style is not None:
        out += ["", f"**🎭 플레이스타일: {style.name}**", *(f"- {t}" for t in style.tags)]
    shown = _pick_factors(main)
    if shown:
        out += ["", f"**📊 {unit}로 본 내 위치** ({whose}괄호는 같은 실험체·같은 점수대 평균)"]
        out += [_factor_line(x, i, what=what) for i, x in enumerate(shown, 1)]
        gap = "판당 RP 차이" if s is not None else "평균 등수 차이"
        out.append(f"{what} 영향률 = 이 지표를 잘하는 사람과 못하는 사람의 {gap}를 {SCORE_MAX}점 만점으로 매긴 점수 "
                   f"(높음 {SCORE_HIGH}점 이상 · 보통 {SCORE_MID}점 이상)")
        out.append(LEGEND)
    out += ["", "**🎯 RP 올리려면**" if s is not None else "**🎯 먼저 해 볼 것**"]
    out += [f"- {t}" for t in _tips(s, weak, strong, fits, phases)]
    out.append("")
    brief = character_brief(fits)
    if brief:
        out.append("**🎮 실험체** " + " / ".join(brief))
    if main_char:
        out.append(f"**🛠 빌드({main_char})** "
                   + (" / ".join(build_changes) if build_changes else "지금 빌드가 같은 점수대 정석이에요"))
    out.append(f"**💀 죽는 패턴** {_death_brief(deaths, phases, findings)}")
    footer = f"📌 {mode} · 이번 시즌 최근 {n}판 · 비교: {scope} 구간, {patch} 패치 경기"
    out.append(footer)

    detail = [f"{report.nickname} 플레이 분석 근거 자료 ({mode}, 이번 시즌 최근 {n}판)",
              f"[요인 전체] {unit}. 영향률은 '{band}' 구간의 {basis or '전체'} 역할군에서 잰 값(지표가 좋은 25%와 "
              f"나쁜 25%의 판당 RP 차이), 비교 평균은 {scope} 구간 참가 기록 "
              f"{population:,}건(같은 실험체 표본이 {MIN_BASE}건 넘으면 같은 실험체끼리)"]
    detail += [_factor_line(x, i, what=what, detail=True) for i, x in enumerate(main, 1)]
    if refs:
        detail.append("[참고 지표: RP·등수와 관련이 약하거나 이 역할군의 일이 아님. 강점·약점으로 말하지 않음]")
        detail += [f"- {x.factor.label}: {x.fmt(x.mine)} (평균 {x.fmt(x.base)})" for x in refs]
    inv = _involvement(grid, matches)
    if inv:
        detail.append(f"[킬 관여율] {inv[0]:.0%} · 같은 실험체 평균 {inv[1]:.0%}")
    if s is not None:
        detail.append(f"[처치 구성] 판당 팀 제거 {s.elim:.1f}회 · 빈사 {s.down:.1f}회 · 자동 부활 구간 빈사 "
                      f"{s.down_early:.1f}회")
    detail += trend_lines(matches) + character_lines(fits) + build_detail + _phase_lines(phases)
    detail += _contrast_lines(matches) + _death_lines(deaths)
    detail.append(footer)
    return Diagnosis("\n".join(out), "\n".join(detail))
