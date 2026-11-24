"""패치노트 수집 파이프라인: 목록 -> 본문 -> 파싱 -> 분류 -> 저장."""

import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from erbot.gamedata.repository import GameData
from erbot.patchnotes.classifier import EntityDictionary, classify_block
from erbot.patchnotes.crawler import ArticleRef, PatchNoteCrawler
from erbot.patchnotes.facts import build_facts
from erbot.patchnotes.parser import extract_content, parse_content
from erbot.patchnotes.repository import PatchNoteRepository

log = logging.getLogger(__name__)
RECHECK_DAYS = 14   # 게시 후 이 기간 안의 글은 수정됐는지 본문 해시로 다시 확인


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


def _process(repo: PatchNoteRepository, ref: ArticleRef, title: str, content: str,
             dictionary: EntityDictionary) -> int:
    parsed = parse_content(content, title)
    blocks = [classify_block(b, dictionary, title) for b in parsed.blocks]
    return repo.save_article(ref, title, content, blocks)


def _recent(published_at: str, days: int) -> bool:
    try:
        return date.fromisoformat(published_at) >= date.today() - timedelta(days=days)
    except ValueError:
        return True


async def sync_patchnotes(conn: sqlite3.Connection, crawler: PatchNoteCrawler, *,
                          max_articles: int | None = None, full: bool = False) -> SyncReport:
    """새 글을 받고, 최근 글은 본문 해시로 수정 여부를 확인합니다. full=True면 모두 다시 받습니다.

    사이트의 updated_at은 글을 열어 볼 때마다 바뀌어서 수정 판단에 쓸 수 없습니다.
    그래서 이미 저장한 글은 게시 후 RECHECK_DAYS일 이내일 때만 본문을 다시 받아 해시를 비교하고,
    그보다 오래된 글과 본문이 없는 글(점검 안내 등)은 건너뜁니다.
    """
    repo = PatchNoteRepository(conn)
    dictionary = build_dictionary(conn)
    known = repo.known_articles()
    skipped_ids = set() if full else repo.skipped_articles()
    report = SyncReport()
    page, total = 1, 1
    limit_hit = False
    while page <= total and not limit_hit:
        refs, total = await crawler.list_page(page)
        page_had_new = False
        for ref in refs:
            if max_articles is not None and report.checked >= max_articles:
                limit_hit = True
                break
            report.checked += 1
            stored = known.get(ref.article_id)
            if ref.article_id in skipped_ids or (stored and not full and not _recent(stored[1], RECHECK_DAYS)):
                report.skipped += 1
                continue
            page_had_new = page_had_new or stored is None
            try:
                title, content = extract_content(await crawler.article_html(ref.article_id))
                title = title or ref.title
                if stored and not full and repo.content_hash(content) == stored[0]:
                    report.skipped += 1          # 최근 글이지만 본문이 그대로
                    continue
                report.lines += _process(repo, ref, title, content, dictionary)
                report.saved += 1
                log.info("패치노트 저장: %s", ref.title)
            except ValueError as exc:            # 본문 구조가 없는 글: 기록해 두고 다음부터 건너뜀
                repo.mark_skipped(ref.article_id, ref.title, str(exc))
                report.failed.append(f"{ref.article_id} {ref.title}: {exc}")
                log.info("본문 없는 글 건너뜀: %s", ref.title)
            except Exception as exc:  # 네트워크 오류 등: 다음 동기화에서 다시 시도
                log.exception("패치노트 처리 실패: %s", ref.title)
                report.failed.append(f"{ref.article_id} {ref.title}: {exc}")
        if limit_hit or (not full and not page_had_new):
            break  # 이 페이지에 새 글이 없으면 그 뒤 페이지도 이미 받은 글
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
        report.lines += _process(repo, ref, row["title"], content, dictionary)
        report.saved += 1
    repo.prune_unused_entities()
    report.facts = build_facts(conn)
    return report
