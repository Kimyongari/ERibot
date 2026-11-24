"""SQLite 연결과 스키마.

테이블 접두사로 기능을 나눕니다.
- gd_: 게임 데이터(ER Open API의 데이터 테이블과 한국어 이름)
- pn_: 패치노트(글, 엔티티, 변경 줄, 개발자 코멘트)
"""

import sqlite3
from pathlib import Path

SCHEMA = """
-- 게임 데이터 ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS gd_table_hash (
    name       TEXT PRIMARY KEY,
    hash       INTEGER NOT NULL,
    synced_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gd_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
-- 언어 파일 중 필요한 키만 (Character/Name/1 -> 재키)
CREATE TABLE IF NOT EXISTS gd_l10n (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gd_character (
    code          INTEGER PRIMARY KEY,
    name_en       TEXT,
    weapon_codes  TEXT NOT NULL DEFAULT '[]'   -- JSON, 숙련 코드 목록
);
CREATE TABLE IF NOT EXISTS gd_item (
    code         INTEGER PRIMARY KEY,
    kind         TEXT NOT NULL,                -- ItemWeapon, ItemArmor ...
    grade        TEXT,
    weapon_type  TEXT,
    material1    INTEGER,                      -- 조합 재료 코드(없으면 0/NULL)
    material2    INTEGER
);
CREATE TABLE IF NOT EXISTS gd_trait (
    code        INTEGER PRIMARY KEY,
    trait_group TEXT
);
CREATE TABLE IF NOT EXISTS gd_season (
    season_id   INTEGER PRIMARY KEY,
    name        TEXT,
    start_at    TEXT,
    end_at      TEXT,
    is_current  INTEGER NOT NULL DEFAULT 0
);

-- 패치노트 --------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pn_patch (
    article_id    INTEGER PRIMARY KEY,         -- 공식 사이트 글 번호
    version       TEXT,                        -- 13.1, 12.5a ...
    title         TEXT NOT NULL,
    kind          TEXT NOT NULL,               -- patch / hotfix
    published_at  TEXT,                        -- YYYY-MM-DD
    updated_at    TEXT,
    url           TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    raw_html      BLOB,                        -- 본문 HTML(zlib). 파서 개선 시 재수집 없이 다시 파싱
    parsed_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS pn_patch_version ON pn_patch(version);

-- 실험체, 아이템, 특성 등 변경 대상. 대상마다 한 행
CREATE TABLE IF NOT EXISTS pn_entity (
    id    INTEGER PRIMARY KEY,
    type  TEXT NOT NULL,                       -- character / item / trait / item_skill / area / system
    name  TEXT NOT NULL,
    code  INTEGER,                             -- 게임 데이터 코드(알 때만)
    UNIQUE(type, name)
);

-- 변경 줄. 패치노트 한 줄 = 한 행
CREATE TABLE IF NOT EXISTS pn_change (
    id          INTEGER PRIMARY KEY,
    article_id  INTEGER NOT NULL REFERENCES pn_patch(article_id) ON DELETE CASCADE,
    entity_id   INTEGER NOT NULL REFERENCES pn_entity(id),
    category    TEXT NOT NULL,                 -- 실험체, 무기, 방어구, 특성, 코발트 프로토콜 ...
    section     TEXT NOT NULL DEFAULT '',
    target      TEXT NOT NULL DEFAULT '',      -- 스킬명, 아이템 효과명 등 세부 대상
    text        TEXT NOT NULL,
    seq         INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS pn_change_entity ON pn_change(entity_id);
CREATE INDEX IF NOT EXISTS pn_change_article ON pn_change(article_id);

-- 시점 사실: "속성 이전값 → 새값" 줄을 (대상, 속성, 값, 유효 구간)으로 정리한 것. facts.build_facts가 만듭니다.
-- patch_seq는 게시 순서(1부터). valid_to_seq는 같은 속성이 다음에 바뀐 패치(없으면 지금까지 유효).
CREATE TABLE IF NOT EXISTS pn_fact (
    id            INTEGER PRIMARY KEY,
    change_id     INTEGER NOT NULL REFERENCES pn_change(id) ON DELETE CASCADE,
    entity_id     INTEGER NOT NULL REFERENCES pn_entity(id),
    article_id    INTEGER NOT NULL,
    patch_seq     INTEGER NOT NULL,
    mode          TEXT NOT NULL DEFAULT '',    -- '' = 일반 대전, 그 밖에는 모드 이름
    target        TEXT NOT NULL DEFAULT '',
    attribute     TEXT NOT NULL,
    fact_key      TEXT NOT NULL,               -- 같은 속성을 묶는 키
    before        TEXT NOT NULL,
    after         TEXT NOT NULL,
    direction     TEXT NOT NULL,               -- buff / nerf / change
    valid_to_seq  INTEGER,
    reverted      INTEGER NOT NULL DEFAULT 0   -- 예전 값으로 되돌린 변경
);
CREATE INDEX IF NOT EXISTS pn_fact_entity ON pn_fact(entity_id, fact_key, patch_seq);
CREATE INDEX IF NOT EXISTS pn_fact_change ON pn_fact(change_id);

-- 본문을 찾지 못한 글(점검 안내 등). 다음 동기화에서 다시 받지 않도록 기록합니다(--full이면 다시 시도)
CREATE TABLE IF NOT EXISTS pn_skipped (
    article_id  INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    reason      TEXT NOT NULL,
    skipped_at  TEXT NOT NULL
);

-- 개발자 코멘트(변경 의도)
CREATE TABLE IF NOT EXISTS pn_comment (
    article_id  INTEGER NOT NULL REFERENCES pn_patch(article_id) ON DELETE CASCADE,
    entity_id   INTEGER NOT NULL REFERENCES pn_entity(id),
    text        TEXT NOT NULL,
    PRIMARY KEY (article_id, entity_id)
);
"""


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """예전 DB에 새 열을 더합니다. 열이 새로 생기면 그 테이블을 다시 받도록 해시를 지웁니다."""
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(gd_item)")}
    if "material1" not in columns:
        with conn:
            conn.execute("ALTER TABLE gd_item ADD COLUMN material1 INTEGER")
            conn.execute("ALTER TABLE gd_item ADD COLUMN material2 INTEGER")
            conn.execute("DELETE FROM gd_table_hash WHERE name LIKE 'Item%'")
