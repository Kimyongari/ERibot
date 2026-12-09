"""작은 가상 게임 데이터 + 패치노트. 시점 사실과 지식그래프 테스트가 함께 씁니다.

실험체 '테스트맨'(투척) / 무기 '시험 투척기'(재료: 시험 공) / 방어구 '시험 갑옷'(고유 효과 '굳건함')
패치 1.0 -> 2.0 -> 2.0a(핫픽스) -> 3.0
"""

from erbot.common.db import Database

PATCHES = [(1, "1.0", "2025-01-01"), (2, "2.0", "2025-02-01"), (3, "2.0a", "2025-02-02"), (4, "3.0", "2025-03-01")]

# (글, 대상 종류, 대상 이름, 코드, 분류, 세부 대상, 줄)
CHANGES = [
    (1, "character", "테스트맨", 1, "실험체", "시험 타격(Q)", "쿨다운 10/9/8초 → 12/11/10초"),
    (2, "character", "테스트맨", 1, "실험체", "시험 타격(Q)", "쿨다운 12/11/10초 → 11/10/9초"),
    (2, "item", "시험 공", 100, "무기", "", "공격력 5 → 7"),
    (3, "item", "시험 갑옷", 300, "방어구", "굳건함 - [고유 장착 효과]", "받는 피해 감소 5% → 8%"),
    (3, "item_skill", "굳건함", None, "아이템 스킬", "굳건함", "지속 시간 2초 → 3초"),
    (4, "character", "테스트맨", 1, "실험체", "시험 타격(Q)", "쿨다운 11/10/9초 → 12/11/10초"),
    (4, "character", "테스트맨", 1, "실험체", "", "기본 체력 900 → 950"),
    (4, "system", "무기 스킬", None, "무기 스킬", "투척 - 연막탄(D)", "투사체 속도 15m/s → 18m/s"),
    (4, "character", "테스트맨", 1, "코발트 프로토콜", "", "입히는 피해량 98% → 100%"),
]


def seed(conn: Database) -> None:
    with conn.transaction():
        conn.executemany("INSERT INTO gd_l10n(key, value) VALUES (%s, %s)", [
            ("Character/Name/1", "테스트맨"), ("Character/Name/2", "다른맨"),
            ("Item/Name/100", "시험 공"), ("Item/Name/200", "시험 투척기"), ("Item/Name/300", "시험 갑옷"),
            ("Trait/Name/7001", "시험 특성"), ("Skill/Group/Name/1001100", "시험 타격"),
            ("Trait/Name/7101", "시험 순환"), ("Trait/Name/7102", "시험 탄환"), ("Trait/Name/7201", "시험 보조"),
        ])
        conn.execute("INSERT INTO gd_character(code, weapon_codes, role1, role2)"
                     " VALUES (1, '[\"HighAngleFire\"]', 'Mage', 'Supporter')")
        conn.execute("INSERT INTO gd_character(code, weapon_codes, role1) VALUES (2, '[\"Glove\"]', 'Warrior')")
        conn.executemany(
            "INSERT INTO gd_item(code, kind, grade, weapon_type, material1, material2)"
            " VALUES (%s, %s, %s, %s, %s, %s)", [
                (100, "ItemWeapon", "Common", "HighAngleFire", None, None),
                (200, "ItemWeapon", "Epic", "HighAngleFire", 100, None),
                (300, "ItemArmor", "Epic", None, None, None),
            ])
        conn.execute("INSERT INTO gd_trait(code, trait_group) VALUES (7001, 'Havoc'), (7101, 'Havoc'),"
                     " (7102, 'Havoc'), (7201, 'Support')")
        for aid, version, date in PATCHES:
            conn.execute(
                "INSERT INTO pn_patch(article_id, version, title, kind, published_at, updated_at, url, content_hash,"
                " parsed_at) VALUES (%s, %s, %s, %s, %s, %s, '', '', '')",
                (aid, version, f"{version} 패치노트", "hotfix" if version.endswith("a") else "patch", date, date))
        for seq, (aid, etype, name, code, category, target, text) in enumerate(CHANGES, 1):
            eid = conn.execute(
                "INSERT INTO pn_entity(type, name, code) VALUES (%s, %s, %s) ON CONFLICT(type, name)"
                " DO UPDATE SET code = excluded.code RETURNING id", (etype, name, code)).fetchone()[0]
            conn.execute("INSERT INTO pn_change(article_id, entity_id, category, section, target, text, seq)"
                         " VALUES (%s, %s, %s, '', %s, %s, %s)", (aid, eid, category, target, text, seq))
        tid = conn.execute("SELECT id FROM pn_entity WHERE name = '테스트맨'").fetchone()[0]
        conn.execute("INSERT INTO pn_comment(article_id, entity_id, text) VALUES (4, %s, %s)",
                     (tid, "쿨다운을 되돌립니다."))
