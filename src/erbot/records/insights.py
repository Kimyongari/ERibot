"""플레이 진단에 붙이는 '실전 정보': 실험체별 성적, 주 실험체 빌드 비교, 최근 흐름, 킬 관여.

같은 점수대(현재 RP ±1000) 플레이어의 실제 경기와 견줍니다. 비교 자료는 에리봇이 모은 경기 단위 기록과
빌드 요약표(meta)이고, 패치는 진단과 같은 최신 패치를 씁니다.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.gamedata.repository import GameData
from erbot.records.service import MatchRecord
from erbot.records.views import final_items_line

RP_WINDOW = 1000
FIT_GAP = 0.5        # 같은 점수대 같은 실험체 평균 등수보다 이만큼 좋거나 나쁘면 '잘 맞음'/'안 맞음'
FIT_MIN_GAMES = 8    # 실험체 궁합을 말하는 최소 판수(그 아래는 수치만). 5판으로는 '안 맞음'이 운에 좌우됨
BEST_MIN_SHARE = 0.05   # '성적이 가장 좋은 선택'은 그 점수대 채택 5% 이상인 것만(드문 선택의 운을 거름)
BEST_MIN_GAMES = 50
BEST_GAP = 0.1       # 성적 1위가 가장 많이 쓰는 선택보다 평균 등수로 이만큼은 좋아야 따로 보여 줌
TREND_GAP = 0.5      # 최근 절반과 그 전 절반의 평균 등수 차이가 이보다 크면 흐름이 있다고 봄
TREND_MIN_GAMES = 10


def _band_sql(rp: int | None, column: str = "p.mmr_before") -> tuple[str, list]:
    if rp is None:
        return "", []
    return f" AND {column} >= %s AND {column} < %s", [max(0, rp - RP_WINDOW), rp + RP_WINDOW]


def _avg_rank(ms: list[MatchRecord]) -> float:
    return sum(m.rank for m in ms) / len(ms)


def _top3(ms: list[MatchRecord]) -> float:
    return sum(1 for m in ms if m.rank <= 3) / len(ms)


def _rp(ms: list[MatchRecord]) -> int | None:
    gains = [m.mmr_gain for m in ms if m.mmr_gain is not None]
    return sum(gains) if gains else None


@dataclass
class CharacterFit:
    name: str
    games: int
    avg_rank: float
    top3: float
    rp_sum: int | None
    base_rank: float | None     # 같은 점수대 같은 실험체 평균 등수(표본 30건 미만이면 None)
    base_top3: float | None

    @property
    def fit(self) -> str | None:
        """잘 맞음 / 안 맞음 / 평균 수준. 판수가 모자라거나 비교 기준이 없으면 None."""
        if self.base_rank is None or self.games < FIT_MIN_GAMES:
            return None
        gap = self.base_rank - self.avg_rank
        return "잘 맞음" if gap >= FIT_GAP else "안 맞음" if gap <= -FIT_GAP else "평균 수준"


def character_fits(db: Database, gd: GameData, matches: list[MatchRecord], patch: str,
                   rp: int | None) -> list[CharacterFit]:
    by: dict[int, list[MatchRecord]] = defaultdict(list)
    for m in matches:
        if m.character_code:
            by[m.character_code].append(m)
    top = [(c, ms) for c, ms in sorted(by.items(), key=lambda kv: -len(kv[1])) if len(ms) >= 2][:4]
    if not top:
        return []
    band, params = _band_sql(rp)
    rows = db.execute(
        "SELECT p.character, count(*), avg(p.game_rank), avg((p.game_rank <= 3)::int)"
        " FROM mt_player p JOIN mt_game g USING (game_id) WHERE g.patch = %s AND p.character = ANY(%s)" + band
        + " GROUP BY 1", [patch, [c for c, _ in top], *params]).fetchall()
    base = {r[0]: (r[1], float(r[2]), float(r[3])) for r in rows}
    out = []
    for code, ms in top:
        b = base.get(code)
        ok = bool(b) and b[0] >= 30
        out.append(CharacterFit(gd.character_name(code), len(ms), _avg_rank(ms), _top3(ms), _rp(ms),
                                b[1] if ok else None, b[2] if ok else None))
    return out


def character_lines(fits: list[CharacterFit]) -> list[str]:
    """근거 자료용: 실험체마다 내 성적과 같은 점수대 같은 실험체 평균."""
    if not fits:
        return []
    lines = ["[실험체별 성적] 최근 경기 / 같은 점수대 같은 실험체 평균"]
    for c in fits:
        mine = (f"{c.name} {c.games}판: 평균 {c.avg_rank:.1f}등 · TOP3 {c.top3:.0%}"
                + (f" · RP 합계 {c.rp_sum:+,}" if c.rp_sum is not None else ""))
        if c.base_rank is None:
            lines.append(f"- {mine}")
            continue
        gap = c.base_rank - c.avg_rank
        fit = {"잘 맞음": f" → 잘 맞음(평균보다 {gap:.1f}등 높음)",
               "안 맞음": f" → 안 맞음(평균보다 {-gap:.1f}등 낮음)", "평균 수준": " → 평균 수준", None: ""}[c.fit]
        lines.append(f"- {mine} / 평균 {c.base_rank:.1f}등 · TOP3 {c.base_top3:.0%}{fit}")
    return lines


def character_brief(fits: list[CharacterFit], limit: int = 3) -> list[str]:
    """리포트용 한 줄씩: '헨리 22판 · 판당 +24 · 평균 3.8등 → 잘 맞음'."""
    out = []
    for c in fits[:limit]:
        per_game = f" · 판당 {c.rp_sum / c.games:+.0f}" if c.rp_sum is not None else ""
        verdict = f" → {c.fit}" if c.fit else ""
        out.append(f"{c.name} {c.games}판{per_game} · 평균 {c.avg_rank:.1f}등{verdict}")
    return out


def _first_weapon(m: MatchRecord) -> int | None:
    v = ((m.raw or {}).get("equipFirstItemForLog") or {}).get("0")
    if isinstance(v, list):
        v = v[0] if v else None
    return int(v) if v else None


def build_review(db: Database, gd: GameData, matches: list[MatchRecord], patch: str,
                 rp: int | None, character: int | None = None) -> tuple[str | None, list[str], list[str]]:
    """(실험체 이름, 근거 자료 줄, 바꾸라는 제안). 제안이 비어 있으면 지금 빌드가 같은 점수대 정석입니다.
    character를 주면 그 실험체를, 없으면 가장 많이 한 실험체를 봅니다."""
    counts = Counter(m.character_code for m in matches if m.character_code)
    if not counts:
        return None, [], []
    code, n_main = (character, counts.get(character, 0)) if character else counts.most_common(1)[0]
    mine = [m for m in matches if m.character_code == code]
    if n_main < 3:
        return None, [], []
    lo = max(0, rp - RP_WINDOW) // 1000 * 1000 if rp is not None else -1
    hi = rp + RP_WINDOW if rp is not None else 1 << 30
    where = " WHERE patch = %s AND character = %s AND rp_bucket >= %s AND rp_bucket < %s"
    params = [patch, code, lo, hi]
    char_games = db.execute("SELECT COALESCE(sum(games), 0) FROM mt_char_summary" + where, params).fetchone()[0]
    sub_games = db.execute("SELECT COALESCE(sum(games), 0) FROM mt_build_summary" + where + " AND kind = 'sub_games'",
                           params).fetchone()[0]
    if not char_games:
        return None, [], []
    dims = [
        ("주 특성", "trait", 0, [[m.core_trait_code] for m in mine if m.core_trait_code], gd.trait_name, char_games),
        ("부특성 첫 묶음", "sub", 0, [m.sub_trait_codes[:2] for m in mine if m.sub_trait_codes], gd.trait_name,
         sub_games),
        ("부특성 두 번째 묶음", "sub", 1, [m.sub_trait_codes[2:4] for m in mine if m.sub_trait_codes], gd.trait_name,
         sub_games),
        ("첫 무기(처음 낀 영웅 이상)", "first", 0, [[c] for m in mine if (c := _first_weapon(m))], gd.item_name,
         char_games),
    ]
    cname = gd.character_name(code)
    lines = [f"[{'실험체' if character else '주 실험체'} 빌드: {cname}] 내 선택 / 같은 점수대 {cname}의 선택과 성적"]
    changes: list[str] = []
    for label, kind, slot, picks, name_of, total in dims:
        if not picks or not total:
            continue
        rows = db.execute(
            "SELECT code, sum(games) games, sum(top3) top3, sum(rank_sum) rank_sum FROM mt_build_summary" + where
            + " AND kind = %s AND slot = %s GROUP BY code ORDER BY sum(games) DESC LIMIT 12",
            [*params, kind, slot]).fetchall()
        if not rows:
            continue
        stat = {r["code"]: (r["games"], r["rank_sum"] / r["games"], r["top3"] / r["games"]) for r in rows}
        my = Counter(c for codes in picks for c in codes if c)
        mine_txt = ", ".join(f"{name_of(c)} {k}/{len(picks)}판" for c, k in my.most_common(2 if kind == "sub" else 1))
        pop = rows[0]["code"]
        ok = [c for c, s in stat.items() if s[0] >= BEST_MIN_GAMES and s[0] / total >= BEST_MIN_SHARE]
        best = min(ok, key=lambda c: stat[c][1]) if ok else None
        if best is not None and stat[pop][1] - stat[best][1] < BEST_GAP:
            best = None

        def desc(c: int, stat=stat, name_of=name_of, total=total) -> str:
            g, avg, t3 = stat[c]
            return f"{name_of(c)}(채택 {g / total:.0%}, 평균 {avg:.2f}등, TOP3 {t3:.0%})"

        chosen = [c for c, _ in my.most_common(2 if kind == "sub" else 1)]
        parts = [f"내 선택 {mine_txt}", f"가장 많이 씀 {desc(pop)}"]
        if best is not None and best != pop:
            parts.append(f"성적 1위 {desc(best)}")
        lines.append(f"- {label}: " + " · ".join(parts))
        suggestion = _suggest(chosen, pop, best, stat, name_of)
        lines.append(f"  → {suggestion}")
        if not suggestion.startswith(KEEP):
            changes.append(f"{label}: {suggestion.removeprefix('제안: ')}")
    if len(lines) == 1:
        return None, [], []
    if final := final_items_line(mine, cname):
        lines.append("- 내 " + final.split("  ←")[0].removeprefix(f"{cname} "))
    return cname, lines, changes


KEEP = "제안: 지금 선택이 같은 점수대 정석·성적 상위라 그대로 유지"


def _suggest(chosen: list[int], pop: int, best: int | None, stat: dict, name_of) -> str:
    """답에 그대로 옮길 제안 한 줄. 내가 이미 쓰는 것은 권하지 않습니다."""
    known = [c for c in chosen if c in stat]
    target = best if best is not None else pop
    if target in chosen:
        return KEEP
    if not known:
        return f"제안: 같은 점수대에서 많이 쓰는 {name_of(pop)}"
    worst = max(known, key=lambda c: stat[c][1])
    gain = stat[worst][1] - stat[target][1]
    if gain < BEST_GAP:
        return KEEP
    return (f"제안: {name_of(worst)} 대신 {name_of(target)}"
            f"(같은 점수대 평균 {stat[worst][1]:.2f}등 → {stat[target][1]:.2f}등)")


def trend(matches: list[MatchRecord]) -> tuple[str, int, float, int, float] | None:
    """(흐름, 최근 판수, 최근 평균 등수, 그 전 판수, 그 전 평균 등수). 최근 경기는 최신 순입니다."""
    if len(matches) < TREND_MIN_GAMES:
        return None
    half = len(matches) // 2
    new, old = matches[:half], matches[half:]
    gap = _avg_rank(old) - _avg_rank(new)
    flow = "좋아지는 중" if gap >= TREND_GAP else "떨어지는 중" if gap <= -TREND_GAP else "비슷하게 유지"
    return flow, len(new), _avg_rank(new), len(old), _avg_rank(old)


def trend_lines(matches: list[MatchRecord]) -> list[str]:
    """최근 절반과 그 전 절반을 견줍니다."""
    if len(matches) < TREND_MIN_GAMES:
        return []
    half = len(matches) // 2
    new, old = matches[:half], matches[half:]

    def part(ms: list[MatchRecord]) -> str:
        rp = _rp(ms)
        return f"평균 {_avg_rank(ms):.1f}등 · TOP3 {_top3(ms):.0%}" + (f" · RP {rp:+,}" if rp is not None else "")

    gap = _avg_rank(old) - _avg_rank(new)
    flow = ("좋아지는 중" if gap >= TREND_GAP else "떨어지는 중" if gap <= -TREND_GAP else "비슷하게 유지")
    return ["[최근 흐름]", f"- 최근 {len(new)}판 {part(new)} / 그 전 {len(old)}판 {part(old)} → {flow}"]
