"""슬래시 명령: 기능 두 가지를 채널 공개와 나만 보기로 나눠 네 개 + /개선사항.

/대화, /대화-나만보기: 에이전트(Claude)가 질문을 읽고 MCP 도구(패치노트, 시점 수치, 변경 이력, 맞춤 브리핑,
       파급 효과, 의미 검색, 전적, 통계)를 골라 답합니다.
/전적, /전적-나만보기: 닉네임의 이번 시즌 요약과 최근 20게임 카드. LLM 없이 바로 조회해 빠르고 비용이 들지 않습니다.
나만 보기는 답이 그 사람에게만 보입니다(분석이 채팅창에 그대로 올라오는 걸 부담스러워하는 사람용).
디스코드 명령 이름에는 괄호를 쓸 수 없어 '-나만보기'로 붙였습니다.
멘션이나 DM으로 말을 걸어도 /대화와 같은 에이전트가 답합니다.
/개선사항: 이용자가 바라는 점을 개발자에게 보냅니다(DB에 저장 + 봇 주인에게 DM, feedback.py).
"""

import io
import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from erbot.common.er_api import ErApiError
from erbot.discord_bot.feedback import DAILY_LIMIT, MAX_LEN, Feedback, owner_message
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

    async def _ask(interaction: discord.Interaction, question: str, private: bool) -> None:
        await interaction.response.defer(thinking=True, ephemeral=private)
        event = event_from(interaction, "ask_private" if private else "ask", question)
        text = await bot.ask((interaction.channel_id, interaction.user.id), event)
        await _send_chunks(interaction, f"> {question}\n{text}", ephemeral=private)

    @tree.command(name="대화", description="패치노트·통계·전적 무엇이든 물어보기 (채널에 공개)")
    @app_commands.rename(question="내용")
    @app_commands.describe(question="예) 이번 패치 미르카 뭐 바뀌었어? / 닉네임 OO 객관적 평가")
    async def ask(interaction: discord.Interaction, question: str) -> None:
        await _ask(interaction, question, private=False)

    @tree.command(name="대화-나만보기", description="무엇이든 물어보기, 답은 나에게만 보여요")
    @app_commands.rename(question="내용")
    @app_commands.describe(question="예) 닉네임 OO 객관적 평가")
    async def ask_private(interaction: discord.Interaction, question: str) -> None:
        await _ask(interaction, question, private=True)

    async def _record_command(interaction: discord.Interaction, nickname: str, private: bool) -> None:
        event = event_from(interaction, "record_private" if private else "record", nickname)
        start = time.monotonic()
        try:
            event.status = await _record(interaction, nickname, not private)
        except Exception:
            event.status = "error"
            raise
        finally:
            event.ms = round((time.monotonic() - start) * 1000)
            bot.usage.record(event)

    @tree.command(name="전적", description="닉네임의 이번 시즌 랭크와 최근 20게임 카드 (채널에 공개)")
    @app_commands.rename(nickname="닉네임")
    @app_commands.describe(nickname="게임 안 닉네임 그대로")
    async def record(interaction: discord.Interaction, nickname: str) -> None:
        await _record_command(interaction, nickname, private=False)

    @tree.command(name="전적-나만보기", description="닉네임의 이번 시즌 랭크와 최근 20게임 카드, 나에게만 보여요")
    @app_commands.rename(nickname="닉네임")
    @app_commands.describe(nickname="게임 안 닉네임 그대로")
    async def record_private(interaction: discord.Interaction, nickname: str) -> None:
        await _record_command(interaction, nickname, private=True)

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

    @tree.command(name="개선사항",
                  description="에리봇이 이렇게 바뀌었으면 좋겠다는 의견을 개발자에게 보내기 (나에게만 보여요)")
    @app_commands.rename(text="내용")
    @app_commands.describe(text="예) 전적 카드에 최근 10판만 보는 옵션이 있으면 좋겠어요")
    async def feedback(interaction: discord.Interaction, text: app_commands.Range[str, 2, MAX_LEN]) -> None:
        await _feedback(interaction, text)

    async def _feedback(interaction: discord.Interaction, text: str) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        box = bot.feedback
        if box.db is None:
            await interaction.followup.send("지금은 개선사항을 받을 수 없어요. 잠시 뒤 다시 보내 주세요.",
                                            ephemeral=True)
            return
        if box.today_count(interaction.user.id) >= DAILY_LIMIT:
            await interaction.followup.send(
                f"개선사항은 하루 {DAILY_LIMIT}건까지 보낼 수 있어요. 내일 다시 보내 주세요.", ephemeral=True)
            return
        guild = interaction.guild
        f = Feedback(interaction.user.id, str(interaction.user), guild.id if guild else None,
                     guild.name if guild else None, interaction.channel_id, text.strip())
        fid = box.save(f)
        if fid is not None and await bot.notify_owner(owner_message(fid, f)):
            box.mark_notified(fid)
        await interaction.followup.send(
            f"개발자에게 전달했어요. 고마워요! (디스코드 이름과 함께 전달돼요)\n> {f.text[:300]}", ephemeral=True)
