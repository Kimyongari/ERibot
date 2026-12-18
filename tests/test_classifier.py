from erbot.patchnotes.classifier import classify_block
from erbot.patchnotes.parser import extract_content, parse_content


def _classified(sample_html, dictionary):
    _, content = extract_content(sample_html)
    lines = []
    for block in parse_content(content).blocks:
        lines += classify_block(block, dictionary).lines
    return lines


def test_each_line_goes_to_its_own_entity(sample_html, dictionary):
    lines = _classified(sample_html, dictionary)
    got = {(c.entity.type, c.entity.name, c.target, c.text) for c in lines}

    assert ("character", "테스트맨", "시험 타격(Q)", "쿨다운 8초 → 7초") in got
    assert ("item", "시험의 팔찌", "", "스킬 증폭 73 → 70") in got
    assert ("item", "시험 반지", "유대 - [고유 장착 효과]", "지속 시간 1.5초 → 1초") in got
    assert ("trait", "시험 특성", "", "추가 피해 5% → 6%") in got
    assert ("item_skill", "번개 손길", "번개 손길 - [고유 장착 효과]", "피해량 30 → 25") in got


def test_area_lines_are_not_mistaken_for_item_changes(sample_html, dictionary):
    lines = _classified(sample_html, dictionary)
    area = [c for c in lines if c.category == "지역"]
    assert [(c.entity.type, c.entity.name) for c in area] == [("area", "창고")]


def test_mode_adjustment_stays_on_character_with_category(sample_html, dictionary):
    lines = _classified(sample_html, dictionary)
    cobalt = [c for c in lines if c.category == "코발트 프로토콜"]
    assert cobalt[0].entity.name == "테스트맨"
    assert cobalt[0].entity.code == 101


def test_whole_article_mode_comes_from_title(sample_html, dictionary):
    _, content = extract_content(sample_html)
    block = next(b for b in parse_content(content).blocks if b.category == "실험체")
    plain = classify_block(block, dictionary, "9.9 패치노트").lines[0]
    rumble = classify_block(block, dictionary, "9.9 패치노트 Part.3 - 럼블 아웃").lines[0]
    assert plain.category == "실험체"
    assert rumble.category == "럼블 아웃 · 실험체"


def test_codes_are_attached_from_dictionary(sample_html, dictionary):
    lines = _classified(sample_html, dictionary)
    codes = {c.entity.name: c.entity.code for c in lines}
    assert codes["시험의 팔찌"] == 2001
    assert codes["시험 특성"] == 7001


def test_new_character_intro_goes_to_character(dictionary):
    html = ('<h5 class="er-point-title">신규 실험체 - 테스트맨</h5>'
            "<p><span>활을 사용하는 새로운 실험체 <strong>테스트맨</strong>이 루미아 섬에 등장합니다.</span></p>"
            "<p><span>12월 1일(화)까지 랭크 대전에서 선택할 수 없습니다.</span></p>")
    lines = [c for block in parse_content(html).blocks for c in classify_block(block, dictionary).lines]
    assert {(c.entity.type, c.entity.name, c.entity.code) for c in lines} == {("character", "테스트맨", 101)}
    assert lines[0].target == "신규 실험체"


def _lines(html, dictionary):
    return [(c.entity.type, c.entity.name, c.entity.code, c.target, c.text)
            for block in parse_content(html).blocks for c in classify_block(block, dictionary).lines]


def _cat(name):
    return f'<h5 class="er-point-title">{name}</h5>'


def test_names_written_differently_resolve_to_the_dictionary_name(dictionary):
    """글의 표기가 사전과 달라도 같은 대상으로: 꼬리표, 띄어쓰기, 한 글자 차이."""
    html = (_cat("방어구") + "<ul>"
            "<li>시험의 팔찌 (신규 전설 등급)<ul><li>방어력 10</li></ul></li>"
            "<li>시험의팔찌<ul><li>방어력 10 → 12</li></ul></li>"
            "<li>시험의 팔치<ul><li>방어력 12 → 13</li></ul></li>"
            "<li>시험 반지 [테스트맨]<ul><li>공격력 5 → 4</li></ul></li></ul>")
    got = _lines(html, dictionary)
    assert [g[:3] for g in got] == [("item", "시험의 팔찌", 2001)] * 3 + [("item", "시험 반지", 2002)]
    assert got[3][3] == "[테스트맨]"                       # 실험체 전용 수치라는 표시는 세부 대상에 남음
    assert dictionary.resolve("item", "시험 반지2") is None and dictionary.resolve("item", "반지") is None


def test_one_line_change_matches_a_name_written_without_spaces(dictionary):
    html = (_cat("방어구") + "<ul><li>시험의팔찌 방어력 10 → 12</li>"
            "<li>시험의 팔찌-새벽 방어력 10 → 12</li>"
            "<li>시험의팔찌, 시험 반지 등 장신구가 조정됩니다.</li></ul>")
    got = _lines(html, dictionary)
    assert got[0] == ("item", "시험의 팔찌", 2001, "", "방어력 10 → 12")
    assert got[1][:3] == ("item", "시험의 팔찌", 2001)        # 사전에 '-새벽' 판이 없으면 본 아이템의 줄
    assert got[2][0] == "system"


def test_change_lines_and_sentences_do_not_become_entities(dictionary):
    """목록 윗줄이 변경 줄이나 설명 문장이면 새 아이템·특성으로 만들지 않습니다."""
    html = (_cat("음식") + "<ul><li>음식 제작 수량 2 → 3<ul><li>적용 음식: 감자 튀김</li></ul></li>"
            "<li>대부분의 음식 조합식이 변경됩니다.<ul><li>재료 하나로 만듭니다</li></ul></li>"
            "<li>옛날 빵<ul><li>조합식 추가: 빵 + 물</li></ul></li>"
            "<li>일반 등급 음식<ul><li>체력 회복량 300 → 400</li></ul></li></ul>"
            + _cat("아이템 추천 로직") + "<ul><li>추천 점수<ul><li>점수 기준이 바뀝니다</li></ul></li></ul>"
            + _cat("아이템") + "<h3>CCTV</h3><ul><li>골목길<ul><li>위치 변경</li></ul></li></ul>"
            "<h3>설치형 아이템</h3><ul><li>옛날 덫<ul><li>제작식이 사라집니다</li></ul></li></ul>"
            + _cat("무기") + "<p><strong>돌격 소총</strong></p>"
            "<ul><li>돌격 소총 무기군 기본 공격 피해량<ul><li>3연발 공격: 공격력의 30%</li></ul></li></ul>")
    got = _lines(html, dictionary)
    assert [(g[0], g[1]) for g in got] == [
        ("system", "음식"), ("system", "음식"), ("item", "옛날 빵"), ("system", "음식"),
        ("system", "아이템 추천 로직"), ("system", "CCTV"), ("item", "옛날 덫"), ("system", "돌격 소총")]


def test_sections_under_trait_category_follow_their_own_scope(dictionary):
    """공식 글은 '특성' 카테고리 아래에 전술 스킬·무기 스킬·야생동물 절을 두기도 합니다. 그 줄은 특성이 아닙니다."""
    html = (_cat("특성") + "<h3>전술 스킬</h3><p><strong>무효화</strong></p>"
            "<ul><li>이동 속도 증가 60% → 20/30%<ul><li>추가로 1초 동안 20%</li></ul></li></ul>"
            "<ul><li>치유의 바람 (신규)<ul><li>쿨다운 40초</li></ul></li></ul>"
            "<h3>무기 스킬</h3><ul><li>VF 의수 - VF 안정화(D)<ul><li>이동 속도 증가 20% → 25%</li></ul></li></ul>"
            "<h3>야생동물</h3><p><strong>곰</strong></p><ul><li>크레딧 획득량 5 → 4</li></ul>"
            + _cat("무기") + "<p><strong>창</strong></p>"
            "<ul><li>그림자 찌르기(D)<ul><li>피해량 100 → 120</li></ul></li></ul>")
    got = _lines(html, dictionary)
    assert [(g[0], g[1]) for g in got] == [
        ("system", "무효화"), ("system", "무효화"), ("system", "VF의수 - VF 안정화"), ("system", "야생동물"),
        ("system", "창 - 그림자 찌르기")]
    assert got[0][3] == "이동 속도 증가 60% → 20/30%"       # 변경 줄은 세부 대상으로 남음


def test_item_skill_takes_its_name_from_the_heading(dictionary):
    html = (_cat("아이템 스킬") + "<p><strong>광휘</strong></p>"
            "<ul><li>모든 피해 증가 12% → 스킬 피해 증가 12%<ul><li>전술 스킬에는 적용 안 됨</li></ul></li></ul>"
            "<p>적용 아이템: 검은 베일 - 진홍</p>"
            + _cat("아이템 스킬") + "<ul><li>번개 손길 - [고유 장착 효과]<ul><li>피해량 30 → 25</li></ul></li>"
            "<li>신속 - 산들바람<ul><li>쿨다운 10초 → 12초</li></ul></li></ul>")
    got = _lines(html, dictionary)
    assert [(g[0], g[1]) for g in got] == [("item_skill", "광휘"), ("item_skill", "광휘"),
                                           ("item_skill", "번개 손길"), ("item_skill", "신속 - 산들바람")]


def test_variant_lines_under_the_base_item_go_to_the_variant(dictionary):
    """'시험 반지' 아래 '진홍 공격 속도 ...' 줄은 '시험 반지-진홍'의 변경. 사전에 그 판이 없으면 본 아이템 그대로."""
    html = (_cat("방어구") + "<ul><li>시험 반지<ul><li>공격력 5 → 4</li><li>진홍 공격 속도 40% → 35%</li>"
            "<li>진홍<ul><li>방어력 3 → 4</li></ul></li><li>새벽 공격 속도 40% → 35%</li></ul></li>"
            "<li>시험 반지 - 진홍 공격력 5 → 6</li></ul>")
    got = _lines(html, dictionary)
    assert got.pop()[:5] == ("item", "시험 반지-진홍", 2003, "", "공격력 5 → 6")
    assert [g[:5] for g in got] == [
        ("item", "시험 반지", 2002, "", "공격력 5 → 4"),
        ("item", "시험 반지-진홍", 2003, "", "공격 속도 40% → 35%"),
        ("item", "시험 반지-진홍", 2003, "", "방어력 3 → 4"),
        ("item", "시험 반지", 2002, "", "새벽 공격 속도 40% → 35%")]
