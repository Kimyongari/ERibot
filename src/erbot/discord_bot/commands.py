"""슬래시 명령.

/질문, /패치노트, /브리핑: 에이전트(LLM)를 거칩니다. /브리핑은 지식그래프 도구를 씁니다.
/전적, /변경이력: LLM 없이 바로 조회해 빠르고 비용이 들지 않습니다.
"""

import io
import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from erbot.common.er_api import ErApiError
from erbot.discord_bot.messages import CARD_FILENAME, HELP_TEXT, report_embed, split_message
from erbot.patchnotes import queries
from erbot.patchnotes.repository import PatchNoteRepository
from erbot.records.card import FontNotFound, render_report_card
from erbot.records.service import PlayerNotFound

if TYPE_CHECKING:
    from erbot.discord_bot.bot import ErBot

log = logging.getLogger(__name__)


async def _send_chunks(interaction: discord.Interaction, text: str, *, ephemeral: bool = False) -> None:
    for chunk in split_message(text):
        # 패치노트 링크마다 미리보기 카드가 붙으면 화면이 길어져서 끕니다
        await interaction.followup.send(chunk, ephemeral=ephemeral, suppress_embeds=True)


def register_commands(bot: "ErBot") -> None:
    tree = bot.tree

    @tree.command(name="질문", description="패치노트나 전적에 대해 자유롭게 물어보기")
    @app_commands.rename(question="내용")
    @app_commands.describe(question="예) 이번 패치 미르카 뭐 바뀌었어?")
    async def ask(interaction: discord.Interaction, question: str) -> None:
        await interaction.response.defer(thinking=True)
        text = await bot.ask((interaction.channel_id, interaction.user.id), interaction.user.id, question)
        await _send_chunks(interaction, f"> {question}\n{text}")

    @tree.command(name="전적", description="닉네임의 이번 시즌 랭크와 최근 20게임 (LLM 없이 바로)")
    @app_commands.rename(nickname="닉네임", public="공개")
    @app_commands.describe(nickname="게임 안 닉네임 그대로", public="켜면 채널 모두가 볼 수 있어요 (기본: 나만 보기)")
    async def record(interaction: discord.Interaction, nickname: str, public: bool = False) -> None:
        await interaction.response.defer(thinking=True, ephemeral=not public)
        records = bot.app.records
        if records is None:
            await interaction.followup.send("전적 기능이 꺼져 있어요(ER_API_KEY 필요).", ephemeral=True)
            return
        try:
            report = await records.report(nickname, 20)
        except PlayerNotFound:
            await interaction.followup.send(
                f"'{nickname}' 닉네임을 찾지 못했어요. 게임 안 표기와 똑같은지 확인해 주세요.", ephemeral=True)
            return
        except ErApiError:
            await interaction.followup.send("전적 서버가 잠시 응답하지 않아요. 조금 뒤 다시 해 주세요.", ephemeral=True)
            return
        card = None
        if report.matches:
            try:
                card = discord.File(io.BytesIO(render_report_card(report)), filename=CARD_FILENAME)
            except FontNotFound:
                log.warning("한글 폰트가 없어 전적을 글로 보냅니다")
        embed = report_embed(report, with_card=card is not None)
        if card:
            await interaction.followup.send(embed=embed, file=card, ephemeral=not public)
        else:
            await interaction.followup.send(embed=embed, ephemeral=not public)

    @tree.command(name="변경이력", description="실험체·아이템·특성의 패치별 변경 내용")
    @app_commands.rename(target="대상", count="패치수")
    @app_commands.describe(target="실험체, 아이템, 특성 이름 (스킬 이름도 가능)", count="최근 몇 개 패치까지")
    async def history(interaction: discord.Interaction, target: str,
                      count: app_commands.Range[int, 1, 10] = 4) -> None:
        await interaction.response.defer(thinking=True)
        await _send_chunks(interaction, queries.change_history(bot.app.conn, target, limit_patches=count))

    @history.autocomplete("target")
    async def history_autocomplete(interaction: discord.Interaction, current: str):
        names = PatchNoteRepository(bot.app.conn).entity_names(None, current.strip(), 25)
        return [app_commands.Choice(name=n[:100], value=n[:100]) for n in names]

    @tree.command(name="브리핑", description="내 최근 20게임 기준, 이번 패치에서 나와 관련된 변경만 골라 보기")
    @app_commands.rename(nickname="닉네임", version="버전", public="공개")
    @app_commands.describe(nickname="게임 안 닉네임 그대로", version="비우면 최신 패치 (예: 13.0)",
                           public="켜면 채널 모두가 볼 수 있어요 (기본: 나만 보기)")
    async def briefing(interaction: discord.Interaction, nickname: str, version: str | None = None,
                       public: bool = False) -> None:
        await interaction.response.defer(thinking=True, ephemeral=not public)
        question = (f"닉네임 '{nickname}'의 최근 전적 기준으로 {version or '최신'} 패치 맞춤 브리핑을 해 줘. "
                    "나와 관련된 변경을 영향이 큰 순서로, 왜 관련 있는지 경로와 함께.")
        text = await bot.ask((interaction.channel_id, interaction.user.id), interaction.user.id, question)
        await _send_chunks(interaction, text, ephemeral=not public)

    @tree.command(name="패치노트", description="패치노트 핵심 요약 (버전을 비우면 최신)")
    @app_commands.rename(version="버전")
    @app_commands.describe(version="예) 13.1, 12.5a")
    async def patch(interaction: discord.Interaction, version: str | None = None) -> None:
        await interaction.response.defer(thinking=True)
        question = (f"{version or '최신'} 패치노트의 핵심 변경점을 실험체, 아이템, 특성, 시스템 순서로 "
                    "짧게 요약해 줘. 상향/하향이 분명한 것부터.")
        text = await bot.ask((interaction.channel_id, interaction.user.id), interaction.user.id, question)
        await _send_chunks(interaction, text)

    @tree.command(name="도움말", description="에리봇 사용법")
    async def help_command(interaction: discord.Interaction) -> None:
        await interaction.response.send_message(HELP_TEXT, ephemeral=True)

    @tree.command(name="대화초기화", description="이 채널에서 나와 이어지던 대화를 잊어요")
    async def reset(interaction: discord.Interaction) -> None:
        bot.memory.clear((interaction.channel_id, interaction.user.id))
        await interaction.response.send_message("대화를 새로 시작할게요.", ephemeral=True)
