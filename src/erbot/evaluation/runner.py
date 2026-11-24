"""GraphRAG 평가.

1단계(검색, LLM 없음, 무료에 가까움)
  - semantic: 이름 없이 서술한 질문 -> 정답 문서(대상+버전)가 몇 위에 오나. keyword / vector / hybrid 비교
  - multihop: "X가 바뀌면 영향 받는 실험체" -> 결과 글에 정답 실험체가 얼마나 들어 있나.
    정답은 게임 데이터(무기군, 조합식)에서 SQL로 따로 계산해 그래프 구현과 독립시킵니다.
2단계(--answers, LLM 비용 발생)
  - 같은 질문을 '그래프·시점 도구 없는 봇'과 '전체 봇'에 물어 답 안의 정답 포함 여부를 비교합니다.
"""

import asyncio
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from erbot.config import PROJECT_ROOT, get_settings
from erbot.gamedata.repository import GameData
from erbot.graph.embeddings import Embedder
from erbot.graph.queries import DocRow, GraphQueries
from erbot.graph.service import GraphService
from erbot.graph.store import GraphStore

GOLDEN = PROJECT_ROOT / "eval" / "golden.json"
COMPLETED = ("Epic", "Legend", "Mythic")
BASELINE_TOOLS = {
    "patchnotes__list_patches", "patchnotes__get_patch_notes", "patchnotes__get_change_history",
    "patchnotes__search_changes", "patchnotes__find_entities", "patchnotes__get_character_info",
    "records__get_player_summary", "records__get_recent_matches",
}


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


# --- 정답 계산(그래프와 독립) -------------------------------------------------
def _item_code(conn: sqlite3.Connection, name: str) -> int | None:
    return next((c for c, n in GameData(conn).item_names.items() if n == name), None)


def _chars_for_weapons(conn: sqlite3.Connection, weapons: set[str]) -> set[str]:
    gd = GameData(conn)
    out = set()
    for r in conn.execute("SELECT code, weapon_codes FROM gd_character"):
        if weapons & set(json.loads(r["weapon_codes"])) and r["code"] in gd.character_names:
            out.add(gd.character_names[r["code"]])
    return out


def truth_characters(conn: sqlite3.Connection, item: dict) -> set[str]:
    from erbot.gamedata.constants import WEAPON_ENUM_KO

    kind = item["kind"]
    if kind == "weapon":
        enum = next(e for e, ko in WEAPON_ENUM_KO.items() if ko == item["target"])
        return _chars_for_weapons(conn, {enum})
    if kind == "item":
        row = conn.execute("SELECT weapon_type FROM gd_item WHERE code = ?",
                           (_item_code(conn, item["target"]),)).fetchone()
        return _chars_for_weapons(conn, {row["weapon_type"]}) if row and row["weapon_type"] else set()
    if kind == "material":
        rows = conn.execute(
            "WITH RECURSIVE up(code, depth) AS ("
            " SELECT ?, 0 UNION SELECT i.code, up.depth + 1 FROM gd_item i JOIN up"
            " ON i.material1 = up.code OR i.material2 = up.code WHERE up.depth < 3)"
            " SELECT DISTINCT i.weapon_type FROM up JOIN gd_item i ON i.code = up.code"
            f" WHERE up.depth > 0 AND i.kind = 'ItemWeapon' AND i.grade IN {COMPLETED}",
            (_item_code(conn, item["target"]),)).fetchall()
        return _chars_for_weapons(conn, {r["weapon_type"] for r in rows if r["weapon_type"]})
    if kind == "patch":
        rows = conn.execute(
            "SELECT DISTINCT i.weapon_type FROM pn_change c JOIN pn_entity e ON e.id = c.entity_id"
            " JOIN pn_patch p ON p.article_id = c.article_id JOIN gd_item i ON i.code = e.code"
            " WHERE e.type = 'item' AND i.kind = 'ItemWeapon' AND p.version = ?", (item["version"],)).fetchall()
        return _chars_for_weapons(conn, {r["weapon_type"] for r in rows if r["weapon_type"]})
    raise ValueError(kind)


def mentioned_characters(conn: sqlite3.Connection, text: str) -> set[str]:
    return {n for n in GameData(conn).character_names.values() if len(n) >= 2 and n in text}


# --- 1단계: 검색 ---------------------------------------------------------
def _doc_text(docs: list[DocRow]) -> str:
    return "\n".join(f"{d.entity_name} {d.comment} {d.body}" for d in docs)


@dataclass
class Table:
    title: str
    header: list[str]
    rows: list[list[str]] = field(default_factory=list)

    def markdown(self) -> str:
        lines = [f"### {self.title}", "", "| " + " | ".join(self.header) + " |",
                 "|" + "---|" * len(self.header)]
        lines += ["| " + " | ".join(r) + " |" for r in self.rows]
        return "\n".join(lines)


def eval_semantic(svc: GraphService, items: list[dict]) -> tuple[Table, Table]:
    methods = ["keyword", "vector", "hybrid"]
    scores = {m: {"hit1": 0, "hit5": 0, "mrr": 0.0} for m in methods}
    detail = Table("의미 검색 문항별 정답 순위 (없음 = 10위 밖)", ["문항", "정답", *methods])
    for item in items:
        exp = item["expect"]
        ranks = []
        for m in methods:
            docs, _ = svc.retrieve(item["question"], m, 10)
            rank = next((i for i, d in enumerate(docs, 1)
                         if d.entity_name == exp["entity"] and d.version == exp["version"]), None)
            if rank:
                scores[m]["hit1"] += rank == 1
                scores[m]["hit5"] += rank <= 5
                scores[m]["mrr"] += 1 / rank
            ranks.append(str(rank) if rank else "없음")
        detail.rows.append([item["id"], f"{exp['entity']} {exp['version']}", *ranks])
    n = len(items)
    summary = Table(f"의미 검색 ({n}문항)", ["방식", "Hit@1", "Hit@5", "MRR@10"])
    names = {"keyword": "키워드(LIKE)", "vector": "벡터(bge-m3)", "hybrid": "하이브리드(RRF)"}
    for m in methods:
        s = scores[m]
        summary.rows.append([names[m], f"{s['hit1'] / n:.0%}", f"{s['hit5'] / n:.0%}", f"{s['mrr'] / n:.2f}"])
    return summary, detail


def eval_multihop(svc: GraphService, conn: sqlite3.Connection, items: list[dict]) -> tuple[Table, Table]:
    methods = ["keyword", "vector", "hybrid", "graph"]
    totals = {m: {"recall": 0.0, "precision": 0.0} for m in methods}
    detail = Table("파급 효과 문항별 재현율 (정답 실험체 중 결과에 나온 비율)", ["문항", "정답 수", *methods])
    for item in items:
        truth = truth_characters(conn, item)
        row = [item["id"], str(len(truth))]
        for m in methods:
            if m == "graph":
                text = (svc.patch_impact(item["version"], limit=40) if item["kind"] == "patch"
                        else svc.target_impact(item["target"]))
            else:
                docs, _ = svc.retrieve(item["question"], m, 8)
                text = _doc_text(docs)
            found = mentioned_characters(conn, text)
            recall = len(found & truth) / len(truth) if truth else 0.0
            precision = len(found & truth) / len(found) if found else 0.0
            totals[m]["recall"] += recall
            totals[m]["precision"] += precision
            row.append(f"{recall:.0%}")
        detail.rows.append(row)
    n = len(items)
    names = {"keyword": "키워드", "vector": "벡터", "hybrid": "하이브리드", "graph": "그래프(Cypher 멀티홉)"}
    summary = Table(f"파급 효과 ({n}문항, 검색 결과 글 기준)", ["방식", "평균 재현율", "평균 정밀도"])
    for m in methods:
        summary.rows.append([names[m], f"{totals[m]['recall'] / n:.0%}", f"{totals[m]['precision'] / n:.0%}"])
    return summary, detail


# --- 2단계: 답변 -----------------------------------------------------------
@dataclass
class AnswerResult:
    correct: bool
    score: float
    tools: int
    tokens: int
    footer: bool
    seconds: float


async def _ask(agent, question: str) -> tuple[str, int, int, float]:
    started = time.monotonic()
    ans = await agent.answer(question)
    return ans.text, len(ans.tools_used), ans.prompt_tokens + ans.completion_tokens, time.monotonic() - started


def _judge(conn: sqlite3.Connection, group: str, item: dict, text: str) -> tuple[bool, float]:
    if group == "temporal":
        ok = all(_squash(e) in _squash(text) for e in item["expect"])
        return ok, float(ok)
    if group == "semantic":
        ok = item["expect"]["entity"] in text
        return ok, float(ok)
    truth = truth_characters(conn, item)
    recall = len(mentioned_characters(conn, text) & truth) / len(truth) if truth else 0.0
    return recall >= 0.8, recall


async def eval_answers(conn: sqlite3.Connection, golden: dict) -> tuple[Table, Table]:
    from erbot.agent.agent import Agent
    from erbot.app import open_app

    configs = {"baseline": BASELINE_TOOLS, "full": None}
    results: dict[tuple[str, str], AnswerResult] = {}
    async with open_app() as app:
        agents = {name: Agent(app.agent.llm, app.agent.model, app.agent.hub, app.agent.latest_patch,
                              allowed_tools=tools, effort=app.agent.effort) for name, tools in configs.items()}
        sem = asyncio.Semaphore(4)
        jobs = [(g, item, c) for g in ("temporal", "multihop", "semantic") for item in golden[g] for c in configs]

        async def run(group: str, item: dict, config: str) -> None:
            async with sem:
                text, tools, tokens, secs = await _ask(agents[config], item["question"])
            ok, score = _judge(conn, group, item, text)
            results[(item["id"], config)] = AnswerResult(ok, score, tools, tokens, "📌" in text, secs)

        await asyncio.gather(*(run(*j) for j in jobs))

    summary = Table("답변 정확도 (LLM: 같은 모델, 도구만 다름)",
                    ["유형", "그래프·시점 도구 없는 봇", "전체 봇(GraphRAG)"])
    for group, label in (("temporal", "시점 수치"), ("multihop", "파급 효과(재현율≥80%)"), ("semantic", "의미 검색")):
        ids = [i["id"] for i in golden[group]]
        cells = []
        for config in configs:
            rs = [results[(i, config)] for i in ids]
            cells.append(f"{sum(r.correct for r in rs)}/{len(rs)} ({sum(r.score for r in rs) / len(rs):.0%})")
        summary.rows.append([label, *cells])
    for config_metric, fn in (("평균 도구 호출", lambda rs: f"{sum(r.tools for r in rs) / len(rs):.1f}"),
                              ("평균 토큰", lambda rs: f"{sum(r.tokens for r in rs) / len(rs):,.0f}"),
                              ("평균 응답 시간", lambda rs: f"{sum(r.seconds for r in rs) / len(rs):.1f}초"),
                              ("기준 버전 표기율", lambda rs: f"{sum(r.footer for r in rs) / len(rs):.0%}")):
        cells = [fn([r for (_, c), r in results.items() if c == config]) for config in configs]
        summary.rows.append([config_metric, *cells])
    detail = Table("답변 문항별 결과 (O = 정답)", ["문항", "질문", "도구 없는 봇", "전체 봇"])
    for group in ("temporal", "multihop", "semantic"):
        for item in golden[group]:
            cells = []
            for config in configs:
                r = results[(item["id"], config)]
                cells.append(("O" if r.correct else "X") + (f" ({r.score:.0%})" if group == "multihop" else ""))
            detail.rows.append([item["id"], item["question"], *cells])
    return summary, detail


async def run_evaluation(*, answers: bool = False, out: str = "docs/EVAL_RESULTS.md") -> None:
    from erbot.common.db import connect

    settings = get_settings()
    conn = connect(settings.db_path)
    golden = json.loads(GOLDEN.read_text())
    store = GraphStore(settings.graph_db_url)
    svc = GraphService(conn, GraphQueries(store), Embedder(settings.openrouter_key, settings.embedding_model))
    sections = []
    sem_summary, sem_detail = eval_semantic(svc, golden["semantic"])
    hop_summary, hop_detail = eval_multihop(svc, conn, golden["multihop"])
    sections += [sem_summary, hop_summary]
    details = [sem_detail, hop_detail]
    if answers:
        ans_summary, ans_detail = await eval_answers(conn, golden)
        sections.insert(0, ans_summary)
        details.append(ans_detail)
    body = [
        "# GraphRAG 평가 결과", "",
        f"- 실행: {time.strftime('%Y-%m-%d %H:%M')} · 정답 세트: `eval/golden.json` "
        f"(시점 {len(golden['temporal'])}, 파급 {len(golden['multihop'])}, 의미 {len(golden['semantic'])}문항)",
        f"- 답변 모델: {settings.claude_model}(Claude API, effort {settings.claude_effort})"
        f" · 임베딩: {settings.embedding_model}(OpenRouter)",
        "- 다시 돌리기: `uv run erbot eval` (검색만), `uv run erbot eval --answers` (LLM 답변까지)", "",
        *[s.markdown() + "\n" for s in sections],
        "## 문항별", "", *[d.markdown() + "\n" for d in details],
    ]
    path = Path(out) if Path(out).is_absolute() else PROJECT_ROOT / out
    path.write_text("\n".join(body))
    for s in sections:
        print(s.markdown(), "\n")
    print(f"저장: {path}")
