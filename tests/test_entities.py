from erbot.gamedata.entities import EntityIndex, jamo
from tests.kg_fixture import seed


def test_entity_hint_finds_game_names_not_nicknames(conn):
    seed(conn)
    conn.execute("UPDATE gd_item SET armor_type = 'Chest' WHERE code = 300")
    conn.execute("INSERT INTO mt_build_summary(patch, character, weapon, rp_bucket, kind, slot, code, games, wins,"
                 " top3, rank_sum) VALUES ('3.0', 1, 5, 6000, 'trait', 0, 7001, 1, 0, 0, 4),"
                 " ('3.0', 1, 5, 6000, 'sub', 0, 7101, 1, 0, 0, 4), ('3.0', 1, 5, 6000, 'sub', 1, 7102, 1, 0, 0, 4)")
    idx = EntityIndex(conn)
    hint = idx.hint("시험투척기랑 시험 갑옷 가는 테스트맨 어때")
    assert hint.startswith("[질문 속 게임 이름")
    assert "시험투척기랑 → 시험 투척기 = 장비(무기" in hint and "영웅" in hint
    assert "시험 갑옷 = 장비(옷, 영웅)" in hint
    assert "테스트맨 = 실험체(스킬 딜러, 보조 지원가(서포터)" in hint
    assert "닉네임이 아니라" in hint
    assert "시험 순환 = 부특성(파괴)" in idx.hint("시험순환 vs 시험 탄환")
    assert "주 특성(파괴)" in idx.hint("시험 특성 좋아?")
    assert idx.hint("테스트맨장인 전적") is None          # 덩어리 전체가 이름이 아니면 닉네임일 수 있음
    assert idx.hint("코깜기니 분석해줘") is None
    typo = idx.hint("시험 갑웃 승률")
    assert "시험 갑웃 → 시험 갑옷" not in (typo or "")      # 띄어 쓴 두 덩어리는 오타로 잇지 않음
    assert "→ 시험 갑옷" in idx.hint("시험갑웃 승률") and "비슷한 이름" in idx.hint("시험갑웃 승률")
    assert jamo("값") == "값"
