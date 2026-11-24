import pytest

from erbot.patchnotes import queries
from erbot.patchnotes.classifier import classify_block
from erbot.patchnotes.crawler import ArticleRef
from erbot.patchnotes.parser import extract_content, parse_content
from erbot.patchnotes.repository import PatchNoteRepository, parse_title


@pytest.mark.parametrize(
    ("title", "version", "kind", "date"),
    [
        ("2026.11.19 - 13.1 패치노트", "13.1", "patch", "2026-11-19"),
        ("13.0b 핫픽스", "13.0b", "hotfix", "2026-11-13"),
        ("[수정] 12.5a 핫픽스", "12.5a", "hotfix", "2026-11-13"),
        ("13.0 패치노트 Part.2 - 실험체 및 아이템 (2026.11.12)", "13.0", "patch", "2026-11-12"),
        ("2025.03.27 - 1.43.1 패치노트", "1.43.1", "patch", "2025-03-27"),
        ("1.43.1a 핫픽스", "1.43.1a", "hotfix", "2026-11-13"),
    ],
)
def test_parse_title(title, version, kind, date):
    assert parse_title(title, "2026-11-12T23:00:00.000000Z") == (version, kind, date)


@pytest.fixture
def repo(conn, sample_html, dictionary):
    title, content = extract_content(sample_html)
    blocks = [classify_block(b, dictionary) for b in parse_content(content, title).blocks]
    repository = PatchNoteRepository(conn)
    repository.save_article(ArticleRef(1, title, "2026-01-01T00:00:00Z", "u1"), title, content, blocks)
    return repository


def test_history_groups_by_patch_and_includes_comment(repo):
    resolution = repo.resolve("테스트맨")
    assert resolution.entity["type"] == "character"
    history = repo.entity_history(resolution.entity["id"])
    patch, rows, comment = history[0]
    assert patch["version"] == "9.9"
    assert len(rows) == 3  # 스킬 2줄 + 코발트 보정 1줄
    assert comment.startswith("테스트맨의 교전 능력")


def test_resave_replaces_previous_lines(repo, conn, sample_html, dictionary):
    title, content = extract_content(sample_html)
    blocks = [classify_block(b, dictionary) for b in parse_content(content, title).blocks]
    repo.save_article(ArticleRef(1, title, "2026-01-01T00:00:00Z", "u2"), title, content, blocks)
    assert conn.execute("SELECT COUNT(*) FROM pn_patch").fetchone()[0] == 1
    assert repo.known_updates() == {1: "u2"}


def test_resolve_by_skill_name_and_partial_name(repo):
    by_skill = repo.resolve("시험 타격", skill_owner={"시험 타격": "테스트맨"})
    assert by_skill.entity["name"] == "테스트맨" and by_skill.skill == "시험 타격"
    assert repo.resolve("팔찌").entity["name"] == "시험의 팔찌"
    assert repo.resolve("없는이름").entity is None


def test_latest_version_and_search(repo, conn):
    assert [a["version"] for a in repo.articles_for("latest")] == ["9.9"]
    text = queries.search_changes(conn, "쿨다운")
    assert "테스트맨" in text and "8초 → 7초" in text


class FakeCrawler:
    """목록 1쪽짜리 가짜 사이트. updated_at은 실제 사이트처럼 매번 바뀝니다."""

    def __init__(self, pages: dict[int, str]) -> None:
        self.pages = pages
        self.fetched: list[int] = []
        self.calls = 0

    async def list_page(self, page: int):
        self.calls += 1
        refs = [ArticleRef(aid, f"글 {aid}", "2026-01-01T00:00:00Z", f"u{self.calls}") for aid in self.pages]
        return refs, 1

    async def article_html(self, article_id: int) -> str:
        self.fetched.append(article_id)
        return self.pages[article_id]


def test_sync_ignores_changing_updated_at_and_remembers_bodyless(conn, sample_html):
    import asyncio

    from erbot.patchnotes.service import sync_patchnotes

    crawler = FakeCrawler({1: sample_html, 2: "<html><body>점검 안내</body></html>"})
    first = asyncio.run(sync_patchnotes(conn, crawler))
    assert (first.saved, len(first.failed)) == (1, 1)
    crawler.fetched.clear()
    second = asyncio.run(sync_patchnotes(conn, crawler))
    # 1번은 오래된 글(2026-01-01 게시로 저장)이라 본문을 다시 받지 않고, 2번은 본문 없는 글로 기억해 건너뜀
    assert crawler.fetched == [] and second.saved == 0 and second.skipped == 2


def test_history_counts_versions_not_articles(conn, sample_html, dictionary):
    """한 버전이 여러 글로 나뉘어도(Part.2, Part.3) limit_patches=1이면 그 버전의 글을 모두 보여 줍니다."""
    title, content = extract_content(sample_html)
    blocks = [classify_block(b, dictionary) for b in parse_content(content, title).blocks]
    repo = PatchNoteRepository(conn)
    for aid in (1, 2):   # 같은 제목(같은 버전) 글 두 편
        repo.save_article(ArticleRef(aid, title, "2026-01-01T00:00:00Z", "u"), title, content, blocks)
    entity = repo.resolve("테스트맨").entity
    assert len(repo.entity_history(entity["id"], limit_patches=1)) == 2
