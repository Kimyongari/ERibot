import pytest

from erbot.agent.agent import ensure_version_footer
from erbot.patchnotes import temporal
from erbot.patchnotes.facts import build_facts, direction_of, parse_fact
from tests.kg_fixture import seed


@pytest.mark.parametrize(
    ("text", "attribute", "before", "after", "direction"),
    [
        ("쿨다운 11/10.5/10초 → 13/12.5/12초", "쿨다운", "11/10.5/10초", "13/12.5/12초", "nerf"),
        ("기본 체력 930 → 900", "기본 체력", "930", "900", "nerf"),
        ("받는 피해량 99% → 101%", "받는 피해량", "99%", "101%", "nerf"),
        ("받는 피해 감소 50% → 55%", "받는 피해 감소", "50%", "55%", "buff"),
        ("쿨다운 회복 속도 증가 40% → 30%", "쿨다운 회복 속도 증가", "40%", "30%", "nerf"),
        ("등급: 고급 → 희귀", "등급", "고급", "희귀", "change"),
        ("단검(D2) 적 이동 속도 감소 30/40/50% → 20/25/30%", "단검(D2) 적 이동 속도 감소", "30/40/50%",
         "20/25/30%", "nerf"),
        ("발동 조건 현재 체력 60% 이상 → 현재 체력 70% 이상", "발동 조건 현재 체력", "60% 이상",
         "현재 체력 70% 이상", "change"),
    ],
)
def test_parse_fact(text, attribute, before, after, direction):
    fact = parse_fact(text)
    assert (fact.attribute, fact.before, fact.after, fact.direction) == (attribute, before, after, direction)


def test_parse_fact_rejects_non_value_lines():
    assert parse_fact("이제 무기 스킬은 자동으로 레벨 업 됩니다.") is None
    assert parse_fact("A → B → C") is None
    assert parse_fact("기존: 7/14 레벨 → 5/10/15 레벨") is None   # 속성 이름이 없는 줄


def test_mixed_direction_is_change():
    assert direction_of("피해량", "10/20", "12/18") == "change"


@pytest.fixture
def facts_db(conn):
    seed(conn)
    build_facts(conn)
    return conn


def test_timeline_links_validity_and_revert(facts_db):
    rows = facts_db.execute(
        "SELECT patch_seq, valid_to_seq, reverted FROM pn_fact WHERE attribute = '쿨다운' ORDER BY patch_seq"
    ).fetchall()
    assert [tuple(r) for r in rows] == [(1, 2, 0), (2, 4, 0), (4, None, 1)]  # 3.0에서 1.0 때 값으로 되돌림


def test_value_at_past_version_and_footer(facts_db):
    text = temporal.value_at(facts_db, "테스트맨", "Q 쿨다운", "2.0a")
    assert "**11/10/9초**" in text and "2.0(2025-02-01)부터" in text
    assert text.endswith("📌 기준: 2.0a 패치 (2025-02-02)")


def test_value_at_defaults_to_latest(facts_db):
    text = temporal.value_at(facts_db, "테스트맨", "쿨다운")
    assert "**12/11/10초**" in text and "저장된 최신" in text


def test_value_before_first_change(facts_db):
    text = temporal.value_at(facts_db, "테스트맨", "기본 체력", "1.0")
    assert "**900**" in text and "3.0(2025-03-01) 이전 값" in text


def test_mode_facts_are_separate(facts_db):
    assert "입히는 피해량" not in temporal.value_at(facts_db, "테스트맨")
    assert "100%" in temporal.value_at(facts_db, "테스트맨", mode="코발트 프로토콜")


def test_unknown_version_suggests_nearby(facts_db):
    assert "비슷한 버전" in temporal.value_at(facts_db, "테스트맨", "쿨다운", "2.9")


def test_reverted_changes(facts_db):
    assert "테스트맨 [시험 타격(Q)] 쿨다운" in temporal.reverted_changes(facts_db)


def test_version_footer_is_added_only_when_missing():
    assert ensure_version_footer("답", ["patchnotes__get_value_at"], "13.1 패치").endswith("📌 기준: 13.1 패치")
    assert ensure_version_footer("답\n📌 기준: 9.5", ["graph__x"], "13.1") == "답\n📌 기준: 9.5"
    # 이름 확인만 한 답(예: 닉네임을 못 찾음)에는 붙이지 않음
    name_check = ["patchnotes__find_entities", "records__get_player_summary"]
    assert ensure_version_footer("못 찾음", name_check, "13.2") == "못 찾음"
    assert ensure_version_footer("답", ["records__get_recent_matches"], "13.1") == "답"


def test_search_finds_mode_adjustments_by_category(facts_db):
    from erbot.patchnotes import queries

    text = queries.search_changes(facts_db, "코발트")
    assert "테스트맨" in text and "(모드 전용: 코발트 프로토콜)" in text and "입히는 피해량" in text


def test_change_history_narrows_by_skill_slot(facts_db):
    from erbot.patchnotes import queries

    by_slot = queries.change_history(facts_db, "테스트맨 Q")       # 이름 뒤에 스킬 칸
    explicit = queries.change_history(facts_db, "테스트맨", skill="Q")
    for text in (by_slot, explicit):
        assert "스킬 '(Q)' 관련만" in text and "쿨다운" in text and "기본 체력" not in text


def test_search_changes_by_item_slot(conn):
    from erbot.patchnotes import queries
    from tests.kg_fixture import seed

    seed(conn)
    conn.execute("UPDATE gd_item SET armor_type = 'Leg' WHERE code = 300")   # 시험 갑옷을 신발로
    conn.execute("UPDATE pn_entity SET code = NULL WHERE name = '시험 갑옷'")  # 코드가 없어도 이름으로 찾음
    shoes = queries.search_changes(conn, "피해", slot="다리")
    assert "[아이템·다리(신발)] 시험 갑옷" in shoes and "부위 '다리'" in shoes
    assert "변경 기록이 없습니다" in queries.search_changes(conn, "피해", slot="머리")
    assert "[아이템·무기] 시험 공" in queries.search_changes(conn, "공격력")
    assert "부위 다리" in queries.find_entities(conn, "시험 갑옷")


def test_this_patch_means_base_patch_plus_hotfixes(conn):
    from erbot.app import latest_patch_label
    from erbot.patchnotes.repository import PatchNoteRepository
    from tests.kg_fixture import seed

    seed(conn)
    conn.execute("INSERT INTO pn_patch(article_id, version, title, kind, published_at, updated_at, url, content_hash,"
                 " parsed_at) VALUES (99, '3.0a', '3.0a 핫픽스', 'hotfix', '2025-03-05', '2025-03-05', '', '', '')")
    repo = PatchNoteRepository(conn)
    assert repo.latest_base_version() == "3.0"                       # 핫픽스가 최신이어도 본 패치
    assert [a["version"] for a in repo.articles_for("latest")] == ["3.0", "3.0a"]
    assert latest_patch_label(conn).startswith("3.0 패치") and "핫픽스 3.0a 포함" in latest_patch_label(conn)
