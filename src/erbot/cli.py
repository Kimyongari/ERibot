"""명령줄 진입점. 모든 명령이 PostgreSQL(GRAPH_DB_URL)에 접속합니다. 테이블은 처음 접속할 때 만들어집니다.

  erbot sync [--full] [--max N]     게임 데이터 + 패치노트 수집
  erbot reparse                      저장된 패치노트 다시 분류
  erbot ask "질문"                   디스코드 없이 에이전트에 질문
  erbot history 미르카               변경 이력 바로 보기 (LLM 없음)
  erbot graph                        지식그래프·임베딩 다시 만들기 (PostgreSQL+AGE+pgvector)
  erbot eval [--answers]             GraphRAG 평가 (검색 방식 비교, 답변 비교)
  erbot stats                        저장 현황
  erbot bot                          디스코드 봇 실행
"""

import argparse
import asyncio
import logging

from erbot.app import open_app
from erbot.config import require
from erbot.patchnotes import queries
from erbot.patchnotes.repository import PatchNoteRepository
from erbot.patchnotes.service import reparse_all


async def _sync(args: argparse.Namespace) -> None:
    async with open_app(with_agent=False) as app:
        print(await app.sync(full=args.full, max_articles=args.max))


async def _reparse(_: argparse.Namespace) -> None:
    async with open_app(with_agent=False) as app:
        print(reparse_all(app.conn).summary())


async def _ask(args: argparse.Namespace) -> None:
    async with open_app() as app:
        answer = await app.agent.answer(args.question)
        print(answer.text)
        print(f"\n[도구] {', '.join(answer.tools_used) or '없음'} "
              f"[토큰] 입력 {answer.prompt_tokens}(캐시 {answer.cached_tokens}) / 출력 {answer.completion_tokens}")


async def _history(args: argparse.Namespace) -> None:
    async with open_app(with_agent=False) as app:
        print(queries.change_history(app.conn, args.name, limit_patches=args.limit))


async def _graph(args: argparse.Namespace) -> None:
    async with open_app(with_agent=False) as app:
        print(await app.rebuild_graph(force=True))


async def _eval(args: argparse.Namespace) -> None:
    from erbot.evaluation.runner import run_evaluation

    await run_evaluation(answers=args.answers, out=args.out)


async def _stats(_: argparse.Namespace) -> None:
    async with open_app(with_agent=False) as app:
        for key, value in PatchNoteRepository(app.conn).counts().items():
            print(f"{key}: {value}")


async def _bot(_: argparse.Namespace) -> None:
    from erbot.discord_bot.bot import start_bot

    async with open_app() as app:
        await start_bot(app, require(app.settings.discord_token, "DISCORD_TOKEN"))


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="erbot",
        description="이터널 리턴 패치노트·전적 봇. 데이터는 PostgreSQL(GRAPH_DB_URL)에 저장합니다.")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("sync", help="게임 데이터와 패치노트 수집")
    p.add_argument("--full", action="store_true", help="이미 받은 글도 모두 다시 받기")
    p.add_argument("--max", type=int, default=None, help="확인할 글 수 상한")
    p.set_defaults(func=_sync)

    sub.add_parser("reparse", help="저장된 패치노트 다시 분류").set_defaults(func=_reparse)

    p = sub.add_parser("ask", help="에이전트에 질문")
    p.add_argument("question")
    p.set_defaults(func=_ask)

    p = sub.add_parser("history", help="변경 이력 바로 보기")
    p.add_argument("name")
    p.add_argument("--limit", type=int, default=5)
    p.set_defaults(func=_history)

    sub.add_parser("graph", help="지식그래프·임베딩 다시 만들기").set_defaults(func=_graph)

    p = sub.add_parser("eval", help="GraphRAG 평가")
    p.add_argument("--answers", action="store_true", help="LLM 답변까지 비교(토큰 비용 발생)")
    p.add_argument("--out", default="docs/EVAL_RESULTS.md", help="결과를 쓸 파일")
    p.set_defaults(func=_eval)

    sub.add_parser("stats", help="저장 현황 (DB 연결 확인용으로도 씁니다)").set_defaults(func=_stats)
    sub.add_parser("bot", help="디스코드 봇 실행").set_defaults(func=_bot)

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO if args.verbose or args.command == "bot" else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(args.func(args))


if __name__ == "__main__":
    main()
