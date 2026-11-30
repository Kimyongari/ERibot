"""디스코드 봇 본체.

- 멘션이나 DM으로 말 걸면 에이전트가 답합니다(이어지는 질문 기억).
- 슬래시 명령은 commands.py.
- 6시간마다 게임 데이터와 패치노트를 동기화합니다.
- 한 시간마다 메타 통계용 랭크 경기를 조금씩 모읍니다(하루 한도까지, API 한도에 걸리면 쉬었다 이어 감).
"""

import logging
import re
import time
from collections.abc import Hashable

import discord
from discord.ext import commands, tasks

from erbot import __version__
from erbot.app import App
from erbot.discord_bot.commands import register_commands
from erbot.discord_bot.feedback import FeedbackBox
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
        self.feedback = FeedbackBox(app.conn)
        self._last_question: dict[int, float] = {}
        self._meta_runner = None     # 메타 수집 순환(모드별 출발점·DB 연결을 실행 사이에 이어 씀, 메모리에만)

    async def setup_hook(self) -> None:
        register_commands(self)
        synced = await self.tree.sync()
        log.info("슬래시 명령 %d개 등록", len(synced))
        self.periodic_sync.start()
        if self.app.settings.meta_collect and self.app.api is not None:
            self.meta_collect.start()

    async def on_ready(self) -> None:
        log.info("로그인: %s (서버 %d곳)", self.user, len(self.guilds))
        await self.change_presence(activity=discord.Game(name=f"/대화 · /전적 | v{__version__}"))

    async def notify_owner(self, text: str) -> bool:
        """봇 주인(디스코드 앱 소유자, 팀이면 팀 소유자)에게 DM. 실패하면 False."""
        try:
            info = await self.application_info()
            owner = info.team.owner if info.team and info.team.owner else info.owner
            await owner.send(text[:1900])
            return True
        except Exception:
            log.exception("개발자 DM 실패")
            return False

    @tasks.loop(hours=6)
    async def periodic_sync(self) -> None:
        try:
            log.info("동기화: %s", await self.app.sync())
        except Exception:
            log.exception("정기 동기화 실패")
        if pruned := self.usage.prune():
            log.info("오래된 사용 기록 %d건 정리", pruned)

    @tasks.loop(minutes=5)
    async def meta_collect(self) -> None:
        """랭크·일반·코발트를 번갈아 한 묶음씩(meta/runner.py). 한도를 채운 모드는 건너뜀."""
        from erbot.meta.collector import COBALT, NORMAL, RANKED
        from erbot.meta.runner import MetaRunner

        s = self.app.settings
        if self._meta_runner is None:
            self._meta_runner = MetaRunner(
                self.app.api, self.app.conn, s.graph_db_url, keep_patches=s.meta_keep_patches,
                daily={RANKED: s.meta_daily_games, NORMAL: s.meta_normal_daily_games,
                       COBALT: s.meta_cobalt_daily_games})
        try:
            await self._meta_runner.step()
        except Exception:
            log.exception("메타 수집 실패")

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
