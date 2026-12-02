"""문서(docs/ER_API.md)에 정의된 코드표."""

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

ITEM_TABLES = ("ItemWeapon", "ItemArmor", "ItemSpecial", "ItemConsumable", "ItemMisc")
SYNC_TABLES = ("Character", "CharacterMastery", "Trait", "Season", *ITEM_TABLES)
L10N_PREFIXES = ("Character/Name/", "Item/Name/", "Trait/Name/", "Skill/Group/Name/")
# 경기 기록의 지역 코드(placeOfDeath, placeOfStart) -> 이름. 출처: Open API 데이터 표 Area와 언어 파일 Area/Name/*
# (2026-12-02 확인: 금지 구역 사망 기록의 지역 이름 Hospital과 코드 120이 일치)
AREA_KO = {10: "항구", 20: "창고", 30: "연못", 40: "개울", 50: "모래사장", 60: "고급 주택가", 70: "골목길",
           80: "주유소", 90: "호텔", 100: "경찰서", 110: "소방서", 120: "병원", 130: "절", 140: "양궁장", 150: "묘지",
           160: "숲", 170: "공장", 180: "성당", 190: "학교", 200: "바지선", 1000: "연구소"}
