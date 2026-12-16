"""게임 기본 지식 평가: 규칙을 묻는 말에 맞게 답하는지(eval/base_knowledge.json).

채점은 정규식입니다: must가 모두 답에 있고, must_not은 없고, no_player_lookup 문항은 전적 도구를 부르지 않았어야 합니다.
사람이 읽고 매긴 점수보다 거칠지만, 고친 뒤 같은 기준으로 다시 잴 수 있습니다.
"""

import asyncio
import json
import re
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
BASE_SET = PROJECT_ROOT / "eval" / "base_knowledge.json"
PLAYER_TOOL_PREFIX = "records__"


def judge(item: dict, text: str, tools: list[str]) -> list[str]:
    """틀린 이유 목록(비어 있으면 통과)."""
    problems = [f"빠짐: {p}" for p in item.get("must", []) if not re.search(p, text)]
    problems += [f"있으면 안 됨: {p}" for p in item.get("must_not", []) if re.search(p, text)]
    if item.get("no_player_lookup") and any(t.startswith(PLAYER_TOOL_PREFIX) for t in tools):
        problems.append("게임 낱말을 닉네임으로 조회함")
    return problems


async def run_base_eval(agent, out: str | None = None, parallel: int = 3) -> dict:
    items = json.loads(BASE_SET.read_text(encoding="utf-8"))["items"]
    gate = asyncio.Semaphore(parallel)

    async def one(item: dict) -> dict:
        async with gate:
            start = time.time()
            answer = await agent.answer(item["question"])
        return {"id": item["id"], "question": item["question"], "answer": answer.text, "tools": answer.tools_used,
                "problems": judge(item, answer.text, answer.tools_used), "seconds": round(time.time() - start, 1),
                "prompt_tokens": answer.prompt_tokens, "completion_tokens": answer.completion_tokens}

    rows = await asyncio.gather(*(one(item) for item in items))
    passed = sum(1 for r in rows if not r["problems"])
    summary = {"passed": passed, "total": len(rows),
               "avg_seconds": round(sum(r["seconds"] for r in rows) / len(rows), 1),
               "avg_prompt_tokens": round(sum(r["prompt_tokens"] for r in rows) / len(rows)),
               "avg_tool_calls": round(sum(len(r["tools"]) for r in rows) / len(rows), 2)}
    result = {"summary": summary, "rows": rows}
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result
