"""슬래시 명령은 두 개만 둡니다.

/질문: 에이전트(Claude)가 질문을 읽고 MCP 도구(패치노트, 시점 수치, 변경 이력, 맞춤 브리핑, 파급 효과,
       의미 검색, 전적)를 골라 답합니다. 기능은 모두 도구로 나뉘어 있어 명령을 따로 만들지 않습니다.
/전적: 닉네임의 이번 시즌 요약과 최근 20게임 카드. LLM 없이 바로 조회해 빠르고 비용이 들지 않습니다.
멘션이나 DM으로 말을 걸어도 /질문과 같은 에이전트가 답합니다.
"""

import io
import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from erbot.common.er_api import ErApiError
from erbot.discord_bot.messages import CARD_FILENAME, report_embed, split_message
from erbot.discord_bot.usage import event_from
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
        text = await bot.ask((interaction.channel_id, interaction.user.id), event_from(interaction, "ask", question))
        await _send_chunks(interaction, f"> {question}\n{text}")

    @tree.command(name="전적", description="닉네임의 이번 시즌 랭크와 최근 20게임 (LLM 없이 바로)")
    @app_commands.rename(nickname="닉네임", public="공개")
    @app_commands.describe(nickname="게임 안 닉네임 그대로", public="켜면 채널 모두가 볼 수 있어요 (기본: 나만 보기)")
    async def record(interaction: discord.Interaction, nickname: str, public: bool = False) -> None:
        event = event_from(interaction, "record", nickname)
        start = time.monotonic()
        try:
            event.status = await _record(interaction, nickname, public)
        except Exception:
            event.status = "error"
            raise
        finally:
            event.ms = round((time.monotonic() - start) * 1000)
            bot.usage.record(event)

    async def _record(interaction: discord.Interaction, nickname: str, public: bool) -> str:
        await interaction.response.defer(thinking=True, ephemeral=not public)
        records = bot.app.records
        if records is None:
            await interaction.followup.send("전적 기능이 꺼져 있어요(ER_API_KEY 필요).", ephemeral=True)
            return "disabled"
        try:
            report = await records.report(nickname, 20)
        except PlayerNotFound:
            await interaction.followup.send(
                f"'{nickname}' 닉네임을 찾지 못했어요. 게임 안 표기와 똑같은지 확인해 주세요.", ephemeral=True)
            return "not_found"
        except ErApiError:
            await interaction.followup.send(
                "지금 이터널 리턴 서버에서 정보를 받아올 수 없어요(게임 점검 중일 수 있어요). 잠시 뒤 다시 해 주세요.",
                ephemeral=True)
            return "api_error"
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
        return "ok"
