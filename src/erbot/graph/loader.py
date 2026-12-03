"""지식그래프와 검색 문서를 PostgreSQL에 적재합니다.

그래프는 매번 통째로 다시 만듭니다(노드 2천여 개, 간선 1만 6천여 개, 몇 초).
노드·간선은 Cypher CREATE 대신 AGE 라벨 테이블에 SQL로 바로 넣어 빠르게 적재하고, 조회는 Cypher로 합니다.
문서 임베딩은 내용 해시 캐시에 없는 것만 새로 만듭니다.
키워드 검색 토큰(형태소 분석 결과)도 내용이 그대로인 문서는 옮겨 두고, 새 문서만 여기서 미리 분석합니다.
(적재 때 비워 두면 그 뒤 첫 검색이 문서 전체를 다시 분석하느라 느려집니다.)
"""

import json
import logging
import time
from collections import defaultdict
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.graph.embeddings import Embedder
from erbot.graph.ontology import Ontology, build_ontology
from erbot.graph.queries import GraphQueries
from erbot.graph.store import GraphStore, vector_literal

log = logging.getLogger(__name__)


@dataclass
class BuildReport:
    counts: dict[str, int]
    embedded: int
    seconds: float
    tokenized: int = 0     # 형태소 분석을 새로 한 문서 수

    def summary(self) -> str:
        nodes = sum(v for k, v in self.counts.items() if k[0].isupper() and not k.isupper())
        edges = sum(v for k, v in self.counts.items() if k.isupper())
        return (f"그래프 노드 {nodes}, 간선 {edges}, 문서 {self.counts.get('docs', 0)}, "
                f"새 임베딩 {self.embedded}, 새 키워드 토큰 {self.tokenized}, {self.seconds:.1f}초")


def load_graph(store: GraphStore, g: Ontology) -> None:
    conn, graph = store.conn, store.graph
    with conn.transaction():
        if store.graph_exists():
            conn.execute("SELECT ag_catalog.drop_graph(%s, true)", (graph,))
        conn.execute("SELECT ag_catalog.create_graph(%s)", (graph,))
        by_label: dict[str, list] = defaultdict(list)
        for node in g.nodes.values():
            by_label[node.label].append(node)
        ids: dict[str, str] = {}
        for label, nodes in by_label.items():
            conn.execute("SELECT ag_catalog.create_vlabel(%s, %s)", (graph, label))
            cur = conn.cursor()
            cur.executemany(f'INSERT INTO {graph}."{label}"(properties) VALUES (%s::agtype) RETURNING id',
                            [(n.properties(),) for n in nodes], returning=True)
            for n in nodes:
                ids[n.key] = cur.fetchone()[0]
                cur.nextset()
        edges: dict[str, list] = defaultdict(list)
        for e in g.edges:
            edges[e.label].append((ids[e.start], ids[e.end], json.dumps(e.props, ensure_ascii=False)))
        for label, rows in edges.items():
            conn.execute("SELECT ag_catalog.create_elabel(%s, %s)", (graph, label))
            conn.cursor().executemany(
                f'INSERT INTO {graph}."{label}"(start_id, end_id, properties)'
                " VALUES (%s::text::graphid, %s::text::graphid, %s::agtype)", rows)
            conn.execute(f'CREATE INDEX ON {graph}."{label}"(start_id)')
            conn.execute(f'CREATE INDEX ON {graph}."{label}"(end_id)')
        for label in by_label:
            conn.execute(f'CREATE INDEX ON {graph}."{label}"(id)')


def load_docs(store: GraphStore, g: Ontology) -> None:
    conn = store.conn
    with conn.transaction():
        # 내용 해시가 같으면 검색 글도 같으므로 형태소 분석 결과를 그대로 옮깁니다
        tokens = dict(conn.execute("SELECT content_hash, bm25_tokens FROM public.change_doc"
                                   " WHERE bm25_tokens IS NOT NULL").fetchall())
        conn.execute("TRUNCATE public.change_doc")
        conn.cursor().executemany(
            "INSERT INTO public.change_doc(doc_id, article_id, patch_seq, version, published_at, entity_type,"
            " entity_name, node_key, mode, buff, nerf, line_count, comment, body, search_text, content_hash,"
            " bm25_tokens)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [(d.doc_id, d.article_id, d.patch_seq, d.version, d.published_at or None, d.entity_type,
              d.entity_name, d.node_key, d.mode, d.buff, d.nerf, d.line_count, d.comment, d.body,
              d.embed_text.lower(), d.content_hash, tokens.get(d.content_hash)) for d in g.docs])
        conn.execute(
            "UPDATE public.change_doc d SET embedding = c.embedding FROM public.embedding_cache c"
            " WHERE c.content_hash = d.content_hash")


async def embed_missing(store: GraphStore, g: Ontology, embedder: Embedder) -> int:
    conn = store.conn
    missing = {r[0] for r in conn.execute("SELECT content_hash FROM public.change_doc WHERE embedding IS NULL")}
    texts = {d.content_hash: d.embed_text for d in g.docs if d.content_hash in missing}
    if not texts:
        return 0
    hashes = list(texts)
    log.info("임베딩 %d건 생성 중 (%s)", len(hashes), embedder.model)
    vectors = await embedder.embed_many([texts[h] for h in hashes])
    with conn.transaction():
        conn.cursor().executemany(
            "INSERT INTO public.embedding_cache(content_hash, model, embedding) VALUES (%s, %s, %s::vector)"
            " ON CONFLICT(content_hash) DO NOTHING",
            [(h, embedder.model, vector_literal(v)) for h, v in zip(hashes, vectors, strict=True)])
        conn.execute(
            "UPDATE public.change_doc d SET embedding = c.embedding FROM public.embedding_cache c"
            " WHERE c.content_hash = d.content_hash AND d.embedding IS NULL")
    return len(hashes)


def prepare_keyword_tokens(store: GraphStore) -> int:
    """토큰이 빈 문서를 미리 형태소 분석해 둡니다. 실패해도 적재는 계속합니다(그때는 첫 검색이 채웁니다)."""
    queries = GraphQueries(store)
    try:
        return queries.prepare_keyword_tokens()[1]
    except Exception:
        log.exception("키워드 토큰 준비 실패(첫 검색 때 다시 시도합니다)")
        return 0
    finally:
        queries.close()


async def build_graph(db: Database, store: GraphStore, embedder: Embedder | None) -> BuildReport:
    started = time.monotonic()
    store.ensure_schema()
    g = build_ontology(db)
    load_graph(store, g)
    # 벡터 색인은 적재가 끝난 뒤 한 번에 만드는 편이 훨씬 빠릅니다
    store.conn.execute("DROP INDEX IF EXISTS public.change_doc_hnsw")
    load_docs(store, g)
    embedded = await embed_missing(store, g, embedder) if embedder else 0
    tokenized = prepare_keyword_tokens(store)
    store.conn.execute("CREATE INDEX IF NOT EXISTS change_doc_hnsw ON public.change_doc"
                       " USING hnsw (embedding vector_cosine_ops)")
    latest = db.execute("SELECT MAX(updated_at) FROM pn_patch").fetchone()[0] or ""
    store.set_meta("source_updated_at", latest)
    store.set_meta("built_at", time.strftime("%Y-%m-%dT%H:%M:%S"))
    return BuildReport(g.counts(), embedded, time.monotonic() - started, tokenized)


def needs_rebuild(db: Database, store: GraphStore) -> bool:
    latest = db.execute("SELECT MAX(updated_at) FROM pn_patch").fetchone()[0] or ""
    try:
        return not store.graph_exists() or store.meta("source_updated_at") != latest
    except Exception:  # 메타 테이블이 아직 없음
        return True
