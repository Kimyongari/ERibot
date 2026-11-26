"""스킬 찍는 순서 통계.

경기 단위 기록(mt_player.skill_order: 레벨업마다 찍은 칸 P/Q/W/E/R/D)으로
(1) 1~3레벨에 찍는 순서(시작 순서), (2) 11레벨까지 Q/W/E에 투자한 우선순위(선마 순서),
(3) 가장 흔한 11레벨까지의 전체 순서를 보여 줍니다.
우선순위는 11레벨까지 살아남은 판만 셀 수 있어서, 아주 일찍 탈락한 판은 빠집니다.
"""

from collections import Counter, defaultdict

from erbot.meta.stats import MetaStats, patch_mark, pct, wilson
from erbot.meta.vision import _where

BASIC = "QWE"
PRIORITY_LEVELS = 11
MIN_ROWS = 30


def opening(order: str) -> str | None:
    basics = [c for c in order if c in BASIC][:3]
    return "→".join(basics) if len(basics) == 3 else None


def priority(order: str) -> str | None:
    """11레벨까지 찍은 횟수가 많은 순(같으면 그 횟수에 먼저 닿은 쪽). 예: 'Q > E > W'."""
    head = order[:PRIORITY_LEVELS]
    if len(head) < PRIORITY_LEVELS:
        return None
    counts = Counter(c for c in head if c in BASIC)
    reached: dict[str, int] = {}
    seen: Counter = Counter()
    for i, c in enumerate(head):
        if c in BASIC:
            seen[c] += 1
            if seen[c] == counts[c]:
                reached[c] = i
    ranked = sorted(BASIC, key=lambda c: (-counts[c], reached.get(c, 99)))
    return " > ".join(ranked)


def _group_lines(groups: dict[str, list], total: int, top: int) -> list[str]:
    out = []
    for key, rows in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:top]:
        n = len(rows)
        wins = sum(1 for r in rows if r["victory"])
        lo, hi = wilson(wins, n)
        avg_rank = sum(r["game_rank"] for r in rows) / n
        note = " (표본 적음)" if n < MIN_ROWS else ""
        out.append(f"  - {key}: {pct(n / total)} ({n:,}판) · 승률 {pct(wins / n)} (범위 {pct(lo)}~{pct(hi)})"
                   f" · 평균 {avg_rank:.2f}등{note}")
    return out


def skill_order_stats(stats: MetaStats, character: str, version: str | None = None, min_rp: int | None = None,
                      tier: str | None = None, weapon: str | None = None) -> str:
    scope = stats.scope(version, min_rp, tier)
    if isinstance(scope, str):
        return scope
    found = stats.character(character)
    if isinstance(found, str):
        return found
    code, cname = found
    wcode = stats.weapon(weapon)
    if isinstance(wcode, str):
        return wcode
    where, params = _where(scope, code, min_seconds=0, require_vision=False)
    where += " AND p.skill_order IS NOT NULL AND p.skill_order <> '-'"
    if wcode is not None:
        where += " AND p.weapon = %s"
        params.append(wcode)
    rows = stats.db.execute("SELECT p.skill_order, p.game_rank, p.victory" + where, params).fetchall()
    wlabel = f"({stats.gd.weapon_name(wcode)})" if wcode is not None else ""
    title = f"{cname}{wlabel} 스킬 찍는 순서 ({scope.label}, {scope.rp_label})"
    if not rows:
        return f"{title}\n스킬 순서 기록이 아직 없습니다(지난 경기는 채우는 중일 수 있어요)."
    openings: dict[str, list] = defaultdict(list)
    priorities: dict[str, list] = defaultdict(list)
    full: dict[str, list] = defaultdict(list)
    for r in rows:
        if (o := opening(r["skill_order"])) is not None:
            openings[o].append(r)
        if (p := priority(r["skill_order"])) is not None:
            priorities[p].append(r)
            full[" ".join(r["skill_order"][:PRIORITY_LEVELS])].append(r)
    out = [title, f"- 표본: {len(rows):,}판 (P 패시브, D 무기 스킬)"]
    if openings:
        out.append("[1~3레벨 시작 순서]")
        out += _group_lines(openings, sum(len(v) for v in openings.values()), 4)
    if priorities:
        n_pri = sum(len(v) for v in priorities.values())
        out.append(f"[11레벨까지 투자 우선순위(선마 순서), 11레벨까지 간 {n_pri:,}판]")
        out += _group_lines(priorities, n_pri, 4)
        out.append("[가장 흔한 1~11레벨 전체 순서]")
        out += _group_lines(full, n_pri, 3)
    out.append("주의: 우선순위는 11레벨까지 살아남은 판만 셉니다."
               " 승률 차이는 순서 자체보다 실험체 숙련도·운영 차이일 수"
               " 있고, 범위가 겹치면 의미 있는 차이로 보기 어렵습니다.")
    out.append(patch_mark(scope))
    return "\n".join(out)
