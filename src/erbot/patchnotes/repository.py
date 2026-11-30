"""패치노트 저장과 조회(PostgreSQL)."""

import difflib
import hashlib
import re
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone

from erbot.common.db import Database, Row
from erbot.patchnotes.classifier import ClassifiedBlock, EntityRef
from erbot.patchnotes.crawler import ArticleRef

KST = timezone(timedelta(hours=9))
_VERSION_RE = re.compile(r"(?<![\d.])(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?[a-z]?)(?![\d.])")  # 13.1, 12.5a, 1.43.1
_DATE_RE = re.compile(r"(20\d{2})\.(\d{1,2})\.(\d{1,2})")
ENTITY_PRIORITY = {"character": 0, "item": 1, "trait": 2, "item_skill": 3, "area": 4, "system": 5}


def parse_title(title: str, created_at: str) -> tuple[str | None, str, str]:
    """(버전, 종류, 게시일 YYYY-MM-DD)."""
    version = (m.group(1) if (m := _VERSION_RE.search(title)) else None)
    kind = "hotfix" if "핫픽스" in title else "patch"
    if m := _DATE_RE.search(title):
        published = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    else:
        published = datetime.fromisoformat(created_at).astimezone(KST).date().isoformat()
    return version, kind, published


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


@dataclass
class Resolution:
    entity: Row | None
    skill: str | None = None                 # 스킬 이름으로 찾았을 때 그 스킬
    candidates: list[Row] = field(default_factory=list)


# 아이템 엔티티(e)의 장비 부위: 코드로 먼저, 코드가 없으면 한국어 이름으로 게임 데이터에서 찾음
ITEM_SLOT_SQL = (
    "SELECT CASE WHEN gi.kind = 'ItemWeapon' THEN '무기' WHEN gi.armor_type = 'Chest' THEN '옷'"
    " WHEN gi.armor_type = 'Head' THEN '머리' WHEN gi.armor_type = 'Arm' THEN '팔'"
    " WHEN gi.armor_type = 'Leg' THEN '다리' END AS slot FROM gd_item gi"
    " WHERE gi.code = e.code OR gi.code IN (SELECT substr(l.key, 11)::int FROM gd_l10n l"
    " WHERE l.key LIKE 'Item/Name/%%' AND l.value = e.name AND substr(l.key, 11) ~ '^[0-9]+$')"
    " ORDER BY (gi.code = e.code) DESC LIMIT 1")


class PatchNoteRepository:
    def __init__(self, conn: Database) -> None:
        self.conn = conn

    # --- 저장 ------------------------------------------------------------
    def known_updates(self) -> dict[int, str]:
        return {r["article_id"]: r["updated_at"] for r in self.conn.execute(
            "SELECT article_id, updated_at FROM pn_patch")}

    def known_articles(self) -> dict[int, tuple[str, str]]:
        """article_id -> (본문 해시, 게시일)."""
        return {r["article_id"]: (r["content_hash"], r["published_at"] or "") for r in self.conn.execute(
            "SELECT article_id, content_hash, published_at FROM pn_patch")}

    def skipped_articles(self) -> set[int]:
        return {r["article_id"] for r in self.conn.execute("SELECT article_id FROM pn_skipped")}

    def mark_skipped(self, article_id: int, title: str, reason: str) -> None:
        self.conn.execute(
            "INSERT INTO pn_skipped(article_id, title, reason, skipped_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT(article_id) DO UPDATE SET title = excluded.title, reason = excluded.reason,"
            " skipped_at = excluded.skipped_at",
            (article_id, title, reason[:300], datetime.now(UTC).isoformat(timespec="seconds")))

    @staticmethod
    def content_hash(content_html: str) -> str:
        return hashlib.sha256(content_html.encode()).hexdigest()

    def save_article(self, ref: ArticleRef, title: str, content_html: str,
                     blocks: list[ClassifiedBlock]) -> int:
        version, kind, published = parse_title(title, ref.created_at)
        now = datetime.now(UTC).isoformat(timespec="seconds")
        # 줄마다 DB를 왕복하지 않도록 모아서 보냅니다(글 하나에 줄이 천 개를 넘기도 합니다)
        entities: dict[EntityRef, None] = {}   # 이 글에 나오는 대상(처음 나온 순서)
        for block in blocks:
            entities.update(dict.fromkeys(line.entity for line in block.lines))
            if block.comment_owner and block.comments:
                entities[block.comment_owner] = None
        with self.conn.transaction():
            self.conn.execute("DELETE FROM pn_patch WHERE article_id = %s", (ref.article_id,))
            self.conn.execute(
                "INSERT INTO pn_patch(article_id, version, title, kind, published_at, updated_at, url,"
                " content_hash, raw_html, parsed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (ref.article_id, version, title, kind, published, ref.updated_at, ref.url,
                 self.content_hash(content_html),
                 zlib.compress(content_html.encode()), now),
            )
            entity_ids = self._entity_ids(list(entities))
            changes: list[tuple] = []
            comments: list[tuple] = []
            for block in blocks:
                for line in block.lines:
                    changes.append((ref.article_id, entity_ids[line.entity], line.category, line.section,
                                    line.target, line.text, len(changes) + 1))
                if block.comment_owner and block.comments:
                    comments.append((ref.article_id, entity_ids[block.comment_owner], "\n".join(block.comments)))
            self.conn.executemany(
                "INSERT INTO pn_change(article_id, entity_id, category, section, target, text, seq)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)", changes)
            self.conn.executemany(
                "INSERT INTO pn_comment(article_id, entity_id, text) VALUES (%s, %s, %s)"
                " ON CONFLICT(article_id, entity_id) DO UPDATE"
                " SET text = pn_comment.text || chr(10) || excluded.text", comments)
        return len(changes)

    def _entity_ids(self, entities: list[EntityRef]) -> dict[EntityRef, int]:
        """대상마다 id를 받아 옵니다. 처음 보는 대상은 만들고, 코드를 몰랐던 대상은 코드를 채웁니다."""
        rows = self.conn.executemany(
            "INSERT INTO pn_entity(type, name, code) VALUES (%s, %s, %s)"
            " ON CONFLICT(type, name) DO UPDATE SET code = COALESCE(pn_entity.code, excluded.code)"
            " RETURNING id",
            [(e.type, e.name, e.code) for e in entities], returning=True)
        return {entity: row["id"] for entity, row in zip(entities, rows, strict=True)}

    def stored_articles(self) -> list[Row]:
        return self.conn.execute(
            "SELECT article_id, title, published_at, updated_at, url, raw_html FROM pn_patch"
            " ORDER BY article_id").fetchall()

    def prune_unused_entities(self) -> None:
        self.conn.execute(
            "DELETE FROM pn_entity WHERE id NOT IN (SELECT entity_id FROM pn_change)"
            " AND id NOT IN (SELECT entity_id FROM pn_comment)")

    @staticmethod
    def decompress(raw: bytes) -> str:
        return zlib.decompress(raw).decode()

    # --- 패치 ------------------------------------------------------------
    def latest_patches(self, limit: int = 10, include_hotfix: bool = True) -> list[Row]:
        where = "" if include_hotfix else "WHERE p.kind = 'patch'"
        return self.conn.execute(
            f"SELECT p.*, (SELECT COUNT(*) FROM pn_change c WHERE c.article_id = p.article_id) AS changes"
            f" FROM pn_patch p {where} ORDER BY p.published_at DESC, p.article_id DESC LIMIT %s",
            (limit,),
        ).fetchall()

    def latest_base_version(self) -> str | None:
        """가장 최근 본 패치 버전(핫픽스 제외, 예: 13.2b가 최신이어도 13.2)."""
        row = self.conn.execute(
            "SELECT version FROM pn_patch WHERE kind = 'patch' AND version ~ '^[0-9]+[.][0-9]+$'"
            " ORDER BY published_at DESC, article_id DESC LIMIT 1").fetchone()
        return row["version"] if row else None

    def articles_for(self, version: str) -> list[Row]:
        """버전(13.1), 'latest', 또는 제목 일부로 글을 찾습니다."""
        if version.strip().lower() in ("latest", "최신", "이번", ""):
            # '이번 패치' = 최신 본 패치 + 그 뒤의 핫픽스(13.2, 13.2a, 13.2b). 핫픽스만 보면 본 패치 변경을 놓침
            base = self.latest_base_version()
            if not base:
                return []
            return self.conn.execute(
                "SELECT * FROM pn_patch WHERE version ~ %s ORDER BY published_at, article_id",
                (f"^{re.escape(base)}[a-z]?$",)).fetchall()
        rows = self.conn.execute(
            "SELECT * FROM pn_patch WHERE version = %s ORDER BY article_id", (version.strip(),)).fetchall()
        if rows:
            return rows
        return self.conn.execute(
            "SELECT * FROM pn_patch WHERE title ILIKE %s ORDER BY published_at DESC, article_id LIMIT 3",
            (f"%{version.strip()}%",)).fetchall()

    def changes_for_articles(self, article_ids: list[int], entity_type: str | None = None) -> list[Row]:
        params: list = [list(article_ids)]
        type_filter = ""
        if entity_type:
            type_filter = " AND e.type = %s"
            params.append(entity_type)
        return self.conn.execute(
            f"SELECT c.*, e.type AS entity_type, e.name AS entity_name FROM pn_change c"
            f" JOIN pn_entity e ON e.id = c.entity_id WHERE c.article_id = ANY(%s){type_filter}"
            f" ORDER BY c.article_id, c.seq", params).fetchall()

    def comments_for_articles(self, article_ids: list[int]) -> dict[tuple[int, int], str]:
        rows = self.conn.execute(
            "SELECT article_id, entity_id, text FROM pn_comment WHERE article_id = ANY(%s)", (list(article_ids),))
        return {(r["article_id"], r["entity_id"]): r["text"] for r in rows}

    # --- 엔티티 ----------------------------------------------------------
    def entities(self, entity_type: str | None = None) -> list[Row]:
        sql = ("SELECT e.*, COUNT(c.id) AS changes FROM pn_entity e LEFT JOIN pn_change c ON c.entity_id = e.id"
               " {where} GROUP BY e.id ORDER BY e.id")
        if entity_type:
            return self.conn.execute(sql.format(where="WHERE e.type = %s"), (entity_type,)).fetchall()
        return self.conn.execute(sql.format(where="")).fetchall()

    def resolve(self, query: str, entity_type: str | None = None,
                skill_owner: dict[str, str] | None = None) -> Resolution:
        """이름을 엔티티로 바꿉니다. 정확히 일치 > 스킬 이름 > 부분 일치 > 비슷한 이름(후보만)."""
        q = _norm(query)
        rows = [r for r in self.entities(entity_type) if r["changes"] > 0]
        if not q or not rows:
            return Resolution(None)

        def best(cands: list[Row]) -> Row:
            return sorted(cands, key=lambda r: (ENTITY_PRIORITY.get(r["type"], 9), -r["changes"]))[0]

        exact = [r for r in rows if _norm(r["name"]) == q]
        if exact:
            return Resolution(best(exact))
        if skill_owner and entity_type in (None, "character"):
            for skill, owner in skill_owner.items():
                if _norm(skill) == q:
                    owner_rows = [r for r in rows if r["type"] == "character" and r["name"] == owner]
                    if owner_rows:
                        return Resolution(owner_rows[0], skill=skill)
        partial = [r for r in rows if q in _norm(r["name"])]
        if len(partial) == 1:
            return Resolution(partial[0])
        if partial:
            return Resolution(None, candidates=sorted(partial, key=lambda r: -r["changes"])[:8])
        names = {_norm(r["name"]): r for r in rows}
        close = difflib.get_close_matches(q, list(names), n=6, cutoff=0.5)
        return Resolution(None, candidates=[names[c] for c in close])

    def entity_history(self, entity_id: int, limit_patches: int = 6, version: str | None = None,
                       target_filter: str | None = None) -> list[tuple[Row, list[Row], str | None]]:
        params: list = [entity_id]
        extra = ""
        if version:
            extra += " AND p.version = %s"
            params.append(version)
        if target_filter:
            extra += " AND (c.target ILIKE %s OR c.text ILIKE %s)"
            params += [f"%{target_filter}%", f"%{target_filter}%"]
        rows = self.conn.execute(
            "SELECT c.*, p.version, p.title, p.kind, p.published_at, p.url FROM pn_change c"
            " JOIN pn_patch p ON p.article_id = c.article_id"
            f" WHERE c.entity_id = %s{extra} ORDER BY p.published_at DESC, p.article_id DESC, c.seq",
            params).fetchall()
        # limit_patches는 '버전' 수입니다. 13.0처럼 한 버전이 여러 글(Part.2 실험체, Part.3 럼블 아웃)이면
        # 글 단위로 세다가 같은 버전의 다른 글이 잘리지 않도록, 버전이 바뀔 때만 셉니다.
        grouped: dict[int, list[Row]] = {}
        versions: list[str] = []
        for r in rows:
            key = r["version"] or f"article:{r['article_id']}"
            if key not in versions:
                if len(versions) >= limit_patches:
                    break
                versions.append(key)
            grouped.setdefault(r["article_id"], []).append(r)
        comments = self.comments_for_articles(list(grouped)) if grouped else {}
        return [(changes[0], changes, comments.get((aid, entity_id))) for aid, changes in grouped.items()]

    def entity_patch_count(self, entity_id: int) -> int:
        return self.conn.execute(
            "SELECT COUNT(DISTINCT article_id) FROM pn_change WHERE entity_id = %s", (entity_id,)).fetchone()[0]

    def search(self, keyword: str, entity_type: str | None = None, version: str | None = None,
               limit: int = 30, slot: str | None = None) -> list[Row]:
        """slot: 무기/옷/머리/팔/다리. 아이템 부위는 게임 데이터(gd_item)에서 코드로,
        코드가 없으면 이름으로 찾습니다."""
        like = f"%{keyword.strip()}%"
        params: list = [like] * 5
        extra = ""
        if entity_type:
            extra += " AND e.type = %s"
            params.append(entity_type)
        if version:
            extra += " AND p.version = %s"
            params.append(version)
        if slot:
            extra += " AND it.slot = %s"
            params.append(slot)
        params.append(limit)
        return self.conn.execute(
            "SELECT c.*, e.type AS entity_type, e.name AS entity_name, p.version, p.title, p.published_at,"
            " it.slot AS item_slot"
            " FROM pn_change c JOIN pn_entity e ON e.id = c.entity_id JOIN pn_patch p ON p.article_id = c.article_id"
            f" LEFT JOIN LATERAL ({ITEM_SLOT_SQL}) it ON e.type = 'item'"
            f" WHERE (c.text ILIKE %s OR c.target ILIKE %s OR e.name ILIKE %s"
            f" OR c.category ILIKE %s OR c.section ILIKE %s){extra}"
            " ORDER BY p.published_at DESC, c.seq, c.id LIMIT %s", params).fetchall()

    def item_slot(self, code: int | None, name: str) -> str | None:
        sql = ITEM_SLOT_SQL.replace("e.code", "%s").replace("e.name", "%s")   # 자리: 코드, 이름, 코드
        row = self.conn.execute(f"SELECT slot FROM ({sql}) x", (code, name, code)).fetchone()
        return row[0] if row else None

    def entity_names(self, entity_type: str | None, prefix: str, limit: int = 25) -> list[str]:
        sql = "SELECT e.name FROM pn_entity e JOIN pn_change c ON c.entity_id = e.id WHERE e.name ILIKE %s"
        params: list = [f"%{prefix}%"]
        if entity_type:
            sql += " AND e.type = %s"
            params.append(entity_type)
        sql += " GROUP BY e.id ORDER BY COUNT(c.id) DESC, e.id LIMIT %s"
        params.append(limit)
        return [r["name"] for r in self.conn.execute(sql, params)]

    def counts(self) -> dict[str, int]:
        out = {"patches": self.conn.execute("SELECT COUNT(*) FROM pn_patch").fetchone()[0],
               "changes": self.conn.execute("SELECT COUNT(*) FROM pn_change").fetchone()[0]}
        for r in self.conn.execute("SELECT type, COUNT(*) AS n FROM pn_entity GROUP BY type"):
            out[f"entities_{r['type']}"] = r["n"]
        return out
