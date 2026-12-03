from collections import Counter

import pytest

from erbot.config import get_settings
from erbot.graph.ontology import build_ontology, effect_name, item_skill_name
from erbot.graph.queries import DocRow, GraphQueries, Hit, keyword_tokens
from erbot.graph.service import rank_hits, resolve_scope, rrf
from erbot.patchnotes.facts import build_facts
from tests.kg_fixture import seed


@pytest.fixture
def kg_db(conn):
    seed(conn)
    build_facts(conn)
    return conn


def test_effect_and_item_skill_names():
    assert effect_name("깨달음 - 선봉장 - [고유 장착 효과] (신규)") == "선봉장"
    assert effect_name("새벽 > 영혼 수확 - [고유 장착 효과]") == "영혼 수확"
    assert effect_name("공격력") is None
    assert item_skill_name("근거리/원거리 구분", "근거리/원거리 구분 > 선고") == "선고"


def test_keyword_tokens_strip_particles_and_stopwords():
    assert keyword_tokens("최근 탱커들을 너프한 패치 알려줘") == ["탱커", "너프한"]


def test_ontology_structure(kg_db):
    g = build_ontology(kg_db)
    edges = {(e.label, e.start, e.end) for e in g.edges}
    assert ("USES_WEAPON", "character:1", "weapon:HighAngleFire") in edges
    assert ("MATERIAL_OF", "item:100", "item:200") in edges
    assert ("FOR_WEAPON", "item:200", "weapon:HighAngleFire") in edges
    assert ("HAS_SKILL", "character:1", "skill:1:시험 타격") in edges
    assert ("HAS_EFFECT", "item:300", "effect:굳건함") in edges
    # 무기 스킬 줄은 무기군 노드로, 실험체 스킬 줄은 스킬 노드로도 이어집니다
    assert ("CHANGED_IN", "weapon:HighAngleFire", "patch:4") in edges
    assert ("CHANGED_IN", "skill:1:시험 타격", "patch:1") in edges
    modes = {e.props["mode"] for e in g.edges if e.label == "CHANGED_IN" and e.start == "character:1"}
    assert modes == {"", "코발트 프로토콜"}


def test_ontology_docs_carry_direction_and_comment(kg_db):
    doc = next(d for d in build_ontology(kg_db).docs if d.entity_name == "테스트맨" and d.version == "3.0"
               and not d.mode)
    assert (doc.buff, doc.nerf) == (1, 1)   # 체력 상향, 쿨다운 하향
    assert "쿨다운을 되돌립니다" in doc.embed_text and doc.embed_text.startswith("3.0 패치(2025-03-01)")


def test_scope_includes_hotfixes(kg_db):
    scope = resolve_scope(kg_db, "2.0")
    assert scope.article_ids == [2, 3] and "핫픽스 2.0a" in scope.label
    assert resolve_scope(kg_db, None).article_ids == [4]
    assert resolve_scope(kg_db, "9.9") is None


def _doc(doc_id: str, seq: int = 1) -> DocRow:
    return DocRow(doc_id, 1, "1.0", "2025-01-01", seq, "character", doc_id, None, "", 0, 0, "", "")


def test_rrf_rewards_agreement():
    fused = rrf([[_doc("a"), _doc("b"), _doc("c")], [_doc("c"), _doc("a")]])
    assert [d.doc_id for d in fused] == ["a", "c", "b"]


def test_rank_hits_weights_usage_and_hops():
    usage = {"characters": Counter({"테스트맨": 10}), "weapons": Counter({"투척": 10}),
             "items": Counter({"시험 투척기": 2}), "traits": Counter()}
    hits = [
        Hit("시험 공", "Item", "d1", 1, 0, "", ["시험 투척기", "재료 시험 공"], "material", "시험 투척기"),
        Hit("테스트맨", "Character", "d2", 0, 1, "", ["테스트맨"], "direct", "테스트맨"),
    ]
    ranked = rank_hits(hits, usage, 10)
    assert [r.hit.doc for r in ranked] == ["d2", "d1"]
    assert ranked[0].hit.path[0] == "테스트맨(10판)"


@pytest.fixture
def test_store(kg_db):
    """실제 그래프 DB가 있을 때만: 'erbot_test' 그래프에 적재하고 끝나면 지웁니다."""
    from erbot.graph.loader import load_graph
    from erbot.graph.store import GraphStore, GraphUnavailable

    url = get_settings().graph_db_url
    if not url:
        pytest.skip("그래프 DB 설정 없음")
    store = GraphStore(url, graph="erbot_test")
    try:
        store.ensure_schema()
    except GraphUnavailable:
        pytest.skip("그래프 DB에 연결할 수 없음")
    load_graph(store, build_ontology(kg_db))
    yield store
    store.conn.execute("SELECT ag_catalog.drop_graph('erbot_test', true)")
    store.close()


def test_cypher_multihop_and_briefing(test_store):
    q = GraphQueries(test_store)
    rows = q.item_to_characters(["patch:2"])   # 2.0: 재료 '시험 공' 상향 -> 완성품 '시험 투척기' -> 투척 -> 테스트맨
    assert {(r["ch"], r["top"], r["changed"]) for r in rows} >= {("테스트맨", "시험 투척기", "시험 공")}
    assert "다른맨" not in {r["ch"] for r in rows}
    hits = q.briefing_hits(["patch:2", "patch:3"], {"items": ["item:200", "item:300"]}, [])
    relations = {(h.relation, h.changed) for h in hits}
    assert ("material", "시험 공") in relations and ("effect", "굳건함") in relations
    weapon = q.briefing_hits(["patch:4"], {"weapons": ["weapon:HighAngleFire"], "characters": ["character:1"]},
                             ["코발트 프로토콜"])
    assert {h.relation for h in weapon} == {"weapon", "direct"}
    assert {h.mode for h in weapon if h.relation == "direct"} == {"", "코발트 프로토콜"}


class _FakeAnalyzer:
    version = "v2"

    def __init__(self) -> None:
        self.analyzed: list[str] = []

    def doc_tokens(self, text: str) -> list[str]:
        self.analyzed.append(text)
        return text.split()


def test_tokenize_docs_reuses_stored_tokens():
    """저장된 토큰이 지금 토크나이저 버전이면 다시 분석하지 않고, 비었거나 예전 버전이면 그 문서만 분석합니다."""
    from erbot.graph.queries import tokenize_docs

    an = _FakeAnalyzer()
    rows = [("a", "레온 상향", "v2|저장 토큰", 1, "character", 1, 0, ""),
            ("b", "글러브 하향", None, 2, "item", 0, 1, ""),
            ("c", "쿨다운 감소", "v1|예전 사전", 3, "character", 1, 0, "")]
    index_rows, updates = tokenize_docs(rows, an)
    assert an.analyzed == ["글러브 하향", "쿨다운 감소"]
    assert [r[1] for r in index_rows] == [["저장", "토큰"], ["글러브", "하향"], ["쿨다운", "감소"]]
    assert index_rows[1][2:] == (2, "item", 0, 1, "")
    assert updates == [("v2|글러브 하향", "b"), ("v2|쿨다운 감소", "c")]


class _FakeConn:
    """load_docs가 쓰는 만큼만 흉내 냅니다(실제 public.change_doc은 건드리지 않음)."""

    def __init__(self, stored: dict[str, str]) -> None:
        self.stored, self.inserted, self.sql = stored, [], []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        return self

    def fetchall(self):
        return list(self.stored.items())

    def cursor(self):
        return self

    def executemany(self, sql, rows):
        self.sql.append(sql)
        self.inserted = list(rows)

    def transaction(self):
        from contextlib import nullcontext
        return nullcontext()


def test_load_docs_keeps_tokens_of_unchanged_docs(kg_db):
    """그래프를 다시 적재해도 내용이 그대로인 문서는 형태소 분석 결과를 잃지 않습니다."""
    from types import SimpleNamespace

    from erbot.graph.loader import load_docs

    g = build_ontology(kg_db)
    kept = g.docs[0]
    conn = _FakeConn({kept.content_hash: "v2|저장 토큰", "사라진 문서 해시": "v2|x"})
    load_docs(SimpleNamespace(conn=conn), g)
    by_id = {row[0]: row for row in conn.inserted}
    assert len(by_id) == len(g.docs) > 1
    assert by_id[kept.doc_id][-1] == "v2|저장 토큰"
    others = [row[-1] for doc_id, row in by_id.items() if row[-2] != kept.content_hash]
    assert others and all(tok is None for tok in others)
    select_at = next(i for i, s in enumerate(conn.sql) if "SELECT content_hash, bm25_tokens" in s)
    truncate_at = next(i for i, s in enumerate(conn.sql) if s.startswith("TRUNCATE"))
    assert select_at < truncate_at      # 비우기 전에 먼저 읽어 둠
