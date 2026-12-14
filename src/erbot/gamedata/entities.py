"""질문 속 게임 이름 알아보기: 실험체·장비·특성 이름을 질문에서 찾아 기본 정보를 붙입니다.

모델이 "큐브워치"(장비 '큐브 워치')를 닉네임으로, "아오자이"(옷)를 스킨으로 읽는 일을 막으려고,
질문을 받자마자 게임 데이터와 대조해 "이 말은 장비(팔, 전설)"처럼 알려 줍니다.
- 띄어쓰기는 무시합니다("큐브워치" = "큐브 워치", "앙가르드" = "앙 가르드").
- 끝에 붙은 조사는 떼어 보고("슈린이랑", "아오자이는"), 붙은 그대로가 이름이면 그대로 씁니다("아오자이").
- 그래도 없으면 자모 단위로 한 글자 정도 틀린 이름을 찾고 '비슷한 이름'으로 표시합니다.
- 실험체 이름이 들어 있어도 덩어리 전체가 이름이 아니면("루치아장인") 알려 주지 않습니다(닉네임일 수 있음).
"""

import re
import time
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.gamedata.constants import ROLE_KO, WEAPON_ENUM_KO
from erbot.gamedata.repository import GameData

GRADE_KO = {"Common": "일반", "Uncommon": "고급", "Rare": "희귀", "Epic": "영웅", "Legend": "전설", "Mythic": "초월"}
ARMOR_KO = {"Chest": "옷", "Head": "머리", "Arm": "팔", "Leg": "다리"}
ITEM_KINDS = ("ItemWeapon", "ItemArmor", "ItemSpecial", "ItemMisc")   # 음식·소모품은 흔한 말과 겹쳐 뺍니다
PARTICLES = ("이랑", "랑", "하고", "이나", "이면", "이야", "인데", "에서", "으로", "이에요", "예요", "보다",
             "은", "는", "이", "가", "을", "를", "과", "와", "도", "의", "로", "에", "만", "면", "야", "요")
SPLIT = re.compile(r"[\s+,/&·?!.()\[\]\"'~|]+|vs", re.IGNORECASE)
REFRESH_SECONDS = 6 * 3600
MAX_WINDOW = 3   # 띄어 쓴 이름은 최대 3덩어리까지 이어 봅니다


@dataclass(frozen=True)
class Entity:
    name: str
    kind: str      # 실험체 / 장비 / 주 특성 / 부특성
    info: str


def norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def jamo(text: str) -> str:
    """한글 음절을 초성·중성·종성으로 풉니다(오타 비교용)."""
    out = []
    for ch in text:
        code = ord(ch) - 0xAC00
        if 0 <= code < 11172:
            out += [chr(0x1100 + code // 588), chr(0x1161 + code % 588 // 28)]
            if code % 28:
                out.append(chr(0x11A7 + code % 28))
        else:
            out.append(ch)
    return "".join(out)


def _distance(a: str, b: str, limit: int) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        if min(cur) > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def _trait_kind(code: int, seen: dict[int, str]) -> str:
    """경기 기록에서 주 특성·부특성으로 쓰인 적이 있으면 그대로, 없으면 코드 모양(7자리, 셋째 자리 0 주·1 부)으로."""
    if code in seen:
        return seen[code]
    text = str(code)
    if len(text) != 7:
        return "특성"
    if text.startswith("79"):
        return "코발트 전용 특성"
    return "부특성" if text[2] == "1" else "주 특성"


def _used_traits(db: Database) -> dict[int, str]:
    try:
        rows = db.execute("SELECT DISTINCT kind, code FROM mt_build_summary WHERE kind IN ('trait', 'sub')").fetchall()
    except Exception:   # 통계표가 없는 DB(테스트·새 설치)
        return {}
    out: dict[int, str] = {}
    for kind, code in rows:
        out.setdefault(code, "주 특성" if kind == "trait" else "부특성")
    return out


class EntityIndex:
    def __init__(self, db: Database) -> None:
        gd = GameData(db)
        self.by_norm: dict[str, Entity] = {}
        items = {r["code"]: r for r in db.execute(
            "SELECT code, kind, grade, weapon_type, armor_type FROM gd_item WHERE kind = ANY(%s)", (list(ITEM_KINDS),))}
        # 겹치는 이름은 실험체 > 특성 > 장비 순으로 남깁니다(뒤에 넣은 것이 덮어쓰지 않게)
        for code, name in gd.character_names.items():
            role1, role2 = gd.character_roles.get(code, (None, None))
            parts = [ROLE_KO.get(role1, role1) if role1 else None,
                     f"보조 {ROLE_KO.get(role2, role2)}" if role2 else None,
                     "무기 " + "·".join(gd.character_weapons(code)) if gd.character_weapons(code) else None]
            self._add(Entity(name, "실험체", ", ".join(p for p in parts if p)))
        used = _used_traits(db)
        for code, name in gd.trait_names.items():
            group = gd.trait_group(code)
            kind = _trait_kind(code, used)
            self._add(Entity(name, kind, group if group and group != "None" else ""))
        for code, name in gd.item_names.items():
            r = items.get(code)
            if r is None:
                continue
            if r["kind"] == "ItemWeapon":
                slot = "무기 " + WEAPON_ENUM_KO.get(r["weapon_type"] or "", r["weapon_type"] or "")
            elif r["kind"] == "ItemArmor":
                slot = ARMOR_KO.get(r["armor_type"] or "", "방어구")
            else:
                slot = "재료"
            grade = GRADE_KO.get(r["grade"] or "", "")
            if slot == "재료":
                self._add(Entity(name, "재료", grade))
            else:
                self._add(Entity(name, "장비", ", ".join(p for p in (slot.strip(), grade) if p)))
        self.by_jamo = {jamo(k): v for k, v in self.by_norm.items()}

    def _add(self, e: Entity) -> None:
        key = norm(e.name)
        old = self.by_norm.get(key)
        # 같은 이름이 여럿이면(모드 전용 사본 등) 먼저 넣은 종류를 지키되, 정보가 빈 것은 정보가 있는 것으로 바꿉니다
        if len(key) >= 2 and (old is None or (old.kind == e.kind and not old.info and e.info)):
            self.by_norm[key] = e

    def _exact(self, token: str) -> Entity | None:
        if token in self.by_norm:
            return self.by_norm[token]
        for p in PARTICLES:
            if token.endswith(p) and token[: -len(p)] in self.by_norm:
                return self.by_norm[token[: -len(p)]]
        return None

    def _fuzzy(self, token: str) -> Entity | None:
        if len(token) < 3 or not re.search(r"[가-힣]", token):
            return None
        target = jamo(token)
        limit = 2 if len(token) >= 5 else 1
        best: list[tuple[int, Entity]] = []
        for key, e in self.by_jamo.items():
            d = _distance(target, key, limit)
            if d <= limit:
                best.append((d, e))
        if not best:
            return None
        best.sort(key=lambda x: x[0])
        if len(best) > 1 and best[1][0] == best[0][0] and best[1][1] != best[0][1]:
            return None   # 똑같이 비슷한 이름이 둘 이상이면 고르지 않음
        return best[0][1]

    def find(self, question: str) -> list[tuple[str, Entity, bool]]:
        """(질문에 쓰인 말, 이름, 비슷한 이름으로 찾았는지). 질문 순서대로, 같은 이름은 한 번만."""
        tokens = [t for t in SPLIT.split(question or "") if t]
        out: list[tuple[str, Entity, bool]] = []
        seen: set[str] = set()
        i = 0
        while i < len(tokens):
            hit = None
            for w in range(min(MAX_WINDOW, len(tokens) - i), 0, -1):
                said = " ".join(tokens[i:i + w])
                e = self._exact(norm(said))
                if e:
                    hit = (said, e, False, w)
                    break
            if hit is None:
                e = self._fuzzy(norm(tokens[i]))
                if e:
                    hit = (tokens[i], e, True, 1)
            if hit:
                said, e, fuzzy, w = hit
                if e.name not in seen:
                    seen.add(e.name)
                    out.append((said, e, fuzzy))
                i += w
            else:
                i += 1
        return out

    def hint(self, question: str) -> str | None:
        found = self.find(question)
        if not found:
            return None
        parts = []
        for said, e, fuzzy in found:
            label = e.name if norm(said) == norm(e.name) else f"{said} → {e.name}"
            info = f"{e.kind}{f'({e.info})' if e.info else ''}"
            parts.append(f"{label} = {info}{' (비슷한 이름, 오타일 수 있음)' if fuzzy else ''}")
        return ("[질문 속 게임 이름: 에리봇 게임 데이터로 확인함] " + " · ".join(parts)
                + "\n이 말들은 닉네임이 아니라 게임 이름입니다. 도구에는 → 뒤의 정확한 이름을 씁니다.")


_cache: tuple[float, int, EntityIndex] | None = None


def entity_hint(db: Database, question: str) -> str | None:
    """게임 데이터로 만든 이름 표를 6시간마다 다시 만들어 씁니다."""
    global _cache
    now = time.monotonic()
    if _cache is None or now - _cache[0] > REFRESH_SECONDS or _cache[1] != id(db):
        _cache = (now, id(db), EntityIndex(db))
    return _cache[2].hint(question)
