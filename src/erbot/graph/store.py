"""PostgreSQL 연결: Apache AGE(Cypher 그래프)와 pgvector(문서 임베딩).

- 그래프 이름은 'erbot'. 노드는 모두 고유한 key 속성을 가집니다(character:1, item:101104 ...).
- 문서(change_doc)는 관계형 테이블이고, 그래프의 CHANGED_IN.doc 속성으로 이어집니다.
- 임베딩은 내용 해시로 캐시해서(embedding_cache) 그래프를 다시 만들어도 다시 사지 않습니다.
- 게임 데이터와 패치노트 테이블(gd_, pn_)은 같은 데이터베이스의 erbot_data 스키마에 있고, common/db.py가 맡습니다.
"""

import json
import logging
import threading
from collections.abc import Sequence

import psycopg

log = logging.getLogger(__name__)
GRAPH = "erbot"
EMBED_DIM = 1024

SCHEMA = f"""
CREATE EXTENSION IF NOT EXISTS age;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS public.embedding_cache (
    content_hash  text PRIMARY KEY,
    model         text NOT NULL,
    embedding     vector({EMBED_DIM}) NOT NULL
);
CREATE TABLE IF NOT EXISTS public.change_doc (
    doc_id        text PRIMARY KEY,
    article_id    integer NOT NULL,
    patch_seq     integer NOT NULL,
    version       text NOT NULL,
    published_at  date,
    entity_type   text NOT NULL,
    entity_name   text NOT NULL,
    node_key      text,
    mode          text NOT NULL DEFAULT '',
    buff          integer NOT NULL DEFAULT 0,
    nerf          integer NOT NULL DEFAULT 0,
    line_count    integer NOT NULL DEFAULT 0,
    comment       text NOT NULL DEFAULT '',
    body          text NOT NULL,
    search_text   text NOT NULL,           -- 키워드 검색용(소문자, 공백 제거 안 함)
    content_hash  text NOT NULL,
    embedding     vector({EMBED_DIM})
);
-- BM25 토큰(형태소 분석 결과, '토크나이저버전|토큰 토큰 ...'). 사전이 바뀌면 다시 계산(graph/queries.py)
ALTER TABLE public.change_doc ADD COLUMN IF NOT EXISTS bm25_tokens text;
CREATE INDEX IF NOT EXISTS change_doc_seq ON public.change_doc(patch_seq);
CREATE INDEX IF NOT EXISTS change_doc_node ON public.change_doc(node_key);
CREATE INDEX IF NOT EXISTS change_doc_hnsw ON public.change_doc USING hnsw (embedding vector_cosine_ops);
CREATE TABLE IF NOT EXISTS public.graph_meta (
    key    text PRIMARY KEY,
    value  text NOT NULL
);
"""


class GraphUnavailable(RuntimeError):
    pass


def vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in values) + "]"


def _parse(value):
    if value is None:
        return None
    text = str(value)
    for suffix in ("::vertex", "::edge", "::path", "::numeric"):
        text = text.removesuffix(suffix)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


class GraphStore:
    """스레드 하나가 연결 하나를 씁니다. 끊기면 다음 호출에서 다시 붙습니다."""

    def __init__(self, url: str | None, graph: str = GRAPH) -> None:
        if not url:
            raise GraphUnavailable("그래프 DB 설정(GRAPH_DB_PASSWORD 또는 GRAPH_DB_URL)이 없습니다.")
        self.url = url
        self.graph = graph
        self._local = threading.local()

    @property
    def conn(self) -> psycopg.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None or conn.closed:
            try:
                conn = psycopg.connect(self.url, autocommit=True, connect_timeout=5)
            except psycopg.OperationalError as exc:
                raise GraphUnavailable(f"그래프 DB에 연결하지 못했습니다: {exc.__class__.__name__}") from exc
            conn.execute("LOAD 'age'")
            conn.execute('SET search_path = ag_catalog, "$user", public')
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None and not conn.closed:
            conn.close()

    def ensure_schema(self) -> None:
        self.conn.execute(SCHEMA)

    def graph_exists(self) -> bool:
        return bool(self.conn.execute(
            "SELECT count(*) FROM ag_catalog.ag_graph WHERE name = %s", (self.graph,)).fetchone()[0])

    def cypher(self, query: str, params: dict | None = None, columns: Sequence[str] = ("v",)) -> list[dict]:
        """Cypher를 실행하고 행마다 {열: 값} 딕셔너리를 돌려줍니다. 값은 숫자·문자열·리스트·맵만 씁니다."""
        cols = ", ".join(f"{c} agtype" for c in columns)
        if params:
            sql = f"SELECT * FROM cypher('{self.graph}', $$ {query} $$, %s::agtype) AS ({cols})"
            rows = self.conn.execute(sql, (json.dumps(params, ensure_ascii=False),)).fetchall()
        else:
            sql = f"SELECT * FROM cypher('{self.graph}', $$ {query} $$) AS ({cols})"
            rows = self.conn.execute(sql).fetchall()
        return [{c: _parse(v) for c, v in zip(columns, row, strict=True)} for row in rows]

    def meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM public.graph_meta WHERE key = %s", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO public.graph_meta(key, value) VALUES (%s, %s)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
