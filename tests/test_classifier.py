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
