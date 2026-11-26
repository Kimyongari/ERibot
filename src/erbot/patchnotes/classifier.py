"""파싱된 줄을 실험체 / 아이템 / 특성 / 아이템 스킬 / 지역 / 시스템 엔티티로 나눕니다.

이름 사전(게임 데이터의 한국어 이름)과 먼저 맞춰 보고, 맞는 이름이 없을 때만 카테고리로 판단합니다.
"""

import re
from dataclasses import dataclass, field

from erbot.patchnotes.parser import Block, Line

ENTITY_LABELS = {
    "character": "실험체",
    "item": "아이템",
    "trait": "특성",
    "item_skill": "아이템 스킬",
    "area": "지역",
    "system": "시스템",
}
_ITEM_CATEGORIES = ("무기", "방어구", "아이템", "음식")
_NAME_BOUNDARY = " -:([/"
# 일반 랭크 대전과 따로 조정되는 모드. 글 제목, 카테고리, 섹션 중 하나에 있으면 모드 전용 변경으로 봅니다.
MODE_KEYWORDS = ("코발트 프로토콜", "럼블 아웃", "스쿼드 럼블", "론울프")


def detect_mode(title: str, block: Block) -> str | None:
    for text in (block.category, block.section, title):
        for mode in MODE_KEYWORDS:
            if mode in text:
                return mode
    return None


def is_mode_category(category: str) -> bool:
    return any(mode in category for mode in MODE_KEYWORDS)


@dataclass(frozen=True)
class EntityRef:
    type: str
    name: str
    code: int | None = None


@dataclass
class ClassifiedLine:
    entity: EntityRef
    target: str
    text: str
    category: str
    section: str


@dataclass
class ClassifiedBlock:
    lines: list[ClassifiedLine]
    comment_owner: EntityRef | None
    comments: list[str]


@dataclass
class EntityDictionary:
    characters: dict[str, int] = field(default_factory=dict)
    items: dict[str, int] = field(default_factory=dict)
    traits: dict[str, int] = field(default_factory=dict)
    skills: dict[str, int] = field(default_factory=dict)  # 스킬 이름 -> 실험체 코드

    def __post_init__(self) -> None:
        self._longest_first = {
            "item": sorted(self.items, key=len, reverse=True),
            "trait": sorted(self.traits, key=len, reverse=True),
        }

    @classmethod
    def from_index(cls, index: dict[str, dict[str, int]]) -> "EntityDictionary":
        return cls(index.get("character", {}), index.get("item", {}), index.get("trait", {}),
                   index.get("skill", {}))

    def table(self, kind: str) -> dict[str, int]:
        return {"character": self.characters, "item": self.items, "trait": self.traits}[kind]

    def prefix_match(self, text: str, kind: str) -> str | None:
        """줄이 아이템/특성 이름으로 시작하면 그 이름. 예: '아흐라만의 손길 스킬 증폭 73 → 70'."""
        for name in self._longest_first[kind]:
            if len(name) >= 2 and text.startswith(name) and (
                len(text) == len(name) or text[len(name)] in _NAME_BOUNDARY
            ):
                return name
        return None


def _join(parts: tuple[str, ...]) -> str:
    return " > ".join(parts)


def _ref(kind: str, name: str, d: EntityDictionary) -> EntityRef:
    code = d.table(kind).get(name) if kind in ("character", "item", "trait") else None
    return EntityRef(kind, name, code)


_NEW_CHARACTER = re.compile(r"신규 실험체\s*[-:–]\s*(?P<name>\S+)")


def new_character(block: Block, d: EntityDictionary) -> str | None:
    for title in (block.category, block.section, block.heading):
        m = _NEW_CHARACTER.search(title or "")
        if m and m.group("name") in d.characters:
            return m.group("name")
    return None


def classify_line(block: Block, line: Line, d: EntityDictionary) -> tuple[EntityRef, str, str]:
    """(엔티티, 세부 대상, 변경 텍스트)."""
    cat, head, path, text = block.category, block.heading, line.path, line.text

    # 1) 실험체: 제목 문단이나 첫 목록 항목이 실험체 이름
    if head in d.characters:
        return _ref("character", head, d), _join(path), text
    if path and path[0] in d.characters:
        return _ref("character", path[0], d), _join(path[1:]), text
    # 신규 실험체 소개: 카테고리·절 제목이 "신규 실험체 - 메이사"
    if (name := new_character(block, d)) is not None:
        return _ref("character", name, d), _join(("신규 실험체",) + path), text

    # 2) 지역: 아이템 이름이 섞여 있어도(스폰 수량) 지역 변경으로 둠
    if "지역" in cat:
        return EntityRef("area", head or block.section or cat), _join(path), text

    # 3) 첫 목록 항목이 아이템/특성 이름
    for kind in ("item", "trait"):
        if path and path[0] in d.table(kind):
            return _ref(kind, path[0], d), _join(path[1:]), text

    # 4) 아이템 스킬: "포톤 런처 - [고유 장착 효과] ..."
    if "아이템 스킬" in cat:
        source = path[0] if path else text
        name = source.split(" - ")[0].strip() if " - " in source else (source if path else head or cat)
        return EntityRef("item_skill", name), _join(path), text

    # 5) 한 줄짜리 아이템/특성 변경: 줄이 이름으로 시작
    item_like = any(k in cat for k in _ITEM_CATEGORIES)
    trait_like = "특성" in cat
    for kind, allowed in (("item", item_like), ("trait", trait_like)):
        if not allowed:
            continue
        candidates = [text] + ([path[0]] if path else [])
        for candidate in candidates:
            name = d.prefix_match(candidate, kind)
            if name:
                rest = text[len(name):].strip(" -:") if candidate is text else text
                return _ref(kind, name, d), _join(path), rest or text

    # 6) 제목이 특성 이름이거나 특성 카테고리
    if head in d.traits:
        return _ref("trait", head, d), _join(path), text
    if trait_like:
        return EntityRef("trait", path[0] if path else head or cat), _join(path[1:]), text
    if item_like and path:
        return EntityRef("item", path[0]), _join(path[1:]), text

    # 7) 나머지는 시스템 변경
    return EntityRef("system", block.section or head or cat), _join((head,) + path if head else path), text


def classify_block(block: Block, d: EntityDictionary, title: str = "") -> ClassifiedBlock:
    """title은 글 제목. '13.0 패치노트 Part.3 - 럼블 아웃'처럼 글 전체가 모드 전용인지 판단합니다."""
    mode = detect_mode(title, block)
    category = block.category
    if mode and mode not in category:
        category = f"{mode} · {category}"
    lines = []
    for line in block.lines:
        entity, target, text = classify_line(block, line, d)
        lines.append(ClassifiedLine(entity, target, text, category, block.section))
    owner = None
    if block.comments:
        if block.heading in d.characters:
            owner = _ref("character", block.heading, d)
        elif (name := new_character(block, d)) is not None:
            owner = _ref("character", name, d)
        elif lines:
            owner = lines[0].entity
        else:
            owner = EntityRef("system", block.section or block.heading or block.category)
    return ClassifiedBlock(lines, owner, block.comments)
