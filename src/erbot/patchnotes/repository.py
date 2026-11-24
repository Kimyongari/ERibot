"""패치노트 저장과 조회(SQLite)."""

import difflib
import hashlib
import re
import sqlite3
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone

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
    entity: sqlite3.Row | None
    skill: str | None = None                 # 스킬 이름으로 찾았을 때 그 스킬
    candidates: list[sqlite3.Row] = field(default_factory=list)


class PatchNoteRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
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
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO pn_skipped(article_id, title, reason, skipped_at) VALUES (?, ?, ?, ?)",
                (article_id, title, reason[:300], datetime.now(UTC).isoformat(timespec="seconds")))

    @staticmethod
    def content_hash(content_html: str) -> str:
        return hashlib.sha256(content_html.encode()).hexdigest()

    def save_article(self, ref: ArticleRef, title: str, content_html: str,
                     blocks: list[ClassifiedBlock]) -> int:
        version, kind, published = parse_title(title, ref.created_at)
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with self.conn:
            self.conn.execute("DELETE FROM pn_patch WHERE article_id = ?", (ref.article_id,))
            self.conn.execute(
                "INSERT INTO pn_patch(article_id, version, title, kind, published_at, updated_at, url,"
                " content_hash, raw_html, parsed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ref.article_id, version, title, kind, published, ref.updated_at, ref.url,
                 self.content_hash(content_html),
                 zlib.compress(content_html.encode()), now),
            )
            seq = 0
            for block in blocks:
                for line in block.lines:
                    seq += 1
                    self.conn.execute(
                        "INSERT INTO pn_change(article_id, entity_id, category, section, target, text, seq)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (ref.article_id, self._entity_id(line.entity), line.category, line.section,
                         line.target, line.text, seq),
                    )
                if block.comment_owner and block.comments:
                    self.conn.execute(
                        "INSERT INTO pn_comment(article_id, entity_id, text) VALUES (?, ?, ?)"
                        " ON CONFLICT(article_id, entity_id) DO UPDATE SET text = text || char(10) || excluded.text",
                        (ref.article_id, self._entity_id(block.comment_owner), "\n".join(block.comments)),
                    )
        return seq

    def _entity_id(self, entity: EntityRef) -> int:
        row = self.conn.execute(
            "INSERT INTO pn_entity(type, name, code) VALUES (?, ?, ?)"
            " ON CONFLICT(type, name) DO UPDATE SET code = COALESCE(pn_entity.code, excluded.code)"
            " RETURNING id",
            (entity.type, entity.name, entity.code),
        ).fetchone()
        return row["id"]

    def stored_articles(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT article_id, title, published_at, updated_at, url, raw_html FROM pn_patch").fetchall()

    def prune_unused_entities(self) -> None:
        with self.conn:
            self.conn.execute(
                "DELETE FROM pn_entity WHERE id NOT IN (SELECT entity_id FROM pn_change)"
                " AND id NOT IN (SELECT entity_id FROM pn_comment)")

    @staticmethod
    def decompress(raw: bytes) -> str:
        return zlib.decompress(raw).decode()

    # --- 패치 ------------------------------------------------------------
    def latest_patches(self, limit: int = 10, include_hotfix: bool = True) -> list[sqlite3.Row]:
        where = "" if include_hotfix else "WHERE p.kind = 'patch'"
        return self.conn.execute(
            f"SELECT p.*, (SELECT COUNT(*) FROM pn_change c WHERE c.article_id = p.article_id) AS changes"
            f" FROM pn_patch p {where} ORDER BY p.published_at DESC, p.article_id DESC LIMIT ?",
            (limit,),
        ).fetchall()

    def articles_for(self, version: str) -> list[sqlite3.Row]:
        """버전(13.1), 'latest', 또는 제목 일부로 글을 찾습니다."""
        if version.strip().lower() in ("latest", "최신", ""):
            latest = self.conn.execute(
                "SELECT version FROM pn_patch WHERE version IS NOT NULL"
                " ORDER BY published_at DESC, article_id DESC LIMIT 1").fetchone()
            if not latest:
                return []
            version = latest["version"]
        rows = self.conn.execute(
            "SELECT * FROM pn_patch WHERE version = ? ORDER BY article_id", (version.strip(),)).fetchall()
        if rows:
            return rows
        return self.conn.execute(
            "SELECT * FROM pn_patch WHERE title LIKE ? ORDER BY published_at DESC LIMIT 3",
            (f"%{version.strip()}%",)).fetchall()

    def changes_for_articles(self, article_ids: list[int], entity_type: str | None = None) -> list[sqlite3.Row]:
        marks = ",".join("?" * len(article_ids))
        params: list = list(article_ids)
        type_filter = ""
        if entity_type:
            type_filter = " AND e.type = ?"
            params.append(entity_type)
        return self.conn.execute(
            f"SELECT c.*, e.type AS entity_type, e.name AS entity_name FROM pn_change c"
            f" JOIN pn_entity e ON e.id = c.entity_id WHERE c.article_id IN ({marks}){type_filter}"
            f" ORDER BY c.article_id, c.seq", params).fetchall()

    def comments_for_articles(self, article_ids: list[int]) -> dict[tuple[int, int], str]:
        marks = ",".join("?" * len(article_ids))
        rows = self.conn.execute(
            f"SELECT article_id, entity_id, text FROM pn_comment WHERE article_id IN ({marks})", article_ids)
        return {(r["article_id"], r["entity_id"]): r["text"] for r in rows}

    # --- 엔티티 ----------------------------------------------------------
    def entities(self, entity_type: str | None = None) -> list[sqlite3.Row]:
        sql = ("SELECT e.*, COUNT(c.id) AS changes FROM pn_entity e LEFT JOIN pn_change c ON c.entity_id = e.id"
               " {where} GROUP BY e.id")
        if entity_type:
            return self.conn.execute(sql.format(where="WHERE e.type = ?"), (entity_type,)).fetchall()
        return self.conn.execute(sql.format(where="")).fetchall()

    def resolve(self, query: str, entity_type: str | None = None,
                skill_owner: dict[str, str] | None = None) -> Resolution:
        """이름을 엔티티로 바꿉니다. 정확히 일치 > 스킬 이름 > 부분 일치 > 비슷한 이름(후보만)."""
        q = _norm(query)
        rows = [r for r in self.entities(entity_type) if r["changes"] > 0]
        if not q or not rows:
            return Resolution(None)

        def best(cands: list[sqlite3.Row]) -> sqlite3.Row:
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
                       target_filter: str | None = None) -> list[tuple[sqlite3.Row, list[sqlite3.Row], str | None]]:
        params: list = [entity_id]
        extra = ""
        if version:
            extra += " AND p.version = ?"
            params.append(version)
        if target_filter:
            extra += " AND (c.target LIKE ? OR c.text LIKE ?)"
            params += [f"%{target_filter}%", f"%{target_filter}%"]
        rows = self.conn.execute(
            "SELECT c.*, p.version, p.title, p.kind, p.published_at, p.url FROM pn_change c"
            " JOIN pn_patch p ON p.article_id = c.article_id"
            f" WHERE c.entity_id = ?{extra} ORDER BY p.published_at DESC, p.article_id DESC, c.seq",
            params).fetchall()
        grouped: dict[int, list[sqlite3.Row]] = {}
        for r in rows:
            if r["article_id"] not in grouped and len(grouped) >= limit_patches:
                break
            grouped.setdefault(r["article_id"], []).append(r)
        comments = self.comments_for_articles(list(grouped)) if grouped else {}
        return [(changes[0], changes, comments.get((aid, entity_id))) for aid, changes in grouped.items()]

    def entity_patch_count(self, entity_id: int) -> int:
        return self.conn.execute(
            "SELECT COUNT(DISTINCT article_id) FROM pn_change WHERE entity_id = ?", (entity_id,)).fetchone()[0]

    def search(self, keyword: str, entity_type: str | None = None, version: str | None = None,
               limit: int = 30) -> list[sqlite3.Row]:
        like = f"%{keyword.strip()}%"
        params: list = [like, like, like]
        extra = ""
        if entity_type:
            extra += " AND e.type = ?"
            params.append(entity_type)
        if version:
            extra += " AND p.version = ?"
            params.append(version)
        params.append(limit)
        return self.conn.execute(
            "SELECT c.*, e.type AS entity_type, e.name AS entity_name, p.version, p.title, p.published_at"
            " FROM pn_change c JOIN pn_entity e ON e.id = c.entity_id JOIN pn_patch p ON p.article_id = c.article_id"
            f" WHERE (c.text LIKE ? OR c.target LIKE ? OR e.name LIKE ?){extra}"
            " ORDER BY p.published_at DESC, c.seq LIMIT ?", params).fetchall()

    def entity_names(self, entity_type: str | None, prefix: str, limit: int = 25) -> list[str]:
        sql = "SELECT e.name FROM pn_entity e JOIN pn_change c ON c.entity_id = e.id WHERE e.name LIKE ?"
        params: list = [f"%{prefix}%"]
        if entity_type:
            sql += " AND e.type = ?"
            params.append(entity_type)
        sql += " GROUP BY e.id ORDER BY COUNT(c.id) DESC LIMIT ?"
        params.append(limit)
        return [r["name"] for r in self.conn.execute(sql, params)]

    def counts(self) -> dict[str, int]:
        out = {"patches": self.conn.execute("SELECT COUNT(*) FROM pn_patch").fetchone()[0],
               "changes": self.conn.execute("SELECT COUNT(*) FROM pn_change").fetchone()[0]}
        for r in self.conn.execute("SELECT type, COUNT(*) AS n FROM pn_entity GROUP BY type"):
            out[f"entities_{r['type']}"] = r["n"]
        return out
