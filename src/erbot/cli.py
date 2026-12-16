"""명령줄 진입점. 모든 명령이 PostgreSQL(GRAPH_DB_URL)에 접속합니다. 테이블은 처음 접속할 때 만들어집니다.

  erbot sync [--full] [--max N]     게임 데이터 + 패치노트 수집
  erbot reparse                      저장된 패치노트 다시 분류
  erbot ask "질문"                   디스코드 없이 에이전트에 질문
  erbot history 미르카               변경 이력 바로 보기 (LLM 없음)
  erbot graph                        지식그래프·임베딩 다시 만들기 (PostgreSQL+AGE+pgvector)
  erbot eval [--answers]             GraphRAG 평가 (검색 방식 비교, 답변 비교)
  erbot eval-routing [--stage-only]  닉네임·게임 이름 판별과 도구 고르기 평가 (eval/routing.json)
  erbot eval-base                    게임 기본 지식 평가 (eval/base_knowledge.json)
  erbot collect [--games N]          메타 통계용 랭크 경기 수집 (하루 한도 안에서)
  erbot meta-status                  메타 수집 현황
  erbot meta-rebuild                 남아 있는 경기로 통계 요약표 다시 만들기(RP 구간 단위를 바꾼 뒤 등)
  erbot meta-backfill [--max N]      이미 모은 경기에 시야·스킬 순서 등 채우기(경기당 API 1번)
  erbot stats                        저장 현황
  erbot usage [--days N] [--recent N] 봇 사용 기록(누가, 어디서, 무엇을)
  erbot announce "글" [--channel ID] [--dry-run]  봇을 쓰는 채널에 공지(배포 전·후 알림)
  erbot bot                          디스코드 봇 실행
"""

import argparse
import asyncio
import logging

from erbot.app import open_app
from erbot.config import require
from erbot.meta.collector import KST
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


async def _eval_rag(args: argparse.Namespace) -> None:
    from erbot.evaluation import rag_vs_graph, retrieval_eval

    if args.rejudge:
        await rag_vs_graph.rejudge(args.rejudge, args.answers_out, args.categories)
        return
    if args.only != "answers":
        await asyncio.to_thread(retrieval_eval.main, args.retrieval_out)
    if args.only != "retrieval":
        if args.limit:
            items = rag_vs_graph.load_items()[: args.limit]
            answers = await rag_vs_graph.run_answers(items, args.systems or list(rag_vs_graph.SYSTEMS))
            print([(a.system, a.qid, a.verdict, a.reason[:80]) for a in answers])
        else:
            await rag_vs_graph.main(args.answers_out, args.systems)


async def _eval(args: argparse.Namespace) -> None:
    from erbot.evaluation.runner import run_evaluation

    await run_evaluation(answers=args.answers, out=args.out)


async def _eval_routing(args: argparse.Namespace) -> None:
    from erbot.evaluation import routing_eval

    await routing_eval.main(args.stage_only, args.out, args.only)


async def _eval_base(args: argparse.Namespace) -> None:
    from erbot.evaluation.base_eval import run_base_eval

    async with open_app() as app:
        result = await run_base_eval(app.agent, args.out)
    s = result["summary"]
    print(f"통과 {s['passed']}/{s['total']} · 평균 {s['avg_seconds']}초 · 입력 {s['avg_prompt_tokens']:,}토큰 ·"
          f" 도구 {s['avg_tool_calls']}번")
    for row in result["rows"]:
        if row["problems"]:
            print(f"틀림 {row['id']} {row['question']} -> {'; '.join(row['problems'])}")
    print(f"자세한 결과: {args.out}")


async def _collect(args: argparse.Namespace) -> None:
    from erbot.meta.service import collect_once

    async with open_app(with_agent=False) as app:
        if app.api is None:
            raise SystemExit("ER_API_KEY가 필요합니다.")
        s = app.settings
        if args.mode in ("normal", "cobalt"):
            from erbot.common.db import COBALT_SCHEMA, NORMAL_SCHEMA, connect_normal
            from erbot.meta.collector import COBALT, NORMAL

            normal = args.mode == "normal"
            db = connect_normal(s.graph_db_url, schema=NORMAL_SCHEMA if normal else COBALT_SCHEMA)
            report = await collect_once(app.api, db, max_games=args.games,
                                        daily_games=s.meta_normal_daily_games if normal else s.meta_cobalt_daily_games,
                                        keep_patches=s.meta_keep_patches, mode=NORMAL if normal else COBALT)
        else:
            report = await collect_once(app.api, app.conn, max_games=args.games, daily_games=s.meta_daily_games,
                                        keep_patches=s.meta_keep_patches)
        print(report.summary())


async def _meta_status(_: argparse.Namespace) -> None:
    async with open_app(with_agent=False) as app:
        db = app.conn
        games = db.execute("SELECT patch, count(*) FROM mt_game GROUP BY patch ORDER BY patch").fetchall()
        print("경기 단위 기록:", ", ".join(f"{r[0]} {r[1]:,}경기" for r in games) or "없음")
        size = db.execute("SELECT pg_size_pretty(sum(pg_total_relation_size(c.oid))) FROM pg_class c"
                          " JOIN pg_namespace n ON n.oid = c.relnamespace"
                          " WHERE n.nspname = current_schema() AND c.relname LIKE 'mt\\_%' AND c.relkind = 'r'"
                          ).fetchone()[0]
        print("메타 테이블 용량:", size)
        print("최근 수집(한국 시간):")
        for r in db.execute("SELECT started_at, finished_at, games, calls, rate_limits, status, message"
                            " FROM mt_collect_log ORDER BY id DESC LIMIT 8").fetchall():
            start = r[0].astimezone(KST)
            took = f" {(r[1] - r[0]).total_seconds() / 60:.0f}분" if r[1] else ""
            per = f" (경기당 {r[3] / r[2]:.1f})" if r[2] else ""
            print(f"- {start:%m-%d %H:%M}{took} {r[5]} 경기 {r[2]} 호출 {r[3]}{per} 한도대기 {r[4]} {r[6]}")


async def _meta_rebuild(_: argparse.Namespace) -> None:
    from erbot.meta.rollup import refresh_summaries

    async with open_app(with_agent=False) as app:
        print(f"요약표를 다시 만든 패치 수: {refresh_summaries(app.conn, force_factors=True)}")


async def _usage(args: argparse.Namespace) -> None:
    from erbot.discord_bot.usage import report

    async with open_app(with_agent=False) as app:
        print(report(app.conn, days=args.days, recent=args.recent, tz=KST))


async def _feedback(args: argparse.Namespace) -> None:
    from erbot.discord_bot.feedback import report

    async with open_app(with_agent=False) as app:
        print(report(app.conn, limit=args.limit, tz=KST))


async def _meta_backfill(args: argparse.Namespace) -> None:
    from erbot.meta.backfill import backfill_details

    async with open_app(with_agent=False) as app:
        if app.api is None:
            raise SystemExit("ER_API_KEY 환경변수가 필요합니다.")
        print(await backfill_details(app.api, app.conn, args.max))


async def _announce(args: argparse.Namespace) -> None:
    from erbot.config import get_settings
    from erbot.discord_bot.announce import busiest_channels, send, with_version

    async with open_app(with_agent=False) as app:
        targets = [(c, "(지정)", 0) for c in args.channel] or busiest_channels(app.conn, args.days, args.min_uses)
    for cid, guild, n in targets:
        print(f"대상: {guild} 채널 {cid} (최근 사용 {n}건)")
    if args.dry_run or not targets:
        print("보내지 않음(--dry-run)" if targets else "보낼 채널이 없음")
        return
    text = args.text if args.no_version else with_version(args.text)
    for line in await send(require(get_settings().discord_token, "DISCORD_TOKEN"), [t[0] for t in targets], text):
        print(line)


async def _icons_index(_: argparse.Namespace) -> None:
    import zlib

    from erbot.gamedata.repository import GameData
    from erbot.records.icons import asset_dir, write_index

    async with open_app(with_agent=False) as app:
        if app.api is None:
            raise SystemExit("ER_API_KEY 환경변수가 필요합니다.")
        english = await app.api.l10n("English")
        rows = app.conn.execute("SELECT raw_html FROM pn_patch WHERE raw_html IS NOT NULL"
                                " ORDER BY published_at DESC, article_id DESC").fetchall()
        htmls = [zlib.decompress(bytes(r[0])).decode("utf-8") for r in rows]
        korean = GameData(app.conn).item_names
    root = asset_dir()
    # 팬키트에 없는 새 장비는 패치노트 그림을 받아 채움(인터넷 연결 필요)
    print(f"{root}: {await asyncio.to_thread(write_index, root, english, htmls, korean)}")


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

    p = sub.add_parser("eval-rag", help="일반 RAG vs GraphRAG 평가(검색 단계 + 답변, docs/GRAPHRAG_EVAL.md)")
    p.add_argument("--retrieval-out", default="eval/results/retrieval.json")
    p.add_argument("--answers-out", default="eval/results/answers.json")
    p.add_argument("--only", choices=("retrieval", "answers"), help="한쪽만 돌림")
    p.add_argument("--systems", nargs="*", help="답변 비교 시스템(기본: 전부)")
    p.add_argument("--limit", type=int, help="답변 문항 수 제한(시험 실행용)")
    p.add_argument("--rejudge", metavar="ANSWERS_JSON", help="저장된 답을 채점만 다시 해서 --answers-out에 저장")
    p.add_argument("--categories", nargs="*", help="--rejudge 때 이 유형만")
    p.set_defaults(func=_eval_rag)

    p = sub.add_parser("eval", help="GraphRAG 평가")
    p.add_argument("--answers", action="store_true", help="LLM 답변까지 비교(토큰 비용 발생)")
    p.add_argument("--out", default="docs/EVAL_RESULTS.md", help="결과를 쓸 파일")
    p.set_defaults(func=_eval)

    p = sub.add_parser("eval-routing", help="닉네임·게임 이름 판별과 도구 고르기 평가(eval/routing.json)")
    p.add_argument("--stage-only", action="store_true", help="이름 확인 단계만(에이전트와 실제 전적 조회 없이)")
    p.add_argument("--out", default="eval/results/routing.json", help="문항별 결과를 쓸 파일")
    p.add_argument("--only", nargs="*", help="이 id의 문항만")
    p.set_defaults(func=_eval_routing)

    p = sub.add_parser("eval-base", help="게임 기본 지식 평가(eval/base_knowledge.json)")
    p.add_argument("--out", default="eval/results/base_knowledge.json", help="문항별 결과를 쓸 파일")
    p.set_defaults(func=_eval_base)

    p = sub.add_parser("collect", help="메타 통계용 경기 수집(하루 한도 안에서)")
    p.add_argument("--games", type=int, default=3000, help="이번에 모을 최대 경기 수")
    p.add_argument("--mode", choices=("ranked", "normal", "cobalt"), default="ranked",
                   help="랭크(기본), 일반 게임, 코발트 프로토콜")
    p.set_defaults(func=_collect)
    sub.add_parser("meta-status", help="메타 수집 현황(경기 수, 용량, 최근 실행·API 한도 대기)").set_defaults(
        func=_meta_status)
    sub.add_parser("meta-rebuild", help="경기 단위 기록으로 통계 요약표 다시 만들기").set_defaults(func=_meta_rebuild)

    p = sub.add_parser("meta-backfill", help="이미 모은 경기에 시야·스킬 순서 등 채우기(경기당 API 1번)")
    p.add_argument("--max", type=int, default=None, help="최대 몇 경기(기본: 전부)")
    p.set_defaults(func=_meta_backfill)

    sub.add_parser("stats", help="저장 현황 (DB 연결 확인용으로도 씁니다)").set_defaults(func=_stats)
    p = sub.add_parser("usage", help="봇 사용 기록(누가, 어디서, 무엇을 물었는지)")
    p.add_argument("--days", type=int, default=7, help="최근 며칠(기본 7)")
    p.add_argument("--recent", type=int, default=20, help="최근 기록 몇 건을 함께 볼지(기본 20)")
    p.set_defaults(func=_usage)
    p = sub.add_parser("feedback", help="/개선사항으로 받은 글 보기")
    p.add_argument("--limit", type=int, default=30, help="최근 몇 건(기본 30)")
    p.set_defaults(func=_feedback)
    p = sub.add_parser("announce", help="봇을 쓰는 채널에 공지 보내기(배포 전·후 알림)")
    p.add_argument("text")
    p.add_argument("--channel", type=int, action="append", default=[], help="보낼 채널 ID(여러 번 가능)")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--min-uses", type=int, default=5, help="이보다 적게 쓴 서버는 뺌")
    p.add_argument("--dry-run", action="store_true", help="대상만 보여 주고 보내지 않음")
    p.add_argument("--no-version", action="store_true", help="공지 첫 줄에 버전(에리봇 vX.Y)을 붙이지 않음")
    p.set_defaults(func=_announce)
    sub.add_parser("icons-index", help="팬키트 이미지와 게임 코드 짝 다시 맞추기(자산 폴더의 index.json)").set_defaults(
        func=_icons_index)
    sub.add_parser("bot", help="디스코드 봇 실행").set_defaults(func=_bot)

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO if args.verbose or args.command == "bot" else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(args.func(args))


if __name__ == "__main__":
    main()
