"""패치노트 조회 기능. MCP 서버(server.py)와 디스코드 명령이 함께 씁니다."""

import re

from erbot.common.db import Database
from erbot.gamedata.repository import GameData
from erbot.patchnotes import views
from erbot.patchnotes.classifier import ENTITY_LABELS
from erbot.patchnotes.repository import PatchNoteRepository


def _skill_owner_names(conn: Database) -> dict[str, str]:
    gd = GameData(conn)
    return {skill: gd.character_name(code) for skill, code in gd.skill_owner.items()}


def list_patches(conn: Database, limit: int = 10, include_hotfix: bool = True) -> str:
    return views.render_patch_list(PatchNoteRepository(conn).latest_patches(min(limit, 40), include_hotfix))


def patch_notes(conn: Database, version: str = "latest", entity_type: str | None = None,
                max_lines: int = 120) -> str:
    repo = PatchNoteRepository(conn)
    articles = repo.articles_for(version)
    ids = [a["article_id"] for a in articles]
    changes = repo.changes_for_articles(ids, entity_type) if ids else []
    comments = repo.comments_for_articles(ids) if ids else {}
    return views.render_patch(articles, changes, comments, max(20, min(max_lines, 300)))


_SLOT_RE = re.compile(r"^(.+?)\s*([QWERPD]\d?)$", re.IGNORECASE)   # '재키 Q', '재키Q'


def _skill_filter(skill: str | None) -> str | None:
    """'Q' -> '(Q)'처럼 스킬 칸이면 괄호 표기로, 스킬 이름이면 그대로."""
    if not skill or not skill.strip():
        return None
    s = skill.strip()
    return f"({s.upper()})" if re.fullmatch(r"[QWERPD]\d?", s, re.IGNORECASE) else s


def change_history(conn: Database, name: str, entity_type: str | None = None,
                   limit_patches: int = 6, version: str | None = None, skill: str | None = None) -> str:
    repo = PatchNoteRepository(conn)
    owners = _skill_owner_names(conn)
    resolution = repo.resolve(name, entity_type, owners)
    if resolution.entity is None and not skill and (m := _SLOT_RE.match(name.strip())):
        base = repo.resolve(m.group(1), entity_type, owners)   # '재키 Q' -> 재키 + Q
        if base.entity is not None:
            resolution, skill = base, m.group(2)
    if resolution.entity is None:
        return views.render_candidates(name, resolution.candidates)
    entity = resolution.entity
    target = _skill_filter(skill) or resolution.skill
    history = repo.entity_history(entity["id"], max(1, min(limit_patches, 20)), version, target)
    return views.render_history(entity, history, repo.entity_patch_count(entity["id"]), target)


def search_changes(conn: Database, keyword: str, entity_type: str | None = None,
                   version: str | None = None, limit: int = 30, slot: str | None = None) -> str:
    rows = PatchNoteRepository(conn).search(keyword, entity_type, version, max(1, min(limit, 60)), slot)
    text = views.render_search(keyword, rows)
    if slot and rows:
        text += f"\n(부위 '{slot}' 장비만 거름. 부위는 게임 데이터 기준)"
    elif slot:
        text = f"'{keyword}'가 들어간 '{slot}' 부위 장비의 변경 기록이 없습니다."
    return text


def find_entities(conn: Database, query: str, entity_type: str | None = None) -> str:
    resolution = PatchNoteRepository(conn).resolve(query, entity_type, _skill_owner_names(conn))
    if resolution.entity is None:
        return views.render_candidates(query, resolution.candidates)
    e = resolution.entity
    extra = f", 스킬 '{resolution.skill}'의 주인" if resolution.skill else ""
    label = ENTITY_LABELS.get(e["type"], e["type"])
    if e["type"] == "item" and (slot := PatchNoteRepository(conn).item_slot(e["code"] if "code" in e.columns else None,
                                                                          e["name"])):
        label += f"·부위 {slot}"
    return f"찾음: {e['name']} ({label}, 변경 {e['changes']}줄{extra})"


def character_info(conn: Database, name: str) -> str:
    gd = GameData(conn)
    code = next((c for c, n in gd.character_names.items() if n == name.strip()), None)
    if code is None:
        return (f"'{name}' 실험체를 찾지 못했습니다. find_entities로 이름을 확인하세요."
                " 실험체가 아니라 플레이어 닉네임일 수 있으니"
                " records__get_player_summary나 get_recent_matches로 찾아보세요.")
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
