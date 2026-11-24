"""디스코드 메시지 모양: 2,000자 나누기, 전적 임베드, 도움말."""

import discord

from erbot.records.service import PlayerReport
from erbot.records.views import rank_strip, recent_line, render_match_line, season_line, signed, top_pct

DISCORD_LIMIT = 1_900
COLOR = 0x5865F2

HELP_TEXT = """**에리봇 사용법**
그냥 말 걸면 됩니다. 봇을 멘션하거나 DM으로 물어보세요.
> @에리봇 이번 패치 미르카 뭐 바뀌었어?
> @에리봇 아흐라만의 손길 최근에 너프됐어?
> @에리봇 닉네임 OOO 최근 전적 보여줘
> @에리봇 11.0 때 가넷 E 쿨다운 얼마였어?
> @에리봇 이번 패치 아이템 변경으로 간접 영향 받는 실험체는?
> @에리봇 교전 능력 보완하려고 상향된 실험체 찾아줘

**바로가기 명령**
`/질문` 무엇이든 물어보기
`/전적 닉네임` 이번 시즌 랭크와 최근 20게임 카드 (기본은 나만 보기)
`/브리핑 닉네임` 내 최근 20게임 기준, 이번 패치에서 나와 관련된 변경만 (기본은 나만 보기)
`/변경이력 대상` 실험체·아이템·특성의 패치별 변경 (빠르고 무료)
`/패치노트 버전` 해당 버전 핵심 요약 (비우면 최신)
`/대화초기화` 이 채널에서 이어지던 대화 잊기
버전을 말하지 않으면 저장된 최신 패치 기준으로 답하고, 답 끝에 기준 버전을 적어 드려요."""


def split_message(text: str, limit: int = DISCORD_LIMIT) -> list[str]:
    """줄 단위로 나누고, 한 줄이 너무 길면 글자 수로 자릅니다."""
    chunks: list[str] = []
    current = ""
    for line in text.splitlines():
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) + 1 > limit:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current.strip():
        chunks.append(current)
    return chunks or ["(빈 답변)"]


CARD_FILENAME = "recent_matches.png"


def report_embed(report: PlayerReport, *, with_card: bool) -> discord.Embed:
    """전적 요약 임베드. with_card면 아래에 경기 카드 이미지를 붙이고, 아니면 경기 목록을 글로 넣습니다."""
    s, r = report.season, report.recent
    description = s.season_label
    if s.mmr is not None:
        description = f"**{s.mmr:,} RP** · {s.rank or '-'}위 (상위 {top_pct(s.rank_percent)})\n{s.season_label}"
    embed = discord.Embed(title=f"{report.nickname} 전적", description=description, color=COLOR)
    embed.add_field(name="이번 시즌 랭크", value=season_line(s), inline=False)
    if report.matches:
        embed.add_field(name=f"최근 {r.games}게임", inline=False,
                        value=f"{recent_line(r)} · RP {signed(r.rp_change)}\n{rank_strip(r.ranks)}")
        embed.add_field(name="최근 많이 한 실험체", inline=False, value="\n".join(
            f"**{c.name}** {c.games}판 · {c.wins}승 · 평균 #{c.avg_rank:.1f} · RP {signed(c.rp_change)}"
            for c in r.characters[:3]))
        if with_card:
            embed.set_image(url=f"attachment://{CARD_FILENAME}")
        else:
            lines = "\n".join(render_match_line(m) for m in report.matches)
            embed.description = f"{embed.description}\n\n{lines}"[:4000]
    else:
        embed.add_field(name="최근 경기", value="최근 90일 경기 기록이 없어요", inline=False)
    embed.set_footer(text="데이터: Eternal Return Open API · 최근 90일")
    return embed
