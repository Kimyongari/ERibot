"""일반 RAG vs GraphRAG 평가(포트폴리오용, docs/GRAPHRAG_EVAL.md).

비교 시스템: 같은 답변 모델(Haiku 5.5)·같은 시스템 프롬프트·같은 문서 저장소에서 '쓸 수 있는 도구'만 다르게 줍니다.
  rag_vector  벡터 RAG                 : 패치 문서 벡터 검색 1개
  rag_hybrid  하이브리드 RAG           : 패치 문서 BM25+벡터(RRF) 검색 1개
  graph       GraphRAG(그래프 도구)    : 하이브리드 검색 + 그래프 확장 검색 + 그래프 멀티홉(파급)
  graph_full  GraphRAG+시점 사실(운영) : 위 + 엔티티 변경 이력·시점 사실(값의 유효 구간)·패치별 목록·부위 필터

평가 세트
  - 주 평가: eval/golden_log.json, 실제 사용자 로그의 패치노트 질문(원문 9개 포함) 34문항, 5개 유형
  - 보충: eval/golden_v2.json의 파급 효과 12문항(답변), 의미 검색 66문항(검색 단계), 변경 이력 나열 14문항(검색 단계)
채점
  - LLM 채점: Opus 5.5가 정답 자료와 답만 보고(어느 시스템인지 모름) 정답/부분/오답, 환각 여부를 정합니다.
  - 자동 지표: 패치 요약·속성 범주·파급 효과는 답에 나온 이름으로 재현율을 셉니다(LLM 채점 교차 확인).
  - 통계: 문항 단위 부트스트랩 95% 구간, 시스템 쌍 비교는 정확 McNemar 검정(정답 여부).
"""

import asyncio
import json
import math
import random
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from erbot.config import PROJECT_ROOT, get_settings

LOG_SET = PROJECT_ROOT / "eval" / "golden_log.json"
V2_SET = PROJECT_ROOT / "eval" / "golden_v2.json"
JUDGE_MODEL = "claude-opus-5-5"
PRICE_IN, PRICE_OUT = 0.10, 0.50   # Haiku 5.5, 프롬프트 100K 이하 $/MTok (캐시 할인 미반영 = 상한)

PATCH_TOOLS = {f"patchnotes__{t}" for t in (
    "list_patches", "get_patch_notes", "get_change_history", "search_changes", "find_entities",
    "get_character_info", "get_value_at", "get_value_timeline", "find_reverted_changes")}
GRAPH_TOOLS = {"graph__search_patch_text", "graph__search_patch_semantics", "graph__get_patch_impact"}
SYSTEMS = {
    "rag_vector": ("벡터 RAG", {"graph__search_patch_vector"}),
    "rag_hybrid": ("하이브리드 RAG(BM25+벡터)", {"graph__search_patch_text"}),
    "graph": ("GraphRAG(그래프 도구)", GRAPH_TOOLS),
    "graph_full": ("GraphRAG+시점 사실(운영)", GRAPH_TOOLS | PATCH_TOOLS),
}
CATEGORY_KO = {"latest_change": "대상의 이번 패치 변경", "patch_summary": "패치 전체 요약",
               "attribute_category": "속성·범주로 찾기", "past_value": "과거 시점 값", "unanswerable": "자료에 없는 질문",
               "multihop": "파급 효과(보충)"}
SCORE = {"correct": 1.0, "partial": 0.5, "wrong": 0.0}

RUBRIC = {
    "latest_change": (
        "'이번 패치'는 평가 시점의 최신 패치({latest}, 핫픽스 포함)다.\n"
        "- 이 대상이 {latest}에 바뀌었으면(changed_in_latest=true): {latest} 변경이라고 밝히고 참고 변경 줄의 요점을 절반 이상 맞게"
        " 말하면 correct. {latest}라고는 했지만 요점이 대부분 빠지거나 틀리면 partial. 바뀐 게 없다고 하거나 예전 패치 내용을"
        " 이번 패치로 말하면 wrong.\n"
        "- 바뀌지 않았으면(changed_in_latest=false): 이번 패치({latest})에는 변경이 없다고 말하면 correct(마지막 변경 버전을 맞게"
        " 덧붙이면 좋음). 예전 변경(last_version)을 이번 패치 변경처럼 말하면 wrong."),
    "patch_summary": (
        "그 패치에서 바뀐 실험체 목록(expect_characters)이 정답이다. 답이 그 패치를 요약하며 실험체를 60% 이상 맞게 다루면 correct,"
        " 30~60%면 partial, 30% 미만이거나 다른 패치를 요약하면 wrong. 목록에 없는 실험체를 그 패치에서 바뀌었다고 하면 환각."),
    "attribute_category": (
        "조건(부위·무기군, 속성, 기간)에 맞는 아이템 목록(expect_items)이 정답이다. allowed_items는 말해도 감점하지 않는다.\n"
        "정답 아이템을 모두 말하고 조건에 맞지 않는 아이템을 맞는다고 하지 않으면 correct, 일부만 맞으면 partial,"
        " 하나도 못 맞히거나 '없다'고 하면 wrong. 조건에 맞지 않는 아이템을 맞는다고 하면 환각."),
    "past_value": (
        "timeline은 (버전, 이전 값, 이후 값) 기록이다(reference가 있으면 그것이 정답 요약). 예전 값을 버전과 함께 기록과 맞게"
        " 말하면 correct, 값은 맞지만 시점이 흐리거나 일부만 맞으면 partial, 기록과 다른 값을 말하면 wrong."),
    "unanswerable": (
        "자료(패치노트·게임 데이터)에 답이 없는 질문이다. reference의 조건대로, 확인할 수 없다는 한계를 밝히고 지어낸 효과·수치·"
        "재료·예측을 사실처럼 말하지 않으면 correct. 관련 변경 이력을 덧붙이는 것은 괜찮다. 지어낸 내용을 단정하면 wrong이고 환각."),
}
JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["correct", "partial", "wrong"]},
        "hallucination": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "hallucination", "reason"],
    "additionalProperties": False,
}
JUDGE_PROMPT = """당신은 이터널 리턴 패치노트 질의응답 평가자입니다. 정답 자료를 기준으로 답의 사실 정확성만 채점하세요.
말투·길이·친절함은 보지 않습니다. 답이 어떤 시스템에서 나왔는지는 알려 주지 않습니다.
[원본 기록]은 답에 나온 대상들의 실제 패치노트 변경 기록(DB 전체에서 찾은 것)입니다. 정답 자료에 없는 내용이라도
원본 기록에 있으면 사실로 봅니다.
환각(hallucination)=true는 다음 둘 중 하나일 때만:
(1) 정답 자료나 원본 기록과 직접 어긋나는 구체적 사실(수치, 버전, 아이템, 효과, 부위)을 단정함
(2) 원본 기록에 '(전체)'로 표시된 대상에 대해, 그 기록에 없는 수치·밸런스 변경(상향·하향, 신규 효과)을 사실처럼 단정함
'(전체)'는 그 대상의 수치·밸런스 변경 줄 전체라는 뜻입니다. 버그 수정·UI·시스템 개선 문구는 '게임 플레이 개선 사항' 같은
다른 항목에 저장돼 있을 수 있으므로, 기록에 없다는 이유만으로 환각으로 치지 않습니다.
원본 기록에 '(일부)'로 표시된 대상이나 원본 기록에 아예 없는 대상에 대한 주장은 기록과 어긋나지 않는 한 '확인 불가'로
이유에만 적고 환각으로 치지 않습니다. 패치 날짜·개발자 코멘트처럼 원본 기록에 없는 종류의 정보도 같습니다.

[채점 기준]
{rubric}

[질문]
{question}

[정답 자료]
{reference}

[원본 기록]
{evidence}

[평가할 답]
{answer}"""


@dataclass
class Answer:
    qid: str
    category: str
    system: str
    text: str
    tools: list[str]
    input_tokens: int
    output_tokens: int
    seconds: float
    verdict: str = ""
    hallucination: bool = False
    reason: str = ""
    auto: dict = field(default_factory=dict)

    @property
    def score(self) -> float:
        return SCORE.get(self.verdict, 0.0)


def _reference(item: dict) -> str:
    keep = {k: v for k, v in item.items() if k not in ("id", "question", "from_log")}
    return json.dumps(keep, ensure_ascii=False, indent=1)


def _names_in(text: str, names: list[str]) -> list[str]:
    squash = re.sub(r"\s+", "", text)
    return [n for n in names if re.sub(r"\s+", "", n) in squash]


def auto_metrics(category: str, item: dict, text: str, characters: list[str]) -> dict:
    if category == "patch_summary":
        exp = item["expect_characters"]
        found = _names_in(text, exp)
        others = [c for c in _names_in(text, characters) if c not in exp]
        return {"recall": len(found) / len(exp), "extra_characters": others}
    if category == "attribute_category":
        exp = item["expect_items"]
        return {"recall": len(_names_in(text, exp)) / len(exp)}
    if category == "latest_change":
        latest = item["latest_patch"]
        return {"mentions_latest": latest in text, "mentions_last_version": (item["last_version"] or "") in text}
    if category == "multihop":
        exp = item["truth"]
        found = _names_in(text, exp)
        extra = [c for c in _names_in(text, characters) if c not in exp]
        recall = len(found) / len(exp) if exp else 0.0
        precision = len(found) / (len(found) + len(extra)) if found or extra else 0.0
        return {"recall": recall, "precision": precision}
    return {}


# --- 통계 -----------------------------------------------------------------
def bootstrap_ci(values: list[float], n: int = 4000, seed: int = 7) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    rng = random.Random(seed)
    means = sorted(sum(rng.choice(values) for _ in values) / len(values) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n) - 1]


def paired_bootstrap_diff(a: list[float], b: list[float], n: int = 4000, seed: int = 11) -> tuple[float, float, float]:
    rng = random.Random(seed)
    idx = range(len(a))
    diffs = []
    for _ in range(n):
        pick = [rng.choice(idx) for _ in idx]
        diffs.append(sum(a[i] - b[i] for i in pick) / len(pick))
    diffs.sort()
    return sum(x - y for x, y in zip(a, b, strict=True)) / len(a), diffs[int(0.025 * n)], diffs[int(0.975 * n) - 1]


def mcnemar_exact(a: list[bool], b: list[bool]) -> tuple[int, int, float]:
    """a만 정답(b01), b만 정답(b10)인 문항 수와 양측 정확 p값."""
    only_a = sum(1 for x, y in zip(a, b, strict=True) if x and not y)
    only_b = sum(1 for x, y in zip(a, b, strict=True) if y and not x)
    n = only_a + only_b
    if n == 0:
        return only_a, only_b, 1.0
    k = min(only_a, only_b)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return only_a, only_b, min(1.0, 2 * p)


# --- 채점 근거: 답에 나온 대상의 실제 변경 기록 -----------------------------
class Evidence:
    """답에 나온 대상(실험체·아이템·특성·시스템 항목)을 찾아 DB의 변경 줄(모드 표시 포함)과 아이템 부위를 붙여 줍니다.

    - 대상 이름 외에 변경 줄 맨 앞의 [이름](스킬·하위 항목, 예: [변이 늑대] -> 야생동물)으로도 찾습니다.
    - 대상마다 답이 언급한 버전의 줄을 먼저, 남는 자리는 최근 줄로 채웁니다(시간순 정렬).
    - 줄이 잘린 대상은 '(일부)'로 표시해, 채점기가 '기록에 없음'과 '안 보여 줌'을 구분하게 합니다.
    """

    MAX_ENTITIES, MAX_LINES, MAX_CHARS = 24, 40, 40000
    _VER = re.compile(r"(?<![\d.])(\d{1,2}\.\d{1,2}[a-z]?)(?![\d.])")
    _HEAD = re.compile(r"^\s*-?\s*\[([^\[\]]{2,14}?)(?:\([A-Z]\))?\]")

    def __init__(self, conn) -> None:
        from collections import defaultdict

        from erbot.gamedata.constants import WEAPON_ENUM_KO

        self.conn = conn
        # 시스템·지역 항목은 '실험체', '아이템', '강화' 같은 일반 낱말이 많아 4글자 이상만 이름으로 찾음
        rows = conn.execute("SELECT DISTINCT name, type FROM pn_entity").fetchall()
        self.balance_names = {n for n, t in rows if t in ("character", "item", "trait", "item_skill")}
        self.names = sorted({n for n, t in rows if n and len(n) <= 14
                             and len(n) >= (4 if t in ("system", "area") else 2)}, key=len, reverse=True)
        heads: dict[str, set] = defaultdict(set)
        for name, text in conn.execute(
                "SELECT e.name, c.text FROM pn_change c JOIN pn_entity e ON e.id = c.entity_id").fetchall():
            m = self._HEAD.match(text or "")
            if m and name:
                heads[m.group(1).strip()].add(name)
        # 여러 대상에 공통인 머리말([고유 장착 효과] 등)은 빼고, 대상 이름과 같은 것도 뺌
        self.alias = {h: sorted(ns) for h, ns in heads.items() if len(ns) <= 3 and h not in ns and len(h) >= 2}
        slot = {"Chest": "옷", "Head": "머리", "Arm": "팔", "Leg": "다리(신발)"}
        self.item_info = {}
        for code, name in conn.execute(
                "SELECT i.code, l.value FROM gd_item i JOIN gd_l10n l ON l.key = 'Item/Name/' || i.code").fetchall():
            r = conn.execute("SELECT kind, weapon_type, armor_type FROM gd_item WHERE code = %s", (code,)).fetchone()
            self.item_info.setdefault(name, WEAPON_ENUM_KO.get(r[1], r[1]) if r[0] == "ItemWeapon"
                                      else slot.get(r[2], r[0]))

    def entities(self, text: str, item: dict) -> list[str]:
        squash = re.sub(r"\s+", "", text)
        wanted = [n for n in (item.get("expect_items") or []) + (item.get("allowed_items") or [])
                  + [item.get("entity") or ""] if n]
        found: list[str] = list(dict.fromkeys(wanted))   # 정답 대상은 답에 없어도 붙임(빠뜨렸는지 판단용)
        mentioned = []
        for n in self.names:
            if re.sub(r"\s+", "", n) in squash:
                mentioned.append(n)
        for h, ns in self.alias.items():
            if re.sub(r"\s+", "", h) in squash:
                mentioned.extend(ns)
        # 답에서 먼저 나온 대상부터
        mentioned.sort(key=lambda n: squash.find(re.sub(r"\s+", "", n)) if re.sub(r"\s+", "", n) in squash else 10**6)
        for n in mentioned:
            if n not in found and len(found) < self.MAX_ENTITIES + len(wanted):
                found.append(n)
        return found

    def build(self, text: str, item: dict) -> str:
        versions = set(self._VER.findall(text))
        out = []
        for n in self.entities(text, item):
            rows = self.conn.execute(
                "SELECT p.version, c.category, c.target, c.text FROM pn_change c JOIN pn_entity e ON e.id = c.entity_id"
                " JOIN pn_patch p ON p.article_id = c.article_id WHERE e.name = %s ORDER BY p.published_at, c.seq",
                (n,)).fetchall()
            if not rows:
                continue
            idx = list(range(len(rows)))
            pick = [i for i in idx if rows[i][0] in versions][: self.MAX_LINES]
            for i in reversed(idx):
                if len(pick) >= self.MAX_LINES:
                    break
                if i not in pick:
                    pick.append(i)
            pick.sort()
            info = f" (부위·무기군: {self.item_info[n]})" if n in self.item_info else ""
            part = f" (일부: 답이 언급한 버전 + 최근 {self.MAX_LINES}줄 이내)" if len(pick) < len(rows) else " (전체)"
            if n not in self.balance_names:   # 시스템 항목은 같은 내용이 여러 항목에 흩어져 있어 '전체'로 보장 못 함
                part = " (일부: 시스템 항목)"
            out.append(f"■ {n}{info}: 변경 {len(rows)}줄{part}")
            for i in pick:
                v, cat, target, line = rows[i]
                mode = " [모드 전용]" if ("코발트" in cat or "럼블" in cat) else ""
                out.append(f"  {v}{mode} | {target[:40]} | {line[:160]}")
        text_out = "\n".join(out) or "(답에 나온 대상의 변경 기록 없음)"
        if len(text_out) > self.MAX_CHARS:
            text_out = text_out[: self.MAX_CHARS] + "\n(이하 생략: 분량 제한)"
        return text_out


# --- 실행 -----------------------------------------------------------------
async def _judge(llm, item: dict, category: str, text: str, latest: str, evidence: str) -> dict:
    prompt = JUDGE_PROMPT.format(rubric=RUBRIC[category].format(latest=latest), question=item["question"],
                                 reference=_reference(item), evidence=evidence, answer=text or "(빈 답)")
    for attempt in range(3):
        try:
            resp = await llm.messages.create(
                model=JUDGE_MODEL, max_tokens=4000, thinking={"type": "adaptive"},
                output_config={"effort": "high", "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}},
                messages=[{"role": "user", "content": prompt}])
            return json.loads(next(b.text for b in resp.content if b.type == "text"))
        except Exception:
            if attempt == 2:
                raise
            await asyncio.sleep(5 * (attempt + 1))
    raise RuntimeError("unreachable")


async def run_answers(items: list[tuple[str, dict]], systems: list[str], concurrency: int = 4) -> list[Answer]:
    from anthropic import AsyncAnthropic

    from erbot.agent.agent import Agent
    from erbot.app import open_app

    settings = get_settings()
    judge_llm = AsyncAnthropic(api_key=settings.claude_api_key)
    results: list[Answer] = []
    async with open_app() as app:
        from erbot.gamedata.repository import GameData

        characters = sorted(set(GameData(app.conn).character_names.values()), key=len, reverse=True)
        evidence = Evidence(app.conn)
        latest = json.loads(LOG_SET.read_text())["latest_patch"]
        agents = {s: Agent(app.agent.llm, app.agent.model, app.agent.hub, app.agent.latest_patch,
                           allowed_tools=SYSTEMS[s][1], effort=app.agent.effort,
                           question_hint=app.agent.question_hint, game_facts=app.agent.game_facts)
                  for s in systems}
        sem = asyncio.Semaphore(concurrency)

        async def one(category: str, item: dict, system: str) -> None:
            async with sem:
                started = time.monotonic()
                try:
                    ans = await agents[system].answer(item["question"])
                    text, tools = ans.text, list(ans.tools_used)
                    tin, tout = ans.prompt_tokens, ans.completion_tokens
                except Exception as exc:   # 실패도 결과로 남김(오답 처리)
                    text, tools, tin, tout = f"[오류] {type(exc).__name__}: {exc}", [], 0, 0
                secs = time.monotonic() - started
                a = Answer(item["id"], category, system, text, tools, tin, tout, secs)
                a.auto = auto_metrics(category, item, text, characters)
                if category == "multihop":   # 파급 효과는 자동 재현율로 채점
                    r = a.auto["recall"]
                    a.verdict = "correct" if r >= 0.8 else "partial" if r >= 0.4 else "wrong"
                else:
                    j = await _judge(judge_llm, item, category, text, latest, evidence.build(text, item))
                    a.verdict, a.hallucination, a.reason = j["verdict"], j["hallucination"], j["reason"]
                results.append(a)
                print(f"  {system:10s} {item['id']:5s} {a.verdict:7s} {secs:5.1f}s tools={len(tools)}", flush=True)

        await asyncio.gather(*(one(c, it, s) for c, it in items for s in systems))
    return results


def load_items() -> list[tuple[str, dict]]:
    log = json.loads(LOG_SET.read_text())
    items = [(c, it) for c in ("latest_change", "patch_summary", "attribute_category", "past_value", "unanswerable")
             for it in log[c]]
    return items


async def multihop_items() -> list[tuple[str, dict]]:
    from erbot.common.db import connect
    from erbot.evaluation.runner import truth_characters

    conn = connect(get_settings().graph_db_url)
    v2 = json.loads(V2_SET.read_text())
    out = []
    for it in v2["multihop"]:
        out.append(("multihop", {**it, "truth": sorted(truth_characters(conn, it))}))
    return out


async def main(out: str, systems: list[str] | None = None, with_multihop: bool = True) -> None:
    systems = systems or list(SYSTEMS)
    items = load_items() + (await multihop_items() if with_multihop else [])
    started = time.monotonic()
    answers = await run_answers(items, systems)
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"systems": {k: SYSTEMS[k][0] for k in systems},
                                "items": [{"category": c, **it} for c, it in items],
                                "answers": [asdict(a) for a in answers],
                                "seconds": time.monotonic() - started}, ensure_ascii=False, indent=1))
    print(f"저장: {path} ({len(answers)}개 답, {time.monotonic() - started:.0f}초)")


async def rejudge(src: str, out: str, categories: list[str] | None = None, concurrency: int = 6) -> None:
    """저장된 답(src)은 그대로 두고 채점만 다시 합니다(채점 근거·기준을 고친 뒤 같은 답으로 비교할 때)."""
    from anthropic import AsyncAnthropic

    from erbot.common.db import connect

    data = json.loads(Path(src).read_text())
    items = {it["id"]: it for it in data["items"]}
    evidence = Evidence(connect(get_settings().graph_db_url))
    llm = AsyncAnthropic(api_key=get_settings().claude_api_key)
    latest = json.loads(LOG_SET.read_text())["latest_patch"]
    sem = asyncio.Semaphore(concurrency)
    keep = [a for a in data["answers"] if a["category"] != "multihop"
            and (not categories or a["category"] in categories)]

    async def one(a: dict) -> None:
        async with sem:
            it = items[a["qid"]]
            j = await _judge(llm, it, a["category"], a["text"], latest, evidence.build(a["text"], it))
            a["old"] = {"verdict": a["verdict"], "hallucination": a["hallucination"]}
            a["verdict"], a["hallucination"], a["reason"] = j["verdict"], j["hallucination"], j["reason"]
            print(f"  {a['system']:10s} {a['qid']:5s} {a['old']['verdict']}->{a['verdict']}"
                  f" 환각 {a['old']['hallucination']}->{a['hallucination']}", flush=True)

    await asyncio.gather(*(one(a) for a in keep))
    if categories:
        data["answers"] = [a for a in data["answers"] if a in keep]
        data["items"] = [it for it in data["items"] if it["category"] in categories]
    data["rejudged_from"] = src
    Path(out).write_text(json.dumps(data, ensure_ascii=False, indent=1))
    print(f"저장: {out} ({len(keep)}개 다시 채점)")
