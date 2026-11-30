"""메타 통계 조회: 실험체 성적, 빌드(첫템·최종 장비·증강), 실험체 순위.

요약표(mt_char_summary, mt_build_summary)만 읽습니다. 모든 결과 끝에 표본 크기와 기간을 붙입니다.
랭크 스쿼드는 보통 8팀이 겨루므로(7팀으로 시작하는 판도 있음)
아무 정보 없이 고르면 승률 12.5%, TOP3 37.5%, 평균 순위 4.5가 기준입니다.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property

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
# 늦게 나오는 특수 재료: VF 혈액 샘플, 운석, 미스릴, 포스 코어, 생명의 나무
LATE_MATERIALS = {401401, 401209, 401304, 401403, 401208}
BASE_WIN, BASE_TOP3, BASE_RANK = 0.125, 0.375, 4.5
MIN_GAMES = 30          # 이보다 적으면 순위·비교에서 빼고 "표본 적음"이라고 씀
LATEST_MIN_GAMES = 500  # 새 패치가 이만큼 모이기 전에는 직전 패치를 기본으로 씀
DEFAULT_TIER = "다이아몬드 이상"   # 랭크 통계 기본 점수대(dak.gg 실시간 통계 기본값과 같음)
ALL_TIERS_WORDS = {"전체", "모든점수대", "전체점수대", "전구간", "전체티어", "모든티어", "all"}
DEFAULT_PLAYERS = 22    # 경기당 평균 참가자(경기 단위 기록이 없을 때만 씀)
_WEAPON_BY_KO = {ko: code for code, ko in MASTERY_KO.items()}


def version_key(version: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", version)) or (0,)


def pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def basis(scope) -> str:
    """어떤 게임 기준인지. 예: '랭크 게임(모든 점수대)', '랭크 게임(점수 기준: 다이아몬드 이상)',
    '일반 게임(점수 구분 없음)'."""
    mode = getattr(scope, "mode", "랭크")
    if mode != "랭크":
        return f"{'코발트 프로토콜' if mode == '코발트' else mode + ' 게임'}(점수 구분 없음)"
    return "랭크 게임(모든 점수대)" if scope.rp_label == "전체 RP" else f"랭크 게임(점수 기준: {scope.rp_label})"


def patch_mark(scope) -> str:
    """통계 답의 기준 줄: 어떤 게임·점수 기준인지와 버전. 최신 패치노트(예: 13.2)와 통계 기준(예: 13.1)이 다를 수 있어
    따로 적습니다."""
    span = scope.patches[0] if len(scope.patches) == 1 else f"{scope.patches[0]}~{scope.patches[-1]}"
    return f"📌 기준: {basis(scope)} · {span} 패치 통계"


def wilson(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """승률의 95% 범위(윌슨 구간). 표본이 적을수록 넓어집니다."""
    if n <= 0:
        return 0.0, 1.0
    p = wins / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / denom
    return max(0.0, center - half), min(1.0, center + half)


def verdict(wins: int, n: int, base: float = BASE_WIN) -> str:
    lo, hi = wilson(wins, n)
    b = pct(base).replace(".0%", "%")
    if lo > base:
        return f"승률이 기준값({b})보다 뚜렷이 높음(범위 {pct(lo)}~{pct(hi)})"
    if hi < base:
        return f"승률이 기준값({b})보다 뚜렷이 낮음(범위 {pct(lo)}~{pct(hi)})"
    return f"승률 범위({pct(lo)}~{pct(hi)})가 기준값 {b}를 포함해 평균과 뚜렷이 다르다고 보기 어려움"


def shrunk(value_sum: float, n: int, prior: float, k: int = 100) -> float:
    """표본이 적으면 기준값 쪽으로 당긴 평균(순위 정렬용). k판만큼 기준값을 섞습니다."""
    return (value_sum + prior * k) / (n + k)


@dataclass
class Scope:
    patches: list[str]
    label: str
    min_bucket: int
    max_bucket: int | None   # 이 값 미만(없으면 끝까지)
    rp_label: str
    mode: str = "랭크"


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
        lo, hi = wilson(self.wins, self.games)
        return (f"{self.games:,}판 · 승률 {pct(self.win)}(범위 {pct(lo)}~{pct(hi)}) · TOP3 {pct(self.top3_rate)}"
                f" · 평균 {self.avg_rank:.2f}등"
                f" · 평균 TK {self.tk_sum / self.games:.1f} · 평균 딜 {self.damage_sum / self.games:,.0f}{rp}")


class MetaStats:
    def __init__(self, db: Database, mode: str = "랭크") -> None:
        """mode: '랭크' 또는 '일반'. 일반이면 db는 일반 게임 스키마 연결(connect_normal)입니다."""
        self.db = db
        self.gd = GameData(db)
        self.mode = mode
        self.cobalt = mode == "코발트"
        self.mode_label = "코발트 프로토콜(4인 2팀)" if self.cobalt else f"{mode} 스쿼드"
        # 아무 정보 없이 고를 때 기준값: 스쿼드는 보통 8팀, 코발트는 2팀(TOP3·등수는 의미 없음)
        self.base_win, self.base_top3, self.base_rank = (0.5, 1.0, 1.5) if self.cobalt else (
            BASE_WIN, BASE_TOP3, BASE_RANK)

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
        if tier and re.sub(r"\s+", "", tier).lower() in ALL_TIERS_WORDS:
            tier = None                       # '전체'를 콕 집어 말하면 모든 점수대
        elif self.mode == "랭크" and not tier and not min_rp:
            tier = DEFAULT_TIER               # 따로 말이 없으면 dak.gg처럼 다이아몬드 이상
        if self.mode != "랭크" and (tier or min_rp):
            return "일반 게임은 RP가 오르내리지 않아 티어·RP로 나눠 볼 수 없습니다. tier·min_rp 없이 다시 조회하세요."
        patches = self.patches()
        if not patches:
            return "아직 모인 경기 통계가 없습니다(수집을 시작한 직후일 수 있어요)."
        v = (version or "").strip().lower().removesuffix("패치").strip()
        if v in ("", "latest", "최신", "이번", "현재"):
            chosen, label = [patches[-1]], f"{patches[-1]} 패치"
            # 새 패치 직후엔 경기가 적어서, 일정량이 모일 때까지 직전 패치를 기본으로 씀
            if len(patches) > 1 and (n := self._patch_games(patches[-1])) < LATEST_MIN_GAMES:
                chosen = [patches[-2]]
                label = (f"{patches[-2]} 패치 ({patches[-1]} 패치는 아직 {n:,}경기뿐이라 직전 패치 기준."
                         f" {patches[-1]}만 보려면 version='{patches[-1]}')")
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
        rp_label = ", ".join(labels) or ("전체 RP" if self.mode == "랭크" else "RP 구분 없음")
        return Scope(chosen, label, low, high, rp_label, self.mode)

    def tier_cutoffs(self) -> str:
        season = self.gd.current_season()
        return tier_table(self.db, season["season_id"] if season else None)

    def _patch_games(self, patch: str) -> int:
        n = self.db.execute("SELECT count(*) FROM mt_game WHERE patch = %s", (patch,)).fetchone()[0]
        if n:
            return n
        total = self.db.execute("SELECT COALESCE(sum(games), 0) FROM mt_char_summary WHERE patch = %s",
                                (patch,)).fetchone()[0]
        return round(total / DEFAULT_PLAYERS)

    def _games_in(self, scope: Scope) -> tuple[int, float]:
        """(경기 수, 경기당 평균 참가자). 경기 단위 기록이 있으면 그걸로, 없으면 참가자 수로 추정."""
        row = self.db.execute("SELECT count(*), avg(players) FROM mt_game WHERE patch = ANY(%s)",
                              (scope.patches,)).fetchone()
        if row[0]:
            return row[0], float(row[1])
        total = self.db.execute("SELECT COALESCE(sum(games), 0) FROM mt_char_summary WHERE patch = ANY(%s)",
                                (scope.patches,)).fetchone()[0]
        return round(total / DEFAULT_PLAYERS), float(DEFAULT_PLAYERS)

    @property
    def base_note(self) -> str:
        if self.cobalt:
            return ("기준값(4인 2팀, 아무 정보 없이 고를 때): 승률 50%."
                    " 코발트는 이기거나 지거나라 TOP3·평균 등수는 보지 않습니다")
        return "기준값(8팀 기준, 아무 정보 없이 고를 때): 승률 12.5%, TOP3 37.5%, 평균 4.5등"

    def games_for(self, name: str, version: str | None = None, min_rp: int | None = None,
                  tier: str | None = None) -> int | None:
        """그 범위에서 실험체 판수. 이름·범위가 틀리면 None."""
        scope = self.scope(version, min_rp, tier)
        found = self.character(name)
        if isinstance(scope, str) or isinstance(found, str):
            return None
        sql = "SELECT COALESCE(sum(games), 0) FROM mt_char_summary WHERE patch = ANY(%s) AND character = %s"
        params: list = [scope.patches, found[0]]
        if scope.min_bucket >= 0:
            sql += " AND rp_bucket >= %s"
            params.append(scope.min_bucket)
        if scope.max_bucket is not None:
            sql += " AND rp_bucket < %s"
            params.append(scope.max_bucket)
        return int(self.db.execute(sql, params).fetchone()[0])

    def pick_version(self, name: str, version: str | None) -> str | None:
        """기본 범위(새 패치 직후엔 직전 패치)에 0판인데 최신 패치에만 있는 실험체(새 실험체)는 최신 패치로 봄."""
        if version is not None:
            return version
        patches = self.patches()
        if len(patches) > 1 and self.games_for(name) == 0 and self.games_for(name, patches[-1]):
            return patches[-1]
        return version

    def no_data(self, code: int, cname: str, scope: Scope) -> str:
        """표본이 없을 때. 모은 경기 전체에 한 번도 없으면 새 실험체일 가능성을 알려 줌."""
        ever = self.db.execute("SELECT 1 FROM mt_char_summary WHERE character = %s LIMIT 1", (code,)).fetchone()
        if ever:
            note = ""
        elif self.mode == "랭크":
            note = ("\n에리봇이 모은 랭크 경기 전체에 아직 이 실험체 기록이 없습니다."
                    " 새로 나온 실험체라면 랭크에서 고를 수 있게 되고 경기가 쌓인 뒤에 통계를 볼 수 있어요"
                    "(출시 직후에는 랭크에서 선택이 막히기도 함)."
                    " 일반 게임 통계(mode='일반')에는 있을 수 있습니다.")
        else:
            note = "\n에리봇이 모은 일반 게임 전체에 아직 이 실험체 기록이 없습니다."
        return f"{cname}: {scope.label}, {scope.rp_label} 표본에 기록이 없습니다.{note}\n{self.footer(scope)}"

    def _rows_in(self, scope: Scope) -> int:
        """그 범위(패치·점수대)의 참가자 기록 수. 점수대를 걸면 전체 경기 수보다 훨씬 적습니다."""
        sql = "SELECT COALESCE(sum(games), 0) FROM mt_char_summary WHERE patch = ANY(%s)"
        params: list = [scope.patches]
        if scope.min_bucket >= 0:
            sql += " AND rp_bucket >= %s"
            params.append(scope.min_bucket)
        if scope.max_bucket is not None:
            sql += " AND rp_bucket < %s"
            params.append(scope.max_bucket)
        return int(self.db.execute(sql, params).fetchone()[0])

    def footer(self, scope: Scope) -> str:
        games, _ = self._games_in(scope)
        rows = self._rows_in(scope)
        part = (f" 중 {scope.rp_label} 참가자 기록 {rows:,}개" if scope.min_bucket >= 0 or scope.max_bucket is not None
                else f", 참가자 기록 {rows:,}개")
        return (f"📊 표본: {scope.label} {self.mode_label} {games:,}경기(에리봇이 모은 표본){part}. "
                f"{self.base_note}\n"
                f"{patch_mark(scope)}")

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
            return self.no_data(code, cname, scope)
        games, players = self._games_in(scope)
        out = [f"{cname} 성적 ({scope.label}, {scope.rp_label})",
               f"- 전체: {total.line()}",
               f"- 판정: {verdict(total.wins, total.games, self.base_win)}",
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
            return self.no_data(code, cname, scope)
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
            prev_range: tuple[float, float] | None = None
            for r in rows:
                note = " (표본 적음)" if r["games"] < MIN_GAMES else ""
                late = " [후반 재료 장비]" if kind != "trait" and r["code"] in self.late_items else ""
                lo, hi = wilson(r["wins"], r["games"])
                if prev_range and lo <= prev_range[1] and hi >= prev_range[0]:
                    note += " (바로 위 선택과 승률 범위가 겹쳐 차이를 단정하기 어려움)"
                prev_range = (lo, hi)
                out.append(f"  - {self._code_name(kind, r['code'])}{late}: 채택 {pct(r['games'] / char_games)}"
                           f" ({r['games']:,}판) · 승률 {pct(r['wins'] / r['games'])}(범위 {pct(lo)}~{pct(hi)})"
                           f" · TOP3 {pct(r['top3'] / r['games'])} · 평균 {r['rank_sum'] / r['games']:.2f}등{note}")
                if kind == "final":
                    fair = self._survival_adjusted(scope, code, wcode, s, r["code"])
                    if fair:
                        out.append(f"    {fair}")
        if kind == "final":
            out.append("  최종 장비 승률은 그 장비를 완성할 때까지 살아남은 판만 들어가 높게 나옵니다."
                       " '생존 보정' 줄(같은 시점까지 산 사람끼리 비교)을 기준으로 보세요.")
        elif any("[후반 재료 장비]" in r_line for r_line in out):
            out.append("  [후반 재료 장비]는 VF 혈액 샘플·운석·미스릴·포스 코어·생명의 나무가 들어가"
                       " 늦게 완성되는 장비라"
                       " 오래 살아남은 판에만 나와 승률이 높게 보입니다.")
        out.append(self.footer(scope))
        return "\n".join(out)

    @cached_property
    def late_items(self) -> set[int]:
        """레시피 어딘가에 후반 재료(LATE_MATERIALS)가 들어가는 장비 코드."""
        recipe = {r[0]: (r[1], r[2]) for r in self.db.execute("SELECT code, material1, material2 FROM gd_item")}
        memo: dict[int, bool] = {}

        def late(code: int, depth: int = 0) -> bool:
            if code in LATE_MATERIALS:
                return True
            if code in memo or depth > 8:
                return memo.get(code, False)
            memo[code] = any(m and late(m, depth + 1) for m in recipe.get(code, ()))
            return memo[code]

        return {c for c in recipe if c not in LATE_MATERIALS and late(c)}

    def _survival_adjusted(self, scope: Scope, character: int, weapon: int | None, slot: int, item: int) -> str | None:
        """그 장비를 가진 사람 대부분(90%)이 살아 있던 시점까지 산 같은 실험체 플레이어끼리, 보유 vs 미보유."""
        sql = (" FROM mt_player p JOIN mt_game g USING (game_id) WHERE g.patch = ANY(%s) AND p.character = %s"
               " AND p.play_seconds > 0")
        params: list = [scope.patches, character]
        if weapon is not None:
            sql += " AND p.weapon = %s"
            params.append(weapon)
        if scope.min_bucket >= 0:
            sql += " AND p.mmr_before >= %s"
            params.append(scope.min_bucket)
        if scope.max_bucket is not None:
            sql += " AND p.mmr_before < %s"
            params.append(scope.max_bucket)
        has = f"p.final_items[{slot + 1}] = %s"
        t = self.db.execute(f"SELECT percentile_cont(0.1) WITHIN GROUP (ORDER BY p.play_seconds), count(*)"
                            f"{sql} AND {has}", [*params, item]).fetchone()
        if not t[1] or t[1] < MIN_GAMES or t[0] is None:
            return None
        r = self.db.execute(
            f"SELECT count(*) FILTER (WHERE {has}), count(*) FILTER (WHERE {has} AND p.victory),"
            f" count(*) FILTER (WHERE NOT {has}), count(*) FILTER (WHERE NOT {has} AND p.victory)"
            f"{sql} AND p.play_seconds >= %s", [item, item, item, item, *params, t[0]]).fetchone()
        if not r[0] or r[2] < MIN_GAMES:
            return None
        return (f"생존 보정 승률: {t[0] / 60:.0f}분까지 살아남은 같은 실험체끼리 비교하면 이 장비를 가진 판 승률"
                f" {pct(r[1] / r[0])}({r[0]:,}판), 다른 장비 판 승률 {pct(r[3] / r[2])}({r[2]:,}판)")

    # --- 3. 순위 ----------------------------------------------------------
    def ranking(self, sort: str = "win", weapon: str | None = None, version: str | None = None,
                min_rp: int | None = None, by_weapon: bool = True, min_games: int = MIN_GAMES,
                limit: int = 15, tier: str | None = None, order: str = "high") -> str:
        """order: 'high'(위에서부터) 또는 'low'(아래에서부터, '안 좋은 실험체'·'승률 낮은 실험체')."""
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
        # 표본이 적은 조합이 운으로 위에 오르지 않게, 기준값 쪽으로 당긴 값으로 정렬합니다(표시는 실제 값)
        keyfn = {
            "win": lambda t: -shrunk(t.wins, t.games, self.base_win),
            "top3": lambda t: -shrunk(t.top3, t.games, self.base_top3),
            "rank": lambda t: shrunk(t.rank_sum, t.games, self.base_rank),
            "pick": lambda t: -t.games,
            "rp": lambda t: -shrunk(t.rp_gain_sum, t.rp_gain_n, 0.0),
        }.get(sort, lambda t: -shrunk(t.wins, t.games, self.base_win))
        eligible = [(k, t) for k, t in groups.items() if t.games >= min_games]
        low = order == "low"
        eligible.sort(key=lambda kv: keyfn(kv[1]), reverse=low)
        sort_ko = {"win": "승률", "top3": "TOP3", "rank": "평균 순위", "pick": "픽",
                   "rp": "평균 RP 변화"}.get(sort, "승률")
        # 순서를 정한 값(표본 보정값)을 줄마다 같이 보여 줘서, 실제 값 순서와 달라 보여도 이유가 드러나게 함
        shown = {
            "win": lambda t: f"보정 승률 {pct(shrunk(t.wins, t.games, self.base_win))}",
            "top3": lambda t: f"보정 TOP3 {pct(shrunk(t.top3, t.games, self.base_top3))}",
            "rank": lambda t: f"보정 평균 {shrunk(t.rank_sum, t.games, self.base_rank):.2f}등",
            "rp": lambda t: f"보정 RP {shrunk(t.rp_gain_sum, t.rp_gain_n, 0.0):+.1f}",
        }.get(sort)
        wlabel = f" · {MASTERY_KO.get(wcode)}" if wcode else ""
        direction = "하위(낮은 쪽부터)" if low else "순위"
        out = [f"실험체{'·무기' if by_weapon else ''} {sort_ko} {direction}{wlabel} ({scope.label}, {scope.rp_label},"
               f" {min_games}판 이상만)"]
        if shown:
            out.append("순서는 '보정' 값 기준입니다(판수가 적을수록 기준값 쪽으로 당긴 값이라,"
                       " 실제 값 순서와 조금 다를 수 있음). 답에는 이 순서를 그대로 쓰세요.")
        if not eligible:
            out.append(f"  {min_games}판 이상 모인 조합이 아직 없습니다.")
        for i, (k, t) in enumerate(eligible[:limit], 1):
            name = self.gd.character_name(k[0]) + (f"({MASTERY_KO.get(k[1], k[1])})" if by_weapon else "")
            extra = f" · {shown(t)}" if shown else ""
            out.append(f"{i}. {name}: {t.line()} · 픽 {pct(t.games / picks_total)}{extra}")
        out.append(self.footer(scope))
        return "\n".join(out)
