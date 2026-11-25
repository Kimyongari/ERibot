import asyncio
from datetime import datetime

import pytest

from erbot.common.er_api import ErApiRateLimited
from erbot.meta.collector import KST, Frontier, MetaCollector, PatchCalendar, parse_time, player_row, valid_game
from erbot.meta.rollup import prune_old_games, refresh_summaries
from erbot.meta.stats import MetaStats
from tests.kg_fixture import seed

SEASON = 43


def _player(char: int, rank: int, *, weapon: int = 5, mmr: int = 6200, first_weapon: int = 200,
            start: str = "2025-03-02T15:00:00.000+0900", nickname: str = "p") -> dict:
    return {
        "nickname": nickname, "characterNum": char, "bestWeapon": weapon, "gameRank": rank, "victory": int(rank == 1),
        "mmrBefore": mmr, "mmrGain": 20 if rank <= 3 else -10, "teamKill": 8, "playerKill": 3,
        "playerAssistant": 4, "damageToPlayer": 20000, "traitFirstCore": 7001,
        "equipFirstItemForLog": {"0": [first_weapon], "1": [300]}, "equipment": {"0": 200, "1": 300},
        "matchingMode": 3, "matchingTeamMode": 3, "seasonId": SEASON, "startDtm": start, "botAdded": 0,
    }


def _game(start: str = "2025-03-02T15:00:00.000+0900") -> list[dict]:
    # 테스트맨(1) 1등 우승, 다른맨(2) 5등, 나머지 채우기
    rows = [_player(1, 1, start=start, nickname="a"), _player(2, 5, weapon=1, first_weapon=100, start=start,
                                                             nickname="b")]
    rows += [_player(2, 8, weapon=1, start=start, nickname=f"x{i}") for i in range(6)]
    return rows


@pytest.fixture
def meta_db(conn):
    seed(conn)
    conn.execute("INSERT INTO gd_season(season_id, name, start_at, is_current) VALUES (%s, 'S', '2025-01-01', 1)",
                 (SEASON,))
    return conn


def test_player_row_and_validation():
    p = _player(1, 1)
    row = player_row(7, 0, p)
    assert row[:6] == (7, 0, 1, 5, 1, True)
    assert row[-2] == [200, 300, 0, 0, 0] and row[-1] == [200, 300, 0, 0, 0]
    assert "a" not in row and "p" not in row   # 닉네임은 저장하지 않음
    assert valid_game(_game(), SEASON) and not valid_game(_game()[:3], SEASON)
    bot_game = _game()
    bot_game[0]["botAdded"] = 1
    assert not valid_game(bot_game, SEASON)


def test_patch_calendar_uses_noon_of_patch_day(meta_db):
    cal = PatchCalendar(meta_db)
    assert cal.at(datetime(2025, 3, 1, 11, 0, tzinfo=KST)) == "2.0"     # 3.0 패치 날 오전 = 아직 2.0
    assert cal.at(datetime(2025, 3, 1, 13, 0, tzinfo=KST)) == "3.0"
    assert cal.at(datetime(2025, 2, 2, 13, 0, tzinfo=KST)) == "2.0"     # 핫픽스 2.0a는 2.0으로 묶음
    assert parse_time("2025-03-02T15:00:00.000+0900").hour == 15


class FakeApi:
    def __init__(self, games: dict[int, list[dict]], fail_first: int = 0) -> None:
        self.games = games
        self.fail_first = fail_first
        self.calls = 0
        self.ranker_calls = 0

    async def _maybe_fail(self):
        self.calls += 1
        if self.fail_first > 0:
            self.fail_first -= 1
            raise ErApiRateLimited("HTTP 429")

    async def top_rankers(self, season_id):
        self.ranker_calls += 1
        await self._maybe_fail()
        return [{"nickname": "seed"}]

    async def user_id(self, nickname):
        await self._maybe_fail()
        return f"uid-{nickname}"

    async def user_games(self, uid, cursor=None):
        await self._maybe_fail()
        return [{"gameId": gid, "matchingMode": 3, "matchingTeamMode": 3, "seasonId": SEASON}
                for gid in self.games], None

    async def game(self, game_id):
        await self._maybe_fail()
        return self.games[game_id]


def test_collector_saves_games_and_waits_out_rate_limits(meta_db):
    api = FakeApi({101: _game(), 102: _game()}, fail_first=2)   # 처음 두 번은 429
    collector = MetaCollector(api, meta_db, daily_games=10, pause=0, backoff_first=0, backoff_max=0)
    report = asyncio.run(collector.run(5))
    assert report.games == 2 and report.rate_limits == 2 and report.status != "error"
    assert meta_db.execute("SELECT count(*) FROM mt_player").fetchone()[0] == 16
    log = meta_db.execute("SELECT status, rate_limits, games FROM mt_collect_log").fetchone()
    assert (log[1], log[2]) == (2, 2)
    # 이미 모은 경기는 다시 받지 않고, 하루 한도를 넘지 않음
    again = asyncio.run(MetaCollector(FakeApi({101: _game()}), meta_db, daily_games=2, pause=0).run(5))
    assert again.games == 0 and again.status == "budget"


def test_frontier_carries_over_between_runs(meta_db):
    frontier = Frontier()
    first = asyncio.run(MetaCollector(FakeApi({101: _game()}), meta_db, daily_games=100, pause=0,
                                      frontier=frontier).run(1))
    assert first.games == 1 and len(frontier) == 3          # 그 경기 참가자 3명을 다음 출발점으로
    api = FakeApi({101: _game(), 102: _game()})
    second = asyncio.run(MetaCollector(api, meta_db, daily_games=100, pause=0, frontier=frontier).run(1))
    assert second.games == 1 and api.ranker_calls == 0       # 남은 출발점으로 이어 가서 랭커 목록을 다시 받지 않음
    assert second.calls == 3                                  # userId, 경기 목록, 경기 상세


def test_frontier_skips_recent_visits():
    now = [0.0]
    f = Frontier(revisit_seconds=60, clock=lambda: now[0])
    f.mark("a")
    f.add(["a", "b"])
    assert f.pop() == "b" and f.pop() is None                # a는 방금 들렀으니 건너뜀
    now[0] = 61
    f.add(["a"])
    assert f.pop() == "a"


def _load(meta_db, games: dict[int, str]) -> None:
    api = FakeApi({gid: _game(start) for gid, start in games.items()})
    report = asyncio.run(MetaCollector(api, meta_db, daily_games=100, pause=0).run(50))
    refresh_summaries(meta_db, sorted(report.patches))


def test_stats_builds_and_ranking(meta_db):
    _load(meta_db, {201: "2025-03-02T15:00:00.000+0900", 202: "2025-03-03T15:00:00.000+0900"})
    stats = MetaStats(meta_db)
    text = stats.character_stats("테스트맨")
    assert "3.0 패치" in text and "2판" in text and "승률 100.0%" in text and "표본이 2판뿐" in text
    builds = stats.builds("테스트맨", "first", "무기")
    assert "시험 투척기: 채택 100.0%" in builds
    traits = stats.builds("테스트맨", "trait")
    assert "시험 특성" in traits
    ranking = stats.ranking("pick", min_games=1)
    assert ranking.index("다른맨") < ranking.index("테스트맨")   # 다른맨이 더 많이 뽑힘
    assert "📊 표본: 3.0 패치 랭크 스쿼드 2경기" in text
    assert "찾지 못했습니다" in stats.character_stats("없는맨")
    assert "경기 통계는 없습니다" in stats.character_stats("테스트맨", "9.9")


def test_prune_keeps_summaries(meta_db):
    _load(meta_db, {301: "2025-02-10T15:00:00.000+0900", 302: "2025-03-02T15:00:00.000+0900"})
    deleted = prune_old_games(meta_db, keep_patches=1)
    assert deleted == 1
    assert [r[0] for r in meta_db.execute("SELECT DISTINCT patch FROM mt_game").fetchall()] == ["3.0"]
    # 2.0 경기는 지웠지만 요약표로 계속 조회됨
    assert "1판" in MetaStats(meta_db).character_stats("테스트맨", "2.0")
