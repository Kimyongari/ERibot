"""패치노트 수집 파이프라인: 목록 -> 본문 -> 파싱 -> 분류 -> 저장."""

import logging
import sqlite3
from dataclasses import dataclass, field

from erbot.gamedata.repository import GameData
from erbot.patchnotes.classifier import EntityDictionary, classify_block
from erbot.patchnotes.crawler import ArticleRef, PatchNoteCrawler
from erbot.patchnotes.facts import build_facts
from erbot.patchnotes.parser import extract_content, parse_content
from erbot.patchnotes.repository import PatchNoteRepository

log = logging.getLogger(__name__)


@dataclass
class SyncReport:
    checked: int = 0
    saved: int = 0
    skipped: int = 0
    lines: int = 0
    failed: list[str] = field(default_factory=list)
    facts: int | None = None      # 다시 만든 시점 사실 수

    def summary(self) -> str:
        text = f"확인 {self.checked}, 저장 {self.saved}, 변경 없음 {self.skipped}, 변경 줄 {self.lines}"
        if self.facts is not None:
            text += f", 시점 사실 {self.facts}"
        if self.failed:
            text += f", 실패 {len(self.failed)}"
        return text


def build_dictionary(conn: sqlite3.Connection) -> EntityDictionary:
    return EntityDictionary.from_index(GameData(conn).name_index())


def _process(repo: PatchNoteRepository, ref: ArticleRef, html_or_content: str, dictionary: EntityDictionary,
             *, is_content: bool = False) -> int:
    if is_content:
        title, content = ref.title, html_or_content
    else:
        title, content = extract_content(html_or_content)
        title = title or ref.title
    parsed = parse_content(content, title)
    blocks = [classify_block(b, dictionary, title) for b in parsed.blocks]
    return repo.save_article(ref, title, content, blocks)


async def sync_patchnotes(conn: sqlite3.Connection, crawler: PatchNoteCrawler, *,
                          max_articles: int | None = None, full: bool = False) -> SyncReport:
    """새 글이나 수정된 글만 받습니다. full=True면 모두 다시 받습니다."""
    repo = PatchNoteRepository(conn)
    dictionary = build_dictionary(conn)
    known = repo.known_updates()
    report = SyncReport()
    page, total = 1, 1
    limit_hit = False
    while page <= total and not limit_hit:
        refs, total = await crawler.list_page(page)
        page_had_update = False
        for ref in refs:
            if max_articles is not None and report.checked >= max_articles:
                limit_hit = True
                break
            report.checked += 1
            if not full and known.get(ref.article_id) == ref.updated_at:
                report.skipped += 1
                continue
            page_had_update = True
            try:
                html = await crawler.article_html(ref.article_id)
                report.lines += _process(repo, ref, html, dictionary)
                report.saved += 1
                log.info("패치노트 저장: %s", ref.title)
            except Exception as exc:  # 한 글이 실패해도 나머지는 계속
                log.exception("패치노트 처리 실패: %s", ref.title)
                report.failed.append(f"{ref.article_id} {ref.title}: {exc}")
        if limit_hit or (not full and not page_had_update):
            break  # 이 페이지가 전부 이미 저장된 글이면 그 뒤도 저장돼 있음
        page += 1
    if report.saved:
        report.facts = build_facts(conn)
    return report


def reparse_all(conn: sqlite3.Connection) -> SyncReport:
    """저장된 본문으로 다시 파싱·분류합니다(게임 데이터 사전이 바뀌었을 때)."""
    repo = PatchNoteRepository(conn)
    dictionary = build_dictionary(conn)
    report = SyncReport()
    for row in repo.stored_articles():
        report.checked += 1
        # 게시일을 그대로 유지하도록 저장된 게시일을 created_at 자리에 넣습니다.
        ref = ArticleRef(row["article_id"], row["title"], f"{row['published_at']}T12:00:00+09:00",
                         row["updated_at"])
        content = repo.decompress(row["raw_html"])
        report.lines += _process(repo, ref, content, dictionary, is_content=True)
        report.saved += 1
    repo.prune_unused_entities()
    report.facts = build_facts(conn)
    return report
