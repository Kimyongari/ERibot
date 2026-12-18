"""PostgreSQL 연결 도우미(common/db.py)와, SQLite에서 옮기며 문장이 바뀐 저장 경로."""

import asyncio

from erbot.gamedata.constants import SYNC_TABLES
from erbot.gamedata.repository import GameData
from erbot.gamedata.sync import sync_gamedata
from erbot.patchnotes import queries
from erbot.patchnotes.classifier import ClassifiedBlock, ClassifiedLine, EntityRef
from erbot.patchnotes.crawler import ArticleRef
from erbot.patchnotes.repository import PatchNoteRepository


def test_tables_are_created_in_the_connection_schema(conn):
    assert conn.execute("SELECT current_schema()").fetchone()[0] == conn.schema
    tables = conn.execute(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = %s", (conn.schema,)).fetchone()[0]
    assert tables == 24   # gd_ 7, pn_ 6, mt_ 9, bot_ 2(usage, feedback)
    # search_path는 접속 옵션이라 RESET을 해도 DB 기본값(ag_catalog가 맨 앞)으로 돌아가지 않습니다
    conn.execute("RESET search_path")
    assert conn.execute("SELECT current_schema()").fetchone()[0] == conn.schema


def test_row_reads_by_name_and_by_position(conn):
    row = conn.execute("SELECT 1 AS number, 'x' AS letter").fetchone()
    assert (row["number"], row[1], tuple(row)) == (1, "x", (1, "x"))


def test_reconnects_when_the_connection_is_gone(conn):
    conn.conn.close()
    assert conn.execute("SELECT current_schema()").fetchone()[0] == conn.schema


class FakeApi:
    """데이터 테이블 몇 줄만 가진 가짜 ER API."""

    tables = {
        "Character": [{"code": 1, "name": "Jackie", "charArcheType1": "Warrior", "charArcheType2": "None"}],
        "CharacterMastery": [{"code": 1, "weapon1": "Glove", "weapon2": "None", "weapon3": None}],
        "ItemWeapon": [{"code": 100, "itemGrade": "Common", "weaponType": "Glove", "makeMaterial1": 0}],
        # 같은 코드가 다른 테이블에 또 나오면 나중 값으로 덮어씁니다
        "ItemMisc": [{"code": 100, "itemGrade": "Rare"}, {"code": 200, "itemGrade": "Epic", "makeMaterial1": 100}],
        "Season": [{"seasonID": 7, "seasonName": "Season7", "seasonStart": "2026-01-01 12:00:00", "isCurrent": 1}],
    }

    async def data_hash(self) -> dict[str, int]:
        return {name: 3_910_768_461 for name in SYNC_TABLES}   # 32비트 정수를 넘는 해시

    async def data_table(self, name: str) -> list[dict]:
        return self.tables.get(name, [])

    async def l10n(self, language: str) -> dict[str, str]:
        return {"Character/Name/1": "재키", "Item/Name/200": "100% 물", "Item/Name/100": "돌", "Other/Key": "무시"}


def test_gamedata_sync_replaces_tables_and_remembers_hashes(conn):
    first = asyncio.run(sync_gamedata(conn, FakeApi()))
    assert set(first["changed_tables"]) == set(SYNC_TABLES) and first["l10n_changed"]
    gd = GameData(conn)
    assert gd.character_names == {1: "재키"} and gd.character_weapons(1) == ["글러브"]
    assert gd.item_names == {100: "돌", 200: "100% 물"}
    assert [tuple(r) for r in conn.execute("SELECT code, kind, grade, material1 FROM gd_item ORDER BY code")] == [
        (100, "ItemMisc", "Rare", None), (200, "ItemMisc", "Epic", 100)]
    assert gd.current_season()["season_id"] == 7
    assert gd.character_roles == {1: ("Warrior", None)}
    second = asyncio.run(sync_gamedata(conn, FakeApi()))
    assert second == {"changed_tables": [], "l10n_refreshed": False, "l10n_changed": False}
    # 역할군 칸을 나중에 추가한 DB: 하나도 안 채워졌으면 해시가 같아도 Character 표를 다시 받음
    conn.execute("UPDATE gd_character SET role1 = NULL")
    third = asyncio.run(sync_gamedata(conn, FakeApi()))
    assert third["changed_tables"] == ["Character"]
    assert GameData(conn).character_roles == {1: ("Warrior", None)}


def _save(repo: PatchNoteRepository, article_id: int, blocks: list[ClassifiedBlock]) -> int:
    title = "2026.01.01 - 9.9 패치노트"
    return repo.save_article(ArticleRef(article_id, title, "2026-01-01T00:00:00Z", "u"), title, "<p>본문</p>", blocks)


def test_save_article_batches_lines_comments_and_entities(conn):
    repo = PatchNoteRepository(conn)
    item, same_item_with_code = EntityRef("item", "VF 혈액 샘플"), EntityRef("item", "VF 혈액 샘플", 401)
    blocks = [
        ClassifiedBlock([ClassifiedLine(item, "", "공격력 5 → 7", "무기", "")], item, ["첫 코멘트"]),
        ClassifiedBlock([ClassifiedLine(same_item_with_code, "", "쿨다운 100% 적용", "무기", "")],
                        same_item_with_code, ["둘째 코멘트"]),
    ]
    assert _save(repo, 1, blocks) == 2
    entity = repo.resolve("VF 혈액 샘플").entity
    assert (entity["code"], entity["changes"]) == (401, 2)      # 한 대상으로 합쳐지고, 몰랐던 코드는 채워짐
    assert repo.comments_for_articles([1]) == {(1, entity["id"]): "첫 코멘트\n둘째 코멘트"}
    assert repo.stored_articles()[0]["raw_html"] is not None
    assert repo.decompress(repo.stored_articles()[0]["raw_html"]) == "<p>본문</p>"
    # 영문은 대소문자를 가리지 않고 찾습니다(SQLite의 LIKE와 같게). %는 그대로 글자로 저장됩니다
    assert "VF 혈액 샘플" in queries.search_changes(conn, "vf 혈액")
    assert "쿨다운 100% 적용" in queries.search_changes(conn, "100%")

    # 다시 저장하면 예전 줄과 코멘트가 함께 지워지고(ON DELETE CASCADE), 대상 id는 그대로입니다
    assert _save(repo, 1, blocks[:1]) == 1
    assert conn.execute("SELECT COUNT(*) FROM pn_change").fetchone()[0] == 1
    assert repo.comments_for_articles([1]) == {(1, entity["id"]): "첫 코멘트"}


def test_mark_skipped_twice_keeps_one_row(conn):
    repo = PatchNoteRepository(conn)
    repo.mark_skipped(5, "점검 안내", "본문 없음")
    repo.mark_skipped(5, "점검 안내", "본문 없음(다시)")
    assert [tuple(r) for r in conn.execute("SELECT article_id, reason FROM pn_skipped")] == [(5, "본문 없음(다시)")]
