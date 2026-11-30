"""검색 단계 평가(LLM 없음): 키워드(LIKE→BM25)·벡터·하이브리드·그래프가 정답 문서/대상을 얼마나 찾나.

R1 대상의 이번 패치 변경(로그 기반 10문항): 정답 문서 = 그 대상의 최신 패치 문서(바뀌지 않았으면 마지막 변경 문서)
R2 의미 검색(이름 없는 서술형 66문항, dev/test): 정답 문서 = 대상+버전
R3 파급 효과(12문항): 정답 실험체 집합(게임 데이터 SQL) 중 결과에 나온 비율
R4 변경 이력 나열(14문항): 정답 버전 목록 중 결과에 나온 비율
"""

import json
import math
import re
import time

from erbot.config import get_settings
from erbot.evaluation.rag_vs_graph import LOG_SET, V2_SET

METHODS = ["like", "keyword", "vector", "hybrid_like", "hybrid"]
METHOD_KO = {"like": "키워드(LIKE, 이전)", "keyword": "키워드(BM25)", "vector": "벡터(bge-m3)",
             "hybrid_like": "하이브리드(LIKE+벡터, 이전)", "hybrid": "하이브리드(BM25+벡터)", "graph": "그래프"}


def _family(version: str, base: str) -> bool:
    return bool(re.fullmatch(re.escape(base) + r"[a-z]?", version or ""))


def _rank_metrics(ranks: list[int | None]) -> dict:
    n = len(ranks) or 1
    return {"n": len(ranks), "hit1": sum(r == 1 for r in ranks) / n, "hit5": sum(1 for r in ranks if r and r <= 5) / n,
            "hit10": sum(1 for r in ranks if r) / n, "mrr": sum(1 / r for r in ranks if r) / n,
            "ndcg10": sum(1 / math.log2(r + 1) for r in ranks if r) / n, "ranks": ranks}


def run(svc, conn) -> dict:
    from erbot.evaluation.runner import mentioned_characters, truth_characters

    log = json.loads(LOG_SET.read_text())
    v2 = json.loads(V2_SET.read_text())
    out: dict = {}
    timing = {m: [] for m in METHODS}

    def retrieve(q: str, m: str, k: int = 10):
        t = time.monotonic()
        docs, _ = svc.retrieve(q, m, k)
        timing[m].append((time.monotonic() - t) * 1000)
        return docs

    # R1
    latest = log["latest_patch"]
    r1 = {}
    for m in METHODS:
        ranks = []
        for it in log["latest_change"]:
            docs = retrieve(it["question"], m)

            def ok(d, it=it) -> bool:
                return _family(d.version, latest) if it["changed_in_latest"] else d.version == it["last_version"]

            ranks.append(next((i for i, d in enumerate(docs, 1) if d.entity_name == it["entity"] and ok(d)), None))
        r1[m] = _rank_metrics(ranks)
    out["R1_latest_change"] = r1

    # R2
    r2 = {}
    for split in ("dev", "test"):
        items = [x for x in v2["semantic"] if x["split"] == split]
        r2[split] = {}
        for m in METHODS:
            ranks = []
            for it in items:
                docs = retrieve(it["question"], m)
                e = it["expect"]
                ranks.append(next((i for i, d in enumerate(docs, 1)
                                   if d.entity_name == e["entity"] and d.version == e["version"]), None))
            r2[split][m] = _rank_metrics(ranks)
    out["R2_semantic"] = r2

    # R3
    r3 = {m: [] for m in [*METHODS, "graph"]}
    for it in v2["multihop"]:
        truth = truth_characters(conn, it)
        for m in [*METHODS, "graph"]:
            if m == "graph":
                text = (svc.patch_impact(it["version"], limit=40) if it["kind"] == "patch"
                        else svc.target_impact(it["target"]))
            else:
                docs = retrieve(it["question"], m, 8)
                text = "\n".join(f"{d.entity_name} {d.comment} {d.body}" for d in docs)
            found = mentioned_characters(conn, text)
            r3[m].append({"id": it["id"], "truth": len(truth),
                          "recall": len(found & truth) / len(truth) if truth else 0.0,
                          "precision": len(found & truth) / len(found) if found else 0.0})
    out["R3_multihop"] = r3

    # R4
    r4 = {m: [] for m in ["hybrid", "graph"]}
    for it in v2["enumeration"]:
        gold = set(it["expect_versions"])
        docs = retrieve(it["question"], "hybrid", 10)
        got = {d.version for d in docs if d.entity_name == it["entity"]}
        r4["hybrid"].append({"id": it["id"], "recall": len(got & gold) / len(gold)})
        key, _, _ = svc.resolver.resolve(it["entity"])
        versions = {t["version"] for t in svc.q.change_timeline(key)} if key else set()
        r4["graph"].append({"id": it["id"], "recall": len(versions & gold) / len(gold)})
    out["R4_enumeration"] = r4
    out["latency_ms"] = {m: sum(v) / len(v) for m, v in timing.items() if v}
    return out


def main(path: str) -> None:
    from erbot.common.db import connect
    from erbot.graph.embeddings import Embedder
    from erbot.graph.queries import GraphQueries
    from erbot.graph.service import GraphService
    from erbot.graph.store import GraphStore

    s = get_settings()
    conn = connect(s.graph_db_url)
    svc = GraphService(conn, GraphQueries(GraphStore(s.graph_db_url)), Embedder(s.openrouter_key, s.embedding_model))
    svc.q._bm25()   # 색인을 먼저 만들어 시간 측정에서 뺌
    res = run(svc, conn)
    with open(path, "w") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(f"저장: {path}")
