"""이미 모은 경기에 나중에 추가한 값(시야 점수, 카메라, 게임에 있던 시간, 데스, 야생동물, 받은 피해,
스킬 순서, 플레이 진단용 값, 부특성)을 채웁니다. 최신 경기부터 채우므로 --max로 최근 N경기만 채울 수 있습니다.

경기 상세를 다시 받아야 해서 경기마다 API 호출 1번입니다(초당 10회 한도를 봇과 나눠 씀).
API 한도에 걸리면 멈추지 않고 기다렸다가 이어 갑니다. 기다린 횟수는 결과에 남깁니다.
참가자 순서가 처음 받을 때와 달라도 되도록 (실험체, 순위, 딜량)으로 같은 사람을 찾습니다.
"""

import asyncio
import logging
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.common.er_api import ErApiClient, ErApiError, ErApiNotFound, ErApiRateLimited
from erbot.meta.collector import DETAIL_COLUMNS, detail, extra, sub_traits, vision

log = logging.getLogger(__name__)
UNAVAILABLE = -1   # 경기를 다시 받지 못해 채울 수 없음(다시 시도하지 않음)
NO_SKILLS = "-"


@dataclass
class BackfillReport:
    games: int = 0
    players: int = 0
    calls: int = 0
    rate_limits: int = 0
    missing: int = 0

    def __str__(self) -> str:
        return (f"채운 경기 {self.games}, 참가자 {self.players}, API 호출 {self.calls},"
                f" 한도 대기 {self.rate_limits}, 받지 못한 경기 {self.missing}")


def _match(stored: list, players: list[dict]) -> dict[int, dict]:
    """저장된 slot -> API 참가자."""
    out: dict[int, dict] = {}
    used: set[int] = set()
    for r in stored:
        key = (r["character"], r["game_rank"], r["damage"])
        for i, p in enumerate(players):
            if i not in used and (p.get("characterNum"), p.get("gameRank"), p.get("damageToPlayer")) == key:
                out[r["slot"]] = p
                used.add(i)
                break
        else:
            i = r["slot"]
            if i < len(players) and i not in used and players[i].get("characterNum") == r["character"]:
                out[r["slot"]] = players[i]
                used.add(i)
    return out


async def backfill_details(api: ErApiClient, db: Database, max_games: int | None = None, *,
                          backoff_first: float = 60, backoff_max: float = 900) -> BackfillReport:
    report = BackfillReport()
    ids = [r[0] for r in db.execute(
        "SELECT DISTINCT game_id FROM mt_player WHERE view_score IS NULL OR skill_order IS NULL OR credit_8m IS NULL"
        " OR sub_traits IS NULL"
        " ORDER BY game_id DESC"
        + (" LIMIT %s" if max_games else ""), (max_games,) if max_games else None).fetchall()]
    log.info("시야 채우기: 대상 %d경기", len(ids))
    for n, game_id in enumerate(ids, 1):
        wait = backoff_first
        while True:
            try:
                report.calls += 1
                players = await api.game(game_id)
                break
            except ErApiRateLimited:
                report.rate_limits += 1
                log.warning("API 한도에 걸림. %d초 쉬고 이어 감(누적 %d번)", wait, report.rate_limits)
                await asyncio.sleep(wait)
                wait = min(wait * 2, backoff_max)
            except ErApiNotFound:
                players = []
                break
            except ErApiError:
                log.exception("경기 %d 받기 실패(다음 실행 때 다시 시도)", game_id)
                players = None
                break
        if players is None:
            continue
        stored = db.execute("SELECT slot, character, game_rank, damage FROM mt_player WHERE game_id = %s",
                            (game_id,)).fetchall()
        found = _match(stored, players) if players else {}
        rows = []
        for r in stored:
            p = found.get(r["slot"])
            view, cameras, seconds = vision(p) if p else (None, None, None)
            deaths, monsters, taken, skills = extra(p) if p else (None, None, None, None)
            more = list(detail(p)) if p else [None] * len(DETAIL_COLUMNS)
            if more[1] is None:
                more[1] = UNAVAILABLE   # credit_8m = -1: 다시 받지 못함(다시 시도하지 않음)
            rows.append((UNAVAILABLE if view is None else view, cameras, seconds, deaths, monsters, taken,
                         skills or NO_SKILLS, *more, sub_traits(p) if p else [], game_id, r["slot"]))
        db.executemany("UPDATE mt_player SET view_score = %s, cameras = %s, play_seconds = %s, deaths = %s,"
                       " monster_kill = %s, damage_taken = %s, skill_order = %s, "
                       + ", ".join(f"{c} = %s" for c in DETAIL_COLUMNS)
                       + ", sub_traits = %s WHERE game_id = %s AND slot = %s", rows)
        if found:
            report.games += 1
            report.players += len(found)
        else:
            report.missing += 1
        if n % 200 == 0:
            log.info("시야 채우기 진행: %d/%d경기 (%s)", n, len(ids), report)
    return report


backfill_vision = backfill_details   # 예전 이름
