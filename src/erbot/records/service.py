"""전적 조회 서비스.

API 호출: 닉네임 -> userId(캐시 30분) 1회, 시즌 통계 1회, 최근 경기 10개당 1회.
최근 20게임 리포트는 4회(약 4.5초)입니다.

게임 점검 중에는 ER API가 있는 닉네임에도 '없음'(code 404)을 돌려줍니다. 그래서 닉네임을 못 찾으면
최근에 조회에 성공한 닉네임(gd_meta의 records_canary)으로 한 번 더 확인하고, 그것도 없다고 나오면
'닉네임 없음' 대신 RecordsUnavailable(점검 중이거나 전적 서버 이상)을 냅니다.
"""

import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from erbot.common.db import Database
from erbot.common.er_api import ErApiClient, ErApiError, ErApiNotFound
from erbot.gamedata.constants import MATCHING_MODE_KO
from erbot.gamedata.entities import describe_name
from erbot.gamedata.repository import GameData
from erbot.meta.tiers import cutoffs, tier_of

USER_ID_TTL = 30 * 60
KST = timezone(timedelta(hours=9))
SQUAD = 3
RANKED = 3
MODE_CODE = {"랭크": 3, "일반": 2, "코발트": 6}   # 모드별 최근 경기 도구가 쓰는 matchingMode
MODE_PAGES = 8   # 모드별 최근 경기를 찾을 때 훑는 최대 쪽 수(한 쪽 10판, API 1번)
MODE_MAX_GAMES = 100
EQUIPMENT_SLOTS = ("0", "1", "2", "3", "4")  # 무기, 옷, 머리, 팔, 다리
SLOT_KO = dict(zip(EQUIPMENT_SLOTS, ("무기", "옷", "머리", "팔", "다리"), strict=True))


class PlayerNotFound(LookupError):
    pass


# API가 응답하지 않을 때(오류·시간 초과, 또는 있는 닉네임도 없다고 할 때) MCP 도구가 돌려주는 안내
API_DOWN = ("지금 이터널 리턴 API가 응답하지 않아 전적 정보를 받아올 수 없습니다(게임 점검 중일 수 있음)."
            " '닉네임을 찾을 수 없다'거나 철자를 확인해 달라고 하지 말고,"
            " 현재 정보를 받아올 수 없으니 잠시 뒤 다시 시도해 달라고 안내하세요.")


class RecordsUnavailable(ErApiError):
    """있는 닉네임도 없다고 나옴: API가 제대로 응답하지 않는 상태(점검 등)."""

    def __init__(self) -> None:
        super().__init__(API_DOWN)


CANARY_KEY = "records_canary"


def not_found_text(db: Database, nickname: str) -> str:
    """닉네임을 못 찾았을 때 도구가 돌려주는 안내. 그 말이 게임 사전의 말이면(실험체·장비·용어) 무엇인지도 알려,
    이름 확인(agent/names.py)을 거치지 못한 질문에서도 사람 질문과 게임 질문이 갈리게 합니다."""
    what = describe_name(db, nickname)
    if what is None:
        return f"'{nickname}' 닉네임을 찾지 못했습니다. 게임 안 표기와 똑같은지 확인해 달라고 안내하세요."
    return (f"'{nickname}' 닉네임의 플레이어는 없습니다. {what}. 그 이름의 통계·패치를 물은 것이면 통계·패치 도구로"
            " 답하고, 플레이어를 물은 것이면 그런 닉네임이 없다고 안내하세요.")


@dataclass
class CharacterRecord:
    name: str
    games: int
    wins: int
    top3: int
    avg_rank: float


@dataclass
class PlayerSummary:
    """현재 시즌 랭크 스쿼드 통계(API가 집계한 값)."""

    nickname: str
    season_id: int
    season_label: str
    ranked_games: int
    wins: int
    win_rate: float          # 0~1
    top3_rate: float         # 0~1
    avg_rank: float
    avg_kills: float
    avg_assists: float
    mmr: int | None = None
    rank: int | None = None
    rank_percent: float | None = None
    tier: str | None = None
    characters: list[CharacterRecord] = field(default_factory=list)


@dataclass
class MatchRecord:
    game_id: int
    started_at: datetime | None
    mode: str
    ranked: bool
    character: str
    weapon: str
    level: int
    rank: int
    victory: bool
    team_kills: int
    kills: int
    assists: int
    deaths: int
    damage: int
    mmr_gain: int | None
    mmr_after: int | None
    play_seconds: int
    core_trait: str | None
    items: list[str]
    season_id: int | None = None
    first_items: dict[str, str] = field(default_factory=dict)   # 칸 -> 처음 낀 에픽 이상 장비
    character_code: int | None = None
    weapon_code: int | None = None
    mmr_before: int | None = None
    view_score: int | None = None       # 시야 점수
    monster_kill: int | None = None     # 야생동물 처치
    damage_taken: int | None = None     # 플레이어에게 받은 피해
    item_codes: list[int] = field(default_factory=list)          # 최종 장비 코드(무기, 옷, 머리, 팔, 다리 순)
    item_grades: list[str | None] = field(default_factory=list)  # items와 같은 순서의 등급(Mythic, Legend ...)
    core_trait_code: int | None = None
    core_trait_group: str | None = None                          # 파괴/저항/지원/혼돈
    sub_trait_codes: list[int] = field(default_factory=list)     # 보조 특성(첫 계열 2개, 둘째 계열 2개)
    matching_mode: int | None = None                             # 2 일반, 3 랭크, 6 코발트 ...
    raw: dict | None = field(default=None, repr=False, compare=False)   # API 경기 기록 원본(플레이 진단용)

    @property
    def played_at(self) -> str:
        return self.started_at.strftime("%m/%d %H:%M") if self.started_at else "-"

    @property
    def minutes(self) -> int:
        return round(self.play_seconds / 60)


@dataclass
class CharacterUsage:
    name: str
    games: int
    wins: int
    top3: int
    avg_rank: float
    rp_change: int
    avg_damage: float


@dataclass
class RecentSummary:
    """최근 N게임을 직접 집계한 값."""

    games: int
    wins: int
    top3: int
    avg_rank: float
    avg_team_kills: float
    avg_kills: float
    avg_assists: float
    avg_damage: float
    rp_change: int
    ranks: list[int]
    characters: list[CharacterUsage]


@dataclass
class PlayerReport:
    nickname: str
    season: PlayerSummary
    matches: list[MatchRecord]
    recent: RecentSummary                      # 최근 N게임 전체(카드·임베드용)
    season_recent: RecentSummary | None = None  # 그중 이번 시즌 경기만(LLM 도구 결과용)
    mode: str = "전체"                          # 모드별 최근 경기면 '랭크'·'일반'·'코발트'
    scanned: int = 0                            # 모드별로 찾으며 훑은 최근 경기 수
    complete: bool = False                      # 모드별: 이번 시즌 그 모드 경기를 끝까지 다 모았는지(더 없음)


def summarize(matches: list[MatchRecord]) -> RecentSummary:
    n = len(matches) or 1
    by_char: dict[str, list[MatchRecord]] = defaultdict(list)
    for m in matches:
        by_char[m.character].append(m)
    characters = [
        CharacterUsage(
            name=name, games=len(ms), wins=sum(m.victory for m in ms), top3=sum(m.rank <= 3 for m in ms),
            avg_rank=sum(m.rank for m in ms) / len(ms), rp_change=sum(m.mmr_gain or 0 for m in ms),
            avg_damage=sum(m.damage for m in ms) / len(ms),
        )
        for name, ms in by_char.items()
    ]
    characters.sort(key=lambda c: (-c.games, c.avg_rank))
    return RecentSummary(
        games=len(matches),
        wins=sum(m.victory for m in matches),
        top3=sum(m.rank <= 3 for m in matches),
        avg_rank=sum(m.rank for m in matches) / n,
        avg_team_kills=sum(m.team_kills for m in matches) / n,
        avg_kills=sum(m.kills for m in matches) / n,
        avg_assists=sum(m.assists for m in matches) / n,
        avg_damage=sum(m.damage for m in matches) / n,
        rp_change=sum(m.mmr_gain or 0 for m in matches if m.ranked),
        ranks=[m.rank for m in matches],
        characters=characters,
    )


def _season_of(g: dict, gd: GameData) -> int | None:
    """경기의 시즌. 일반·코발트는 seasonId가 0으로 오므로, 시작 시각이 이번 시즌 시작 이후면 이번 시즌으로 봅니다
    (이전이면 -1 = 지난 시즌)."""
    sid = g.get("seasonId")
    if sid:
        return sid
    season = gd.current_season()
    started = _parse_time(g.get("startDtm"))
    if season is None or started is None or not season["start_at"]:
        return None
    start = datetime.fromisoformat(str(season["start_at"]))
    if start.tzinfo is None:
        start = start.replace(tzinfo=KST)
    return season["season_id"] if started >= start else -1


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


class RecordsService:
    def __init__(self, api: ErApiClient, conn: Database) -> None:
        self.api = api
        self.conn = conn
        self._user_ids: dict[str, tuple[str, float]] = {}
        self._canary: str | None = None

    async def game_feedback(self, game_id: int, nickname: str | None, db_for=None) -> str:
        """경기 번호 하나로 피드백 근거(내 기록, 같은 판 비교, 같은 실험체 평균, 빌드 선택). API 호출 1번.
        db_for(모드 이름) -> 그 모드 표본 DB. 일반·코발트 판은 그 모드 표본과 비교합니다(없으면 비교 생략)."""
        from erbot.records.game_review import GameReview

        try:
            players = await self.api.game(game_id)
        except ErApiNotFound:
            players = []
        mode = {2: "일반", 6: "코발트"}.get(players[0].get("matchingMode")) if players else None
        db = db_for(mode) if mode and db_for else self.conn
        return GameReview(db).render(game_id, players, nickname)

    async def _user_id(self, nickname: str) -> str:
        key = nickname.strip()
        cached = self._user_ids.get(key)
        if cached and time.monotonic() - cached[1] < USER_ID_TTL:
            return cached[0]
        try:
            uid = await self.api.user_id(key)
        except ErApiNotFound as exc:
            if await self._lookup_broken(key):
                raise RecordsUnavailable() from exc
            raise PlayerNotFound(key) from exc
        self._user_ids[key] = (uid, time.monotonic())
        self._remember_canary(key)
        return uid

    def _remember_canary(self, nickname: str) -> None:
        if self._canary == nickname:
            return
        self._canary = nickname
        try:
            self.conn.execute("INSERT INTO gd_meta(key, value) VALUES (%s, %s)"
                              " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (CANARY_KEY, nickname))
        except Exception:   # 기록 실패는 조회에 영향 없음
            pass

    async def _lookup_broken(self, missing: str) -> bool:
        """최근에 찾았던 닉네임도 없다고 나오면 조회 자체가 막힌 것(점검 등)."""
        canary = self._canary
        if canary is None:
            try:
                row = self.conn.execute("SELECT value FROM gd_meta WHERE key = %s", (CANARY_KEY,)).fetchone()
                canary = row[0] if row else None
            except Exception:
                canary = None
        if not canary or canary == missing:
            return False
        try:
            await self.api.user_id(canary)
        except ErApiNotFound:
            return True
        except ErApiError:
            return False
        return False

    async def _season(self, gd: GameData) -> tuple[int, str]:
        row = gd.current_season()
        if row is None:  # 게임 데이터 동기화 전이면 API에서 바로 확인
            seasons = await self.api.data_table("Season")
            current = next(s for s in seasons if s.get("isCurrent") in (1, True))
            return current["seasonID"], f"현재 시즌 ({str(current.get('seasonStart', ''))[:10]} 시작)"
        return row["season_id"], f"현재 시즌 ({str(row['start_at'])[:10]} 시작)"

    async def summary(self, nickname: str) -> PlayerSummary:
        gd = GameData(self.conn)
        uid = await self._user_id(nickname)
        season_id, season_label = await self._season(gd)
        try:
            stats = await self.api.user_stats(uid, season_id)
        except ErApiNotFound:   # 이번 시즌 기록이 없는 계정
            stats = []
        squad = next((s for s in stats if s.get("matchingTeamMode") == SQUAD), stats[0] if stats else None)
        if not squad:
            return PlayerSummary(nickname, season_id, season_label, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0)
        characters = sorted(
            (CharacterRecord(gd.character_name(c.get("characterCode")), c.get("totalGames", 0),
                             c.get("wins", 0), c.get("top3", 0), float(c.get("averageRank") or 0))
             for c in squad.get("characterStats") or []),
            key=lambda c: -c.games,
        )
        return PlayerSummary(
            nickname=squad.get("nickname") or nickname,
            season_id=season_id,
            season_label=season_label,
            ranked_games=squad.get("totalGames", 0),
            wins=squad.get("totalWins", 0),
            win_rate=float(squad.get("top1") or 0),
            top3_rate=float(squad.get("top3") or 0),
            avg_rank=float(squad.get("averageRank") or 0),
            avg_kills=float(squad.get("averageKills") or 0),
            avg_assists=float(squad.get("averageAssistants") or 0),
            mmr=squad.get("mmr"),
            tier=tier_of(squad.get("mmr"), cutoffs(self.conn, season_id)),
            rank=squad.get("rank"),
            rank_percent=squad.get("rankPercent"),
            characters=characters[:5],
        )

    async def _games(self, uid: str, cursor: int | None) -> tuple[list[dict], int | None]:
        """최근 경기 한 쪽. 계정은 있는데 경기 기록이 없으면 API가 '없음'으로 답하므로 빈 목록으로 받습니다
        (그대로 두면 'API가 응답하지 않는다'는 안내가 나갔음)."""
        try:
            return await self.api.user_games(uid, cursor)
        except ErApiNotFound:
            return [], None

    async def recent_matches(self, nickname: str, count: int = 20) -> list[MatchRecord]:
        gd = GameData(self.conn)
        uid = await self._user_id(nickname)
        count = max(1, min(count, 20))
        games: list[dict] = []
        cursor = None
        while len(games) < count:
            page, cursor = await self._games(uid, cursor)
            games.extend(page)
            if not page or not cursor:
                break
        return [self._match(g, gd) for g in games[:count]]

    async def mode_report(self, nickname: str, mode: str = "랭크", count: int = 20,
                          max_pages: int = MODE_PAGES) -> PlayerReport:
        """한 모드(랭크·일반·코발트)의 이번 시즌 최근 경기 count판. 최근 경기 목록을 10판씩 넘기며 그 모드만 고릅니다
        (최대 max_pages쪽 = API max_pages번). 성향 분석도 이걸 써서, 다른 모드를 많이 한 사람도
        판수가 모자라지 않게 합니다."""
        code = MODE_CODE[mode]
        season = await self.summary(nickname)   # 시즌 번호·현재 RP(랭크 기록이 없어도 시즌 정보는 옴)
        gd = GameData(self.conn)
        uid = await self._user_id(nickname)
        count = max(1, min(count, MODE_MAX_GAMES))
        picked: list[MatchRecord] = []
        cursor, scanned, past_season = None, 0, False
        for _ in range(max_pages):
            page, cursor = await self._games(uid, cursor)
            scanned += len(page)
            for g in page:
                sid = _season_of(g, gd)
                if sid is not None and sid != season.season_id:
                    past_season = True     # 목록은 최신 순: 지난 시즌 경기가 나오면 그 뒤도 모두 지난 시즌
                    continue
                if g.get("matchingMode") == code:
                    picked.append(self._match(g, gd))
            if len(picked) >= count or past_season or not page or not cursor:
                break
        matches = picked[:count]
        # 이번 시즌 그 모드 경기를 다 모음(목록 끝 또는 지난 시즌까지 봄)
        complete = len(picked) < count and (past_season or not page or not cursor)
        recent = summarize(matches)
        return PlayerReport(season.nickname, season, matches, recent, recent if matches else None, mode, scanned,
                            complete)

    async def report(self, nickname: str, count: int = 20) -> PlayerReport:
        """dak.gg처럼 시즌 요약 + 최근 N게임 요약 + 경기 목록을 한 번에.
        최근 N게임은 시즌을 가리지 않으므로 경기마다 시즌을 표시하고, 요약은 이번 시즌 경기로만 냅니다."""
        season = await self.summary(nickname)
        matches = await self.recent_matches(nickname, count)
        this_season = [m for m in matches if m.season_id in (None, season.season_id)]
        return PlayerReport(season.nickname, season, matches, summarize(matches),
                            summarize(this_season) if this_season else None)

    @staticmethod
    def _match(g: dict, gd: GameData) -> MatchRecord:
        mode_code = g.get("matchingMode")
        equipment = g.get("equipment") or {}
        items = [gd.item_name(equipment[s]) for s in EQUIPMENT_SLOTS if equipment.get(s)]
        core = g.get("traitFirstCore")
        ranked = mode_code == RANKED
        first: dict[str, str] = {}
        for s, v in (g.get("equipFirstItemForLog") or {}).items():
            code = (v[0] if v else 0) if isinstance(v, list) else v
            if code and s in SLOT_KO:
                first[SLOT_KO[s]] = gd.item_name(code)
        return MatchRecord(
            raw=g,
            game_id=g.get("gameId", 0),
            started_at=_parse_time(g.get("startDtm")),
            mode=MATCHING_MODE_KO.get(mode_code, f"모드{mode_code}"),
            ranked=ranked,
            character=gd.character_name(g.get("characterNum")),
            weapon=gd.weapon_name(g.get("bestWeapon")),
            level=g.get("characterLevel", 0),
            rank=g.get("gameRank", 0),
            victory=bool(g.get("victory")),
            team_kills=g.get("teamKill", 0),
            kills=g.get("playerKill", 0),
            assists=g.get("playerAssistant", 0),
            deaths=g.get("playerDeaths", 0),
            damage=g.get("damageToPlayer", 0),
            mmr_gain=g.get("mmrGain") if ranked else None,
            mmr_after=g.get("mmrAfter") if ranked else None,
            play_seconds=g.get("playTime") or g.get("duration") or 0,
            core_trait=gd.trait_name(core) if core else None,
            items=items,
            season_id=_season_of(g, gd),
            first_items=first,
            character_code=g.get("characterNum"),
            weapon_code=g.get("bestWeapon"),
            mmr_before=g.get("mmrBefore") if ranked else None,
            view_score=g.get("viewContribution"),
            monster_kill=g.get("monsterKill"),
            damage_taken=g.get("damageFromPlayer"),
            item_codes=[int(equipment[s]) for s in EQUIPMENT_SLOTS if equipment.get(s)],
            item_grades=[gd.item_grade(int(equipment[s])) for s in EQUIPMENT_SLOTS if equipment.get(s)],
            core_trait_code=core,
            core_trait_group=gd.trait_group(core) if core else None,
            sub_trait_codes=[int(t) for t in (g.get("traitFirstSub") or []) + (g.get("traitSecondSub") or []) if t],
            matching_mode=mode_code,
        )
