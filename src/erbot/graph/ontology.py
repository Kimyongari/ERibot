"""관계형 테이블(게임 데이터 + 패치노트)에서 지식그래프의 노드, 간선, 검색 문서를 만듭니다.

노드
  Character, Skill, Weapon(무기군), Item, Effect(아이템 고유 효과), Trait(특성/증강), Patch
간선
  (Character)-[:HAS_SKILL]->(Skill)        (Character)-[:USES_WEAPON]->(Weapon)
  (Item)-[:FOR_WEAPON]->(Weapon)            (Item)-[:MATERIAL_OF]->(Item)   재료 -> 완성품
  (Item)-[:HAS_EFFECT]->(Effect)            (X)-[:CHANGED_IN {mode, buff, nerf, lines, doc}]->(Patch)
문서
  (패치 글, 대상, 모드)마다 하나. 개발자 코멘트와 변경 줄을 묶은 글이며 벡터·키워드 검색 단위입니다.
  CHANGED_IN 간선의 doc 속성으로 그래프와 문서가 이어집니다.
"""

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field

from erbot.common.db import Database, Row
from erbot.gamedata.constants import WEAPON_ENUM_KO
from erbot.gamedata.repository import GameData
from erbot.patchnotes.classifier import ENTITY_LABELS
from erbot.patchnotes.facts import mode_of, patch_order

WEAPON_BY_KO = {ko: enum for enum, ko in WEAPON_ENUM_KO.items()}
_WEAPON_PREFIX = re.compile(r"^(" + "|".join(sorted(map(re.escape, WEAPON_BY_KO), key=len, reverse=True))
                            + r")\s*-\s*")
_SLOT_SUFFIX = re.compile(r"\s*\([^)]*\)\s*$")
_EFFECT_ITEMS = re.compile(r"^적용(?: 받는)? 아이템\s*:\s*(.+)$")
GRAPH_ENTITY_TYPES = ("character", "item", "trait", "item_skill")
MAX_DOC_LINES = 30


@dataclass
class Node:
    label: str
    key: str
    props: dict

    def properties(self) -> str:
        return json.dumps({"key": self.key, **self.props}, ensure_ascii=False)


@dataclass
class Edge:
    label: str
    start: str
    end: str
    props: dict = field(default_factory=dict)


@dataclass
class Doc:
    doc_id: str
    article_id: int
    patch_seq: int
    version: str
    published_at: str
    entity_type: str
    entity_name: str
    node_key: str | None
    mode: str
    buff: int
    nerf: int
    line_count: int
    comment: str
    body: str

    @property
    def embed_text(self) -> str:
        label = ENTITY_LABELS.get(self.entity_type, self.entity_type)
        mode = f" · {self.mode} 모드 전용" if self.mode else ""
        head = f"{self.version} 패치({self.published_at}) · {label} {self.entity_name}{mode}"
        comment = f"\n개발자 코멘트: {self.comment[:700]}" if self.comment else ""
        return f"{head}{comment}\n변경:\n{self.body[:1800]}"

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.embed_text.encode()).hexdigest()


@dataclass
class Ontology:
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    docs: list[Doc] = field(default_factory=list)
    _seen: set[tuple] = field(default_factory=set, repr=False)

    def add(self, label: str, key: str, **props) -> str:
        if key not in self.nodes:
            self.nodes[key] = Node(label, key, props)
        return key

    def link(self, label: str, start: str, end: str, **props) -> None:
        signature = (label, start, end, props.get("doc"))
        if start in self.nodes and end in self.nodes and start != end and signature not in self._seen:
            self._seen.add(signature)
            self.edges.append(Edge(label, start, end, props))

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = defaultdict(int)
        for n in self.nodes.values():
            out[n.label] += 1
        for e in self.edges:
            out[e.label] += 1
        out["docs"] = len(self.docs)
        return dict(out)


def weapon_key(enum: str) -> str:
    return f"weapon:{enum}"


def entity_key(entity_type: str, name: str, code: int | None) -> str | None:
    prefix = {"character": "character", "item": "item", "trait": "trait"}.get(entity_type)
    if prefix:
        return f"{prefix}:{code}" if code else f"{prefix}:name:{name}"
    if entity_type == "item_skill":
        return f"effect:{name}"
    return None


def effect_name(target: str) -> str | None:
    """'깨달음 - 선봉장 - [고유 장착 효과] (신규)' -> '선봉장'."""
    if "고유 장착 효과" not in target:
        return None
    parts = [p.strip() for p in re.sub(r"\(신규\)", "", target).split(" - ")]
    parts = [p for p in parts if p and "고유 장착 효과" not in p]
    return parts[-1].split(">")[-1].strip() if parts else None


def item_skill_name(entity_name: str, target: str) -> str:
    """아이템 스킬 줄의 효과 이름. '... > 선봉장' 꼴이면 마지막 조각."""
    return target.split(">")[-1].strip() if ">" in target else entity_name


def build_ontology(conn: Database) -> Ontology:
    g = Ontology()
    gd = GameData(conn)
    _static_nodes(g, gd, conn)
    _patch_nodes(g, conn)
    _changes(g, gd, conn)
    return g


def _static_nodes(g: Ontology, gd: GameData, conn: Database) -> None:
    for enum, ko in WEAPON_ENUM_KO.items():
        g.add("Weapon", weapon_key(enum), name=ko)
    for code, name in gd.character_names.items():
        g.add("Character", f"character:{code}", name=name, code=code)
        row = conn.execute("SELECT weapon_codes FROM gd_character WHERE code = %s", (code,)).fetchone()
        for enum in json.loads(row["weapon_codes"]) if row else []:
            g.link("USES_WEAPON", f"character:{code}", weapon_key(enum))
    for skill, owner in gd.skill_owner.items():
        key = g.add("Skill", f"skill:{owner}:{skill}", name=skill)
        g.link("HAS_SKILL", f"character:{owner}", key)
    items = conn.execute("SELECT code, kind, grade, weapon_type, material1, material2 FROM gd_item"
                         " ORDER BY code").fetchall()
    for r in items:
        if r["code"] not in gd.item_names:
            continue
        weapon = WEAPON_ENUM_KO.get(r["weapon_type"] or "")
        g.add("Item", f"item:{r['code']}", name=gd.item_names[r["code"]], code=r["code"], kind=r["kind"],
              grade=r["grade"] or "", weapon=weapon or "")
    for r in items:
        key = f"item:{r['code']}"
        if r["weapon_type"] in WEAPON_ENUM_KO and r["kind"] == "ItemWeapon":
            g.link("FOR_WEAPON", key, weapon_key(r["weapon_type"]))
        for material in (r["material1"], r["material2"]):
            if material:
                g.link("MATERIAL_OF", f"item:{material}", key)
    for code, name in gd.trait_names.items():
        g.add("Trait", f"trait:{code}", name=name, code=code, group=gd.trait_group(code) or "")


def _patch_nodes(g: Ontology, conn: Database) -> None:
    order = patch_order(conn)
    for r in conn.execute("SELECT article_id, version, title, kind, published_at FROM pn_patch"
                          " ORDER BY article_id"):
        g.add("Patch", f"patch:{r['article_id']}", seq=order[r["article_id"]], version=r["version"] or "",
              title=r["title"], kind=r["kind"], date=r["published_at"])


def _ensure_entity_node(g: Ontology, entity: dict | Row) -> str | None:
    key = entity_key(entity["type"], entity["name"], entity["code"])
    if key is None or key in g.nodes:
        return key
    label = {"character": "Character", "item": "Item", "trait": "Trait", "item_skill": "Effect"}[entity["type"]]
    return g.add(label, key, name=entity["name"], removed=True)  # 지금 게임 데이터엔 없는(삭제된) 대상


def _changes(g: Ontology, gd: GameData, conn: Database) -> None:
    order = patch_order(conn)
    patches = {r["article_id"]: r for r in conn.execute("SELECT article_id, version, published_at FROM pn_patch")}
    entities = {r["id"]: r for r in conn.execute("SELECT id, type, name, code FROM pn_entity")}
    item_by_name = {name: f"item:{code}" for code, name in sorted(gd.item_names.items(), reverse=True)}
    directions = {r["change_id"]: r["direction"] for r in conn.execute("SELECT change_id, direction FROM pn_fact")}
    comments = {(r["article_id"], r["entity_id"]): r["text"] for r in conn.execute("SELECT * FROM pn_comment")}
    skills_of: dict[int, set[str]] = defaultdict(set)
    for skill, owner in gd.skill_owner.items():
        skills_of[owner].add(skill)

    # (글, 대상 종류, 대상 이름, 모드)로 묶습니다.
    # 아이템 스킬은 줄마다 효과 이름이 다를 수 있어 줄 단위로 이름을 정합니다.
    groups: dict[tuple[int, str, str, str], list[Row]] = defaultdict(list)
    group_entity: dict[tuple[int, str, str, str], dict] = {}
    group_comment_ids: dict[tuple[int, str, str, str], set[int]] = defaultdict(set)
    for r in conn.execute("SELECT * FROM pn_change ORDER BY article_id, seq"):
        ent = entities[r["entity_id"]]
        name = item_skill_name(ent["name"], r["target"]) if ent["type"] == "item_skill" else ent["name"]
        key = (r["article_id"], ent["type"], name, mode_of(r["category"], r["section"]))
        groups[key].append(r)
        group_entity.setdefault(key, {"type": ent["type"], "name": name, "code": ent["code"]})
        group_comment_ids[key].add(r["entity_id"])

    for key, rows in groups.items():
        article_id, _, name, mode = key
        entity, patch = group_entity[key], patches[article_id]
        node = _ensure_entity_node(g, entity) if entity["type"] in GRAPH_ENTITY_TYPES else None
        dirs = [directions.get(r["id"]) for r in rows]
        buff, nerf = dirs.count("buff"), dirs.count("nerf")
        doc_id = hashlib.sha1(f"{article_id}|{entity['type']}|{name}|{mode}".encode()).hexdigest()[:16]
        lines = [f"- {('[' + r['target'] + '] ') if r['target'] else ''}{r['text']}" for r in rows]
        g.docs.append(Doc(
            doc_id, article_id, order[article_id], patch["version"] or "공지", patch["published_at"],
            entity["type"], name, node, mode, buff, nerf, len(rows),
            "\n".join(c for eid in sorted(group_comment_ids[key]) if (c := comments.get((article_id, eid)))),
            "\n".join(lines[:MAX_DOC_LINES]) + (f"\n(그 밖에 {len(lines) - MAX_DOC_LINES}줄)"
                                                if len(lines) > MAX_DOC_LINES else ""),
        ))
        edge = {"mode": mode, "buff": buff, "nerf": nerf, "lines": len(rows), "doc": doc_id}
        patch_key = f"patch:{article_id}"
        if node:
            g.link("CHANGED_IN", node, patch_key, **edge)
        _sub_links(g, entity, rows, patch_key, edge, skills_of, item_by_name, node, directions)


def _sub_links(g: Ontology, entity: dict | Row, rows: list[Row], patch_key: str, edge: dict,
               skills_of: dict[int, set[str]], item_by_name: dict[str, str], node: str | None,
               directions: dict[int, str]) -> None:
    """한 묶음 안의 줄에서 무기 스킬, 실험체 스킬, 아이템 고유 효과로 가는 연결을 더 만듭니다.
    연결마다 그 대상에 해당하는 줄만으로 상향·하향 수를 셉니다."""
    linked: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        weapon_scope = "무기 스킬" in f"{r['category']} {r['section']}" or re.search(r"\(D\d?\)", r["target"])
        if weapon_scope:
            for text in (entity["name"], r["target"]):
                if m := _WEAPON_PREFIX.match(text or ""):
                    linked[weapon_key(WEAPON_BY_KO[m.group(1)])].append(r)
                    break
        if entity["type"] == "character" and entity["code"] and r["target"]:
            skill = _SLOT_SUFFIX.sub("", r["target"]).strip()
            if skill in skills_of.get(entity["code"], ()):
                linked[f"skill:{entity['code']}:{skill}"].append(r)
        if entity["type"] == "item" and node and (effect := effect_name(r["target"])):
            effect_key = g.add("Effect", f"effect:{effect}", name=effect)
            g.link("HAS_EFFECT", node, effect_key)
        if entity["type"] == "item_skill" and (m := _EFFECT_ITEMS.match(r["text"])):
            for item in re.split(r"\s*,\s*", m.group(1)):
                if item.strip() in item_by_name:
                    g.link("HAS_EFFECT", item_by_name[item.strip()], f"effect:{entity['name']}")
    for key, sub_rows in linked.items():
        if key == node:
            continue
        dirs = [directions.get(r["id"]) for r in sub_rows]
        g.link("CHANGED_IN", key, patch_key, **{**edge, "buff": dirs.count("buff"), "nerf": dirs.count("nerf"),
                                                 "lines": len(sub_rows)})
