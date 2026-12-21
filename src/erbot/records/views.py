"""전적을 텍스트로 만듭니다(LLM 도구 결과, 디스코드 임베드, 이미지가 안 될 때 대체 텍스트)."""

from collections import Counter
from datetime import UTC, datetime

from erbot.records.service import MatchRecord, PlayerReport, PlayerSummary, RecentSummary

RANK_EMOJI = {1: "🥇", 2: "🥈", 3: "🥉"}


def pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def top_pct(value: float | None) -> str:
    """랭킹 상위 비율. 0.1% 미만은 '0.1% 이내'로 씁니다."""
    if value is None:
        return "-"
    return "0.1% 이내" if value < 0.001 else pct(value)


def ago(when: datetime | None, now: datetime | None = None) -> str:
    if when is None:
        return "-"
    seconds = ((now or datetime.now(UTC)) - when).total_seconds()
    if seconds < 3600:
        return f"{max(1, int(seconds // 60))}분 전"
    if seconds < 86400:
        return f"{int(seconds // 3600)}시간 전"
    return f"{int(seconds // 86400)}일 전"


def signed(value: int | None) -> str:
    return "-" if value is None else f"{value:+d}"


def rank_strip(ranks: list[int]) -> str:
    """최근 순위 흐름. 1~3위는 메달, 나머지는 숫자."""
    return " ".join(RANK_EMOJI.get(r, str(r)) for r in ranks)


def season_line(s: PlayerSummary) -> str:
    if s.ranked_games == 0:
        return "이번 시즌 랭크 기록 없음"
    return (f"{s.ranked_games}게임 · 승률 {pct(s.win_rate)} · TOP3 {pct(s.top3_rate)} · "
            f"평균 #{s.avg_rank:.1f} · 평균 {s.avg_kills:.1f}킬")


def recent_line(r: RecentSummary) -> str:
    return (f"평균 #{r.avg_rank:.1f} · {r.wins}승 · TOP3 {r.top3}회 · 평균 TK {r.avg_team_kills:.1f} · "
            f"평균 딜 {r.avg_damage:,.0f}")


def rank_text(value: float) -> str:
    """API가 실험체별 평균 순위를 정수로 줄 때가 있어 '4.00'처럼 정밀해 보이지 않게 씁니다."""
    return f"약 {value:.0f}위(API 반올림 값)" if value == int(value) else f"{value:.2f}"


def render_summary(s: PlayerSummary) -> str:
    if s.ranked_games == 0:
        return f"{s.nickname}: {s.season_label} 랭크 스쿼드 기록이 없습니다."
    lines = [
        f"{s.nickname} | {s.season_label} 랭크 스쿼드",
        f"RP {s.mmr if s.mmr is not None else '-'}{f' ({s.tier})' if s.tier else ''}"
        f" | 순위 {s.rank or '-'}위 (상위 {top_pct(s.rank_percent)})",
        season_line(s),
    ]
    if s.characters:
        lines.append("많이 한 실험체:")
        for c in s.characters:
            win = c.wins / c.games if c.games else 0
            lines.append(f"- {c.name}: {c.games}판, 승률 {pct(win)}, 평균 순위 {rank_text(c.avg_rank)}")
    return "\n".join(lines)


COBALT = 6


def win_loss(wins: int, losses: int) -> str:
    """'2승 1패', '1패', '3승'. 0인 쪽을 빼서 옮겨 쓸 때 헷갈리지 않게 합니다('0승 1패'를 '0패'로 잘못 쓰는 일)."""
    parts = ([f"{wins}승"] if wins else []) + ([f"{losses}패"] if losses else [])
    return " ".join(parts) or "0판"


def render_match_line(m: MatchRecord, season_id: int | None = None) -> str:
    if m.matching_mode == COBALT:   # 코발트는 2팀이라 순위 대신 승패
        result = "🏆 승리" if m.victory else "패배"
    else:
        result = "🏆 #1" if m.victory else f"#{m.rank}"
    gain = f" | RP {signed(m.mmr_gain)}" if m.mmr_gain is not None else ""
    old = " [지난 시즌]" if season_id is not None and m.season_id not in (None, season_id) else ""
    weapon = f" | 첫 무기 {m.first_items['무기']}" if m.first_items.get("무기") else ""
    return (f"{result} {m.mode}{old} {ago(m.started_at)} | {m.character}({m.weapon}) Lv.{m.level} | "
            f"TK {m.team_kills} / K {m.kills} / A {m.assists} | 딜 {m.damage:,}{gain}{weapon}"
            + (f" | 경기 #{m.game_id}" if m.game_id else ""))


def render_matches(nickname: str, matches: list[MatchRecord], season_id: int | None = None) -> str:
    if not matches:
        return f"{nickname}: 최근 90일 경기 기록이 없습니다."
    lines = [f"{nickname} 최근 {len(matches)}경기 (최신순)"]
    lines += [f"- {render_match_line(m, season_id)}" for m in matches]
    return "\n".join(lines)


def first_items_line(matches: list[MatchRecord], character: str) -> str | None:
    """그 실험체로 한 판들의 칸별 첫 장비(가장 많이 낀 것)."""
    ms = [m for m in matches if m.character == character and m.first_items]
    if not ms:
        return None
    parts = []
    for slot in ("무기", "옷", "머리", "팔", "다리"):
        counts = Counter(m.first_items[slot] for m in ms if m.first_items.get(slot))
        if counts:
            name, n = counts.most_common(1)[0]
            parts.append(f"{slot} {name} {n}/{len(ms)}")
    return f"{character} 칸별 첫 장비(최근 {len(ms)}판 중 가장 많이): " + ", ".join(parts) if parts else None


FINAL_GRADES = ("Legend", "Mythic")
FINAL_SLOTS = ("무기", "옷", "머리", "팔", "다리")


def final_items(m: MatchRecord) -> dict[str, str]:
    """칸 -> 그 판을 끝낼 때 끼고 있던 전설 이상 완성 장비. 일찍 탈락해 중간 장비(영웅 이하)였던 칸은 뺍니다."""
    equipment = (m.raw or {}).get("equipment") or {}
    out = {}
    for i, slot in enumerate(FINAL_SLOTS):
        code = equipment.get(str(i))
        if code and code in m.item_codes and m.item_grades[m.item_codes.index(code)] in FINAL_GRADES:
            out[slot] = m.items[m.item_codes.index(code)]
    return out


def final_items_line(matches: list[MatchRecord], character: str) -> str | None:
    """그 실험체로 한 판들의 칸별 최종 장비(전설 이상 완성 장비 가운데 가장 많이 낀 것)."""
    ms = [m for m in matches if m.character == character]
    finals = [final_items(m) for m in ms]
    parts = []
    for slot in FINAL_SLOTS:
        counts = Counter(f[slot] for f in finals if f.get(slot))
        if counts:
            name, n = counts.most_common(1)[0]
            parts.append(f"{slot} {name} {n}/{len(ms)}")
    if not parts:
        return None
    return (f"{character} 칸별 최종 장비(전설 이상 완성 장비, 최근 {len(ms)}판 중 가장 많이): " + ", ".join(parts)
            + "  ← 최종 장비 통계(get_character_builds kind='final')와는 이 줄로 비교")


def build_lines(matches: list[MatchRecord], characters: list, limit: int = 3) -> list[str]:
    """많이 한 실험체(3명까지)의 첫 장비·최종 장비 줄. 묻는 실험체가 주 실험체가 아니어도 답할 수 있게 합니다."""
    out = []
    for c in characters[:limit]:
        out += [line for line in (first_items_line(matches, c.name), final_items_line(matches, c.name)) if line]
    return out


def render_report(report: PlayerReport) -> str:
    """LLM 도구 결과용 전체 텍스트."""
    r = report.season_recent
    sid = report.season.season_id
    lines = [render_summary(report.season), ""]
    old = sum(1 for m in report.matches if m.season_id not in (None, sid))
    if report.matches:
        split = f" (지난 시즌 경기 {old}개는 아래 목록에만 있고 이 요약에서는 뺌)" if old else ""
        if r is not None and r.games:
            lines.append(f"최근 경기 중 이번 시즌 {r.games}게임: {recent_line(r)},"
                         f" RP 합계 {signed(r.rp_change)}{split}")
            lines.append(f"순위 흐름(최신순): {' '.join(map(str, r.ranks))}")
            lines.append("이번 시즌 최근 많이 한 실험체: " + ", ".join(
                f"{c.name} {c.games}판(1등 {c.wins}번) 평균 #{c.avg_rank:.1f}" for c in r.characters[:3]))
            lines += build_lines([m for m in report.matches if m.season_id in (None, sid)], r.characters)
        else:
            lines.append(f"최근 {len(report.matches)}경기는 모두 지난 시즌 경기입니다.")
    lines.append(render_matches(report.nickname, report.matches, sid))
    return "\n".join(lines)


def render_mode_report(report: PlayerReport, wanted: int = 20) -> str:
    """모드별 최근 경기(랭크·일반·코발트) 도구 결과. 코발트는 4인 2팀이라 승패·승률로 요약합니다."""
    ms, r, mode = report.matches, report.recent, report.mode
    head = f"{report.nickname} 이번 시즌 최근 {mode} {len(ms)}판 (최근 경기 {report.scanned}판을 훑어 {mode}만 골라냄)"
    lines = []
    if mode == "랭크":
        lines += [render_summary(report.season), ""]
    lines.append(head)
    if not ms:
        lines.append(f"최근 경기 {report.scanned}판 안에 이번 시즌 {mode} 경기가 없습니다.")
        return "\n".join(lines)
    if len(ms) < wanted:
        lines.append(f"(최근 {report.scanned}판 중 이번 시즌 {mode}는 {len(ms)}판뿐이라 이것만 보여 줍니다)")
    if mode == "코발트":
        record = win_loss(r.wins, r.games - r.wins)
        lines.append(f"요약: {r.games}판 {record}(승률 {pct(r.wins / r.games)}, 기준 50%) · "
                     f"평균 TK {r.avg_team_kills:.1f} · 평균 킬 {r.avg_kills:.1f} · 평균 어시 {r.avg_assists:.1f} · "
                     f"평균 딜 {r.avg_damage:,.0f}  (코발트는 4인 2팀이라 TOP3·평균 순위는 보지 않음)")
    else:
        gain = f", RP 합계 {signed(r.rp_change)}" if mode == "랭크" else ""
        lines.append(f"요약: {recent_line(r)}{gain}  (순위는 3인 1팀의 팀 순위)")
        lines.append(f"순위 흐름(최신순): {' '.join(map(str, r.ranks))}")
    # 8팀 가운데 1등만 승리라 랭크·일반에서는 '0승 9패'가 아니라 '1등 0번'으로 씁니다(전패라고 옮겨 쓰는 일을 막음)
    lines.append("많이 한 실험체: " + ", ".join(
        f"{c.name} {c.games}판" + (f"({win_loss(c.wins, c.games - c.wins)})" if mode == "코발트"
                                   else f"(1등 {c.wins}번) 평균 #{c.avg_rank:.1f}") for c in r.characters[:3]))
    lines += build_lines(ms, r.characters)
    lines.append(render_matches(report.nickname, ms, report.season.season_id))
    return "\n".join(lines)
