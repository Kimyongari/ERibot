"""BM25 키워드 검색(Okapi BM25).

패치 문서(change_doc) 약 1.3만 개를 프로세스 메모리에 색인합니다. 토큰은 한국어 형태소 분석(graph/morph.py,
kagome + mecab-ko-dic + 게임 용어 사용자 사전)으로 만든 내용어이고, 문서 토큰은 DB(change_doc.bm25_tokens)에
저장해 두었다가 사전이 바뀔 때만 다시 계산합니다.
"""

import math
from collections import Counter, defaultdict
from dataclasses import dataclass

# 개발용 문항(eval/golden_v2.json의 split=dev)으로 고른 값. 시험용 문항으로 따로 확인(docs/GRAPHRAG_EVAL.md)
K1, B = 1.2, 0.75


@dataclass
class _Doc:
    doc_id: str
    length: int
    meta: tuple   # (patch_seq, entity_type, buff, nerf, mode)


class BM25Index:
    def __init__(self, rows: list[tuple], *, k1: float = K1, b: float = B) -> None:
        """rows: (doc_id, 토큰 목록, patch_seq, entity_type, buff, nerf, mode)."""
        self.k1, self.b = k1, b
        self.docs: list[_Doc] = []
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)   # 토큰 -> (문서 번호, 등장 횟수)
        total = 0
        for i, (doc_id, toks, *meta) in enumerate(rows):
            counts = Counter(toks)
            length = sum(counts.values())
            total += length
            self.docs.append(_Doc(doc_id, length, tuple(meta)))
            for tok, tf in counts.items():
                self.postings[tok].append((i, tf))
        self.n = len(self.docs)
        self.avg_len = total / self.n if self.n else 1.0

    def idf(self, tok: str) -> float:
        df = len(self.postings.get(tok, ()))
        return math.log(1 + (self.n - df + 0.5) / (df + 0.5))

    def search(self, query_tokens: list[str], k: int = 40, keep=None) -> list[tuple[str, float]]:
        """keep(meta) -> bool 로 거른 뒤 점수 순 상위 k개 (doc_id, 점수)."""
        scores: dict[int, float] = defaultdict(float)
        k1, b = self.k1, self.b
        for tok in set(query_tokens):
            postings = self.postings.get(tok)
            if not postings:
                continue
            idf = self.idf(tok)
            for i, tf in postings:
                d = self.docs[i]
                scores[i] += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * d.length / self.avg_len))
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], -self.docs[kv[0]].meta[0]))
        out = []
        for i, s in ranked:
            if keep is None or keep(self.docs[i].meta):
                out.append((self.docs[i].doc_id, s))
                if len(out) >= k:
                    break
        return out
