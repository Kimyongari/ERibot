"""문서(docs/ER_API.md)에 정의된 코드표."""

import re

# 숙련(무기) 코드 -> 한국어. 경기 기록의 bestWeapon, masteryLevel 키
MASTERY_KO: dict[int, str] = {
    1: "글러브", 2: "톤파", 3: "방망이", 4: "채찍", 5: "투척", 6: "암기", 7: "활", 8: "석궁",
    9: "권총", 10: "돌격 소총", 11: "저격총", 13: "망치", 14: "도끼", 15: "단검", 16: "양손검",
    17: "폴암", 18: "쌍검", 19: "창", 20: "쌍절곤", 21: "레이피어", 22: "기타", 23: "카메라",
    24: "아르카나", 25: "VF의수",
}

# 데이터 테이블의 무기 타입 문자열 -> 한국어 (CharacterMastery.weapon1, ItemWeapon.weaponType)
WEAPON_ENUM_KO: dict[str, str] = {
    "Glove": "글러브", "Tonfa": "톤파", "Bat": "방망이", "Whip": "채찍", "HighAngleFire": "투척",
    "DirectFire": "암기", "Bow": "활", "CrossBow": "석궁", "Pistol": "권총", "AssaultRifle": "돌격 소총",
    "SniperRifle": "저격총", "Hammer": "망치", "Axe": "도끼", "OneHandSword": "단검",
    "TwoHandSword": "양손검", "Polearm": "폴암", "DualSword": "쌍검", "Spear": "창",
    "Nunchaku": "쌍절곤", "Rapier": "레이피어", "Guitar": "기타", "Camera": "카메라",
    "Arcana": "아르카나", "VFArm": "VF의수",
}

MATCHING_MODE_KO: dict[int, str] = {
    2: "일반", 3: "랭크", 5: "연습", 6: "코발트 프로토콜", 8: "스쿼드 럼블", 9: "론울프",
    11: "스쿼드 럼블 코발트", 12: "멀티 연습", 13: "럼블 아웃",
}

TRAIT_GROUP_KO: dict[str, str] = {
    "Havoc": "파괴", "Fortification": "저항", "Support": "지원", "Chaos": "혼돈",
}

# 공식 역할군(Character 표 charArcheType1/2). 이름은 언어 파일 CharArchetype/* 기준이고,
# 이용자가 흔히 쓰는 말(브루저, 서포터)을 괄호로 붙입니다. 표기 'Assasin'은 게임 데이터 철자 그대로.
ROLE_KO: dict[str, str] = {
    "Tanker": "탱커", "Warrior": "전사(브루저)", "Assasin": "암살자", "Mage": "스킬 딜러",
    "Marksman": "원거리 딜러", "Supporter": "지원가(서포터)",
}
# 이용자 표현 -> 역할군(공백 빼고 소문자로 비교). '딜러'는 스킬 딜러와 원거리 딜러를 함께 봅니다.
ROLE_ALIASES: dict[str, tuple[str, ...]] = {
    **{w: ("Tanker",) for w in ("탱커", "탱", "탱커형", "tank", "tanker")},
    **{w: ("Warrior",) for w in ("전사", "브루저", "투사", "warrior", "bruiser")},
    **{w: ("Assasin",) for w in ("암살자", "암살", "어쌔신", "어새신", "assassin", "assasin")},
    **{w: ("Mage",) for w in ("스킬딜러", "스킬딜", "스증딜러", "메이지", "마법사", "법사", "mage")},
    **{w: ("Marksman",) for w in ("원거리딜러", "원딜", "원거리", "평타딜러", "marksman", "adc")},
    **{w: ("Supporter",) for w in ("지원가", "서포터", "서폿", "서포트", "힐러", "support", "supporter")},
    **{w: ("Mage", "Marksman") for w in ("딜러", "dealer")},
}


def parse_role(text: str | None) -> tuple[str, ...] | str | None:
    """'서포터' -> ('Supporter',). 비었으면 None, 모르는 말이면 안내 문장."""
    if not text or not text.strip():
        return None
    key = re.sub(r"\s+", "", text).lower().removesuffix("실험체").removesuffix("포지션").removesuffix("역할")
    if key in ROLE_ALIASES:
        return ROLE_ALIASES[key]
    known = ", ".join(dict.fromkeys(ROLE_KO.values()))
    return f"'{text}' 역할군을 모릅니다. 가능한 값: {known}, 딜러(스킬 딜러 + 원거리 딜러)"


ITEM_TABLES = ("ItemWeapon", "ItemArmor", "ItemSpecial", "ItemConsumable", "ItemMisc")
SYNC_TABLES = ("Character", "CharacterMastery", "Trait", "Season", *ITEM_TABLES)
L10N_PREFIXES = ("Character/Name/", "Item/Name/", "Trait/Name/", "Skill/Group/Name/")
# 경기 기록의 지역 코드(placeOfDeath, placeOfStart) -> 이름. 출처: Open API 데이터 표 Area와 언어 파일 Area/Name/*
# (2026-12-02 확인: 금지 구역 사망 기록의 지역 이름 Hospital과 코드 120이 일치)
AREA_KO = {10: "항구", 20: "창고", 30: "연못", 40: "개울", 50: "모래사장", 60: "고급 주택가", 70: "골목길",
           80: "주유소", 90: "호텔", 100: "경찰서", 110: "소방서", 120: "병원", 130: "절", 140: "양궁장", 150: "묘지",
           160: "숲", 170: "공장", 180: "성당", 190: "학교", 200: "바지선", 1000: "연구소"}
