"""평가 결과(JSON) -> 표와 통계(마크다운 조각 + 요약 JSON). 해석·사례는 docs/GRAPHRAG_EVAL.md에 사람이 씁니다."""

import json
from collections import defaultdict

from erbot.evaluation.rag_vs_graph import (
    CATEGORY_KO,
    PRICE_IN,
    PRICE_OUT,
    SCORE,
    bootstrap_ci,
    mcnemar_exact,
    paired_bootstrap_diff,
)
from erbot.evaluation.retrieval_eval import METHOD_KO, METHODS

MAIN_CATS = ["latest_change", "patch_summary", "attribute_category", "past_value", "unanswerable"]


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _table(header: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def answers_section(data: dict) -> tuple[str, dict]:
    systems = list(data["systems"])
    label = data["systems"]
    by = defaultdict(dict)   # (system) -> qid -> answer
    cat_of = {}
    for a in data["answers"]:
        by[a["system"]][a["qid"]] = a
        cat_of[a["qid"]] = a["category"]
    main_q = [it["id"] for it in data["items"] if it["category"] in MAIN_CATS]
    hop_q = [it["id"] for it in data["items"] if it["category"] == "multihop"]
    from_log = {it["id"] for it in data["items"] if it.get("from_log")}
    summary: dict = {"systems": {}, "pairs": {}}

    def scores(s, qids):
        return [SCORE[by[s][q]["verdict"]] for q in qids]

    rows = []
    for s in systems:
        sc = scores(s, main_q)
        lo, hi = bootstrap_ci(sc)
        strict = sum(by[s][q]["verdict"] == "correct" for q in main_q) / len(main_q)
        hall = sum(by[s][q]["hallucination"] for q in main_q) / len(main_q)
        log_sc = scores(s, [q for q in main_q if q in from_log])
        summary["systems"][s] = {"label": label[s], "score": sum(sc) / len(sc), "ci": [lo, hi], "strict": strict,
                                 "hallucination": hall, "log_only": sum(log_sc) / len(log_sc) if log_sc else None}
        rows.append([label[s], f"**{_pct(sum(sc) / len(sc))}** ({_pct(lo)}~{_pct(hi)})", _pct(strict), _pct(hall),
                     _pct(sum(log_sc) / len(log_sc)) if log_sc else "-"])
    parts = ["### 1. 답변 정확도 (로그 기반 34문항)", "",
             "점수 = 정답 1, 부분 0.5, 오답 0의 평균. 괄호는 문항 단위 부트스트랩 95% 구간.", "",
             _table(["시스템", "점수(95% 구간)", "완전 정답률", "환각률", "로그 원문 9문항 점수"], rows), ""]

    rows = []
    for c in MAIN_CATS:
        qids = [q for q in main_q if cat_of[q] == c]
        row = [f"{CATEGORY_KO[c]} ({len(qids)})"]
        for s in systems:
            sc = scores(s, qids)
            row.append(_pct(sum(sc) / len(sc)))
            summary["systems"][s].setdefault("by_category", {})[c] = sum(sc) / len(sc)
        rows.append(row)
    parts += ["### 2. 유형별 점수", "", _table(["유형(문항 수)", *[label[s] for s in systems]], rows), ""]

    pairs = [("graph_full", "rag_hybrid"), ("graph", "rag_hybrid"), ("graph_full", "graph"), ("rag_hybrid", "rag_vector")]
    rows = []
    for a, b in pairs:
        if a not in by or b not in by:
            continue
        diff, lo, hi = paired_bootstrap_diff(scores(a, main_q), scores(b, main_q))
        ca = [by[a][q]["verdict"] == "correct" for q in main_q]
        cb = [by[b][q]["verdict"] == "correct" for q in main_q]
        only_a, only_b, p = mcnemar_exact(ca, cb)
        summary["pairs"][f"{a}-{b}"] = {"diff": diff, "ci": [lo, hi], "only_a": only_a, "only_b": only_b, "p": p}
        rows.append([f"{label[a]} − {label[b]}", f"{diff * 100:+.0f}%p ({lo * 100:+.0f}~{hi * 100:+.0f})",
                     f"{only_a} / {only_b}", f"{p:.3f}"])
    parts += ["### 3. 시스템 쌍 비교", "",
              "점수 차이는 같은 문항끼리 짝지은 부트스트랩 95% 구간. 'A만/B만 정답'은 완전 정답 기준, p는 정확 McNemar 검정(양측).", "",
              _table(["비교", "점수 차이(95% 구간)", "A만 정답 / B만 정답", "p"], rows), ""]

    rows = []
    for s in systems:
        ans = [by[s][q] for q in main_q]
        n = len(ans)
        tin = sum(a["input_tokens"] for a in ans) / n
        tout = sum(a["output_tokens"] for a in ans) / n
        cost = (tin * PRICE_IN + tout * PRICE_OUT) / 1e6
        secs = sorted(a["seconds"] for a in ans)
        summary["systems"][s].update(tools=sum(len(a["tools"]) for a in ans) / n, tokens_in=tin, tokens_out=tout,
                                     cost=cost, seconds=sum(secs) / n)
        rows.append([label[s], f"{sum(len(a['tools']) for a in ans) / n:.1f}", f"{tin:,.0f}", f"{tout:,.0f}",
                     f"${cost * 1000:.2f}", f"{sum(secs) / n:.1f}초 (중앙 {secs[n // 2]:.1f})"])
    parts += ["### 4. 효율", "",
              f"비용은 Haiku 5.5 목록가(입력 ${PRICE_IN}/출력 ${PRICE_OUT} per MTok)로 계산한 상한(프롬프트 캐시 할인 미반영). 1,000문항당 달러.", "",
              _table(["시스템", "평균 도구 호출", "평균 입력 토큰", "평균 출력 토큰", "1,000문항 비용", "평균 응답 시간"], rows), ""]

    if hop_q:
        rows = []
        for s in systems:
            rec = [by[s][q]["auto"].get("recall", 0) for q in hop_q]
            pre = [by[s][q]["auto"].get("precision", 0) for q in hop_q]
            ok = sum(by[s][q]["verdict"] == "correct" for q in hop_q)
            summary["systems"][s]["multihop"] = {"recall": sum(rec) / len(rec), "precision": sum(pre) / len(pre)}
            rows.append([label[s], _pct(sum(rec) / len(rec)), _pct(sum(pre) / len(pre)), f"{ok}/{len(hop_q)}"])
        parts += ["### 5. 보충: 파급 효과 답변 (설계 문항 12개, 자동 채점)", "",
                  "정답 = 게임 데이터(무기군·조합식)에서 SQL로 계산한 실험체 집합. 재현율 80% 이상이면 정답.", "",
                  _table(["시스템", "평균 재현율", "평균 정밀도", "정답(재현율≥80%)"], rows), ""]

    rows = []
    for it in data["items"]:
        if it["category"] not in MAIN_CATS:
            continue
        mark = {"correct": "O", "partial": "△", "wrong": "X"}
        row = [it["id"] + (" ★" if it.get("from_log") else ""), it["question"][:40]]
        row += [mark[by[s][it["id"]]["verdict"]] + ("!" if by[s][it["id"]]["hallucination"] else "") for s in systems]
        rows.append(row)
    parts += ["### 문항별 결과", "", "O 정답 · △ 부분 · X 오답 · ! 환각 · ★ 실제 로그 원문 질문", "",
              _table(["문항", "질문", *[label[s] for s in systems]], rows), ""]
    return "\n".join(parts), summary


def retrieval_section(r: dict) -> tuple[str, dict]:
    parts, summary = [], {}

    def rank_rows(block: dict) -> list[list[str]]:
        return [[METHOD_KO[m], _pct(block[m]["hit1"]), _pct(block[m]["hit5"]), _pct(block[m]["hit10"]),
                 f"{block[m]['mrr']:.2f}", f"{block[m]['ndcg10']:.2f}"] for m in METHODS]

    hdr = ["방식", "Hit@1", "Hit@5", "Hit@10", "MRR", "nDCG@10"]
    parts += ["### R1. 대상의 이번 패치 변경 (로그 기반 10문항): 정답 문서 순위", "", _table(hdr, rank_rows(r["R1_latest_change"])), ""]
    t = r["R2_semantic"]
    parts += [f"### R2. 의미 검색 시험용 {t['test']['hybrid']['n']}문항 (BM25는 개발용 {t['dev']['hybrid']['n']}문항으로만 조정)", "",
              _table(hdr, rank_rows(t["test"])), "", "개발용 문항 결과(참고):", "", _table(hdr, rank_rows(t["dev"])), ""]
    summary["R1"] = {m: r["R1_latest_change"][m]["mrr"] for m in METHODS}
    summary["R2_test"] = {m: {k: t["test"][m][k] for k in ("hit1", "hit5", "hit10", "mrr")} for m in METHODS}
    rows = []
    for m, v in r["R3_multihop"].items():
        rows.append([METHOD_KO[m], _pct(sum(x["recall"] for x in v) / len(v)), _pct(sum(x["precision"] for x in v) / len(v))])
    summary["R3"] = {m: sum(x["recall"] for x in v) / len(v) for m, v in r["R3_multihop"].items()}
    parts += ["### R3. 파급 효과 (12문항): 검색 결과에 정답 실험체가 나온 비율", "", _table(["방식", "평균 재현율", "평균 정밀도"], rows), ""]
    rows = [[METHOD_KO[m], _pct(sum(x["recall"] for x in v) / len(v))] for m, v in r["R4_enumeration"].items()]
    summary["R4"] = {m: sum(x["recall"] for x in v) / len(v) for m, v in r["R4_enumeration"].items()}
    parts += ["### R4. 변경 이력 나열 (14문항): 정답 버전 중 찾은 비율", "",
              _table(["방식", "평균 재현율"], rows), "", "(하이브리드는 상위 10개 문서, 그래프는 대상 노드의 CHANGED_IN 시간순 이력)", ""]
    rows = [[METHOD_KO[m], f"{v:.0f}ms"] for m, v in r["latency_ms"].items()]
    parts += ["### 검색 지연(평균, 벡터는 임베딩 API 호출 포함)", "", _table(["방식", "평균"], rows), ""]
    summary["latency_ms"] = r["latency_ms"]
    return "\n".join(parts), summary


def _by(data: dict) -> dict:
    by: dict = defaultdict(dict)
    for a in data["answers"]:
        if a["category"] in MAIN_CATS:
            by[a["system"]][a["qid"]] = a
    return by


def stability_section(first: dict, second: dict) -> tuple[str, dict]:
    """같은 문항·같은 시스템을 두 번 돌린 결과 비교(답 생성의 무작위성)."""
    b1, b2 = _by(first), _by(second)
    rows, summary = [], {}
    for s in first["systems"]:
        qs = sorted(set(b1[s]) & set(b2[s]))
        s1 = sum(SCORE[b1[s][q]["verdict"]] for q in qs) / len(qs)
        s2 = sum(SCORE[b2[s][q]["verdict"]] for q in qs) / len(qs)
        same = sum(b1[s][q]["verdict"] == b2[s][q]["verdict"] for q in qs) / len(qs)
        summary[s] = {"run1": s1, "run2": s2, "mean": (s1 + s2) / 2, "verdict_agree": same}
        rows.append([first["systems"][s], _pct(s1), _pct(s2), _pct((s1 + s2) / 2), _pct(same)])
    pair = {}
    for a, b in [("graph_full", "rag_hybrid"), ("graph", "rag_hybrid")]:
        diffs = []
        for bb in (b1, b2):
            qs = sorted(set(bb[a]) & set(bb[b]))
            diffs.append(sum(SCORE[bb[a][q]["verdict"]] - SCORE[bb[b][q]["verdict"]] for q in qs) / len(qs))
        pair[f"{a}-{b}"] = diffs
    summary["pairs"] = pair
    md = ["### 6. 반복 실행 안정성 (같은 34문항을 처음부터 다시 생성·채점)", "",
          _table(["시스템", "1회차", "2회차", "평균", "문항별 판정 일치율"], rows), "",
          "점수 차이(GraphRAG 전체 − 하이브리드 RAG): "
          + ", ".join(f"{d * 100:+.0f}%p" for d in pair["graph_full-rag_hybrid"])
          + " / (그래프 도구만 − 하이브리드 RAG): "
          + ", ".join(f"{d * 100:+.0f}%p" for d in pair["graph-rag_hybrid"]), ""]
    return "\n".join(md), summary


def judge_change_section(data: dict) -> tuple[str, dict]:
    """채점 근거를 고치기 전(old)과 후의 판정 비교. data는 rejudge 결과."""
    ans = [a for a in data["answers"] if "old" in a and a["category"] in MAIN_CATS]
    if not ans:
        return "", {}
    same = sum(a["old"]["verdict"] == a["verdict"] for a in ans) / len(ans)
    h_old = sum(a["old"]["hallucination"] for a in ans)
    h_new = sum(a["hallucination"] for a in ans)
    summary = {"n": len(ans), "verdict_agree": same, "halluc_old": h_old, "halluc_new": h_new}
    md = ["### 7. 채점 근거 보강 전후 (같은 답을 다시 채점)", "",
          f"- 판정(정답/부분/오답) 일치율: {_pct(same)} ({len(ans)}개 답)",
          f"- 환각 표시: {h_old}개 → {h_new}개 (원본 기록을 잘라 보여 줘서 생긴 오탐을 줄임)", ""]
    return "\n".join(md), summary


def build(retrieval_path: str, answers_path: str, out_md: str, out_json: str, replicate_path: str | None = None) -> None:
    ans = json.load(open(answers_path))
    ret = json.load(open(retrieval_path))
    a_md, a_sum = answers_section(ans)
    j_md, j_sum = judge_change_section(ans)
    st_md, st_sum = ("", {})
    if replicate_path:
        st_md, st_sum = stability_section(ans, json.load(open(replicate_path)))
    r_md, r_sum = retrieval_section(ret)
    with open(out_md, "w") as f:
        f.write("<!-- erbot.evaluation.report가 만든 표. 해석은 docs/GRAPHRAG_EVAL.md -->\n\n## 답변 평가\n\n" + a_md
                + "\n" + st_md + "\n" + j_md + "\n\n## 검색 단계 평가\n\n" + r_md)
    with open(out_json, "w") as f:
        json.dump({"answers": a_sum, "stability": st_sum, "judge_change": j_sum, "retrieval": r_sum},
                  f, ensure_ascii=False, indent=1)
    print(f"저장: {out_md}, {out_json}")
