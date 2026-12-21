"""조합 비교: 한 실험체에서 '장비·특성 묶음'마다 성적을 나란히 봅니다.

예) 아비게일 '앙가르드 + 서큘러 시스템' vs '앙가르드 + 철갑탄'.
요약표에는 조합이 없어서 경기 단위 기록(mt_player)으로 계산하고, 그래서 기록이 남은 최근 패치만 볼 수 있습니다.
- 장비: 그 판에 처음 낀 장비(에픽 이상)나 최종 장비 중 어느 칸에든 있으면 '썼다'고 봅니다.
- 특성: 주 특성이거나 부특성 4개 중 하나면 '골랐다'고 봅니다.
- 부특성이 들어간 비교는 부특성이 기록된 판만 씁니다(2026-12-09 전 경기는 일부만 기록).
"""

import re

from erbot.gamedata.constants import MASTERY_KO, WEAPON_ENUM_KO
from erbot.meta.stats import MIN_GAMES, SUB_SINCE, MetaStats, patch_mark, pct

MAX_OPTIONS = 4


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def _resolve(stats: MetaStats, name: str) -> tuple[str, list[int], str] | str:
    """이름 -> (종류 item/trait, 코드들, 표시 이름). 같은 이름의 코드가 여럿이면(모드 전용 등) 모두."""
    q = _norm(name)
    for kind, names in (("trait", stats.gd.trait_names), ("item", stats.gd.item_names)):
        codes = [c for c, n in names.items() if _norm(n) == q]
        if codes:
            return kind, codes, names[codes[0]]
    partial = sorted({n for names in (stats.gd.trait_names, stats.gd.item_names)
                      for n in names.values() if q and q in _norm(n)})
    if len(partial) == 1:
        return _resolve(stats, partial[0])
    if partial:
        return f"'{name}'에 맞는 장비·특성이 여럿입니다: {', '.join(partial[:8])}"
    return f"'{name}'은(는) 장비나 특성 이름이 아닙니다."


def _unusable_weapons(stats: MetaStats, character: int,
                      conds: list[tuple[str, list[int], str]]) -> list[tuple[str, str]]:
    """비교에 넣은 장비 가운데 이 실험체의 무기군이 아닌 무기: (장비 이름, 그 무기군 이름)."""
    usable = set(stats.gd.character_weapons(character))
    codes = {c: name for kind, cs, name in conds if kind == "item" for c in cs}
    if not codes or not usable:
        return []
    rows = stats.db.execute("SELECT code, weapon_type FROM gd_item WHERE kind = 'ItemWeapon' AND code = ANY(%s)",
                            (list(codes),)).fetchall()
    out = {}
    for r in rows:
        kind_ko = WEAPON_ENUM_KO.get(r[1], r[1])
        if kind_ko and kind_ko not in usable:
            out[codes[r[0]]] = kind_ko
    return sorted(out.items())


def _line(label: str, row, base_games: int) -> str:
    games, wins, top3, rank_sum, rp_sum, rp_n = row
    if not games:
        return f"- {label}: 기록 없음"
    rp = f" · 평균 RP {rp_sum / rp_n:+.1f}" if rp_n else ""
    return (f"- {label}: {games:,}판(이 실험체 판의 {pct(games / base_games)}) · 승률 {pct(wins / games)}"
            f" · TOP3 {pct(top3 / games)} · 평균 {rank_sum / games:.2f}등{rp}")


def _verdict(results: list[tuple[str, tuple]]) -> str:
    """지표마다 앞선 조합을 고르고, 평균 등수(가장 안정적인 지표)로 종합합니다. 30판 미만 조합은 판정에서 뺍니다."""
    ok = [(label, row) for label, row in results if row[0] >= MIN_GAMES]
    small = [label for label, row in results if 0 < row[0] < MIN_GAMES]
    if len(ok) < 2:
        return (f"판정: {MIN_GAMES}판 넘게 모인 조합이 하나뿐이라 비교할 상대가 없습니다"
                + (f"({', '.join(small)}은(는) {MIN_GAMES}판 미만)." if small else "."))
    by_rank = sorted(ok, key=lambda x: x[1][3] / x[1][0])
    best = by_rank[0][0]
    win = max(ok, key=lambda x: x[1][1] / x[1][0])[0]
    top3 = max(ok, key=lambda x: x[1][2] / x[1][0])[0]
    text = f"판정: '{best}'가 가장 좋습니다(평균 등수 기준)."
    others = [f"{name} 1위는 '{who}'" for name, who in (("승률", win), ("TOP3", top3)) if who != best]
    if others:
        text += " 다만 " + ", ".join(others) + "입니다."
    if small:
        text += f" {', '.join(small)}은(는) {MIN_GAMES}판 미만이라 판정에서 뺐습니다."
    return text


def compare_builds(stats: MetaStats, character: str, options: list[str], weapon: str | None = None,
                   version: str | None = None, min_rp: int | None = None, tier: str | None = None) -> str:
    if not 1 <= len(options) <= MAX_OPTIONS:
        return f"비교할 조합을 1~{MAX_OPTIONS}개 주세요. 예) ['앙가르드 + 서큘러 시스템', '앙가르드 + 철갑탄']"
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
    raw = set(stats.db.execute("SELECT DISTINCT patch FROM mt_game").fetchall())
    patches = [p for p in scope.patches if (p,) in raw]
    if not patches:
        return (f"{', '.join(scope.patches)} 패치는 경기 단위 기록이 남아 있지 않아 조합을 비교할 수 없습니다"
                " (조합 비교는 최근 패치만 가능).")

    parsed = []
    for opt in options:
        parts = [p.strip() for p in re.split(r"[+,&/]|\s와\s|\s과\s", opt) if p.strip()]
        if not parts:
            return f"'{opt}'에서 장비·특성 이름을 찾지 못했습니다."
        conds = []
        for part in parts:
            r = _resolve(stats, part)
            if isinstance(r, str):
                return r
            conds.append(r)
        parsed.append((" + ".join(c[2] for c in conds), conds))
    unusable = _unusable_weapons(stats, code, [c for _, conds in parsed for c in conds])
    uses_sub = any(kind == "trait" for _, conds in parsed for kind, _, _ in conds)

    where = " FROM mt_player p JOIN mt_game g USING (game_id) WHERE g.patch = ANY(%s) AND p.character = %s"
    params: list = [patches, code]
    if wcode is not None:
        where += " AND p.weapon = %s"
        params.append(wcode)
    if scope.min_bucket >= 0:
        where += " AND p.mmr_before >= %s"
        params.append(scope.min_bucket)
    if scope.max_bucket is not None:
        where += " AND p.mmr_before < %s"
        params.append(scope.max_bucket)
    if uses_sub:
        where += " AND cardinality(p.sub_traits) > 0"
    agg = ("SELECT count(*), count(*) FILTER (WHERE p.victory), count(*) FILTER (WHERE p.game_rank <= 3),"
           " COALESCE(sum(p.game_rank), 0), COALESCE(sum(p.mmr_gain), 0), count(p.mmr_gain)")
    base = stats.db.execute(agg + where, params).fetchone()
    wlabel = f"({MASTERY_KO.get(wcode, wcode)})" if wcode else ""
    head = f"{cname}{wlabel} 조합 비교 ({', '.join(patches)} 패치, {scope.rp_label})"
    if not base[0]:
        if uses_sub:
            return (f"{head}\n부특성이 기록된 판이 아직 없습니다."
                    f" 에리봇은 {SUB_SINCE}부터 부특성을 모으기 시작했습니다."
                    " '아무도 안 쓴다'는 뜻이 아니니 그렇게 답하지 마세요.")
        return f"{head}\n기록이 없습니다."
    out = [head]
    if uses_sub:
        out.append(f"(특성이 들어간 비교라 부특성이 기록된 판만 씁니다. 에리봇은 {SUB_SINCE}부터 부특성을 모았습니다)")
    out.append(_line(f"{cname} 전체(비교 기준)", base, base[0]))
    results = []
    for label, conds in parsed:
        sql, extra = "", []
        for kind, codes, _ in conds:
            if kind == "item":
                sql += " AND (p.first_items && %s::int[] OR p.final_items && %s::int[])"
                extra += [codes, codes]
            else:
                sql += " AND (p.core_trait = ANY(%s) OR p.sub_traits && %s::int[])"
                extra += [codes, codes]
        row = stats.db.execute(agg + where + sql, params + extra).fetchone()
        results.append((label, row))
        out.append(_line(label, row, base[0]))
    for item, kind_ko in unusable:
        out.append(f"({item}은(는) {kind_ko} 무기라 {cname}은(는) 낄 수 없습니다. 기록이 없는 것은 그래서입니다."
                   f" {cname}의 무기를 찾으려면 get_character_builds를 쓰세요)")
    if len(results) >= 2:
        out.append(_verdict(results))
    out.append(f"📊 표본: 에리봇이 모은 {stats.mode_label} 경기 단위 기록")
    out.append(patch_mark(scope))
    return "\n".join(out)
