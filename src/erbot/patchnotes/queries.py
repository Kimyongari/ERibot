"""패치노트 조회 기능. MCP 서버(server.py)와 디스코드 명령이 함께 씁니다."""

import sqlite3

from erbot.gamedata.repository import GameData
from erbot.patchnotes import views
from erbot.patchnotes.classifier import ENTITY_LABELS
from erbot.patchnotes.repository import PatchNoteRepository


def _skill_owner_names(conn: sqlite3.Connection) -> dict[str, str]:
    gd = GameData(conn)
    return {skill: gd.character_name(code) for skill, code in gd.skill_owner.items()}


def list_patches(conn: sqlite3.Connection, limit: int = 10, include_hotfix: bool = True) -> str:
    return views.render_patch_list(PatchNoteRepository(conn).latest_patches(min(limit, 40), include_hotfix))


def patch_notes(conn: sqlite3.Connection, version: str = "latest", entity_type: str | None = None,
                max_lines: int = 120) -> str:
    repo = PatchNoteRepository(conn)
    articles = repo.articles_for(version)
    ids = [a["article_id"] for a in articles]
    changes = repo.changes_for_articles(ids, entity_type) if ids else []
    comments = repo.comments_for_articles(ids) if ids else {}
    return views.render_patch(articles, changes, comments, max(20, min(max_lines, 300)))


def change_history(conn: sqlite3.Connection, name: str, entity_type: str | None = None,
                   limit_patches: int = 6, version: str | None = None) -> str:
    repo = PatchNoteRepository(conn)
    resolution = repo.resolve(name, entity_type, _skill_owner_names(conn))
    if resolution.entity is None:
        return views.render_candidates(name, resolution.candidates)
    entity = resolution.entity
    history = repo.entity_history(entity["id"], max(1, min(limit_patches, 20)), version, resolution.skill)
    return views.render_history(entity, history, repo.entity_patch_count(entity["id"]), resolution.skill)


def search_changes(conn: sqlite3.Connection, keyword: str, entity_type: str | None = None,
                   version: str | None = None, limit: int = 30) -> str:
    rows = PatchNoteRepository(conn).search(keyword, entity_type, version, max(1, min(limit, 60)))
    return views.render_search(keyword, rows)


def find_entities(conn: sqlite3.Connection, query: str, entity_type: str | None = None) -> str:
    resolution = PatchNoteRepository(conn).resolve(query, entity_type, _skill_owner_names(conn))
    if resolution.entity is None:
        return views.render_candidates(query, resolution.candidates)
    e = resolution.entity
    extra = f", 스킬 '{resolution.skill}'의 주인" if resolution.skill else ""
    return f"찾음: {e['name']} ({ENTITY_LABELS.get(e['type'], e['type'])}, 변경 {e['changes']}줄{extra})"


def character_info(conn: sqlite3.Connection, name: str) -> str:
    gd = GameData(conn)
    code = next((c for c, n in gd.character_names.items() if n == name.strip()), None)
    if code is None:
        return f"'{name}' 실험체를 찾지 못했습니다. find_entities로 이름을 확인하세요."
    skills = [s for s, owner in gd.skill_owner.items() if owner == code]
    repo = PatchNoteRepository(conn)
    resolution = repo.resolve(name, "character")
    last = ""
    if resolution.entity is not None:
        history = repo.entity_history(resolution.entity["id"], 1)
        if history:
            patch = history[0][0]
            last = f"\n마지막 변경: {patch['version']} ({patch['published_at']}) {patch['title']}"
    return (f"{name} (코드 {code})\n무기군: {', '.join(gd.character_weapons(code)) or '-'}\n"
            f"스킬: {', '.join(skills) or '-'}{last}")
