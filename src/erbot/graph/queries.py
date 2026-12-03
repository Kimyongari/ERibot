"""그래프 질의(Cypher)와 문서 검색(pgvector + 키워드).

여기서는 데이터만 꺼내고, 점수 매기기와 글 만들기는 briefing.py / impact.py / search.py가 합니다.
"""

import re
from dataclasses import dataclass, field

from erbot.graph.bm25 import BM25Index
from erbot.graph.morph import MorphAnalyzer
from erbot.graph.store import GraphStore, vector_literal

COMPLETED_GRADES = ["Epic", "Legend", "Mythic"]   # 완성 장비로 볼 등급


@dataclass
class Hit:
    """그래프에서 찾은 '변경 하나'와 거기까지 간 경로."""
    changed: str            # 바뀐 노드 이름
    changed_label: str      # Character / Item / Weapon / Effect / Trait / Skill
    doc: str                # change_doc.doc_id
    buff: int
    nerf: int
    mode: str
    path: list[str] = field(default_factory=list)   # 사람이 읽는 경로 조각
    relation: str = ""       # direct / material / effect / weapon / weapon_item / trait ...
    anchor: str = ""          # 출발점(내가 쓴 실험체·아이템 등)


@dataclass
class DocRow:
    doc_id: str
    article_id: int
    version: str
    published_at: str
    patch_seq: int
    entity_type: str
    entity_name: str
    node_key: str | None
    mode: str
    buff: int
    nerf: int
    comment: str
    body: str
    score: float = 0.0


DOC_COLUMNS = ("doc_id, article_id, version, published_at::text, patch_seq, entity_type, entity_name, node_key, mode,"
               " buff, nerf, comment, body")


def _doc(row) -> DocRow:
    return DocRow(*row)


def tokenize_docs(rows, analyzer: MorphAnalyzer) -> tuple[list[tuple], list[tuple[str, str]]]:
    """rows: (doc_id, search_text, 저장된 토큰, *메타). 저장된 토큰이 지금 토크나이저 버전이면 그대로 쓰고,
    아니면 다시 분석합니다. (색인 행, DB에 새로 저장할 (토큰, doc_id))를 돌려줍니다."""
    prefix = analyzer.version + "|"
    index_rows, updates = [], []
    for doc_id, text, stored, *meta in rows:
        if stored and stored.startswith(prefix):
            toks = stored[len(prefix):].split()
        else:
            toks = analyzer.doc_tokens(text or "")
            updates.append((prefix + " ".join(toks), doc_id))
        index_rows.append((doc_id, toks, *meta))
    return index_rows, updates


class GraphQueries:
    def __init__(self, store: GraphStore) -> None:
        self.store = store
        self._bm25_index: BM25Index | None = None
        self._bm25_sig: tuple | None = None
        self._analyzer: MorphAnalyzer | None = None

    # --- 문서 --------------------------------------------------------------
    def docs(self, doc_ids: list[str]) -> dict[str, DocRow]:
        if not doc_ids:
            return {}
        rows = self.store.conn.execute(
            f"SELECT {DOC_COLUMNS} FROM public.change_doc WHERE doc_id = ANY(%s)", (doc_ids,)).fetchall()
        return {r[0]: _doc(r) for r in rows}

    def _filters(self, since_seq: int | None, until_seq: int | None, entity_type: str | None,
                 direction: str | None, include_modes: bool) -> tuple[str, list]:
        where, params = [], []
        if since_seq:
            where.append("patch_seq >= %s")
            params.append(since_seq)
        if until_seq:
            where.append("patch_seq <= %s")
            params.append(until_seq)
        if entity_type:
            where.append("entity_type = %s")
            params.append(entity_type)
        if direction == "buff":
            where.append("buff > nerf")
        elif direction == "nerf":
            where.append("nerf > buff")
        if not include_modes:
            where.append("mode = ''")
        return (" AND ".join(where) or "TRUE"), params

    def vector_search(self, vector: list[float], k: int = 40, **filters) -> list[DocRow]:
        where, params = self._filters(**filters)
        rows = self.store.conn.execute(
            f"SELECT {DOC_COLUMNS}, 1 - (embedding <=> %s::vector) AS sim FROM public.change_doc"
            f" WHERE embedding IS NOT NULL AND {where} ORDER BY embedding <=> %s::vector LIMIT %s",
            [vector_literal(vector), *params, vector_literal(vector), k]).fetchall()
        out = []
        for r in rows:
            d = _doc(r[:-1])
            d.score = float(r[-1])
            out.append(d)
        return out

    # --- BM25 키워드 검색(graph/bm25.py, 형태소 분석 graph/morph.py) ---------
    def analyzer(self) -> MorphAnalyzer:
        if self._analyzer is None:
            rows = self.store.conn.execute(
                "SELECT value FROM erbot_data.gd_l10n WHERE key LIKE 'Character/Name/%%' OR key LIKE 'Item/Name/%%'"
                " OR key LIKE 'Trait/Name/%%' OR key LIKE 'Skill/Group/Name/%%'").fetchall()
            self._analyzer = MorphAnalyzer([r[0] for r in rows])
        return self._analyzer

    def prepare_keyword_tokens(self) -> tuple[list[tuple], int]:
        """문서마다 BM25 토큰을 준비해 (색인에 넣을 행, 새로 분석한 문서 수)를 돌려줍니다.
        토큰은 change_doc.bm25_tokens에 저장해 두고, 비었거나 토크나이저 버전(사용자 사전 해시)이 다른 문서만
        다시 분석합니다. 그래프를 다시 만들 때(loader.build_graph) 미리 불러 두므로 검색 때는 보통 0건입니다."""
        an = self.analyzer()
        # 그래프를 다시 만들지 않은 DB에도 토큰 칸이 있도록(store.SCHEMA와 같은 문장)
        self.store.conn.execute("ALTER TABLE public.change_doc ADD COLUMN IF NOT EXISTS bm25_tokens text")
        rows = self.store.conn.execute("SELECT doc_id, search_text, bm25_tokens, patch_seq, entity_type, buff, nerf,"
                                       " mode FROM public.change_doc").fetchall()
        index_rows, updates = tokenize_docs(rows, an)
        if updates:
            with self.store.conn.cursor() as cur:
                cur.executemany("UPDATE public.change_doc SET bm25_tokens = %s WHERE doc_id = %s", updates)
        return index_rows, len(updates)

    def _bm25(self) -> BM25Index:
        """문서가 바뀌면(문서 수·최신 패치 번호) 다시 색인합니다."""
        sig = tuple(self.store.conn.execute("SELECT count(*), max(patch_seq) FROM public.change_doc").fetchone())
        if self._bm25_index is not None and self._bm25_sig == sig:
            return self._bm25_index
        index_rows, _ = self.prepare_keyword_tokens()
        self._bm25_index, self._bm25_sig = BM25Index(index_rows), sig
        return self._bm25_index

    def close(self) -> None:
        """형태소 분석기 프로세스를 내립니다(약 310MB). 다시 쓰면 새로 뜹니다."""
        if self._analyzer is not None:
            self._analyzer.close()
            self._analyzer = None

    def bm25_search(self, query: str, k: int = 40, *, since_seq: int | None = None, until_seq: int | None = None,
                    entity_type: str | None = None, direction: str | None = None,
                    include_modes: bool = False) -> list[DocRow]:
        def keep(meta: tuple) -> bool:
            seq, etype, buff, nerf, mode = meta
            return ((not since_seq or seq >= since_seq) and (not until_seq or seq <= until_seq)
                    and (not entity_type or etype == entity_type)
                    and (direction != "buff" or buff > nerf) and (direction != "nerf" or nerf > buff)
                    and (include_modes or mode == ""))

        index = self._bm25()
        hits = index.search(self.analyzer().query_tokens(query), k, keep)
        docs = self.docs([d for d, _ in hits])
        out = []
        for doc_id, score in hits:
            if doc_id in docs:
                d = docs[doc_id]
                d.score = score
                out.append(d)
        return out

    def keyword_search(self, tokens: list[str], k: int = 40, **filters) -> list[DocRow]:
        """예전 키워드 검색(토큰이 들어 있는 개수로 순위). 평가에서 BM25와 비교하려고 남겨 둡니다."""
        if not tokens:
            return []
        where, params = self._filters(**filters)
        score = " + ".join(["(CASE WHEN search_text LIKE %s THEN 1 ELSE 0 END)"] * len(tokens))
        likes = [f"%{t.lower()}%" for t in tokens]
        rows = self.store.conn.execute(
            f"SELECT * FROM (SELECT {DOC_COLUMNS}, ({score}) AS kw FROM public.change_doc WHERE {where}) s"
            " WHERE kw > 0 ORDER BY kw DESC, patch_seq DESC LIMIT %s",
            [*likes, *params, k]).fetchall()
        out = []
        for r in rows:
            d = _doc(r[:-1])
            d.score = float(r[-1])
            out.append(d)
        return out

    # --- 그래프: 이웃 확장 --------------------------------------------------
    def same_patch_neighbors(self, node_key: str, patch_key: str, doc_id: str) -> list[dict]:
        """한 노드와 구조적으로 이어진 노드 중 같은 패치에서 '다른 문서'로 함께 바뀐 것.
        (실험체의 스킬 변경처럼 같은 문서 안의 변경은 빼서 새 정보만 남깁니다.)"""
        return self.store.cypher(
            "MATCH (x {key: $k})-[r]-(y)-[c:CHANGED_IN]->(p:Patch {key: $p})"
            " WHERE type(r) <> 'CHANGED_IN' AND c.mode = '' AND c.doc <> $doc"
            " RETURN DISTINCT type(r), label(y), y.name, c.doc, c.buff, c.nerf",
            {"k": node_key, "p": patch_key, "doc": doc_id}, ("rel", "lbl", "name", "doc", "buff", "nerf"))

    def change_timeline(self, node_key: str) -> list[dict]:
        return self.store.cypher(
            "MATCH (x {key: $k})-[c:CHANGED_IN]->(p:Patch) WHERE c.mode = ''"
            " RETURN p.seq, p.version, p.date, c.doc, c.buff, c.nerf ORDER BY p.seq",
            {"k": node_key}, ("seq", "version", "date", "doc", "buff", "nerf"))

    # --- 그래프: 파급 효과 ---------------------------------------------------
    def patch_changes(self, patch_keys: list[str], label: str) -> list[dict]:
        return self.store.cypher(
            f"MATCH (x:{label})-[c:CHANGED_IN]->(p:Patch) WHERE p.key IN $patches AND c.mode = ''"
            " RETURN x.key, x.name, x.kind, c.doc, c.buff, c.nerf",
            {"patches": patch_keys}, ("key", "name", "kind", "doc", "buff", "nerf"))

    def item_to_characters(self, patch_keys: list[str]) -> list[dict]:
        """바뀐 무기 아이템(또는 그 재료)을 거쳐 그 무기군을 쓰는 실험체까지."""
        direct = self.store.cypher(
            "MATCH (x:Item)-[c:CHANGED_IN]->(p:Patch) WHERE p.key IN $patches AND c.mode = ''"
            " MATCH (x)-[:FOR_WEAPON]->(w:Weapon)<-[:USES_WEAPON]-(ch:Character)"
            " RETURN ch.name, w.name, x.name, x.name, c.doc, c.buff, c.nerf",
            {"patches": patch_keys}, ("ch", "weapon", "top", "changed", "doc", "buff", "nerf"))
        via_material = self.store.cypher(
            "MATCH (x:Item)-[c:CHANGED_IN]->(p:Patch) WHERE p.key IN $patches AND c.mode = ''"
            " MATCH (x)-[:MATERIAL_OF*1..3]->(top:Item)-[:FOR_WEAPON]->(w:Weapon)<-[:USES_WEAPON]-(ch:Character)"
            " WHERE top.grade IN $grades"
            " RETURN DISTINCT ch.name, w.name, top.name, x.name, c.doc, c.buff, c.nerf",
            {"patches": patch_keys, "grades": COMPLETED_GRADES},
            ("ch", "weapon", "top", "changed", "doc", "buff", "nerf"))
        return direct + via_material

    def effect_to_characters(self, patch_keys: list[str]) -> list[dict]:
        return self.store.cypher(
            "MATCH (f:Effect)-[c:CHANGED_IN]->(p:Patch) WHERE p.key IN $patches AND c.mode = ''"
            " MATCH (f)<-[:HAS_EFFECT]-(i:Item)-[:FOR_WEAPON]->(w:Weapon)<-[:USES_WEAPON]-(ch:Character)"
            " RETURN DISTINCT ch.name, w.name, i.name, f.name, c.doc, c.buff, c.nerf",
            {"patches": patch_keys}, ("ch", "weapon", "top", "changed", "doc", "buff", "nerf"))

    def weapon_to_characters(self, patch_keys: list[str]) -> list[dict]:
        return self.store.cypher(
            "MATCH (w:Weapon)-[c:CHANGED_IN]->(p:Patch) WHERE p.key IN $patches AND c.mode = ''"
            " MATCH (w)<-[:USES_WEAPON]-(ch:Character)"
            " RETURN DISTINCT ch.name, w.name, w.name, w.name, c.doc, c.buff, c.nerf",
            {"patches": patch_keys}, ("ch", "weapon", "top", "changed", "doc", "buff", "nerf"))

    # --- 그래프: 한 대상의 연결 ----------------------------------------------
    def node(self, key: str) -> dict | None:
        rows = self.store.cypher("MATCH (x {key: $k}) RETURN label(x), x.name, x.grade, x.weapon",
                                 {"k": key}, ("lbl", "name", "grade", "weapon"))
        return rows[0] if rows else None

    def item_products(self, key: str) -> list[dict]:
        return self.store.cypher(
            "MATCH (x:Item {key: $k})-[:MATERIAL_OF*1..3]->(top:Item)"
            " RETURN DISTINCT top.name, top.grade, top.weapon", {"k": key}, ("name", "grade", "weapon"))

    def item_materials(self, key: str) -> list[dict]:
        return self.store.cypher(
            "MATCH (m:Item)-[:MATERIAL_OF]->(x:Item {key: $k}) RETURN m.name", {"k": key}, ("name",))

    def item_characters(self, key: str) -> list[dict]:
        rows = self.store.cypher(
            "MATCH (x:Item {key: $k})-[:FOR_WEAPON]->(w:Weapon)<-[:USES_WEAPON]-(ch:Character)"
            " RETURN DISTINCT ch.name, w.name, x.name", {"k": key}, ("ch", "weapon", "via"))
        rows += self.store.cypher(
            "MATCH (x:Item {key: $k})-[:MATERIAL_OF*1..3]->(top:Item)-[:FOR_WEAPON]->(w:Weapon)"
            "<-[:USES_WEAPON]-(ch:Character) WHERE top.grade IN $grades"
            " RETURN DISTINCT ch.name, w.name, top.name", {"k": key, "grades": COMPLETED_GRADES},
            ("ch", "weapon", "via"))
        return rows

    def item_effects(self, key: str) -> list[dict]:
        return self.store.cypher(
            "MATCH (x:Item {key: $k})-[:HAS_EFFECT]->(f:Effect)<-[:HAS_EFFECT]-(o:Item)"
            " RETURN f.name, collect(DISTINCT o.name)", {"k": key}, ("effect", "items"))

    def effect_items(self, key: str) -> list[dict]:
        return self.store.cypher(
            "MATCH (f:Effect {key: $k})<-[:HAS_EFFECT]-(i:Item) OPTIONAL MATCH (i)-[:FOR_WEAPON]->(w:Weapon)"
            " RETURN i.name, w.name", {"k": key}, ("item", "weapon"))

    def weapon_characters(self, key: str) -> list[dict]:
        return self.store.cypher(
            "MATCH (w:Weapon {key: $k})<-[:USES_WEAPON]-(ch:Character) RETURN ch.name", {"k": key}, ("name",))

    def character_weapons(self, key: str) -> list[dict]:
        return self.store.cypher(
            "MATCH (ch:Character {key: $k})-[:USES_WEAPON]->(w:Weapon) RETURN w.name, w.key",
            {"k": key}, ("name", "key"))

    # --- 그래프: 맞춤 브리핑 --------------------------------------------------
    def briefing_hits(self, patch_keys: list[str], seeds: dict[str, list[str]], modes: list[str]) -> list[Hit]:
        """내가 쓴 실험체·무기군·아이템·특성(seeds)에서 출발해 이번 패치에 바뀐 노드까지 1~3단계로 찾습니다."""
        p = {"patches": patch_keys, "modes": ["", *modes]}
        hits: list[Hit] = []

        def run(query: str, params: dict, relation: str, label: str, path_fn) -> None:
            cols = ("anchor", "changed", "via", "doc", "buff", "nerf", "mode")
            for r in self.store.cypher(query, {**p, **params}, cols):
                hits.append(Hit(r["changed"], label, r["doc"], r["buff"], r["nerf"], r["mode"],
                                path_fn(r), relation, r["anchor"]))

        changed_in = "-[c:CHANGED_IN]->(p:Patch) WHERE p.key IN $patches AND c.mode IN $modes"
        ret = " RETURN DISTINCT {a}, {ch}, {via}, c.doc, c.buff, c.nerf, c.mode"
        if seeds.get("characters"):
            run(f"MATCH (x:Character){changed_in} AND x.key IN $keys" + ret.format(a="x.name", ch="x.name", via="''"),
                {"keys": seeds["characters"]}, "direct", "Character", lambda r: [r["anchor"]])
        if seeds.get("weapons"):
            run(f"MATCH (x:Weapon){changed_in} AND x.key IN $keys" + ret.format(a="x.name", ch="x.name", via="''"),
                {"keys": seeds["weapons"]}, "weapon", "Weapon", lambda r: [r["anchor"], "무기 스킬"])
        if seeds.get("items"):
            keys = {"keys": seeds["items"]}
            run(f"MATCH (x:Item){changed_in} AND x.key IN $keys" + ret.format(a="x.name", ch="x.name", via="''"),
                keys, "item", "Item", lambda r: [r["anchor"]])
            run("MATCH (i:Item)<-[:MATERIAL_OF*1..2]-(x:Item) WHERE i.key IN $keys"
                f" MATCH (x){changed_in}" + ret.format(a="i.name", ch="x.name", via="''"),
                keys, "material", "Item", lambda r: [r["anchor"], f"재료 {r['changed']}"])
            run("MATCH (i:Item)-[:HAS_EFFECT]->(x:Effect) WHERE i.key IN $keys"
                f" MATCH (x){changed_in}" + ret.format(a="i.name", ch="x.name", via="''"),
                keys, "effect", "Effect", lambda r: [r["anchor"], f"고유 효과 {r['changed']}"])
        if seeds.get("weapons"):
            run("MATCH (w:Weapon)<-[:FOR_WEAPON]-(x:Item) WHERE w.key IN $keys AND NOT x.key IN $mine"
                f" MATCH (x){changed_in}" + ret.format(a="w.name", ch="x.name", via="''"),
                {"keys": seeds["weapons"], "mine": seeds.get("items", [])}, "weapon_item", "Item",
                lambda r: [r["anchor"], f"같은 무기군 무기 {r['changed']}"])
        if seeds.get("traits"):
            run(f"MATCH (x:Trait){changed_in} AND x.key IN $keys" + ret.format(a="x.name", ch="x.name", via="''"),
                {"keys": seeds["traits"]}, "trait", "Trait", lambda r: [r["anchor"]])
        return hits


_PARTICLES = ("으로", "에서", "에게", "한테", "까지", "부터", "처럼", "보다", "이랑", "랑", "을", "를", "이", "가",
              "은", "는", "의", "에", "로", "들", "과", "와", "도", "만")
_STOPWORDS = {"실험체", "패치", "최근", "어떤", "무슨", "뭐", "뭐야", "있어", "있나", "알려줘", "보여줘", "찾아줘",
              "것", "거",
              "관련", "내용", "변경", "변화", "조정", "어떻게", "언제", "했어", "됐어", "된", "한", "위해", "위한",
              "하려고", "때문", "정도", "중", "좀", "그", "이번", "전부", "모두", "목록", "흐름"}


def keyword_tokens(query: str) -> list[str]:
    tokens = []
    for raw in re.split(r"[\s,.?!·/]+", query):
        t = raw.strip()
        for _ in range(2):   # '탱커들을' -> '탱커들' -> '탱커'
            p = next((p for p in _PARTICLES if len(t) > len(p) + 1 and t.endswith(p)), None)
            if p is None:
                break
            t = t[: -len(p)]
        if len(t) >= 2 and t not in _STOPWORDS and t not in tokens:
            tokens.append(t)
    return tokens[:8]
