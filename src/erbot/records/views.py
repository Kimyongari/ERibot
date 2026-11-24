"""전적을 텍스트로 만듭니다(LLM 도구 결과, 디스코드 임베드, 이미지가 안 될 때 대체 텍스트)."""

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


def render_summary(s: PlayerSummary) -> str:
    if s.ranked_games == 0:
        return f"{s.nickname}: {s.season_label} 랭크 스쿼드 기록이 없습니다."
    lines = [
        f"{s.nickname} | {s.season_label} 랭크 스쿼드",
        f"RP {s.mmr if s.mmr is not None else '-'} | 순위 {s.rank or '-'}위 (상위 {top_pct(s.rank_percent)})",
        season_line(s),
    ]
    if s.characters:
        lines.append("많이 한 실험체:")
        for c in s.characters:
            win = c.wins / c.games if c.games else 0
            lines.append(f"- {c.name}: {c.games}판, 승률 {pct(win)}, 평균 순위 {c.avg_rank:.2f}")
    return "\n".join(lines)


def render_match_line(m: MatchRecord) -> str:
    result = "🏆 #1" if m.victory else f"#{m.rank}"
    gain = f" | RP {signed(m.mmr_gain)}" if m.mmr_gain is not None else ""
    return (f"{result} {m.mode} {ago(m.started_at)} | {m.character}({m.weapon}) Lv.{m.level} | "
            f"TK {m.team_kills} / K {m.kills} / A {m.assists} | 딜 {m.damage:,}{gain}")


def render_matches(nickname: str, matches: list[MatchRecord]) -> str:
    if not matches:
        return f"{nickname}: 최근 90일 경기 기록이 없습니다."
    lines = [f"{nickname} 최근 {len(matches)}경기 (최신순)"]
    lines += [f"- {render_match_line(m)}" for m in matches]
    return "\n".join(lines)


def render_report(report: PlayerReport) -> str:
    """LLM 도구 결과용 전체 텍스트."""
    r = report.recent
    lines = [render_summary(report.season), ""]
    if report.matches:
        lines.append(f"최근 {r.games}게임: {recent_line(r)}, RP 합계 {signed(r.rp_change)}")
        lines.append(f"순위 흐름(최신순): {' '.join(map(str, r.ranks))}")
        lines.append("최근 많이 한 실험체: " + ", ".join(
            f"{c.name} {c.games}판 {c.wins}승 평균 #{c.avg_rank:.1f}" for c in r.characters[:3]))
    lines.append(render_matches(report.nickname, report.matches))
    return "\n".join(lines)
