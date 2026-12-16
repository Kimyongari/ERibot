"""구성 요소 조립: 설정, DB, ER API, 에이전트(MCP 허브 + LLM), 전적 서비스.

CLI와 디스코드 봇이 같은 조립 코드를 씁니다.
"""

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from erbot.agent.agent import Agent
from erbot.agent.llm import make_client
from erbot.agent.mcp_hub import McpHub
from erbot.agent.names import NameResolver
from erbot.common.db import Database, DatabaseUnavailable, connect
from erbot.common.er_api import ErApiClient
from erbot.common.ratelimit import FileRateLimiter
from erbot.config import Settings, get_settings, require
from erbot.gamedata.repository import GameData
from erbot.gamedata.sync import sync_gamedata
from erbot.graph.embeddings import Embedder
from erbot.graph.loader import build_graph, needs_rebuild
from erbot.graph.store import GraphStore, GraphUnavailable
from erbot.patchnotes.crawler import PatchNoteCrawler
from erbot.patchnotes.service import reparse_all, sync_patchnotes
from erbot.records.service import RecordsService

log = logging.getLogger(__name__)


def latest_patch_label(conn: Database) -> str | None:
    """에이전트 프롬프트의 '저장된 최신 패치'. 핫픽스가 최신이어도 본 패치를 기준으로 핫픽스를 함께 적습니다
    ('13.2b가 최신이니 이번 패치는 13.2b'로 오해해 13.2 본 패치 변경을 '없다'고 하던 문제, 평가에서 발견)."""
    base = conn.execute("SELECT version, published_at FROM pn_patch WHERE kind = 'patch'"
                        " AND version ~ '^[0-9]+[.][0-9]+$' ORDER BY published_at DESC, article_id DESC LIMIT 1"
                        ).fetchone()
    if not base:
        return None
    fixes = [r[0] for r in conn.execute(
        "SELECT DISTINCT version FROM pn_patch WHERE version ~ %s AND version <> %s ORDER BY version",
        (f"^{re.escape(base['version'])}[a-z]$", base["version"])).fetchall()]
    hot = f", 핫픽스 {'·'.join(fixes)} 포함" if fixes else ""
    return f"{base['version']} 패치 ({base['published_at']}{hot}, 저장된 최신)"


@dataclass
class App:
    settings: Settings
    conn: Database
    api: ErApiClient | None
    records: RecordsService | None
    agent: Agent | None

    async def sync(self, *, full: bool = False, max_articles: int | None = None) -> str:
        """게임 데이터(이름 사전) -> 패치노트 순서로 동기화합니다."""
        notes = []
        gamedata_changed = False
        if self.api:
            result = await sync_gamedata(self.conn, self.api)
            # 이름이 실제로 바뀌었을 때만 재분류 (언어 파일은 하루마다 다시 받지만 대부분 그대로)
            gamedata_changed = bool(result["changed_tables"]) or result["l10n_changed"]
            notes.append(f"게임 데이터: 바뀐 테이블 {len(result['changed_tables'])}개")
        crawler = PatchNoteCrawler()
        try:
            report = await sync_patchnotes(self.conn, crawler, max_articles=max_articles, full=full)
        finally:
            await crawler.aclose()
        notes.append(f"패치노트: {report.summary()}")
        if gamedata_changed and report.saved < report.checked:
            # 이름 사전이 바뀌었으면 이미 저장된 글도 다시 분류
            notes.append(f"재분류: {(await asyncio.to_thread(reparse_all, self.conn)).summary()}")
        notes.append(await self.rebuild_graph(force=gamedata_changed))
        return " / ".join(notes)

    async def rebuild_graph(self, *, force: bool = False) -> str:
        """패치노트가 바뀌었으면 지식그래프와 임베딩을 다시 만듭니다. DB에 붙지 못하면 건너뜁니다.
        DB 작업이 수십 초 걸려 디스코드 연결(heartbeat)이 막히지 않도록 별도 스레드에서 돌립니다."""

        def work() -> str:
            store = GraphStore(self.settings.graph_db_url)
            try:
                if not force and not needs_rebuild(self.conn, store):
                    return "그래프: 최신"
                embedder = (Embedder(self.settings.openrouter_key, self.settings.embedding_model)
                            if self.settings.openrouter_key else None)
                return f"그래프: {asyncio.run(build_graph(self.conn, store, embedder)).summary()}"
            except GraphUnavailable as exc:
                log.warning("그래프 DB 연결 실패: %s", exc)
                return "그래프: DB 연결 실패(건너뜀)"
            finally:
                store.close()

        return await asyncio.to_thread(work)


@asynccontextmanager
async def open_app(*, with_agent: bool = True) -> AsyncIterator[App]:
    settings = get_settings()
    try:
        conn = connect(settings.graph_db_url)
    except DatabaseUnavailable as exc:
        reason = f"\n{str(exc.__cause__).strip()}" if exc.__cause__ else ""
        raise SystemExit(f"{exc}\nPostgreSQL이 떠 있는지, .env의 GRAPH_DB_URL(로컬은 GRAPH_DB_PASSWORD)이 맞는지"
                         f" 확인하세요.{reason}") from exc
    async with AsyncExitStack() as stack:
        api = None
        if settings.er_api_key:
            api = ErApiClient(settings.er_api_key, FileRateLimiter(settings.rate_limit_file))
            stack.push_async_callback(api.aclose)
        records = RecordsService(api, conn) if api else None
        agent = None
        if with_agent:
            llm = make_client(require(settings.claude_api_key, "CLAUDE_API_KEY"))
            hub = await stack.enter_async_context(McpHub())
            agent = Agent(llm, settings.claude_model, hub, latest_patch=lambda: latest_patch_label(conn),
                          effort=settings.claude_effort,
                          question_hint=NameResolver(conn, llm, settings.claude_model, api).hint,
                          game_facts=lambda: GameData(conn).roster_sentence())
        try:
            yield App(settings, conn, api, records, agent)
        finally:
            conn.close()
