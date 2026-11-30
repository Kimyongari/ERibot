from erbot.graph.bm25 import BM25Index
from erbot.graph.morph import MorphAnalyzer, morph_tokens, parse, user_dict_lines


def test_parse_and_keep_content_morphemes_with_lemmas():
    raw = ["방관/NNP/*", "이/VCP/*", "올라갔/VV+EP/올라가/VV/*+았/EP/*", "던/ETM/*", "신발/NNG/*", "?/SF/*",
           "R/SL/*", "110/SN/*", "//SC/*", "량/XSN/*"]
    split = [r.split("/", 2) if not r.startswith("//") else ["/", "SC", "*"] for r in raw]
    line = "\t".join("\x1f".join(p) for p in split)
    morphs = parse(line)
    assert morphs[0] == ("방관", "NNP", "*") and morphs[-2] == ("/", "SC", "*")   # '/' 표면형도 안전하게 나눔
    assert morph_tokens(morphs) == ["방관", "올라가", "신발", "r", "110"]          # 조사·어미·기호·접사 버림, 원형


def test_user_dict_has_glossary_and_name_words():
    lines = user_dict_lines(["전기톱 살인마", "데비&마를렌", "R"])
    assert "패치,패치,패치,NNP" in lines and "전기톱,전기톱,전기톱,NNP" in lines and "데비,데비,데비,NNP" in lines
    assert not any(line.startswith("R,") for line in lines)                        # 한 글자는 넣지 않음


def test_query_expands_abbreviations_without_binary(monkeypatch):
    monkeypatch.setenv("ERBOT_KAGOME_BIN", "/nonexistent")
    an = MorphAnalyzer(binary=None)
    toks = an.query_tokens("방관 올라간 신발 11.5 패치")
    assert "11.5" in toks and "방관" in toks and "방어" in toks and "관통" in toks and "패치" not in toks


def test_bm25_ranks_rare_specific_terms_higher():
    rows = [
        ("a", ["가넷", "돌진", "속도", "쿨다운"], 3, "character", 0, 1, ""),
        ("b", ["레온", "쿨다운"], 2, "character", 1, 0, ""),
        ("c", ["가넷", "체력"], 1, "character", 1, 0, ""),
        ("d", ["코발트", "가넷", "돌진", "속도"], 4, "character", 0, 1, "코발트 프로토콜"),
    ]
    idx = BM25Index(rows)
    hits = idx.search(["돌진", "느리"], 3, keep=lambda m: m[4] == "")
    assert [d for d, _ in hits] == ["a"]                                           # 모드 문서는 거름
