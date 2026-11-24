from erbot.patchnotes.parser import extract_content, parse_content


def test_extract_title_and_content(sample_html):
    title, content = extract_content(sample_html)
    assert title == "2026.01.01 - 9.9 패치노트"
    assert "er-article-detail__content" in content


def test_blocks_follow_category_heading_and_list_structure(sample_html):
    title, content = extract_content(sample_html)
    parsed = parse_content(content, title)
    by_key = {(b.category, b.heading): b for b in parsed.blocks}

    character = by_key[("실험체", "테스트맨")]
    assert character.comments[0].startswith("테스트맨의 교전 능력을 보완합니다.")
    assert [(line.path, line.text) for line in character.lines] == [
        (("시험 타격(Q)",), "피해량 10/20 → 15/25"),
        (("시험 타격(Q)",), "쿨다운 8초 → 7초"),
    ]

    armor = by_key[("방어구", "팔/장식")]
    assert armor.lines[0].text == "시험의 팔찌 스킬 증폭 73 → 70"
    assert armor.lines[1].path == ("시험 반지", "유대 - [고유 장착 효과]")

    gameplay = by_key[("게임플레이", "")]
    assert gameplay.section == "크레딧"


def test_intro_paragraph_is_kept_as_a_line(sample_html):
    _, content = extract_content(sample_html)
    parsed = parse_content(content)
    assert parsed.blocks[0].lines[0].text.startswith("9.9 업데이트는")
