"""경기 번호 하나로 피드백 근거 만들기.

ER Open API의 경기 상세(/v1/games/{id}, 호출 1번)에는 그 판 참가자 전원의 기록이 들어 있습니다.
이걸로 (1) 내 기록, (2) 같은 판 안에서의 비교(딜 순위, 팀 안 비중, 우승 팀과의 차이),
(3) 같은 실험체·무기·비슷한 RP 구간의 평균(메타 통계 요약표), (4) 첫 장비·핵심 증강이 흔한 선택인지를 묶어
에이전트에게 넘깁니다. 피드백 문장은 에이전트가 이 근거로 씁니다.
다른 플레이어의 닉네임은 내보내지 않고 실험체로만 부릅니다.
"""

import re
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.common.er_api import RANKED, SQUAD
from erbot.gamedata.constants import MATCHING_MODE_KO, WEAPON_ENUM_KO
from erbot.gamedata.repository import GameData
from erbot.meta.collector import KST, PatchCalendar, parse_time
from erbot.meta.tiers import RP_BUCKET, cutoffs, tier_of

NORMAL, COBALT = 2, 6
SLOTS = ("무기", "옷", "머리", "팔", "다리")
MIN_SAMPLE = 30        # 같은 구간 표본이 이보다 적으면 전체 RP로 넓힘
TIER_SPAN = 1000       # 비슷한 RP 구간: 내 RP ±1000
TOP_CHOICES = 3


@dataclass
class Baseline:
    label: str
    games: int
    win: float
    avg_rank: float
    avg_tk: float
    avg_damage: float


def _norm(name: str | None) -> str:
    return re.sub(r"\s+", "", name or "").lower()


def _first_items(p: dict) -> dict[int, int]:
    out = {}
    for s, v in (p.get("equipFirstItemForLog") or {}).items():
        code = (v[0] if v else 0) if isinstance(v, list) else v
        if code and s.isdigit() and int(s) < len(SLOTS):
            out[int(s)] = int(code)
    return out


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _vs(mine: float, avg) -> str:
    """avg는 DB 평균이라 Decimal일 수 있어 float로 맞춤."""
    if not avg:
        return ""
    avg = float(avg)
    return f" (평균 대비 {(float(mine) - avg) / avg * 100:+.0f}%)"


class GameReview:
    def __init__(self, db: Database) -> None:
        """db: 그 경기 모드의 표본 연결(랭크는 공용, 일반·코발트는 connect_normal).
        게임 데이터·패치노트도 이걸로 읽습니다(search_path에 공용 스키마가 있음)."""
        self.db = db
        self.gd = GameData(db)
        self.cobalt = False

    def _english_name(self, english: str) -> str:
        """경기 기록의 killerCharacter는 영어 이름(예: Abigail)이라 한국어 이름으로 바꿉니다."""
        row = self.db.execute("SELECT code FROM gd_character WHERE lower(name_en) = lower(%s)", (english,)).fetchone()
        return self.gd.character_name(row[0]) if row else english

    # --- 메타 통계 비교 ---------------------------------------------------
    def _has_patch(self, patch: str) -> bool:
        """그 패치의 요약 통계가 한 줄이라도 있는지(지난 패치는 지워져 없음)."""
        row = self.db.execute("SELECT 1 FROM mt_char_summary WHERE patch = %s LIMIT 1", (patch,)).fetchone()
        return row is not None

    def _baseline(self, patch: str, character: int, weapon: int, rp: int | None) -> Baseline | None:
        """같은 패치·실험체·무기, 비슷한 RP 구간 평균. 표본이 적으면 RP 전체로 넓힙니다."""
        ranges = []
        if rp is not None:
            low = max(0, (rp - TIER_SPAN) // RP_BUCKET * RP_BUCKET)
            high = (rp + TIER_SPAN) // RP_BUCKET * RP_BUCKET
            ranges.append((low, high, f"RP {low:,}~{high:,}"))
        ranges.append((-1, 1 << 30, "전체 RP"))
        for low, high, label in ranges:
            r = self.db.execute(
                "SELECT COALESCE(sum(games), 0) g, COALESCE(sum(wins), 0) w, COALESCE(sum(rank_sum), 0) rs,"
                " COALESCE(sum(tk_sum), 0) tk, COALESCE(sum(damage_sum), 0) dmg FROM mt_char_summary"
                " WHERE patch = %s AND character = %s AND weapon = %s AND rp_bucket >= %s AND rp_bucket <= %s",
                (patch, character, weapon, low, high)).fetchone()
            if r["g"] >= MIN_SAMPLE:
                g = r["g"]
                return Baseline(f"{patch} 패치 {label}", g, r["w"] / g, r["rs"] / g, r["tk"] / g, r["dmg"] / g)
        return None

    def _placement_line(self, me: dict, patch: str, character: int, weapon: int, rp: int | None) -> str | None:
        """같은 순위대(1~3등 / 4~6등 / 7~8등)에서 같은 실험체·무기를 한 사람들과 딜·TK·분당 딜·데스 비교.
        전체 평균에는 일찍 탈락한 판이 섞여 있어서, 오래 산 판일수록 '평균보다 높게' 나오는 문제를 피합니다."""
        rank = me.get("gameRank") or 8
        if self.cobalt:   # 2팀: 이긴 판끼리, 진 판끼리
            low, high, label = (1, 1, "이긴 판") if rank == 1 else (2, 2, "진 판")
        else:
            low, high, label = (1, 3, "1~3등") if rank <= 3 else (4, 6, "4~6등") if rank <= 6 else (7, 8, "7~8등")
        sql = ("SELECT count(*), avg(damage), avg(team_kill), avg(damage * 60.0 / play_seconds), avg(deaths)"
               " FROM mt_player p JOIN mt_game g USING (game_id) WHERE g.patch = %s AND p.character = %s"
               " AND p.weapon = %s AND p.game_rank BETWEEN %s AND %s AND p.play_seconds >= 180")
        params: list = [patch, character, weapon, low, high]
        r = None
        if rp is not None:
            r = self.db.execute(sql + " AND p.mmr_before BETWEEN %s AND %s",
                                [*params, rp - TIER_SPAN, rp + TIER_SPAN]).fetchone()
        scope = "비슷한 RP"
        if r is None or r[0] < MIN_SAMPLE:
            r, scope = self.db.execute(sql, params).fetchone(), "전체 RP"
        if r[0] < MIN_SAMPLE:
            return None
        dmg, tk = me.get("damageToPlayer") or 0, me.get("teamKill") or 0
        seconds = me.get("playTime") or me.get("duration") or 0
        per_min = dmg * 60 / seconds if seconds else None
        line = (f"- 같은 순위대({label})·{scope} 평균 {r[0]:,}판과 비교: 딜 {dmg:,}{_vs(dmg, r[1])}"
                f" | TK {tk}{_vs(tk, r[2])}")
        if per_min is not None and r[3]:
            line += f" | 분당 딜 {per_min:,.0f}{_vs(per_min, r[3])}"
        if r[4] is not None:
            line += f" | 데스 {me.get('playerDeaths', 0)} (평균 {r[4]:.1f})"
        return line

    def _vision_line(self, me: dict, patch: str, character: int, weapon: int, rp: int | None) -> str | None:
        """이 판 시야 점수·분당 시야를 같은 실험체·무기·비슷한 RP 평균과 비교."""
        view, seconds = me.get("viewContribution"), me.get("playTime") or me.get("duration")
        if view is None or not seconds:
            return None
        mine = f"- 시야: 시야 점수 {view} (분당 {view * 60 / seconds:.2f}), 카메라 {me.get('addTelephotoCamera', 0)}개"
        sql = ("SELECT count(*), avg(view_score), avg(view_score * 60.0 / play_seconds) FROM mt_player p"
               " JOIN mt_game g USING (game_id) WHERE g.patch = %s AND p.character = %s AND p.weapon = %s"
               " AND p.view_score >= 0 AND p.play_seconds >= 180")
        params: list = [patch, character, weapon]
        if rp is not None:
            r = self.db.execute(sql + " AND p.mmr_before BETWEEN %s AND %s",
                                [*params, rp - TIER_SPAN, rp + TIER_SPAN]).fetchone()
            if r[0] >= MIN_SAMPLE:
                return mine + f" | 같은 실험체·비슷한 RP 평균 {r[1]:.1f} (분당 {r[2]:.2f}, {r[0]:,}개){_vs(view, r[1])}"
        r = self.db.execute(sql, params).fetchone()
        if r[0] >= MIN_SAMPLE:
            return mine + f" | 같은 실험체 평균 {r[1]:.1f} (분당 {r[2]:.2f}, {r[0]:,}개){_vs(view, r[1])}"
        return mine

    def _choices(self, patch: str, character: int, weapon: int, kind: str, slot: int) -> tuple[int, list]:
        total = self.db.execute(
            "SELECT COALESCE(sum(games), 0) FROM mt_char_summary WHERE patch = %s AND character = %s AND weapon = %s",
            (patch, character, weapon)).fetchone()[0]
        rows = self.db.execute(
            "SELECT code, sum(games) games, sum(wins) wins, sum(rank_sum) rank_sum FROM mt_build_summary"
            " WHERE patch = %s AND character = %s AND weapon = %s AND kind = %s AND slot = %s"
            " GROUP BY code ORDER BY sum(games) DESC", (patch, character, weapon, kind, slot)).fetchall()
        return total, rows

    def _choice_line(self, label: str, mine: int | None, total: int, rows: list, name) -> str:
        mine_name = name(mine) if mine else "없음"
        if not mine and not rows:
            return ""
        if not total or not rows:
            return f"- {label}: {mine_name} (비교할 통계 없음)"
        top = ", ".join(f"{name(r['code'])} {_pct(r['games'] / total)}" for r in rows[:TOP_CHOICES])
        hit = next(((i, r) for i, r in enumerate(rows) if r["code"] == mine), None)
        if hit is None:
            where = "표본에서 거의 안 쓰는 선택"
        else:
            i, r = hit
            where = (f"채택 {i + 1}위({_pct(r['games'] / total)}, 그때 승률 {_pct(r['wins'] / r['games'])},"
                     f" 평균 #{r['rank_sum'] / r['games']:.1f}, {r['games']}판)")
        return f"- {label}: {mine_name} → {where} | 많이 쓰는 것: {top}"

    # --- 본문 -------------------------------------------------------------
    def render(self, game_id: int, players: list[dict], nickname: str | None) -> str:
        if not players:
            return f"경기 #{game_id}을(를) 찾지 못했습니다. 번호가 맞는지, 90일 안의 경기인지 확인해 달라고 안내하세요."
        first = players[0]
        started = parse_time(first["startDtm"]) if first.get("startDtm") else None
        mode = MATCHING_MODE_KO.get(first.get("matchingMode"), f"모드{first.get('matchingMode')}")
        ranked_squad = first.get("matchingMode") == RANKED and first.get("matchingTeamMode") == SQUAD
        self.cobalt = first.get("matchingMode") == COBALT
        # 메타 표본과 비교할 수 있는 모드: 랭크·일반 스쿼드, 코발트(각자 표본 스키마)
        comparable = ranked_squad or self.cobalt or (first.get("matchingMode") == NORMAL
                                                     and first.get("matchingTeamMode") == SQUAD)
        patch = PatchCalendar(self.db).at(started) if started else None
        cut = cutoffs(self.db, first.get("seasonId"))
        avg_mmr = first.get("mmrAvg")
        head = (f"경기 #{game_id} | {mode} | {started.astimezone(KST):%Y-%m-%d %H:%M} 한국 시간" if started
                else f"경기 #{game_id} | {mode}")
        head += f" | {patch} 패치" if patch else ""
        # duration은 사람마다 자기가 게임에 있던 시간이라, 가장 긴 값이 경기 길이
        length = max((p.get("duration") or 0) for p in players)
        teams = len({p.get("teamNumber") for p in players if p.get("teamNumber") is not None}) or len(players)
        if self.cobalt:
            head += f" | {round(length / 60)}분 | {len(players)}명 {teams}팀(코발트 프로토콜: 4인 1팀, 이기거나 지거나)"
        else:
            head += f" | {round(length / 60)}분 | {len(players)}명 {teams}팀(3인 1팀, 순위는 팀 순위)"
        if avg_mmr:
            head += f" | 평균 RP {avg_mmr:,}({tier_of(avg_mmr, cut)})"

        if not nickname:
            return head + "\n누구 기준으로 볼지 닉네임이 필요합니다. 닉네임을 물어보세요."
        me = next((p for p in players if _norm(p.get("nickname")) == _norm(nickname)), None)
        if me is None:
            return head + (f"\n이 경기에 '{nickname}' 닉네임이 없습니다."
                           " 닉네임이나 경기 번호를 다시 확인해 달라고 안내하세요.")

        gd = self.gd
        char, weapon = me.get("characterNum"), me.get("bestWeapon") or 0
        cname, wname = gd.character_name(char), gd.weapon_name(weapon)
        rp = me.get("mmrBefore")
        out = [head, f"\n[{me.get('nickname')}의 기록]"]
        if self.cobalt:
            rank_line = (f"- {cname}({wname}) Lv.{me.get('characterLevel', 0)} | "
                         + ("승리 🏆" if me.get("victory") else "패배"))
        else:
            rank_line = (f"- {cname}({wname}) Lv.{me.get('characterLevel', 0)} | 팀 순위 {me.get('gameRank')}등"
                         f" / {teams}팀")
            if me.get("victory"):
                rank_line += " 🏆"
        if ranked_squad and rp is not None:
            after = me.get("mmrAfter") or rp + (me.get("mmrGain") or 0)
            rank_line += (f" | RP {rp:,}({tier_of(rp, cut)}) → {after:,} ({me.get('mmrGain') or 0:+d}:"
                          f" 경기 점수 {me.get('mmrGainInGame', 0):+d}, 입장료 {me.get('mmrLossEntryCost', 0):+d})")
        out.append(rank_line)
        # TK는 팀 전체가 올린 킬입니다. 'TK 15 / K 2'를 "처치 15회"로 옮겨 쓰는 일이 있어 뜻을 풀어 적습니다
        tk, kills, assists = me.get("teamKill", 0), me.get("playerKill", 0), me.get("playerAssistant", 0)
        involved = f"(팀 킬 {tk}회 중 {kills + assists}회에 관여)" if tk else ""
        out.append(f"- 전투: 본인 킬 {kills} · 어시스트 {assists} · 데스 {me.get('playerDeaths', 0)}"
                   f" | 팀 킬(TK, 팀 전체가 올린 킬) {tk} {involved}".rstrip()
                   + f" | 딜 {me.get('damageToPlayer', 0):,}"
                   f" | 받은 피해 {me.get('damageFromPlayer', 0):,} | 회복 {me.get('healAmount', 0):,}"
                   f" | CC {me.get('ccTimeToPlayer', 0):.0f}초")
        out.append(f"- 성장: 야생동물 {me.get('monsterKill', 0)}마리 | 크레딧 획득 {me.get('totalGainVFCredit', 0):,}"
                   f" / 사용 {me.get('totalUseVFCredit', 0):,} | 제작 전설 {me.get('craftLegend', 0)}"
                   f" · 신화 {me.get('craftMythic', 0)} | 카메라 설치 {me.get('addTelephotoCamera', 0)}"
                   f" · 시야 기여 {me.get('viewContribution', 0)}")
        deaths = []
        for suffix in ("", "2", "3"):
            killer = me.get(f"killer{suffix}")
            if killer == "player" and me.get(f"killerCharacter{suffix}"):
                who = self._english_name(me[f"killerCharacter{suffix}"])
                weapon_en = me.get(f"killerWeapon{suffix}") or ""
                cause = me.get(f"causeOfDeath{suffix}") or ""
                cause = {"basicAttack": "기본 공격"}.get(cause, cause)
                deaths.append(f"{who}({WEAPON_ENUM_KO.get(weapon_en, weapon_en)})의 {cause}")
            elif killer:
                deaths.append(str(killer))
        if deaths:
            phases = [f"{n}페이즈 {me.get(k)}번" for n, k in
                      (("1", "deathsPhaseOne"), ("2", "deathsPhaseTwo"), ("3", "deathsPhaseThree")) if me.get(k)]
            out.append(f"- 쓰러진 원인: {', '.join(deaths)}" + (f" ({', '.join(phases)})" if phases else ""))

        # 같은 판 안에서 비교
        dmg_sorted = sorted(players, key=lambda p: -(p.get("damageToPlayer") or 0))
        my_dmg_rank = next(i for i, p in enumerate(dmg_sorted) if p is me) + 1
        team = [p for p in players if p.get("teamNumber") == me.get("teamNumber")]
        team_dmg = sum(p.get("damageToPlayer") or 0 for p in team) or 1
        mates = [p for p in team if p is not me]
        out.append("\n[같은 판 비교]")
        share = _pct((me.get("damageToPlayer") or 0) / team_dmg)
        mates_text = ", ".join(f"{gd.character_name(p.get('characterNum'))} 딜 {p.get('damageToPlayer', 0):,}"
                               f" K {p.get('playerKill', 0)}" for p in mates)
        out.append(f"- 개인 딜량 {my_dmg_rank}위 / {len(players)}명, 팀 딜 중 {share} (팀원: {mates_text})")
        winners = [p for p in players if p.get("gameRank") == 1]
        if winners and not me.get("victory"):
            w_avg = sum(p.get("damageToPlayer") or 0 for p in winners) / len(winners)
            names = ", ".join(gd.character_name(p.get("characterNum")) for p in winners)
            out.append(f"- {'이긴' if self.cobalt else '우승'} 팀({names}):"
                       f" 1인 평균 딜 {w_avg:,.0f}, 팀 TK {winners[0].get('teamKill', 0)}")

        if not comparable or not patch:
            out.append(f"\n{mode} 경기는 에리봇이 모으는 모드(랭크·일반 스쿼드, 코발트)가 아니라"
                       " 통계와는 비교하지 않습니다.")
            return "\n".join(out)

        # 메타 통계와 비교(랭크만 RP 구간으로 좁힘)
        rp = rp if ranked_squad else None
        base = self._baseline(patch, char, weapon, rp)
        out.append("\n[같은 실험체 평균과 비교]")
        no_patch = base is None and not self._has_patch(patch)
        if no_patch:
            out.append(f"- {patch} 패치는 에리봇에 비교 자료가 없습니다(지난 패치라 앞으로도 생기지 않습니다).")
        elif base is None:
            out.append(f"- {cname}({wname})는 {patch} 패치 표본이 {MIN_SAMPLE}판보다 적어 비교하지 않습니다.")
        else:
            if self.cobalt:
                result = "이 판 " + ("승리" if me.get("victory") else "패배")
            else:
                result = f"이 판 {me.get('gameRank')}등"
            rank_avg = "" if self.cobalt else f" · 평균 {base.avg_rank:.2f}등"
            base_note = " (기준 50%)" if self.cobalt else ""
            out.append(f"- 전체 평균: {mode} {base.label} {cname}({wname}) {base.games:,}판 | 승률 {_pct(base.win)}"
                       f"{base_note}{rank_avg} ({result})")
        group = self._placement_line(me, patch, char, weapon, rp)
        if group:
            out.append(group)

        vision_line = self._vision_line(me, patch, char, weapon, rp)
        if vision_line:
            out.append(vision_line)

        out.append(f"\n[빌드 선택: {patch} 패치 {cname}({wname}) 표본 기준]")
        firsts = _first_items(me)
        for s, label in enumerate(SLOTS):
            total, rows = self._choices(patch, char, weapon, "first", s)
            out.append(self._choice_line(f"첫 {label}", firsts.get(s), total, rows, gd.item_name))
        total, rows = self._choices(patch, char, weapon, "trait", 0)
        out.append(self._choice_line("핵심 증강", me.get("traitFirstCore"), total, rows, gd.trait_name))
        out = [line for line in out if line]
        final = me.get("equipment") or {}
        grades = me.get("equipmentGrade") or {}
        grade_ko = {6: "신화", 5: "전설", 4: "영웅", 3: "희귀", 2: "고급", 1: "일반"}
        out.append("- 최종 장비: " + ", ".join(
            gd.item_name(final[str(s)]) + (f"({grade_ko[grades[str(s)]]})" if grades.get(str(s)) in grade_ko else "")
            for s in range(len(SLOTS)) if final.get(str(s))))
        out.append(f"\n(첫 장비 = 칸마다 처음 낀 에픽 이상 장비. 표본은 에리봇이 모은 {mode} 경기입니다)")
        if base is None:
            out.append("[답할 때] 이 판은 비교할 통계가 없습니다. 위 기록과 '같은 판 비교'로 말할 수 있는 것만 쓰고,"
                       " 근거 없는 '아쉬운 점'·'다음 판에 해 볼 것'은 만들지 않습니다(그 항목을 빼고,"
                       " 비교 자료가 없어 기록만 정리했다고 한 줄로 밝힘)."
                       + (" '통계가 아직 없다'고 하지 않습니다." if no_patch else ""))
        return "\n".join(out)
