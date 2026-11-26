"""디스코드 봇 본체.

- 멘션이나 DM으로 말 걸면 에이전트가 답합니다(이어지는 질문 기억).
- 슬래시 명령은 commands.py.
- 6시간마다 게임 데이터와 패치노트를 동기화합니다.
- 한 시간마다 메타 통계용 랭크 경기를 조금씩 모읍니다(하루 한도까지, API 한도에 걸리면 쉬었다 이어 감).
"""

import asyncio
import logging
import re
import time
from collections.abc import Hashable

import discord
from discord.ext import commands, tasks

from erbot.app import App
from erbot.discord_bot.commands import register_commands
from erbot.discord_bot.memory import ConversationMemory
from erbot.discord_bot.messages import HELP_TEXT, split_message
from erbot.discord_bot.usage import UsageEvent, UsageLog, event_from

log = logging.getLogger(__name__)
USER_COOLDOWN_SECONDS = 4
_MENTION = re.compile(r"<@!?\d+>")


class ErBot(commands.Bot):
    def __init__(self, app: App) -> None:
        intents = discord.Intents.default()
        intents.message_content = True  # 멘션 대화용. 개발자 포털에서 Message Content Intent를 켜야 합니다.
        super().__init__(command_prefix=commands.when_mentioned, intents=intents, help_command=None)
        self.app = app
        self.memory = ConversationMemory()
        self.usage = UsageLog(app.conn)
        self._last_question: dict[int, float] = {}
        self._meta_frontier = None   # 메타 수집 출발점(실행 사이에 이어 씀, 메모리에만)
        self._normal_frontier = None
        self._normal_db = None       # 일반 게임 표본 스키마 연결

    async def setup_hook(self) -> None:
        register_commands(self)
        synced = await self.tree.sync()
        log.info("슬래시 명령 %d개 등록", len(synced))
        self.periodic_sync.start()
        if self.app.settings.meta_collect and self.app.api is not None:
            self.meta_collect.start()

    async def on_ready(self) -> None:
        log.info("로그인: %s (서버 %d곳)", self.user, len(self.guilds))
        await self.change_presence(activity=discord.Game(name="/질문 · /전적"))

    @tasks.loop(hours=6)
    async def periodic_sync(self) -> None:
        try:
            log.info("동기화: %s", await self.app.sync())
        except Exception:
            log.exception("정기 동기화 실패")
        if pruned := self.usage.prune():
            log.info("오래된 사용 기록 %d건 정리", pruned)

    @tasks.loop(hours=1)
    async def meta_collect(self) -> None:
        from erbot.meta.collector import Frontier
        from erbot.meta.service import collect_once

        s = self.app.settings
        if self._meta_frontier is None:
            self._meta_frontier = Frontier()
        try:
            await collect_once(self.app.api, self.app.conn, max_games=max(50, s.meta_daily_games // 16),
                               daily_games=s.meta_daily_games, keep_patches=s.meta_keep_patches,
                               frontier=self._meta_frontier)
        except Exception:
            log.exception("메타 수집 실패")
        if s.meta_normal_daily_games > 0:   # 랭크 다음에 일반 게임(별도 스키마, 별도 하루 한도)
            await self._collect_normal()

    async def _collect_normal(self) -> None:
        from erbot.common.db import connect_normal
        from erbot.meta.collector import NORMAL, Frontier
        from erbot.meta.service import collect_once

        s = self.app.settings
        try:
            if self._normal_db is None:
                self._normal_db = await asyncio.to_thread(connect_normal, s.graph_db_url)
                self._normal_frontier = Frontier()
            await collect_once(self.app.api, self._normal_db, max_games=max(20, s.meta_normal_daily_games // 16),
                               daily_games=s.meta_normal_daily_games, keep_patches=s.meta_keep_patches,
                               frontier=self._normal_frontier, mode=NORMAL)
        except Exception:
            log.exception("일반 게임 수집 실패")

    @meta_collect.before_loop
    async def _wait_before_collect(self) -> None:
        await self.wait_until_ready()

    async def ask(self, key: Hashable, event: UsageEvent) -> str:
        """에이전트에 묻고 대화 기록과 사용 기록을 남깁니다. 같은 사람이 너무 빨리 연달아 물으면 잠깐 막습니다."""
        start = time.monotonic()
        text = await self._answer(key, event)
        event.ms = round((time.monotonic() - start) * 1000)
        event.answer_chars = len(text)
        event.answer = text
        self.usage.record(event)
        return text

    async def _answer(self, key: Hashable, event: UsageEvent) -> str:
        user_id, question = event.user_id, event.input
        now = time.monotonic()
        if now - self._last_question.get(user_id, 0) < USER_COOLDOWN_SECONDS:
            event.status = "cooldown"
            return "조금만 천천히 물어봐 주세요. 앞 질문을 처리하고 있어요."
        self._last_question[user_id] = now
        if self.app.agent is None:
            event.status = "no_agent"
            return "에이전트가 준비되지 않았어요(CLAUDE_API_KEY 확인 필요)."
        try:
            answer = await self.app.agent.answer(question, self.memory.history(key))
        except Exception:
            log.exception("에이전트 실패")
            event.status = "error"
            return "답을 만드는 중에 문제가 생겼어요. 잠시 뒤 다시 물어봐 주세요."
        log.info("답변 완료 도구=%s 토큰=%d/%d", answer.tools_used, answer.prompt_tokens, answer.completion_tokens)
        event.tools = list(answer.tools_used)
        event.prompt_tokens, event.cached_tokens = answer.prompt_tokens, answer.cached_tokens
        event.completion_tokens = answer.completion_tokens
        if not answer.text:
            event.status = "empty"
        text = answer.text or "답을 만들지 못했어요. 질문을 조금 바꿔 다시 물어봐 주세요."
        self.memory.add(key, question, text)
        return text

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return
        is_dm = message.guild is None
        if not is_dm and (self.user is None or self.user not in message.mentions):
            return
        question = _MENTION.sub("", message.content).strip()
        if not question:
            await message.reply(HELP_TEXT, mention_author=False)
            return
        async with message.channel.typing():
            event = event_from(message, "dm" if is_dm else "mention", question)
            text = await self.ask((message.channel.id, message.author.id), event)
        chunks = split_message(text)
        await message.reply(chunks[0], mention_author=False, suppress_embeds=True)
        for chunk in chunks[1:]:
            await message.channel.send(chunk, suppress_embeds=True)


async def start_bot(app: App, token: str) -> None:
    bot = ErBot(app)
    async with bot:
        await bot.start(token)
