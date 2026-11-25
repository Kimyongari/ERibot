"""메타 통계 조회: 실험체 성적, 빌드(첫템·최종 장비·증강), 실험체 순위.

요약표(mt_char_summary, mt_build_summary)만 읽습니다. 모든 결과 끝에 표본 크기와 기간을 붙입니다.
랭크 스쿼드는 8팀이 겨루므로 아무 정보 없이 고르면 승률 12.5%, TOP3 37.5%, 평균 순위 4.5가 기준입니다.
"""

import re
from dataclasses import dataclass
from datetime import datetime

from erbot.common.db import Database
from erbot.gamedata.constants import MASTERY_KO
from erbot.gamedata.repository import GameData
from erbot.meta.collector import KST, PatchCalendar
from erbot.meta.tiers import RP_BUCKET, parse_tier, tier_table

SLOTS = {0: "무기", 1: "옷", 2: "머리", 3: "팔", 4: "다리"}
SLOT_ALIASES = {"무기": 0, "weapon": 0, "옷": 1, "chest": 1, "머리": 2, "head": 2, "팔": 3, "arm": 3,
                "다리": 4, "leg": 4}
KIND_KO = {"first": "칸별 첫 장비(처음 낀 에픽 이상)", "final": "최종 장비(전설 이상 완성 장비만)",
           "trait": "핵심 증강"}
# 최종 장비는 탈락한 순간의 장비라, 일찍 탈락한 판의 중간 장비(에픽 등)가 섞이면 '승률 0%대 장비'처럼 보입니다.
FINAL_GRADES = ("Legend", "Mythic")
BASE_WIN, BASE_TOP3, BASE_RANK = 0.125, 0.375, 4.5
MIN_GAMES = 30          # 이보다 적으면 순위·비교에서 빼고 "표본 적음"이라고 씀
DEFAULT_PLAYERS = 22    # 경기당 평균 참가자(경기 단위 기록이 없을 때만 씀)
_WEAPON_BY_KO = {ko: code for code, ko in MASTERY_KO.items()}


def version_key(version: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", version)) or (0,)


def pct(x: float) -> str:
    return f"{x * 100:.1f}%"


@dataclass
class Scope:
    patches: list[str]
    label: str
    min_bucket: int
    max_bucket: int | None   # 이 값 미만(없으면 끝까지)
    rp_label: str


@dataclass
class Totals:
    games: int = 0
    wins: int = 0
    top3: int = 0
    rank_sum: int = 0
    tk_sum: int = 0
    damage_sum: int = 0
    rp_gain_sum: int = 0
    rp_gain_n: int = 0

    def add(self, r) -> None:
        self.games += r["games"]
        self.wins += r["wins"]
        self.top3 += r["top3"]
        self.rank_sum += r["rank_sum"]
        self.tk_sum += r["tk_sum"]
        self.damage_sum += r["damage_sum"]
        self.rp_gain_sum += r["rp_gain_sum"]
        self.rp_gain_n += r["rp_gain_n"]

    @property
    def win(self) -> float:
        return self.wins / self.games if self.games else 0.0

    @property
    def top3_rate(self) -> float:
        return self.top3 / self.games if self.games else 0.0

    @property
    def avg_rank(self) -> float:
        return self.rank_sum / self.games if self.games else 0.0

    def line(self) -> str:
        if not self.games:
            return "기록 없음"
        rp = f" · 평균 RP {self.rp_gain_sum / self.rp_gain_n:+.1f}" if self.rp_gain_n else ""
        return (f"{self.games:,}판 · 승률 {pct(self.win)} · TOP3 {pct(self.top3_rate)} · 평균 #{self.avg_rank:.2f}"
                f" · 평균 TK {self.tk_sum / self.games:.1f} · 평균 딜 {self.damage_sum / self.games:,.0f}{rp}")


class MetaStats:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.gd = GameData(db)

    # --- 범위 -------------------------------------------------------------
    def patches(self) -> list[str]:
        rows = self.db.execute("SELECT DISTINCT patch FROM mt_char_summary").fetchall()
        return sorted((r[0] for r in rows), key=version_key)

    def season_patches(self) -> list[str]:
        """이번 시즌이 시작된 뒤의 패치(수집한 것만)."""
        all_patches = self.patches()
        season = self.gd.current_season()
        if not season or not season["start_at"]:
            return all_patches
        start = str(season["start_at"])[:19]
        try:
            when = datetime.fromisoformat(start).replace(tzinfo=KST)
        except ValueError:
            return all_patches
        first = PatchCalendar(self.db).at(when)
        return [p for p in all_patches if version_key(p) >= version_key(first)]

    def scope(self, version: str | None, min_rp: int | None, tier: str | None = None) -> Scope | str:
        patches = self.patches()
        if not patches:
            return "아직 모인 경기 통계가 없습니다(수집을 시작한 직후일 수 있어요)."
        v = (version or "").strip().lower().removesuffix("패치").strip()
        if v in ("", "latest", "최신", "이번", "현재"):
            chosen, label = [patches[-1]], f"{patches[-1]} 패치"
        elif v in ("season", "시즌", "이번 시즌", "all", "전체"):
            chosen = self.season_patches() or patches
            label = f"이번 시즌({chosen[0]}~{chosen[-1]} 패치)" if len(chosen) > 1 else f"이번 시즌({chosen[0]} 패치)"
        else:
            base = m.group(0) if (m := re.match(r"\d+\.\d+(?:\.\d+)?", v)) else v
            if base not in patches:
                return f"{base} 패치의 경기 통계는 없습니다. 모인 패치: {', '.join(patches)}"
            chosen, label = [base], f"{base} 패치"
        low, high, labels = -1, None, []
        if tier:
            season = self.gd.current_season()
            rng = parse_tier(tier, self.db, season["season_id"] if season else None)
            if isinstance(rng, str):
                return rng
            low_b, high = rng.bucket_bounds()
            low = low_b   # 티어를 걸면 RP를 모르는 기록(-1)은 뺌
            labels.append(rng.label)
        if min_rp:
            low = max(low, min_rp // RP_BUCKET * RP_BUCKET)
            labels.append(f"RP {min_rp // RP_BUCKET * RP_BUCKET:,} 이상")
        if high is not None and low >= high:
            return f"조건({', '.join(labels)})에 맞는 RP 구간이 없습니다."
        return Scope(chosen, label, low, high, ", ".join(labels) or "전체 RP")

    def tier_cutoffs(self) -> str:
        season = self.gd.current_season()
        return tier_table(self.db, season["season_id"] if season else None)

    def _games_in(self, scope: Scope) -> tuple[int, float]:
        """(경기 수, 경기당 평균 참가자). 경기 단위 기록이 있으면 그걸로, 없으면 참가자 수로 추정."""
        row = self.db.execute("SELECT count(*), avg(players) FROM mt_game WHERE patch = ANY(%s)",
                              (scope.patches,)).fetchone()
        if row[0]:
            return row[0], float(row[1])
        total = self.db.execute("SELECT COALESCE(sum(games), 0) FROM mt_char_summary WHERE patch = ANY(%s)",
                                (scope.patches,)).fetchone()[0]
        return round(total / DEFAULT_PLAYERS), float(DEFAULT_PLAYERS)

    def footer(self, scope: Scope) -> str:
        games, _ = self._games_in(scope)
        return (f"📊 표본: {scope.label} 랭크 스쿼드 {games:,}경기(에리봇이 모은 표본), {scope.rp_label}. "
                f"기준값: 승률 12.5%, TOP3 37.5%, 평균 #4.5")

    # --- 이름 -------------------------------------------------------------
    def character_list(self) -> str:
        names = sorted(set(self.gd.character_names.values()))
        return (f"실험체 {len(names)}명(게임 데이터 기준): {', '.join(names)}\n"
                "이 목록에 이름 전체가 없으면 실험체가 아니라 플레이어 닉네임일 가능성이 큽니다.")

    def character(self, name: str) -> tuple[int, str] | str:
        q = re.sub(r"\s+", "", name)
        names = self.gd.character_names
        exact = [(c, n) for c, n in names.items() if re.sub(r"\s+", "", n) == q]
        if exact:
            return exact[0]
        partial = [(c, n) for c, n in names.items() if q and q in re.sub(r"\s+", "", n)]
        if len(partial) == 1:
            return partial[0]
        if partial:
            return f"'{name}'에 맞는 실험체가 여럿입니다: {', '.join(n for _, n in partial[:8])}"
        return (f"'{name}'은(는) 실험체 이름이 아닙니다(전체 목록은 meta__list_characters)."
                " 플레이어 닉네임일 수 있으니 records__get_player_summary나 get_recent_matches로 찾아보세요.")

    @staticmethod
    def weapon(name: str | None) -> int | None | str:
        if not name:
            return None
        code = _WEAPON_BY_KO.get(name.strip())
        return code if code is not None else f"'{name}' 무기군을 모릅니다. 가능한 값: {', '.join(_WEAPON_BY_KO)}"

    # --- 1. 실험체 성적 -----------------------------------------------------
    def _char_rows(self, patches: list[str], bucket: int, high: int | None = None, character: int | None = None):
        sql = ("SELECT character, weapon, sum(games) games, sum(wins) wins, sum(top3) top3, sum(rank_sum) rank_sum,"
               " sum(tk_sum) tk_sum, sum(damage_sum) damage_sum, sum(rp_gain_sum) rp_gain_sum,"
               " sum(rp_gain_n) rp_gain_n FROM mt_char_summary WHERE patch = ANY(%s) AND rp_bucket >= %s"
               " AND rp_bucket < %s")
        params: list = [patches, bucket, high if high is not None else 1 << 30]
        if character is not None:
            sql += " AND character = %s"
            params.append(character)
        return self.db.execute(sql + " GROUP BY character, weapon", params).fetchall()

    def character_stats(self, name: str, version: str | None = None, min_rp: int | None = None,
                        tier: str | None = None) -> str:
        scope = self.scope(version, min_rp, tier)
        if isinstance(scope, str):
            return scope
        found = self.character(name)
        if isinstance(found, str):
            return found
        code, cname = found
        all_rows = self._char_rows(scope.patches, scope.min_bucket, scope.max_bucket)
        picks_total = sum(r["games"] for r in all_rows)
        mine = [r for r in all_rows if r["character"] == code]
        total = Totals()
        by_weapon: dict[int, Totals] = {}
        for r in mine:
            total.add(r)
            by_weapon.setdefault(r["weapon"], Totals()).add(r)
        if not total.games:
            return f"{cname}: {scope.label}, {scope.rp_label} 표본에 기록이 없습니다.\n{self.footer(scope)}"
        games, players = self._games_in(scope)
        out = [f"{cname} 성적 ({scope.label}, {scope.rp_label})",
               f"- 전체: {total.line()}",
               f"- 픽률: 전체 선택 중 {pct(total.games / picks_total)},"
               f" 경기당 등장 약 {pct(total.games / max(games, 1))}"]
        # 실험체 순위(승률·픽, 표본 MIN_GAMES판 이상)
        per_char: dict[int, Totals] = {}
        for r in all_rows:
            per_char.setdefault(r["character"], Totals()).add(r)
        ranked = [c for c, t in per_char.items() if t.games >= MIN_GAMES]
        if code in ranked:
            by_win = sorted(ranked, key=lambda c: -per_char[c].win)
            by_pick = sorted(per_char, key=lambda c: -per_char[c].games)
            out.append(f"- 순위: 승률 {by_win.index(code) + 1}위 / {len(ranked)}명, 픽 {by_pick.index(code) + 1}위")
        if len(by_weapon) > 1 or total.games < MIN_GAMES:
            out.append("- 무기군별:")
            for w, t in sorted(by_weapon.items(), key=lambda kv: -kv[1].games):
                note = " (표본 적음)" if t.games < MIN_GAMES else ""
                out.append(f"  {MASTERY_KO.get(w, w)}: {t.line()}{note}")
        if total.games < MIN_GAMES:
            out.append(f"- 표본이 {total.games}판뿐이라 수치가 크게 흔들릴 수 있습니다.")
        # 직전 패치와 비교 (한 패치를 볼 때만)
        all_patches = self.patches()
        if len(scope.patches) == 1 and (i := all_patches.index(scope.patches[0])) > 0:
            prev_patch = all_patches[i - 1]
            prev = Totals()
            for r in self._char_rows([prev_patch], scope.min_bucket, scope.max_bucket, code):
                prev.add(r)
            if prev.games >= MIN_GAMES and total.games >= MIN_GAMES:
                out.append(f"- 직전 {prev_patch} 패치: {prev.line()}"
                           f" → 승률 {(total.win - prev.win) * 100:+.1f}%p,"
                           f" 평균 순위 {total.avg_rank - prev.avg_rank:+.2f}")
        out.append(self.footer(scope))
        return "\n".join(out)

    # --- 2. 빌드 ----------------------------------------------------------
    def _code_name(self, kind: str, code: int) -> str:
        return self.gd.trait_name(code) if kind == "trait" else self.gd.item_name(code)

    def builds(self, name: str, kind: str = "first", slot: str | None = "무기", version: str | None = None,
               min_rp: int | None = None, weapon: str | None = None, limit: int = 8, tier: str | None = None) -> str:
        scope = self.scope(version, min_rp, tier)
        if isinstance(scope, str):
            return scope
        found = self.character(name)
        if isinstance(found, str):
            return found
        code, cname = found
        kind = kind if kind in KIND_KO else "first"
        wcode = self.weapon(weapon)
        if isinstance(wcode, str):
            return wcode
        if kind == "trait":
            slots = [0]
        elif not slot or slot in ("all", "전체", "전부"):
            slots = list(SLOTS)
        else:
            if slot not in SLOT_ALIASES:
                return f"장비 칸은 {', '.join(SLOTS.values())} 또는 '전체'로 주세요."
            slots = [SLOT_ALIASES[slot]]
        base_sql = " WHERE patch = ANY(%s) AND rp_bucket >= %s AND rp_bucket < %s AND character = %s"
        params: list = [scope.patches, scope.min_bucket,
                        scope.max_bucket if scope.max_bucket is not None else 1 << 30, code]
        if wcode is not None:
            base_sql += " AND weapon = %s"
            params.append(wcode)
        char_games = self.db.execute("SELECT COALESCE(sum(games), 0) FROM mt_char_summary" + base_sql,
                                     params).fetchone()[0]
        if not char_games:
            return f"{cname}: {scope.label}, {scope.rp_label} 표본에 기록이 없습니다.\n{self.footer(scope)}"
        wlabel = f" · {MASTERY_KO.get(wcode)}" if wcode else ""
        out = [f"{cname}{wlabel} {KIND_KO[kind]} ({scope.label}, {scope.rp_label}, {char_games:,}판 중)"]
        if kind == "final":
            out.append("  (일찍 탈락해 그 칸에 완성 장비가 없던 판은 빠지므로 칸별 채택률 합이 100%보다 작습니다)")
        grade_sql = (" AND code IN (SELECT code FROM gd_item WHERE grade = ANY(%s))" if kind == "final" else "")
        grade_params = [list(FINAL_GRADES)] if kind == "final" else []
        per_slot = limit if len(slots) == 1 else 3
        for s in slots:
            rows = self.db.execute(
                "SELECT code, sum(games) games, sum(wins) wins, sum(top3) top3, sum(rank_sum) rank_sum"
                " FROM mt_build_summary" + base_sql + " AND kind = %s AND slot = %s" + grade_sql +
                " GROUP BY code ORDER BY sum(games) DESC LIMIT %s",
                [*params, kind, s, *grade_params, per_slot]).fetchall()
            if kind != "trait":
                out.append(f"[{SLOTS[s]}]")
            if not rows:
                out.append("  기록 없음")
            for r in rows:
                note = " (표본 적음)" if r["games"] < MIN_GAMES else ""
                out.append(f"  - {self._code_name(kind, r['code'])}: 채택 {pct(r['games'] / char_games)}"
                           f" ({r['games']:,}판) · 승률 {pct(r['wins'] / r['games'])}"
                           f" · TOP3 {pct(r['top3'] / r['games'])} · 평균 #{r['rank_sum'] / r['games']:.2f}{note}")
        out.append(self.footer(scope))
        return "\n".join(out)

    # --- 3. 순위 ----------------------------------------------------------
    def ranking(self, sort: str = "win", weapon: str | None = None, version: str | None = None,
                min_rp: int | None = None, by_weapon: bool = True, min_games: int = MIN_GAMES,
                limit: int = 15, tier: str | None = None) -> str:
        scope = self.scope(version, min_rp, tier)
        if isinstance(scope, str):
            return scope
        wcode = self.weapon(weapon)
        if isinstance(wcode, str):
            return wcode
        rows = self._char_rows(scope.patches, scope.min_bucket, scope.max_bucket)
        picks_total = sum(r["games"] for r in rows) or 1
        groups: dict[tuple, Totals] = {}
        for r in rows:
            if wcode is not None and r["weapon"] != wcode:
                continue
            key = (r["character"], r["weapon"]) if by_weapon else (r["character"],)
            groups.setdefault(key, Totals()).add(r)
        keyfn = {
            "win": lambda t: -t.win, "top3": lambda t: -t.top3_rate, "rank": lambda t: t.avg_rank,
            "pick": lambda t: -t.games,
            "rp": lambda t: -(t.rp_gain_sum / t.rp_gain_n if t.rp_gain_n else -999),
        }.get(sort, lambda t: -t.win)
        eligible = [(k, t) for k, t in groups.items() if t.games >= min_games]
        eligible.sort(key=lambda kv: keyfn(kv[1]))
        sort_ko = {"win": "승률", "top3": "TOP3", "rank": "평균 순위", "pick": "픽",
                   "rp": "평균 RP 변화"}.get(sort, "승률")
        wlabel = f" · {MASTERY_KO.get(wcode)}" if wcode else ""
        out = [f"실험체{'·무기' if by_weapon else ''} {sort_ko} 순위{wlabel} ({scope.label}, {scope.rp_label},"
               f" {min_games}판 이상만)"]
        if not eligible:
            out.append(f"  {min_games}판 이상 모인 조합이 아직 없습니다.")
        for i, (k, t) in enumerate(eligible[:limit], 1):
            name = self.gd.character_name(k[0]) + (f"({MASTERY_KO.get(k[1], k[1])})" if by_weapon else "")
            out.append(f"{i}. {name}: {t.line()} · 픽 {pct(t.games / picks_total)}")
        out.append(self.footer(scope))
        return "\n".join(out)
