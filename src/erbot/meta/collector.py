"""랭크(와 일반) 경기 수집기.

mode=NORMAL이면 일반 스쿼드, COBALT면 코발트 프로토콜(4인 2팀) 경기를 모읍니다.
둘 다 seasonId가 0이라 시즌 대신 '이번 시즌 시작 이후'로 거르고,
저장은 일반 게임 전용 스키마 연결(connect_normal)로 해서 랭크 표본과 섞이지 않습니다.
티어 경계는 랭크 수집만 갱신합니다.

ER Open API에는 '실험체 전체 승률' 같은 집계 API가 없어서, 경기를 표본으로 모아 직접 집계합니다.

흐름 (경기 1건에 호출 약 2번)
  1) 출발점 닉네임: 지난 실행에서 넓혀 둔 출발점(Frontier)을 먼저 쓰고, 다 떨어지면 상위 랭커에서 몇 명씩 뽑음
  2) 닉네임 -> 임시 userId -> 최근 경기 목록 한 쪽(10경기)에서 이번 시즌 랭크 스쿼드 경기 ID
  3) 경기 상세 1번 = 참가자 전원 기록 -> 필요한 칸만 저장
  4) 그 경기 참가자 몇 명을 다음 출발점으로 (상위 랭커에 치우치지 않도록 표본을 넓힘)

- 상위 랭커의 최근 경기는 이미 모아 둔 경우가 많아서, 매번 랭커 목록 전체를 훑으면 호출만 쓰고 새 경기를
  못 찾습니다. 그래서 출발점을 실행 사이에 이어 쓰고, 최근에 들른 사람은 한동안 다시 들르지 않습니다.
- 닉네임과 userId는 메모리에서만 쓰고 저장하지 않습니다(약관: 개인 식별 정보 비공개).
- 하루 수집량(기본 3,000경기)을 넘지 않습니다. 날짜는 한국 시간 기준.
- 429/403(API 한도)을 받아도 멈추지 않습니다. 5분 쉬고 같은 요청부터 다시 하며, 계속 막히면 쉬는 시간을
  두 배씩(최대 1시간) 늘립니다. 몇 번 쉬었는지는 mt_collect_log.rate_limits와 로그에 남깁니다.
- 같은 DB에서 수집기가 둘 이상 돌지 않도록 advisory lock을 잡습니다.
"""

import asyncio
import logging
import random
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from erbot.common.db import Database
from erbot.common.er_api import ErApiClient, ErApiError, ErApiNotFound, ErApiRateLimited
from erbot.gamedata.repository import GameData
from erbot.meta.tiers import save_cutoffs

log = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
NORMAL, RANKED, COBALT, SQUAD = 2, 3, 6, 3
TEAM_MODE = {NORMAL: SQUAD, RANKED: SQUAD, COBALT: 4}   # 코발트 프로토콜은 4인 2팀(matchingTeamMode 4)
COLLECT_LOCK = 20261125    # 모드마다 + mode
MODE_KO = {NORMAL: "일반", RANKED: "랭크", COBALT: "코발트"}
PATCH_HOUR_KST = 12        # 패치 당일 정오(점검 종료 무렵)부터 새 패치로 봅니다
EXPAND_PER_GAME = 3        # 경기 하나에서 다음 출발점으로 쓸 참가자 수
BACKOFF_FIRST = 300        # API 한도에 걸리면 처음 쉬는 시간(초)
BACKOFF_MAX = 3600
RANKER_BATCH = 20          # 출발점이 떨어졌을 때 상위 랭커에서 한 번에 꺼내 쓰는 수
FRONTIER_MAX = 5000        # 메모리에 들고 있는 출발점 최대 수
REVISIT_SECONDS = 6 * 3600 # 한 번 들른 사람은 이 시간 동안 다시 들르지 않음(새 경기가 쌓일 때까지)
_BASE_VERSION = re.compile(r"^\d+\.\d+(?:\.\d+)?")


@dataclass
class CollectReport:
    games: int = 0
    calls: int = 0
    skipped: int = 0
    rate_limits: int = 0   # API 한도에 걸려 쉬었다 이어 간 횟수
    status: str = "done"
    message: str = ""
    patches: set[str] = field(default_factory=set)
    mode: str = "랭크"

    def summary(self) -> str:
        text = f"메타 수집({self.mode}): 새 경기 {self.games}, API 호출 {self.calls}, 상태 {self.status}"
        if self.rate_limits:
            text += f", API 한도로 쉼 {self.rate_limits}번"
        return text + (f" ({self.message})" if self.message else "")


def parse_time(value: str) -> datetime:
    """'2026-11-22T15:46:16.016+0900' -> aware datetime."""
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%f%z")


class PatchCalendar:
    """경기 시각 -> 그때 적용 중이던 패치 버전(핫픽스는 본 버전으로 묶음: 13.0a -> 13.0)."""

    def __init__(self, db: Database) -> None:
        rows = db.execute("SELECT version, published_at FROM pn_patch WHERE version IS NOT NULL"
                          " AND published_at IS NOT NULL ORDER BY published_at, article_id").fetchall()
        self.points: list[tuple[datetime, str]] = []
        for r in rows:
            m = _BASE_VERSION.match(r["version"])
            if not m:
                continue
            start = datetime.fromisoformat(r["published_at"]).replace(hour=PATCH_HOUR_KST, tzinfo=KST)
            if not self.points or self.points[-1][1] != m.group(0):
                self.points.append((start, m.group(0)))

    def at(self, when: datetime) -> str:
        version = self.points[0][1] if self.points else "unknown"
        for start, v in self.points:
            if start <= when:
                version = v
            else:
                break
        return version


def player_row(game_id: int, slot: int, p: dict) -> tuple:
    def items(key: str) -> list[int]:
        raw = p.get(key) or {}
        out = []
        for s in range(5):
            v = raw.get(str(s))
            if isinstance(v, list):
                v = v[0] if v else 0
            out.append(int(v or 0))
        return out

    return (game_id, slot, p["characterNum"], p.get("bestWeapon") or 0, p["gameRank"], bool(p.get("victory")),
            p.get("mmrBefore"), p.get("mmrGain"), p.get("teamKill"), p.get("playerKill"),
            p.get("playerAssistant"), p.get("damageToPlayer"), p.get("traitFirstCore") or None,
            items("equipFirstItemForLog"), items("equipment"), *vision(p), *extra(p), *detail(p), sub_traits(p))


def sub_traits(p: dict) -> list[int]:
    """부특성 [첫 번째 묶음 2개, 두 번째 묶음 2개], 빈 칸은 0. 기록에 부특성이 없으면 빈 배열."""
    first, second = p.get("traitFirstSub") or [], p.get("traitSecondSub") or []
    if not first and not second:
        return []

    def two(codes: list) -> list[int]:
        out = [int(c or 0) for c in codes[:2]]
        return out + [0] * (2 - len(out))

    return two(first) + two(second)


def vision(p: dict) -> tuple[int | None, int, int | None]:
    """(시야 점수, 설치한 카메라 수, 게임에 있던 초)."""
    cameras = (p.get("addTelephotoCamera") or 0) + (p.get("addSurveillanceCamera") or 0)
    return p.get("viewContribution"), cameras, p.get("playTime") or p.get("duration")


# 스킬 그룹 코드 1CCCS00의 S: 1 패시브, 2 Q, 3 W, 4 E, 5 R. 3으로 시작하는 코드는 무기 스킬(D)
SKILL_SLOT = {"1": "P", "2": "Q", "3": "W", "4": "E", "5": "R"}


def skill_order(p: dict) -> str | None:
    """레벨업 순서대로 찍은 칸. {'1': 1090400, '2': 1090200, ...} -> 'EQ...'."""
    raw = p.get("skillOrderInfo")
    if not raw:
        return None
    out = []
    for _, code in sorted(raw.items(), key=lambda kv: int(kv[0])):
        text = str(code)
        if text.startswith("3"):
            out.append("D")
        elif len(text) == 7 and text.startswith("1"):
            out.append(SKILL_SLOT.get(text[4], "?"))
    return "".join(out) or None


def extra(p: dict) -> tuple[int | None, int | None, int | None, str | None]:
    """(데스, 야생동물 처치, 받은 피해, 스킬 순서)."""
    return p.get("playerDeaths"), p.get("monsterKill"), p.get("damageFromPlayer"), skill_order(p)


DETAIL_COLUMNS = ("credit_5m", "credit_8m", "credit_12m", "tk_8m", "tk_12m", "credit_revive", "early_deaths",
                  "grade_sum", "credit_gain", "credit_animal", "rp_in_game", "entry_cost",
                  "cc_time", "team_heal", "shield_absorb")


def _first_minutes(values, minutes: int) -> int:
    return int(sum((values or [])[:minutes]))


def _tk_at(values, minute: int) -> int:
    """분 단위 누적 팀 킬. 탈락한 뒤는 0으로 채워져 있어 그때까지의 최댓값을 씁니다."""
    return int(max((values or [0])[:minute], default=0))


def early_deaths(p: dict) -> int:
    """자동 부활 구간(약 8분까지)의 데스 추정. 그 뒤의 데스는 크레딧·키트로 부활했거나 탈락으로 이어진 마지막 데스뿐이라
    전체 데스에서 그 둘을 뺍니다. 1등 팀과 탈출 성공은 마지막 데스가 없다고 봅니다."""
    final = 0 if p.get("gameRank") == 1 or p.get("escapeState") == 3 else 1
    revived = (p.get("creditRevivalCount") or 0) + (p.get("resurrectionKitUsageCount") or 0)
    return max(0, (p.get("playerDeaths") or 0) - revived - final)


def detail(p: dict) -> tuple:
    """플레이 진단용 값(DETAIL_COLUMNS 순서). 분 단위 크레딧·팀 킬 기록이 없는 옛 응답이면 전부 None."""
    credits = p.get("totalVFCredits")
    if credits is None:
        return (None,) * len(DETAIL_COLUMNS)
    grades = p.get("equipmentGrade") or {}
    return (_first_minutes(credits, 5), _first_minutes(credits, 8), _first_minutes(credits, 12),
            _tk_at(p.get("totalTKPerMin"), 8), _tk_at(p.get("totalTKPerMin"), 12),
            p.get("creditRevivalCount") or 0, early_deaths(p), sum(int(v or 0) for v in grades.values()),
            p.get("totalGainVFCredit"), (p.get("crGetAnimal") or 0) + (p.get("crGetMutant") or 0),
            p.get("mmrGainInGame"), p.get("mmrLossEntryCost"),
            p.get("ccTimeToPlayer") or 0, p.get("teamRecover") or 0, p.get("damageOffsetedByShield_Player") or 0)


def in_season(g: dict, mode: int, season_id: int, season_start: datetime | None) -> bool:
    """랭크는 seasonId로, 일반(seasonId 0)은 이번 시즌 시작 이후 경기인지로."""
    if mode == RANKED:
        return g.get("seasonId") == season_id
    if season_start is None or not g.get("startDtm"):
        return False
    try:
        return parse_time(g["startDtm"]) >= season_start
    except ValueError:
        return False


def valid_game(players: list[dict], season_id: int, mode: int = RANKED, season_start: datetime | None = None) -> bool:
    if len(players) < 6:
        return False
    first = players[0]
    return (first.get("matchingMode") == mode and first.get("matchingTeamMode") == TEAM_MODE.get(mode, SQUAD)
            and in_season(first, mode, season_id, season_start) and not any(p.get("botAdded") for p in players))


def _season_start(season) -> datetime | None:
    """gd_season.start_at('2026-11-19T...' 등) -> 한국 시간 aware datetime."""
    raw = str(season["start_at"] or "")
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=KST)


class Frontier:
    """다음에 들를 닉네임과 최근에 들른 닉네임. 봇 프로세스 메모리에만 있고 DB에는 남기지 않습니다."""

    def __init__(self, *, max_size: int = FRONTIER_MAX, revisit_seconds: float = REVISIT_SECONDS,
                 clock=time.monotonic) -> None:
        self.queue: deque[str] = deque(maxlen=max_size)
        self.visited: dict[str, float] = {}
        self.revisit_seconds = revisit_seconds
        self.clock = clock

    def __len__(self) -> int:
        return len(self.queue)

    def add(self, nicknames) -> None:
        self.queue.extend(n for n in nicknames if n)

    def recently_visited(self, nickname: str) -> bool:
        at = self.visited.get(nickname)
        return at is not None and self.clock() - at < self.revisit_seconds

    def mark(self, nickname: str) -> None:
        now = self.clock()
        self.visited[nickname] = now
        if len(self.visited) > 4 * FRONTIER_MAX:   # 오래된 방문 기록 정리
            self.visited = {n: t for n, t in self.visited.items() if now - t < self.revisit_seconds}

    def pop(self) -> str | None:
        while self.queue:
            nickname = self.queue.popleft()
            if not self.recently_visited(nickname):
                return nickname
        return None


class MetaCollector:
    def __init__(self, api: ErApiClient, db: Database, *, daily_games: int = 3000, pause: float = 0.1,
                 backoff_first: float = BACKOFF_FIRST, backoff_max: float = BACKOFF_MAX,
                 frontier: Frontier | None = None, mode: int = RANKED) -> None:
        self.api = api
        self.db = db
        self.mode = mode
        self.frontier = frontier if frontier is not None else Frontier()
        self.backoff_first = backoff_first
        self.backoff_max = backoff_max
        self.daily_games = daily_games
        self.pause = pause   # 호출 사이 추가 여유. /전적 같은 사용자 요청이 끼어들 틈을 남깁니다
        self._log_id: int | None = None
        self.max_calls: int | None = None

    def collected_today(self) -> int:
        start = datetime.now(KST).replace(hour=0, minute=0, second=0, microsecond=0)
        return self.db.execute("SELECT count(*) FROM mt_game WHERE collected_at >= %s", (start,)).fetchone()[0]

    def _known(self, game_ids: list[int]) -> set[int]:
        if not game_ids:
            return set()
        rows = self.db.execute("SELECT game_id FROM mt_game WHERE game_id = ANY(%s)", (game_ids,)).fetchall()
        return {r[0] for r in rows}

    async def _call(self, report: CollectReport, fn, *args):
        """API 한 번. 한도(429/403)에 걸리면 멈추지 않고 쉬었다가 같은 요청을 다시 합니다."""
        delay = self.backoff_first
        while True:
            report.calls += 1
            try:
                result = await fn(*args)
                break
            except ErApiRateLimited as exc:
                report.rate_limits += 1
                log.warning("메타 수집: API 한도(%s), %d초 쉬고 이어 감 (%d번째)", exc, delay, report.rate_limits)
                self._note(report)
                await asyncio.sleep(delay)
                delay = min(delay * 2, self.backoff_max)
        if self.pause:
            await asyncio.sleep(self.pause)
        return result

    def _note(self, report: CollectReport) -> None:
        if self._log_id is not None:
            self.db.execute("UPDATE mt_collect_log SET games = %s, calls = %s, rate_limits = %s WHERE id = %s",
                            (report.games, report.calls, report.rate_limits, self._log_id))

    def _save(self, game_id: int, players: list[dict], season_id: int, calendar: PatchCalendar) -> str:
        started = parse_time(players[0]["startDtm"])
        patch = calendar.at(started)
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO mt_game(game_id, season_id, patch, started_at, players) VALUES (%s, %s, %s, %s, %s)"
                " ON CONFLICT (game_id) DO NOTHING", (game_id, season_id, patch, started, len(players)))
            self.db.executemany(
                "INSERT INTO mt_player(game_id, slot, character, weapon, game_rank, victory, mmr_before, mmr_gain,"
                " team_kill, kills, assists, damage, core_trait, first_items, final_items, view_score, cameras,"
                " play_seconds, deaths, monster_kill, damage_taken, skill_order, " + ", ".join(DETAIL_COLUMNS)
                + ", sub_traits) VALUES (" + ", ".join(["%s"] * (23 + len(DETAIL_COLUMNS))) + ")"
                " ON CONFLICT DO NOTHING",
                [player_row(game_id, i, p) for i, p in enumerate(players)])
        return patch

    async def run(self, max_games: int, max_calls: int | None = None) -> CollectReport:
        """max_calls: 이번 실행에서 쓸 API 호출 상한(드문 모드가 순환을 오래 붙잡지 않게)."""
        self.max_calls = max_calls
        report = CollectReport(mode=MODE_KO.get(self.mode, str(self.mode)))
        if self.daily_games - self.collected_today() <= 0:   # 한도를 채웠으면 실행 기록도 남기지 않음
            report.status, report.message = "budget", f"오늘 수집량 {self.daily_games}경기를 채움"
            return report
        lock = self.db.execute("SELECT pg_try_advisory_lock(%s)", (COLLECT_LOCK + self.mode,)).fetchone()[0]
        if not lock:
            report.status, report.message = "skipped", "다른 수집기가 돌고 있음"
            return report
        log_id = self._log_id = self.db.execute("INSERT INTO mt_collect_log DEFAULT VALUES RETURNING id").fetchone()[0]
        try:
            await self._run(report, max_games)
        except Exception as exc:  # 네트워크 등: 다음 실행에서 이어 감
            report.status, report.message = "error", f"{exc.__class__.__name__}: {exc}"
            log.exception("메타 수집 실패")
        finally:
            self.db.execute(
                "UPDATE mt_collect_log SET finished_at = now(), games = %s, calls = %s, rate_limits = %s, status = %s,"
                " message = %s WHERE id = %s",
                (report.games, report.calls, report.rate_limits, report.status, report.message[:500], log_id))
            self._log_id = None
            self.db.execute("SELECT pg_advisory_unlock(%s)", (COLLECT_LOCK + self.mode,))
        return report

    async def _rankers(self, report: CollectReport, season_id: int) -> list[str]:
        """상위 랭커 목록을 받아 데미갓·이터니티 경계 RP를 갱신하고, 아직 안 들른 닉네임을 섞어 돌려줍니다."""
        top = await self._call(report, self.api.top_rankers, season_id)
        if self.mode == RANKED:
            save_cutoffs(self.db, season_id, top)
        names = [r.get("nickname") for r in top]
        names = [n for n in names if n and not self.frontier.recently_visited(n)]
        random.shuffle(names)
        return names

    def _cutoffs_stale(self, season_id: int) -> bool:
        if self.mode != RANKED:   # 일반 수집은 출발점이 떨어졌을 때만 랭커 목록을 받음
            return False
        row = self.db.execute("SELECT min(updated_at) > now() - interval '50 minutes' FROM mt_tier_cutoff"
                              " WHERE season_id = %s", (season_id,)).fetchone()
        return not row[0]

    async def _run(self, report: CollectReport, max_games: int) -> None:
        remaining = min(max_games, self.daily_games - self.collected_today())
        if remaining <= 0:
            report.status = "budget"
            report.message = f"오늘 수집량 {self.daily_games}경기를 채움"
            return
        season = GameData(self.db).current_season()
        if season is None:
            raise ErApiError("현재 시즌을 모릅니다(게임 데이터 동기화 필요)")
        season_id = season["season_id"]
        season_start = _season_start(season)
        calendar = PatchCalendar(self.db)

        frontier = self.frontier
        # 출발점이 떨어졌을 때만 받아 옴. 티어 경계는 매 실행(1시간마다) 새로 받음(호출 1번)
        rankers: list[str] | None = await self._rankers(report, season_id) if self._cutoffs_stale(season_id) else None
        queue: deque[int] = deque()

        while report.games < remaining:
            if self.max_calls is not None and report.calls >= self.max_calls:
                report.message = f"이번 실행의 호출 상한({self.max_calls}번)에 닿음"
                break
            if not queue:
                nickname = frontier.pop()
                if nickname is None:
                    if rankers is None:
                        rankers = await self._rankers(report, season_id)
                    if not rankers:
                        report.message = "더 넓힐 출발점이 없음"
                        break
                    frontier.add(rankers[:RANKER_BATCH])
                    del rankers[:RANKER_BATCH]
                    continue
                frontier.mark(nickname)
                try:
                    uid = await self._call(report, self.api.user_id, nickname)
                    games, _ = await self._call(report, self.api.user_games, uid)
                except ErApiNotFound:
                    continue   # 그사이 닉네임이 바뀜
                ids = [g["gameId"] for g in games if g.get("matchingMode") == self.mode
                       and g.get("matchingTeamMode") == TEAM_MODE.get(self.mode, SQUAD)
                       and in_season(g, self.mode, season_id, season_start)]
                known = self._known(ids)
                queue.extend(i for i in ids if i not in known)
                continue
            game_id = queue.popleft()
            if self._known([game_id]):
                continue
            players = await self._call(report, self.api.game, game_id)
            if not valid_game(players, season_id, self.mode, season_start):
                report.skipped += 1
                continue
            report.patches.add(self._save(game_id, players, season_id, calendar))
            report.games += 1
            # 참가자 몇 명을 다음 출발점으로 (닉네임은 메모리에서만)
            others = [p.get("nickname") for p in players if p.get("nickname")]
            random.shuffle(others)
            frontier.add(others[:EXPAND_PER_GAME])
            if report.games % 50 == 0:
                log.info("메타 수집 진행: %d/%d경기, 호출 %d, 출발점 %d", report.games, remaining, report.calls,
                         len(frontier))
        if report.games >= remaining and self.collected_today() >= self.daily_games:
            report.status = "budget"
