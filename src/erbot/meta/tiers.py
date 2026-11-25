"""랭크 티어 -> RP 구간.

티어 경계(최소 RP)는 게임 안 '티어 별 최소 랭크포인트' 기준입니다(2026-11 확인).
시즌마다 바뀔 수 있어 여기 한 곳에만 둡니다.
데미갓·이터니티는 점수가 아니라 순위로 정해집니다(미스릴 이상 중 상위 1000위·300위). 그래서 수집기가 받아 둔
현재 1000위·300위 RP(mt_tier_cutoff)를 경계로 씁니다. 경기 당시 순위가 아니라 지금 기준이라 근사치입니다.
통계 요약표는 RP 100 단위로 묶여 있어서 경계도 100 단위로 내림합니다.
"""

import re
from dataclasses import dataclass
from datetime import timedelta, timezone

from erbot.common.db import Database

_KST = timezone(timedelta(hours=9))
RP_BUCKET = 100
# (이름, 최소 RP). 위로 갈수록 높은 티어
TIERS: list[tuple[str, int]] = [
    ("아이언", 0), ("브론즈", 600), ("실버", 1400), ("골드", 2400), ("플래티넘", 3600),
    ("다이아몬드", 5000), ("메테오라이트", 6400), ("미스릴", 7600),
]
RANKED_TIERS = {"데미갓": 1000, "이터니티": 300}   # 순위로 정하는 티어: 상위 N위
CUTOFF_RANKS = (1, 100, 300, 1000)               # 이 순위들의 RP를 받아 둠('이터니티 컷 몇 점?' 답용)
ALL_TIERS = [n for n, _ in TIERS] + list(RANKED_TIERS)
_ALIASES = {
    "아이언": "아이언", "iron": "아이언",
    "브론즈": "브론즈", "브론": "브론즈", "bronze": "브론즈",
    "실버": "실버", "silver": "실버",
    "골드": "골드", "gold": "골드",
    "플래티넘": "플래티넘", "플레티넘": "플래티넘", "플래": "플래티넘", "플레": "플래티넘", "플랫": "플래티넘",
    "platinum": "플래티넘", "plat": "플래티넘",
    "다이아몬드": "다이아몬드", "다이아": "다이아몬드", "diamond": "다이아몬드", "dia": "다이아몬드",
    "메테오라이트": "메테오라이트", "메테오": "메테오라이트", "메테": "메테오라이트", "meteorite": "메테오라이트",
    "미스릴": "미스릴", "mithril": "미스릴", "mythril": "미스릴",
    "데미갓": "데미갓", "데갓": "데미갓", "demigod": "데미갓",
    "이터니티": "이터니티", "이터": "이터니티", "eternity": "이터니티",
}
_ABOVE = re.compile(r"(이상|위로|부터|\+|and up|above|or higher)\s*$")
_BELOW = re.compile(r"(이하|아래|까지|-|or lower|below)\s*$")


@dataclass
class RpRange:
    low: int                 # 이 RP 이상
    high: int | None         # 이 RP 미만(없으면 끝까지)
    label: str

    def bucket_bounds(self) -> tuple[int, int | None]:
        return self.low // RP_BUCKET * RP_BUCKET, (self.high // RP_BUCKET * RP_BUCKET if self.high else None)


def cutoffs(db: Database, season_id: int | None) -> dict[int, int]:
    """{순위: 그 순위의 RP}. 수집기가 상위 랭커 목록을 받을 때 갱신합니다."""
    if season_id is None:
        return {}
    rows = db.execute("SELECT rank, mmr FROM mt_tier_cutoff WHERE season_id = %s", (season_id,)).fetchall()
    return {r[0]: r[1] for r in rows}


def save_cutoffs(db: Database, season_id: int, rankers: list[dict]) -> None:
    by_rank = {r.get("rank"): r.get("mmr") for r in rankers if r.get("rank") and r.get("mmr") is not None}
    rows = [(season_id, rank, by_rank[rank]) for rank in CUTOFF_RANKS if rank in by_rank]
    if rows:
        db.executemany("INSERT INTO mt_tier_cutoff(season_id, rank, mmr) VALUES (%s, %s, %s)"
                       " ON CONFLICT (season_id, rank) DO UPDATE SET mmr = excluded.mmr, updated_at = now()", rows)


def _tier_bounds(name: str, cut: dict[int, int]) -> tuple[int, int | None] | str:
    """티어 하나의 [하한, 상한)."""
    mithril = dict(TIERS)["미스릴"]
    demigod_low = max(mithril, cut.get(RANKED_TIERS["데미갓"], 0)) if cut.get(RANKED_TIERS["데미갓"]) else None
    eternity_low = max(mithril, cut.get(RANKED_TIERS["이터니티"], 0)) if cut.get(RANKED_TIERS["이터니티"]) else None
    if name in RANKED_TIERS:
        low = demigod_low if name == "데미갓" else eternity_low
        if low is None:
            return f"{name} 경계(현재 상위 {RANKED_TIERS[name]}위 RP)를 아직 모릅니다. 미스릴 이상으로 물어봐 주세요."
        return low, (eternity_low if name == "데미갓" else None)
    names = [n for n, _ in TIERS]
    i = names.index(name)
    low = TIERS[i][1]
    high = TIERS[i + 1][1] if i + 1 < len(TIERS) else demigod_low
    return low, high


def parse_tier(text: str, db: Database, season_id: int | None) -> RpRange | str:
    """'다이아', '다이아몬드 이상', '메테오+', '골드 이하' -> RP 구간."""
    raw = text.strip().lower()
    above, below = bool(_ABOVE.search(raw)), bool(_BELOW.search(raw))
    key = re.sub(r"\s+", "", _BELOW.sub("", _ABOVE.sub("", raw)))
    key = re.sub(r"(티어|구간|[1-4])$", "", key)
    name = _ALIASES.get(key)
    if name is None:
        return f"'{text}' 티어를 모릅니다. 가능한 값: {', '.join(ALL_TIERS)} (뒤에 '이상'·'이하'를 붙일 수 있음)"
    cut = cutoffs(db, season_id)
    bounds = _tier_bounds(name, cut)
    if isinstance(bounds, str):
        return bounds
    low, high = bounds
    if high is not None and high <= low and not (above or below):   # '이상'·'이하'는 빈 구간이 안 생김
        ranks = ", ".join(f"{r}위 RP {v:,}" for r, v in sorted(cut.items()) if r in RANKED_TIERS.values())
        return (f"{name} 구간이 지금은 비어 있습니다. 순위 티어 경계(현재 {ranks})가 미스릴 하한(RP 7,600) 근처라"
                " 겹치기 때문입니다(시즌 초반에 생김). '미스릴 이상'으로 물어봐 주세요.")
    approx = " (현재 순위 기준 근사)" if name in RANKED_TIERS else ""
    if above:
        return RpRange(low, None, f"{name} 이상(RP {low:,}+){approx}")
    if below:
        high = high if high is None or high > low else None   # 위 티어 구간이 비어 있으면 끝까지
        return RpRange(0, high, f"{name} 이하(RP {high:,} 미만){approx}" if high else f"{name} 이하(전체)")
    rp = f"RP {low:,}~{high - 1:,}" if high else f"RP {low:,}+"
    return RpRange(low, high, f"{name}({rp}){approx}")


def tier_table(db: Database, season_id: int | None) -> str:
    """티어별 최소 RP와 데미갓·이터니티의 지금 컷. '이터니티 컷 몇 점?', '다이아 몇 점부터?'에 씁니다."""
    lines = ["🏅 이번 시즌 랭크 티어 경계(티어별 최소 RP, 낮은 티어부터)",
             " < ".join(f"{name} {rp:,}" for name, rp in TIERS)]
    cut: dict[int, int] = {}
    when = None
    if season_id is not None:
        rows = db.execute("SELECT rank, mmr, updated_at FROM mt_tier_cutoff WHERE season_id = %s",
                          (season_id,)).fetchall()
        cut = {r[0]: r[1] for r in rows}
        when = min((r[2] for r in rows), default=None)
    mithril = dict(TIERS)["미스릴"]
    for name, rank in sorted(RANKED_TIERS.items(), key=lambda x: -x[1]):
        rp = cut.get(rank)
        if rp is None:
            lines.append(f"{name}: 미스릴 이상 중 상위 {rank}위. 지금 {rank}위 RP는 아직 받아 두지 못했습니다.")
            continue
        if rp >= mithril:
            lines.append(f"{name}: 상위 {rank}위 안(미스릴 이상). 지금 컷 RP {rp:,} ({rank}위 RP)")
        else:
            lines.append(f"{name}: 상위 {rank}위 안(미스릴 이상). 지금 컷 RP {mithril:,}(미스릴 하한)."
                         f" {rank}위 RP가 {rp:,}로 미스릴 하한보다 낮아, 미스릴 이상인 사람이 {rank}명이 안 됩니다."
                         f" 그래서 지금은 RP {mithril:,}에 닿으면 바로 {name}입니다(시즌 초반에 생김)")
    extra = [f"{r}위 RP {cut[r]:,}" for r in CUTOFF_RANKS if r not in RANKED_TIERS.values() and r in cut]
    if extra:
        lines.append("참고: " + ", ".join(extra))
    if when is not None:
        lines.append(f"🕒 순위 RP 기준 시각: {when.astimezone(_KST):%m-%d %H:%M} 한국 시간"
                     " (에리봇이 1시간마다 상위 랭커 목록에서 받음. 실시간 값과 조금 다를 수 있음)")
    lines.append("티어별 최소 RP는 고정값이고, 데미갓·이터니티만 순위로 정해집니다.")
    return "\n".join(lines)


def tier_of(rp: int | None, cut: dict[int, int]) -> str | None:
    """RP 하나의 티어 이름(데미갓·이터니티는 현재 경계로 근사)."""
    if rp is None:
        return None
    for name in reversed(ALL_TIERS):
        bounds = _tier_bounds(name, cut)
        if isinstance(bounds, str):
            continue
        low, high = bounds
        if rp >= low and (high is None or rp < high):
            return name
    return TIERS[0][0]
