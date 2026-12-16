from erbot.gamedata.entities import Lexicon, describe_name, jamo, norm, strip_particle
from erbot.gamedata.glossary import ALIASES, SEARCH_SYNONYMS, TERMS
from erbot.records.service import not_found_text
from tests.kg_fixture import seed


def _texts(lex: Lexicon, question: str) -> list[str]:
    return [h.text() for h in lex.find(question)]


def _seed(conn) -> None:
    seed(conn)
    conn.execute("UPDATE gd_item SET armor_type = 'Chest' WHERE code = 300")
    conn.execute("INSERT INTO mt_build_summary(patch, character, weapon, rp_bucket, kind, slot, code, games, wins,"
                 " top3, rank_sum) VALUES ('3.0', 1, 5, 6000, 'trait', 0, 7001, 1, 0, 0, 4),"
                 " ('3.0', 1, 5, 6000, 'sub', 0, 7101, 1, 0, 0, 4), ('3.0', 1, 5, 6000, 'sub', 1, 7102, 1, 0, 0, 4)")
    # 용어와 겹치는 이름, 한 글자 이름
    conn.executemany("INSERT INTO gd_l10n(key, value) VALUES (%s, %s)", [
        ("Item/Name/400", "망치"), ("Item/Name/500", "못"), ("Item/Name/600", "미스릴"), ("Character/Name/3", "얀"),
        ("Character/Name/4", "하나&두리")])
    conn.execute("INSERT INTO gd_item(code, kind, grade, weapon_type) VALUES (400, 'ItemWeapon', 'Common', 'Hammer'),"
                 " (500, 'ItemMisc', 'Common', NULL), (600, 'ItemMisc', 'Rare', NULL)")
    conn.execute("INSERT INTO gd_character(code, weapon_codes, role1) VALUES (3, '[\"Tonfa\"]', 'Warrior'),"
                 " (4, '[\"Pistol\"]', 'Marksman')")


def test_lexicon_finds_game_data_names(conn):
    _seed(conn)
    lex = Lexicon(conn)
    found = _texts(lex, "시험투척기랑 시험 갑옷 가는 테스트맨 어때")
    assert found[0].startswith("시험투척기 → 시험 투척기 = 장비(무기 투척, 영웅)")   # 붙여 써도, 조사가 붙어도
    assert found[1] == "시험 갑옷 = 장비(옷, 영웅)"
    assert found[2] == "테스트맨 = 실험체(스킬 딜러, 보조 지원가(서포터), 무기 투척)"
    assert "시험순환 → 시험 순환 = 부특성(파괴)" in _texts(lex, "시험순환 vs 시험 탄환")
    assert _texts(lex, "시험 특성 좋아?")[0] == "시험 특성 = 주 특성(파괴)"   # 긴 이름이 용어 '특성'보다 먼저
    assert _texts(lex, "하나 승률") == ["하나 → 하나&두리 = 실험체(원거리 딜러, 무기 권총)"]
    assert jamo("값") == "\u1100\u1161\u11b9"
    assert norm("AK-12") == norm("ak 12") == "ak12"


def test_lexicon_whole_chunk_only_and_typos(conn):
    _seed(conn)
    lex = Lexicon(conn)
    assert lex.find("테스트맨장인 전적") == []          # 덩어리 전체가 이름이 아니면 닉네임일 수 있음
    assert lex.find("코깜기니 분석해줘") == []
    assert lex.find("시험 갑웃 승률") == []            # 띄어 쓴 두 덩어리는 오타로 잇지 않음
    typo = lex.find("시험갑웃 승률")[0]
    assert typo.fuzzy and typo.text() == "시험갑웃 → 시험 갑옷 = 장비(옷, 영웅) (비슷한 이름, 오타일 수 있음)"
    assert _texts(lex, "얀 승률") == ["얀 = 실험체(전사(브루저), 무기 톤파)"]   # 한 글자 실험체
    assert lex.find("기춘이 메테오 못 가던데") == [lex.find("메테오")[0]]        # 재료 '못'은 흔한 말이라 뺌
    assert [strip_particle(w) for w in ("가을이랑", "모자라", "의")] == ["가을", "모자라", "의"]


def test_lexicon_knows_game_vocabulary(conn):
    _seed(conn)
    lex = Lexicon(conn)
    hit = lex.find("스증 캐릭터 추천해줘")[0]
    assert not hit.is_data and hit.text().startswith("스증 = 스킬 증폭(스킬 피해를 올리는 능력치")
    assert _texts(lex, "임안이 뭐야?") == [f"임안 = 임시 안전지대({TERMS['임시 안전지대']})"]
    assert _texts(lex, "임시 안전지대가 뭐야") == [f"임시 안전지대 = {TERMS['임시 안전지대']}"]
    assert [h.said for h in lex.find("알파, 오메가, 위클라인 박사 언제 나와?")] == ["알파", "오메가", "위클라인 박사"]
    assert _texts(lex, "원딜 추천") == ["원딜 = 역할군 원거리 딜러"]
    assert _texts(lex, "브루저") == [f"브루저 = {TERMS['브루저']} / 역할군 전사(브루저)"]
    assert _texts(lex, "투척 테스트맨")[0] == "투척 = 무기군"
    # 게임 데이터 이름이면서 용어인 말은 둘 다 알려 줌
    assert _texts(lex, "망치 뭐가 좋아") == ["망치 = 장비(무기 망치, 일반) / 무기군"]
    assert _texts(lex, "미스릴") == [f"미스릴 = 재료(희귀) / {TERMS['미스릴']}"]
    assert lex.find("top 3 비율")[0].entries[0].name == "TOP3"


def test_describe_name_for_tool_cross_check(conn):
    _seed(conn)
    assert describe_name(conn, "스증") == "'스증'은 게임 용어(스킬 증폭)입니다"
    assert describe_name(conn, "테스트맨") == "'테스트맨'은 실험체 이름입니다"
    assert describe_name(conn, "시험투척기") == "'시험투척기'는 장비 '시험 투척기'입니다"
    assert describe_name(conn, "루트") == "'루트'는 게임 용어입니다"
    assert describe_name(conn, "서폿") == "'서폿'은 역할군을 가리키는 말(지원가(서포터))입니다"
    assert describe_name(conn, "테스트맨장인") is None and describe_name(conn, "테스트맨은") is None
    assert describe_name(conn, "코깜기니") is None and describe_name(conn, "") is None
    # 전적 도구가 닉네임을 못 찾았을 때의 안내에 그대로 들어감
    assert "'테스트맨'은 실험체 이름입니다" in not_found_text(conn, "테스트맨")
    assert not_found_text(conn, "가을").startswith("'가을' 닉네임을 찾지 못했습니다")


def test_glossary_is_one_source():
    # 패치노트 검색이 쓰던 줄임말 확장은 그대로(바뀌면 BM25 질의가 달라짐)
    assert SEARCH_SYNONYMS == {
        "방관": "방어 관통", "쿨감": "쿨다운 감소", "쿨": "쿨다운", "평타": "기본 공격", "딜": "피해량",
        "딜량": "피해량", "너프": "하향", "버프": "상향", "이속": "이동 속도", "공속": "공격 속도",
        "치확": "치명타 확률", "치피": "치명타 피해량", "흡혈": "생명력 흡수", "체젠": "체력 재생",
        "스증": "스킬 증폭", "궁": "궁극기", "신발": "다리", "모자": "머리"}
    assert not set(ALIASES) & set(TERMS)
    # 티어 줄임말은 통계 도구(meta/tiers.py)가 알아듣는 말과 같은 티어를 가리켜야 함
    from erbot.meta.tiers import _ALIASES as tier_aliases
    for word, tier in tier_aliases.items():
        if word.isascii():
            continue
        assert tier in TERMS and (word == tier or ALIASES[word] == tier), word
