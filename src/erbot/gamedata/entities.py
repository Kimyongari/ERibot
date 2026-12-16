"""게임 낱말 사전: 질문 속 말이 게임 안의 무엇인지 알아봅니다.

닉네임은 아무 말이나 될 수 있어서, 먼저 '게임 쪽에서 아는 말'을 한곳에서 확실히 가려 둡니다.
- 게임 데이터 이름: 실험체, 장비, 재료, 특성(부위·등급·역할군 같은 기본 정보와 함께).
- 게임 용어: 용어 사전(gamedata/glossary.py)의 모드·시스템·능력치·은어·티어, 역할군 낱말(ROLE_ALIASES), 무기군 이름.

찾는 방법은 이것뿐입니다.
1. 질문을 글자·숫자가 이어진 덩어리로 나눕니다(띄어쓰기와 문장 부호에서 끊음).
2. 앞에서부터, 이어진 덩어리 3개 -> 2개 -> 1개 순으로 붙여 사전의 말과 같은지 봅니다(띄어쓰기·기호·대소문자 무시,
   "큐브워치" = "큐브 워치"). 끝에 조사가 붙었으면 떼고 한 번 더 봅니다("슈린이랑"). 조사는 닫힌 목록(PARTICLES)입니다.
3. 그래도 없으면 덩어리 하나를 자모로 풀어 한 글자쯤 틀린 게임 데이터 이름을 찾고 '비슷한 이름'으로 표시합니다.
덩어리 전체가 사전의 말이어야 합니다. "루치아장인"은 실험체 루치아가 아닙니다(닉네임일 수 있음).
"""

import re
import time
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.gamedata.constants import ROLE_ALIASES, ROLE_KO, WEAPON_ENUM_KO
from erbot.gamedata.glossary import ALIASES, TERMS
from erbot.gamedata.repository import GameData

GRADE_KO = {"Common": "일반", "Uncommon": "고급", "Rare": "희귀", "Epic": "영웅", "Legend": "전설", "Mythic": "초월"}
ARMOR_KO = {"Chest": "옷", "Head": "머리", "Arm": "팔", "Leg": "다리"}
ITEM_KINDS = ("ItemWeapon", "ItemArmor", "ItemSpecial", "ItemMisc")   # 음식·소모품은 흔한 말과 겹쳐 뺍니다
# 조사(이름 뒤에 붙여 쓰는 말)의 닫힌 목록. 긴 것부터 봅니다.
# 어미("할게요", "라")는 닉네임의 일부일 수 있고 다른 낱말을 만들기도 해서("모자라") 넣지 않습니다.
PARTICLES = ("이에요", "한테", "에게", "까지", "부터", "처럼", "이랑", "하고", "이나", "이면", "이야", "인데", "에서",
             "으로", "예요", "보다", "이라", "이고", "이지", "이든",
             "랑", "은", "는", "이", "가", "을", "를", "과", "와", "도", "의", "로", "에", "만", "면", "야", "요", "인")
VOCAB_KINDS = ("용어", "역할군", "무기군")      # 게임 데이터 이름이 아닌 게임 용어
# 한 글자 말은 실험체(얀)와 용어(탱, 활)만 받습니다. 재료 '못'·'천'은 흔한 말과 겹칩니다
ONE_LETTER_KINDS = ("실험체", *VOCAB_KINDS)
REFRESH_SECONDS = 6 * 3600
MAX_WINDOW = 3   # 띄어 쓴 이름은 최대 3덩어리까지 이어 봅니다
_CHUNK = re.compile(r"[^\W_]+")


def norm(text: str) -> str:
    """비교용: 글자와 숫자만 남기고 소문자로("큐브 워치" = "큐브워치", "AK-12" = "ak12")."""
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def strip_particle(word: str) -> str:
    """끝에 붙은 조사 하나를 뗍니다(없으면 그대로)."""
    for p in PARTICLES:
        if len(word) > len(p) and word.endswith(p):
            return word[: -len(p)]
    return word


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


def topic_particle(word: str) -> str:
    """'슈린' -> '은', '루치아' -> '는'. 한글로 끝나지 않으면 '은(는)'."""
    code = ord(word[-1]) - 0xAC00 if word else -1
    if not 0 <= code < 11172:
        return "은(는)"
    return "은" if code % 28 else "는"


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


@dataclass(frozen=True)
class Entry:
    name: str        # 정식 이름(용어는 풀어 쓴 말)
    kind: str        # 실험체 / 장비 / 재료 / 주 특성 / 부특성 / ... / 용어 / 역할군 / 무기군
    info: str = ""   # 기본 정보(역할군·부위·등급) 또는 용어의 한 줄 뜻

    @property
    def is_data(self) -> bool:
        return self.kind not in VOCAB_KINDS

    def describe(self, said: str = "") -> str:
        """이 말이 무엇인지: '장비(팔, 전설)', '스킬 증폭(스킬 피해를 올리는 능력치)', '역할군 원거리 딜러'."""
        if self.kind == "용어":
            if norm(said) == norm(self.name):
                return self.info or "게임 용어"
            return f"{self.name}({self.info})" if self.info else self.name
        if self.kind == "역할군":
            return f"역할군 {self.name}"
        return f"{self.kind}({self.info})" if self.info else self.kind


@dataclass(frozen=True)
class Hit:
    said: str                    # 질문에 쓰인 말(조사는 뗌)
    entries: tuple[Entry, ...]   # 같은 말이 여러 가지면 전부(미스릴 = 재료이자 티어)
    fuzzy: bool = False          # 비슷한 이름으로 찾았는지
    short: bool = False          # 실험체 이름을 줄여 부른 말로 보고 찾았는지("코렐" -> 코렐라인)

    @property
    def is_data(self) -> bool:
        return self.entries[0].is_data

    def text(self) -> str:
        """'큐브워치 → 큐브 워치 = 장비(팔, 전설)', '스증 = 스킬 증폭(...)'."""
        head = self.entries[0]
        arrow = f" → {head.name}" if head.is_data and self.said != head.name else ""   # 도구에는 정식 표기를 씀
        what = " / ".join(e.describe(self.said) for e in self.entries)
        note = " (비슷한 이름, 오타일 수 있음)" if self.fuzzy else " (줄여 부른 이름으로 보임)" if self.short else ""
        return f"{self.said}{arrow} = {what}{note}"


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


class Lexicon:
    def __init__(self, db: Database) -> None:
        self.entries: dict[str, list[Entry]] = {}
        self._add_game_data(db)
        self._add_vocabulary()
        self.by_jamo = {jamo(key): es[0] for key, es in self.entries.items() if es[0].is_data}
        self.characters = tuple(dict.fromkeys(es[0].name for es in self.entries.values() if es[0].kind == "실험체"))

    def _add(self, e: Entry, word: str | None = None) -> None:
        key = norm(word or e.name)
        if len(key) < (1 if e.kind in ONE_LETTER_KINDS else 2):
            return
        olds = self.entries.setdefault(key, [])
        for i, old in enumerate(olds):
            # 게임 데이터 이름은 말 하나에 하나만(먼저 넣은 종류), 용어는 종류마다 하나만 둡니다.
            # 같은 종류가 또 오면(모드 전용 사본 등) 정보가 빈 것만 정보가 있는 것으로 바꿉니다.
            if old.kind == e.kind or (old.is_data and e.is_data):
                if old.kind == e.kind and not old.info and e.info:
                    olds[i] = e
                return
        olds.append(e)

    def _add_game_data(self, db: Database) -> None:
        gd = GameData(db)
        items = {r["code"]: r for r in db.execute(
            "SELECT code, kind, grade, weapon_type, armor_type FROM gd_item WHERE kind = ANY(%s)", (list(ITEM_KINDS),))}
        # 겹치는 이름은 실험체 > 특성 > 장비 순으로 남깁니다
        for code, name in gd.character_names.items():
            role1, role2 = gd.character_roles.get(code, (None, None))
            weapons = gd.character_weapons(code)
            parts = [ROLE_KO.get(role1, role1) if role1 else None,
                     f"보조 {ROLE_KO.get(role2, role2)}" if role2 else None,
                     "무기 " + "·".join(weapons) if weapons else None]
            entry = Entry(name, "실험체", ", ".join(p for p in parts if p))
            self._add(entry)
            if "&" in name:   # '데비&마를렌'은 한쪽 이름만 불러도 같은 실험체
                for part in name.split("&"):
                    self._add(entry, part)
        used = _used_traits(db)
        for code, name in gd.trait_names.items():
            group = gd.trait_group(code)
            self._add(Entry(name, _trait_kind(code, used), group if group and group != "None" else ""))
        for code, name in gd.item_names.items():
            r = items.get(code)
            if r is None:
                continue
            grade = GRADE_KO.get(r["grade"] or "", "")
            if r["kind"] == "ItemWeapon":
                slot = "무기 " + WEAPON_ENUM_KO.get(r["weapon_type"] or "", r["weapon_type"] or "")
            elif r["kind"] == "ItemArmor":
                slot = ARMOR_KO.get(r["armor_type"] or "", "방어구")
            else:
                self._add(Entry(name, "재료", grade))
                continue
            self._add(Entry(name, "장비", ", ".join(p for p in (slot.strip(), grade) if p)))

    def _add_vocabulary(self) -> None:
        for term, meaning in TERMS.items():
            self._add(Entry(term, "용어", meaning))
        for word, term in ALIASES.items():
            self._add(Entry(term, "용어", TERMS.get(term, "")), word)
        for word, roles in ROLE_ALIASES.items():
            self._add(Entry(" + ".join(ROLE_KO[r] for r in roles), "역할군"), word)
        for name in WEAPON_ENUM_KO.values():
            self._add(Entry(name, "무기군"))

    def _match(self, text: str, particles: bool = True) -> tuple[str, tuple[Entry, ...]] | None:
        """(조사를 뗀 말, 사전 항목들). 말 전체가 사전의 말과 같을 때만."""
        key = norm(text)
        if key in self.entries:
            return text, tuple(self.entries[key])
        if particles:
            for p in PARTICLES:
                if key.endswith(p) and key[: -len(p)] in self.entries:
                    return text[: -len(p)], tuple(self.entries[key[: -len(p)]])
        return None

    def lookup(self, text: str, particles: bool = True) -> tuple[Entry, ...]:
        """이 말 전체가 사전에 있으면 그 항목들(없으면 빈 튜플)."""
        found = self._match(text.strip(), particles)
        return found[1] if found else ()

    def short_for(self, text: str) -> tuple[Entry, ...]:
        """실험체 이름을 앞에서부터 줄여 부른 말이면 그 실험체("코렐" -> 코렐라인, "데비" -> 데비&마를렌).
        두 글자 이상이고 한 실험체로만 좁혀질 때만 받습니다. 메시지의 아무 낱말에나 쓰면 흔한 말이 걸리므로
        ("아이" -> 아이솔), 질문의 대상으로 짚인 말에만 씁니다."""
        for word in dict.fromkeys((norm(text), norm(strip_particle(text.strip())))):
            if len(word) < 2:
                continue
            names = [name for name in self.characters if norm(name).startswith(word)]
            if len(names) == 1:
                return tuple(self.entries[norm(names[0])])
        return ()

    def _fuzzy(self, token: str) -> Entry | None:
        if len(token) < 3 or not re.search(r"[가-힣]", token):
            return None
        target = jamo(token)
        limit = 2 if len(token) >= 5 else 1
        best: list[tuple[int, Entry]] = []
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

    def find(self, question: str) -> list[Hit]:
        """질문에서 찾은 사전의 말. 질문 순서대로, 같은 이름은 한 번만."""
        question = question or ""
        chunks = list(_CHUNK.finditer(question))
        out: list[Hit] = []
        seen: set[tuple[Entry, ...]] = set()
        i = 0
        while i < len(chunks):
            hit, width = None, 1
            for w in range(min(MAX_WINDOW, len(chunks) - i), 0, -1):
                found = self._match(question[chunks[i].start():chunks[i + w - 1].end()])
                if found:
                    hit, width = Hit(*found), w
                    break
            if hit is None:
                e = self._fuzzy(norm(chunks[i].group()))
                if e:
                    hit = Hit(chunks[i].group(), (e,), fuzzy=True)
            if hit and hit.entries not in seen:
                seen.add(hit.entries)
                out.append(hit)
            i += width
        return out


_cache: tuple[float, int, Lexicon] | None = None


def lexicon(db: Database) -> Lexicon:
    """게임 데이터로 만든 사전을 6시간마다 다시 만들어 씁니다."""
    global _cache
    now = time.monotonic()
    if _cache is None or now - _cache[0] > REFRESH_SECONDS or _cache[1] != id(db):
        _cache = (now, id(db), Lexicon(db))
    return _cache[2]


def describe_name(db: Database, text: str) -> str | None:
    """도구 쪽 교차 확인: 닉네임으로 받은 말이 게임 사전의 말이면 무엇인지 한 문장으로, 아니면 None.
    "'슈린'은 실험체 이름입니다", "'스증'은 게임 용어(스킬 증폭)입니다"."""
    text = (text or "").strip()
    parts = []
    for e in lexicon(db).lookup(text, particles=False):
        same = norm(text) == norm(e.name)
        if e.kind == "용어":
            parts.append("게임 용어" if same else f"게임 용어({e.name})")
        elif e.kind == "역할군":
            parts.append(f"역할군을 가리키는 말({e.name})")
        else:
            parts.append(f"{e.kind} 이름" if text == e.name else f"{e.kind} '{e.name}'")
    if not parts:
        return None
    return f"'{text}'{topic_particle(text)} {', '.join(parts)}입니다"
