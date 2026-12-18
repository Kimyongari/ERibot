"""파싱된 줄을 실험체 / 아이템 / 특성 / 아이템 스킬 / 지역 / 시스템 엔티티로 나눕니다.

순서
1. 이름 사전(게임 데이터의 한국어 이름)과 맞춰 봅니다. 글의 표기가 사전과 조금 달라도 같은 이름으로 풉니다
   (EntityDictionary.resolve: 꼬리표 떼기 -> 띄어쓰기·기호 무시 -> 한 글자 차이).
2. 사전에 없으면 블록이 다루는 영역(scope_of)으로 판단합니다. 공식 글은 '특성' 카테고리 아래에 '전술 스킬'·
   '무기 스킬'·'야생동물' 절을 두기도 해서, 절이나 제목 문단이 영역 이름이면 카테고리보다 그쪽을 따릅니다.
3. 사전에 없는 말을 새 대상(지금은 삭제된 아이템·특성)으로 삼는 것은 이름처럼 생긴 말(looks_like_name)일 때만입니다.
   "이동 속도 증가 60% → 20/30%" 같은 변경 줄이나 설명 문장이 목록의 윗줄에 있어도 대상 이름이 되지 않습니다.
"""

import re
from dataclasses import dataclass, field

from erbot.gamedata.constants import WEAPON_ENUM_KO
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
WEAPON_SKILL, TACTICAL_SKILL, ITEM_SKILL = "무기 스킬", "전술 스킬", "아이템 스킬"
SKILL_SCOPES = (WEAPON_SKILL, TACTICAL_SKILL, ITEM_SKILL)
NAME_MAX_LEN = 30        # 이보다 긴 윗줄은 이름이 아니라 설명 문장으로 봄
FUZZY_MIN_LEN = 4        # 이보다 짧은 이름은 한 글자 차이로 맞추지 않음(다른 이름일 수 있음)
# 이름 뒤에 붙는 꼬리표: "스파크 실드 (신규 전설 등급)", "플라즈마 대시 (신규)", "버건디 47 [다비드]",
# "약한 치유 감소 - [고유 지속 효과]"
_TAIL = re.compile(r"\s*(?:-\s*)?(?:\((?:신규|삭제)[^)]*\)|\[[^\]]*\])\s*$")
_SENTENCE_END = ("다.", "니다", "요.", "음.", "됨.")
# "발동 조건 변경", "항공 보급 상자 추가": 이름이 아니라 변경 제목
_CHANGE_END = ("추가", "변경", "삭제", "조정", "개선")
# 일반 랭크 대전과 따로 조정되는 모드. 글 제목, 카테고리, 섹션 중 하나에 있으면 모드 전용 변경으로 봅니다.
MODE_KEYWORDS = ("코발트 프로토콜", "럼블 아웃", "스쿼드 럼블", "론울프")
TRAIT_GROUPS = ("파괴", "저항", "지원", "혼돈")     # 특성 카테고리 아래의 주 특성 묶음 이름


def base_name(text: str) -> str:
    """이름 뒤 꼬리표를 뗀 말. '킬 힐 (신규 전설 등급)' -> '킬 힐'."""
    prev = None
    while prev != text:
        prev, text = text, _TAIL.sub("", text).strip()
    return text


def name_key(text: str) -> str:
    """표기 차이를 무시한 비교용 열쇠: 글자와 숫자만, 소문자로.
    '나이팅 게일' = '나이팅게일', '하이눈-새벽' = '하이눈 - 새벽'."""
    return "".join(ch for ch in text.lower() if ch.isalnum())


def looks_like_name(text: str) -> bool:
    """사전에 없는 말을 대상 이름으로 삼아도 되는지. 변경 줄('A → B', '적용 아이템: ...')과 설명 문장은 아닙니다."""
    name = base_name(text)
    return any(map(str.isalnum, name)) and len(name) <= NAME_MAX_LEN and "→" not in name and ":" not in name \
        and not name.endswith(_SENTENCE_END + _CHANGE_END)


def _one_edit(a: str, b: str) -> bool:
    """한 글자만 다르거나(바꿈), 한 글자가 더 있거나 없는지. 숫자가 다른 것은 다른 이름으로 봅니다(STG-44와 STG-45)."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = next((k for k in range(len(a)) if a[k] != b[k]), len(a))
    if len(a) == len(b):
        return a[i + 1:] == b[i + 1:] and not (a[i].isdigit() or b[i].isdigit())
    return a[i:] == b[i + 1:] and not b[i].isdigit()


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
        self._by_key = {kind: {} for kind in ("item", "trait")}
        for kind, table in (("item", self.items), ("trait", self.traits)):
            for name in table:
                self._by_key[kind].setdefault(name_key(name), name)

    @classmethod
    def from_index(cls, index: dict[str, dict[str, int]]) -> "EntityDictionary":
        return cls(index.get("character", {}), index.get("item", {}), index.get("trait", {}),
                   index.get("skill", {}))

    def table(self, kind: str) -> dict[str, int]:
        return {"character": self.characters, "item": self.items, "trait": self.traits}[kind]

    def resolve(self, kind: str, text: str, *, fuzzy: bool = True) -> str | None:
        """글에 적힌 아이템·특성 이름을 사전의 이름으로. 꼬리표를 떼고, 띄어쓰기·기호 차이를 무시하고,
        그래도 없으면 한 글자만 다른 이름이 하나뿐일 때 그것으로 봅니다('스파크 쉴드' -> '스파크 실드')."""
        name = base_name(text)
        if name in self.table(kind):
            return name
        key = name_key(name)
        keys = self._by_key[kind]
        if key in keys:
            return keys[key]
        if not fuzzy or len(key) < FUZZY_MIN_LEN or not looks_like_name(text):
            return None
        near = [known for k, known in keys.items() if _one_edit(key, k)]
        return near[0] if len(near) == 1 else None

    def prefix_match(self, text: str, kind: str) -> str | None:
        """줄이 아이템/특성 이름으로 시작하면 그 이름. 예: '아흐라만의 손길 스킬 증폭 73 → 70'."""
        for name in self._longest_first[kind]:
            if len(name) >= 2 and text.startswith(name) and (
                len(text) == len(name) or text[len(name)] in _NAME_BOUNDARY
            ):
                return name
        return None

    def leading_name(self, text: str, kind: str) -> tuple[str, int] | None:
        """줄 머리의 아이템/특성 이름과 그 이름이 차지한 글자 수. 정확히 시작하는 이름이 없으면 앞의 한두 낱말을
        띄어쓰기·기호만 무시하고 맞춰 봅니다('데드아이 스킬 증폭 95 → 92' -> 데드 아이)."""
        if name := self.prefix_match(text, kind):
            return name, len(name)
        words = text.split(" ")
        for k in (3, 2, 1):
            head = " ".join(words[:k])
            # 이름 낱말로 끝나야 합니다('글러브, 단검, 방망이 등 ...'처럼 나열하는 문장은 한 아이템의 변경이 아님)
            if k < len(words) and head[-1:].isalnum() and len(name_key(head)) >= FUZZY_MIN_LEN - 1 \
                    and (name := self._by_key[kind].get(name_key(head))):
                return name, len(head)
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


def scope_of(block: Block) -> str:
    """이 블록이 다루는 영역. 절이나 제목 문단이 스킬 영역 이름이면 그것, '특성' 카테고리 아래의 다른 절
    (야생동물, 가젯 ...)이면 그 절, 아니면 카테고리."""
    for label in (block.section, block.heading):
        for scope in SKILL_SCOPES:
            if scope in (label or ""):
                return scope
    for scope in SKILL_SCOPES:
        if scope in block.category:
            return scope
    if "특성" in block.category and block.section and "특성" not in block.section \
            and block.section not in TRAIT_GROUPS:
        return block.section
    return block.category


def _skill_name(scope: str, head: str, path: tuple[str, ...]) -> tuple[str, tuple[str, ...]] | None:
    """스킬 영역에서 (스킬 이름, 나머지 경로).
    제목 문단이 스킬 이름이면 그것, 아니면 목록에서 처음 나오는 이름 같은 말."""
    if head and scope not in head and looks_like_name(head):
        return head, path
    for i, part in enumerate(path):
        if looks_like_name(part):
            return part, path[:i] + path[i + 1:]
    return None


_WEAPON_BY_KEY = {name_key(ko): ko for ko in WEAPON_ENUM_KO.values()}
_SLOT_D = re.compile(r"\s*\(D\)\s*$")     # 무기 스킬 단축키 표시


def _weapon_skill_name(name: str, head: str = "") -> str:
    """'VF 의수 - VF 안정화(D)' -> 'VF의수 - VF 안정화'.
    무기군 표기를 게임 데이터 이름으로 맞추고 단축키 표시 (D)를 뗍니다.
    무기군이 이름에 없고 제목 문단에 있으면('창' 아래 '그림자 찌르기(D)') 앞에 붙입니다."""
    name = _SLOT_D.sub("", base_name(name)).strip()
    prefix, sep, rest = name.partition(" - ")
    weapon = _WEAPON_BY_KEY.get(name_key(prefix)) if sep else None
    if weapon:
        return f"{weapon} - {rest.strip()}"
    weapon = _WEAPON_BY_KEY.get(name_key(head))
    return f"{weapon} - {name}" if weapon else name


def _variant(d: EntityDictionary, name: str, rest: tuple[str, ...], text: str) -> tuple[str, tuple[str, ...], str]:
    """아이템 아래에 '진홍 공격 속도 40% → 35%'나 '새벽 > 능력치'처럼 적힌 줄은
    그 아이템의 '-진홍'·'-새벽' 판의 변경입니다.
    사전에 '<이름>-<첫 낱말>' 아이템이 있을 때만 그 판으로 옮기고, 첫 낱말은 세부 대상·본문에서 뗍니다."""
    lead = rest[0] if rest else text
    word, _, tail = lead.partition(" ")
    if not word or f"{name}-{word}" not in d.items:
        return name, rest, text
    if rest:
        return f"{name}-{word}", ((tail,) if tail else ()) + rest[1:], text
    return f"{name}-{word}", rest, tail or text


def _is_item_listing(block: Block, name: str) -> bool:
    """사전에 없는 윗줄을 삭제된 아이템으로 봐도 되는 자리인지.
    '일반 등급 음식'·'아이템 공통'처럼 종류 이름이 낱말로 들어 있으면 아이템 묶음이고, '아이템' 카테고리의
    'CCTV'·'항공 보급' 같은 절은 아이템 목록이 아닙니다(무기·방어구·음식·재료·설치형 아이템 절만 목록)."""
    if any(word in _ITEM_CATEGORIES for word in name.split()):
        return False
    if block.heading and name.startswith(block.heading + " "):      # '돌격 소총' 아래 '돌격 소총 무기군 ...'
        return False
    section = block.section
    return block.category != "아이템" or not section or section == "재료" \
        or any(kind in section.split() for kind in _ITEM_CATEGORIES)


def classify_line(block: Block, line: Line, d: EntityDictionary) -> tuple[EntityRef, str, str]:
    """(엔티티, 세부 대상, 변경 텍스트)."""
    cat, head, path, text = block.category, block.heading, line.path, line.text
    scope = scope_of(block)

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

    # 3) 무기 스킬·전술 스킬: 게임 데이터에 이름표가 없는 대상이라 시스템 변경으로 두되 스킬 이름으로 묶습니다.
    #    무기 카테고리의 무기군 제목 아래에 '그림자 찌르기(D)'처럼 적힌 줄도 무기 스킬입니다
    if path and _SLOT_D.search(base_name(path[0])) and scope not in SKILL_SCOPES:
        return EntityRef("system", _weapon_skill_name(path[0], head)), _join(path[1:]), text
    if scope in (WEAPON_SKILL, TACTICAL_SKILL):
        found = _skill_name(scope, head, path)
        if found is None:
            return EntityRef("system", scope), _join(path), text
        name = _weapon_skill_name(found[0]) if scope == WEAPON_SKILL else base_name(found[0])
        return EntityRef("system", name), _join(found[1]), text

    item_like = any(k in scope for k in _ITEM_CATEGORIES)
    trait_like = "특성" in scope
    # 4) 첫 목록 항목이 아이템/특성 이름. 표기가 조금 달라도 풉니다(그 종류의 영역일 때만 한 글자 차이까지)
    if path and scope != ITEM_SKILL:
        for kind, allowed in (("item", item_like), ("trait", trait_like)):
            if name := d.resolve(kind, path[0], fuzzy=allowed):
                tag = path[0][len(base_name(path[0])):].strip(" -")     # "[다비드]" 같은 꼬리표는 세부 대상에 남김
                if kind == "item":
                    name, rest, text = _variant(d, name, path[1:], text)
                else:
                    rest = path[1:]
                return _ref(kind, name, d), _join(((tag,) if tag.startswith("[") else ()) + rest), text

    # 5) 아이템 스킬: "포톤 런처 - [고유 장착 효과] ...". 제목 문단이 스킬 이름이면 목록의 윗줄은 그 스킬의 세부 내용
    if scope == ITEM_SKILL:
        found = _skill_name(scope, head, path)
        if found is None:
            return EntityRef("system", scope), _join(path), text
        return EntityRef("item_skill", base_name(found[0])), _join(path), text

    # 6) 한 줄짜리 아이템/특성 변경: 줄이 이름으로 시작
    for kind, allowed in (("item", item_like), ("trait", trait_like)):
        if not allowed:
            continue
        candidates = [text] + ([path[0]] if path else [])
        for candidate in candidates:
            if found := d.leading_name(candidate, kind):
                name, used = found
                rest = text[used:].strip(" -:") if candidate is text else text
                if kind == "item" and candidate is text:        # "칼날 톤파 - 진홍 공격 속도 40% → 35%"
                    name, _, rest = _variant(d, name, (), rest)
                return _ref(kind, name, d), _join(path), rest or text

    # 7) 제목이 특성 이름
    if (name := d.resolve("trait", head, fuzzy=trait_like)) is not None:
        return _ref("trait", name, d), _join(path), text
    # 8) 사전에 없는 이름(지금은 삭제된 특성·아이템): 이름처럼 생긴 말일 때만 새 대상으로 둡니다.
    #    아이템은 카테고리가 무기·방어구·아이템·음식 그 자체일 때만('아이템 스폰', '아이템 추천 로직'은 아님)
    if path and looks_like_name(path[0]):
        if trait_like:
            return EntityRef("trait", base_name(path[0])), _join(path[1:]), text
        if scope in _ITEM_CATEGORIES and _is_item_listing(block, path[0]):
            return EntityRef("item", base_name(path[0])), _join(path[1:]), text

    # 9) 나머지는 시스템 변경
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
