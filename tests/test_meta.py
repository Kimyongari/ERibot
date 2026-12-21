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
    assert row[13] == [200, 300, 0, 0, 0] and row[14] == [200, 300, 0, 0, 0]
    assert row[15:18] == (None, 0, None) and row[18:22] == (None, None, None, None)   # 추가 정보가 없는 경기
    assert row[22:34] == (None,) * 12                                                   # 진단용 값도 없음
    rich = {**p, "totalVFCredits": [60, 70, 80, 50, 40, 30, 20, 10, 100, 100, 100, 100, 5], "playerDeaths": 4,
            "totalTKPerMin": [0, 1, 1, 2, 2, 3, 3, 4, 6, 6, 7, 9, 0, 0], "creditRevivalCount": 1, "gameRank": 3,
            "equipmentGrade": {"0": 5, "1": 5, "2": 4, "3": 6, "4": 4}, "totalGainVFCredit": 800, "crGetAnimal": 200,
            "crGetMutant": 50, "mmrGainInGame": 60, "mmrLossEntryCost": -45}
    # 5·8·12분 크레딧, 8·12분 팀 킬, 크레딧 부활, 초반 데스(4 - 부활 1 - 마지막 1), 등급 합, 크레딧, 동물, RP, 입장료
    assert player_row(7, 0, rich)[22:34] == (300, 360, 760, 4, 9, 1, 2, 24, 800, 250, 60, -45)
    assert row[-1] == []                                                                # 부특성 기록 없음
    subbed = {**p, "traitFirstSub": [7101, 7201], "traitSecondSub": [7102]}
    assert player_row(7, 0, subbed)[-1] == [7101, 7201, 7102, 0]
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
        return [{"nickname": "seed", "rank": 300, "mmr": 7000}, {"nickname": "seed2", "rank": 1000, "mmr": 6500}]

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
    assert first.games == 1 and len(frontier) == 4          # 남은 랭커 1명 + 그 경기 참가자 3명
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
    assert "3.0 패치" in text and "2판" in text and "승률 100.0%" in text and "표본이" not in text
    builds = stats.builds("테스트맨", "first", "무기")
    assert "시험 투척기: 채택 100.0%" in builds
    traits = stats.builds("테스트맨", "trait")
    assert "시험 특성" in traits
    ranking = stats.ranking("pick", min_games=1)
    assert ranking.index("다른맨") < ranking.index("테스트맨")   # 다른맨이 더 많이 뽑힘
    assert "📊 표본: 3.0 패치 랭크 스쿼드 2경기" in text
    missing = stats.character_stats("페이블")
    # 닉네임으로 다시 찾게 안내
    assert "실험체 이름이 아닙니다" in missing and "records__get_player_summary" in missing
    assert stats.character_list().startswith("실험체 2명(게임 데이터 기준): 다른맨, 테스트맨")
    assert "경기 통계는 없습니다" in stats.character_stats("테스트맨", "9.9")


def test_prune_keeps_summaries(meta_db):
    _load(meta_db, {301: "2025-02-10T15:00:00.000+0900", 302: "2025-03-02T15:00:00.000+0900"})
    deleted = prune_old_games(meta_db, keep_patches=1)
    assert deleted == 1
    assert [r[0] for r in meta_db.execute("SELECT DISTINCT patch FROM mt_game").fetchall()] == ["3.0"]
    # 2.0 경기는 지웠지만 요약표로 계속 조회됨
    assert "1판" in MetaStats(meta_db).character_stats("테스트맨", "2.0")


def test_tier_ranges(meta_db):
    from erbot.meta.tiers import parse_tier, save_cutoffs, tier_of

    dia = parse_tier("다이아", meta_db, SEASON)
    assert (dia.low, dia.high) == (5000, 6400) and "다이아몬드" in dia.label
    up = parse_tier("메테오 이상", meta_db, SEASON)
    assert (up.low, up.high) == (6400, None)
    down = parse_tier("골드 이하", meta_db, SEASON)
    assert (down.low, down.high) == (0, 3600)
    assert "티어를 모릅니다" in parse_tier("챌린저", meta_db, SEASON)
    assert "아직 모릅니다" in parse_tier("데미갓", meta_db, SEASON)
    save_cutoffs(meta_db, SEASON, [{"rank": 300, "mmr": 8400}, {"rank": 1000, "mmr": 7900}])
    demi = parse_tier("데미갓", meta_db, SEASON)
    assert (demi.low, demi.high) == (7900, 8400)
    mith = parse_tier("미스릴", meta_db, SEASON)
    assert (mith.low, mith.high) == (7600, 7900)
    assert tier_of(8500, {300: 8400, 1000: 7900}) == "이터니티" and tier_of(4179, {}) == "플래티넘"
    # 시즌 초반: 1000위 RP가 미스릴 하한보다 낮으면 데미갓 구간이 비어 있다고 알려 줌
    save_cutoffs(meta_db, SEASON, [{"rank": 300, "mmr": 7100}, {"rank": 1000, "mmr": 6700}])
    assert "비어 있습니다" in parse_tier("데미갓", meta_db, SEASON)
    assert parse_tier("미스릴 이상", meta_db, SEASON).low == 7600


def test_tier_cutoff_table(meta_db):
    from erbot.meta.tiers import save_cutoffs, tier_table
    assert "아직 받아 두지 못했습니다" in tier_table(meta_db, SEASON)
    save_cutoffs(meta_db, SEASON, [{"rank": 1, "mmr": 9100}, {"rank": 100, "mmr": 8000},
                                   {"rank": 300, "mmr": 7149}, {"rank": 1000, "mmr": 6750}])
    text = tier_table(meta_db, SEASON)
    assert "다이아몬드 5,000" in text and "1위 RP 9,100" in text and "🕒" in text
    assert "300위 RP가 7,149" in text and "지금 컷 RP 7,600(미스릴 하한)" in text
    save_cutoffs(meta_db, SEASON, [{"rank": 300, "mmr": 8400}, {"rank": 1000, "mmr": 7900}])
    text = tier_table(meta_db, SEASON)
    assert "이터니티: 상위 300위 안(미스릴 이상). 지금 컷 RP 8,400" in text and "컷 RP 7,900" in text


def test_stats_by_tier_and_final_builds(meta_db):
    _load(meta_db, {401: "2025-03-02T15:00:00.000+0900"})   # 모든 참가자 RP 6200 = 메테오라이트 아래, 다이아몬드
    stats = MetaStats(meta_db)
    assert "1판" in stats.character_stats("테스트맨", tier="다이아몬드")
    assert "기록이 없습니다" in stats.character_stats("테스트맨", tier="메테오라이트")
    assert "기록이 없습니다" in stats.character_stats("테스트맨", min_rp=6300)
    assert "1판" in stats.character_stats("테스트맨", min_rp=6200)
    final = stats.builds("테스트맨", "final", "전체")
    assert "전설 이상" in final and "시험 투척기" not in final   # 에픽 장비는 최종 장비에서 뺌
    meta_db.execute("UPDATE gd_item SET grade = 'Legend' WHERE code = 200")
    assert "시험 투척기" in MetaStats(meta_db).builds("테스트맨", "final", "무기")


def test_game_review(meta_db):
    from erbot.records.game_review import GameReview

    api = FakeApi({gid: _game() for gid in range(1, 36)})
    report = asyncio.run(MetaCollector(api, meta_db, daily_games=100, pause=0).run(50))
    refresh_summaries(meta_db, sorted(report.patches))
    meta_db.execute("UPDATE gd_character SET name_en = 'Other' WHERE code = 2")
    players = _game()
    for i, p in enumerate(players):
        p["teamNumber"] = 1 if i < 2 else 2 + i // 3
    me = players[1]   # 다른맨, 5등
    me.update(killer="player", killerCharacter="Other", killerWeapon="Glove", causeOfDeath="basicAttack",
              deathsPhaseTwo=1, mmrAfter=6190, mmrGainInGame=10, mmrLossEntryCost=-20)
    review = GameReview(meta_db)
    text = review.render(101, players, " B ")   # 대소문자·띄어쓰기 무시
    assert "경기 #101" in text and "3.0 패치" in text and "팀 순위 5등 / 4팀" in text
    assert "다른맨(글러브)의 기본 공격 (2페이즈 1번)" in text
    assert "팀 딜 중 50.0%" in text and "우승 팀(테스트맨)" in text
    assert "전체 평균: 랭크 3.0 패치 RP 5,200~7,200 다른맨" in text
    assert "첫 무기: 시험 공 → 채택 2위(14.3%" in text and "많이 쓰는 것: 시험 투척기 85.7%" in text
    assert "핵심 증강: 시험 특성 → 채택 1위" in text and "첫 머리" not in text
    assert "RP 6,200(다이아몬드) → 6,190 (-10: 경기 점수 +10, 입장료 -20)" in text
    assert "a" not in [line.split()[0] for line in text.splitlines() if line]   # 다른 닉네임은 안 씀
    assert "닉네임이 필요" in review.render(101, players, None)
    assert "닉네임이 없습니다" in review.render(101, players, "없는사람")
    assert "찾지 못했습니다" in review.render(999, [], "b")
    rumble = [dict(p, matchingMode=8) for p in players]       # 모으지 않는 모드는 통계와 비교 안 함
    assert "통계와는 비교하지 않습니다" in review.render(101, rumble, "b")
    cobalt = [dict(p, matchingMode=6, matchingTeamMode=4, gameRank=1 if i < 4 else 2, victory=int(i < 4))
              for i, p in enumerate(players)]
    text_c = review.render(101, cobalt, "b")
    assert "4인 1팀, 이기거나 지거나" in text_c and "| 승리" in text_c and "팀 순위" not in text_c


def _with_vision(game: list[dict]) -> list[dict]:
    for p in game:   # 순위가 좋을수록 시야가 높고, 오래 살아남음
        p.update(viewContribution=40 - p["gameRank"] * 4, playTime=1400 - p["gameRank"] * 100,
                 addTelephotoCamera=10)
    return game


def _sub_game(start: str = "2025-03-02T15:00:00.000+0900", *, second: int = 7102, win_second: int = 7102) -> list:
    """테스트맨 1등은 두 번째 묶음에 win_second, 나머지 테스트맨은 second."""
    rows = _game(start)
    for p in rows:
        p["traitFirstSub"], p["traitSecondSub"] = [7201, 0], [7101 if p["characterNum"] == 2 else second, 0]
    rows[0]["traitSecondSub"] = [win_second, 0]
    return rows


def test_sub_traits_and_combos(meta_db):
    from erbot.meta.combos import compare_builds

    stats = MetaStats(meta_db)
    old = {gid: _game() for gid in range(1, 3)}            # 부특성을 모으기 전 경기
    asyncio.run(MetaCollector(FakeApi(old), meta_db, daily_games=100, pause=0).run(5))
    refresh_summaries(meta_db, ["3.0"])
    none_yet = stats.builds("테스트맨", "sub", tier="전체")
    assert "아직 없습니다" in none_yet and "아무도 안 쓴다" in none_yet
    assert "아직 없습니다" in compare_builds(stats, "테스트맨", ["시험 순환"], tier="전체")

    new = {gid: _sub_game(win_second=7101 if gid % 2 else 7102) for gid in range(10, 50)}
    asyncio.run(MetaCollector(FakeApi(new), meta_db, daily_games=100, pause=0).run(50))
    refresh_summaries(meta_db, ["3.0"])
    text = stats.builds("테스트맨", "sub", tier="전체")
    assert "부특성이 기록된 40판 중" in text and "42판 중 95.2%" not in text
    assert "[첫 번째 묶음]" in text and "시험 보조(지원): 채택 100.0%" in text
    assert "[두 번째 묶음]" in text and "시험 탄환(파괴): 채택 50.0%" in text and "시험 순환(파괴): 채택 50.0%" in text
    assert "kind='sub'" in stats.builds("테스트맨", "trait", tier="전체")

    combo = compare_builds(stats, "테스트맨", ["시험 투척기 + 시험 순환", "시험 투척기 + 시험 탄환"], tier="전체")
    assert "부특성이 기록된 판만" in combo
    assert "- 테스트맨 전체(비교 기준): 40판" in combo
    assert "- 시험 투척기 + 시험 순환: 20판" in combo and "- 시험 투척기 + 시험 탄환: 20판" in combo
    assert "판정:" in combo
    assert "여럿" in compare_builds(stats, "테스트맨", ["시험"], tier="전체")
    assert "이름이 아닙니다" in compare_builds(stats, "테스트맨", ["없는것"], tier="전체")
    items_only = compare_builds(stats, "테스트맨", ["시험 투척기"], tier="전체")
    assert "부특성이 기록된 판만" not in items_only and "- 테스트맨 전체(비교 기준): 42판" in items_only


def test_backfill_fills_sub_traits(meta_db):
    from erbot.meta.backfill import backfill_details

    asyncio.run(MetaCollector(FakeApi({1: _game()}), meta_db, daily_games=10, pause=0).run(5))
    assert meta_db.execute("SELECT DISTINCT sub_traits FROM mt_player").fetchone()[0] == []   # 새 경기는 빈 배열
    # 부특성을 모으기 전 경기처럼: 다른 값은 채워졌고 부특성만 없음
    meta_db.execute("UPDATE mt_player SET view_score = 1, skill_order = 'Q', credit_8m = 1, sub_traits = NULL")
    assert meta_db.execute("SELECT count(*) FROM mt_player WHERE sub_traits IS NULL").fetchone()[0] == 8
    report = asyncio.run(backfill_details(FakeApi({1: _sub_game()}), meta_db, backoff_first=0, backoff_max=0))
    assert report.games == 1
    row = meta_db.execute("SELECT sub_traits FROM mt_player WHERE game_id = 1 AND slot = 0").fetchone()
    assert row[0] == [7201, 0, 7102, 0]


def test_backfill_vision(meta_db):
    from erbot.meta.backfill import UNAVAILABLE, backfill_vision

    asyncio.run(MetaCollector(FakeApi({1: _game(), 2: _game()}), meta_db, daily_games=10, pause=0).run(5))
    assert meta_db.execute("SELECT count(*) FROM mt_player WHERE view_score IS NULL").fetchone()[0] == 16
    shuffled = _with_vision(_game())[::-1]   # 참가자 순서가 달라도 같은 사람을 찾음
    api = FakeApi({1: shuffled}, fail_first=1)
    api.games[2] = []   # 받지 못한 경기
    report = asyncio.run(backfill_vision(api, meta_db, backoff_first=0, backoff_max=0))
    assert (report.games, report.players, report.missing, report.rate_limits) == (1, 8, 1, 1)
    rows = meta_db.execute("SELECT game_rank, view_score, cameras, play_seconds FROM mt_player"
                           " WHERE game_id = 1 ORDER BY slot").fetchall()
    assert [tuple(r) for r in rows[:2]] == [(1, 36, 10, 1300), (5, 20, 10, 900)]
    missing = meta_db.execute("SELECT DISTINCT view_score FROM mt_player WHERE game_id = 2").fetchall()
    assert missing[0][0] == UNAVAILABLE
    again = asyncio.run(backfill_vision(api, meta_db))   # 다 채웠거나 못 받은 경기는 다시 받지 않음
    assert again.calls == 0


def test_vision_stats(meta_db):
    from erbot.meta.vision import vision_stats

    api = FakeApi({gid: _with_vision(_game()) for gid in range(1, 36)})
    report = asyncio.run(MetaCollector(api, meta_db, daily_games=100, pause=0).run(50))
    refresh_summaries(meta_db, sorted(report.patches))
    stats = MetaStats(meta_db)
    text = vision_stats(stats)
    assert "플레이어 기록 280개(경기 35판" in text and "순위와의 상관계수: 시야 점수 -1.00" in text
    assert "[시야 점수 5분위" in text and "[분당 시야 5분위" in text and "다이아몬드: 시야 점수" in text
    assert "참고: 시야 점수는 오래 살아남을수록" in text
    one = vision_stats(stats, character="테스트맨")
    assert "테스트맨 시야 점수와 성적" in one and "구간별 비교는 하지 않습니다" in one   # 35개라 분위 비교 안 함
    assert "기록이 없습니다" in vision_stats(stats, tier="골드")
    assert "실험체 이름이 아닙니다" in vision_stats(stats, character="없는맨")



def test_skill_order_and_extra_columns(meta_db):
    from erbot.meta.collector import skill_order
    from erbot.meta.skills import opening, priority, skill_order_stats

    lucia = {str(i + 1): c for i, c in enumerate(
        [1090400, 1090200, 1090300, 1090200, 1090100, 1090500, 1090200, 3011000, 1090200, 1090100, 1090200])}
    assert skill_order({"skillOrderInfo": lucia}) == "EQWQPRQDQPQ"
    assert opening("EQWQPRQDQPQ") == "E→Q→W" and priority("EQWQPRQDQPQ") == "Q > E > W"
    assert priority("EQW") is None

    def game():
        g = _game()
        for p in g:
            p.update(skillOrderInfo=lucia, playerDeaths=1, monsterKill=40, damageFromPlayer=9000, playTime=1200)
        return g

    api = FakeApi({gid: game() for gid in range(1, 36)})
    asyncio.run(MetaCollector(api, meta_db, daily_games=100, pause=0).run(50))
    row = meta_db.execute("SELECT deaths, monster_kill, damage_taken, skill_order FROM mt_player LIMIT 1").fetchone()
    assert tuple(row) == (1, 40, 9000, "EQWQPRQDQPQ")
    refresh_summaries(meta_db, ["3.0"])
    text = skill_order_stats(MetaStats(meta_db), "테스트맨")
    assert "[1~3레벨 시작 순서]" in text and "E→Q→W: 100.0% (35판)" in text and "Q > E > W" in text
    assert "범위" not in text


def test_wilson_shrink_and_patch_transition(meta_db):
    from erbot.meta.stats import shrunk, wilson

    lo, hi = wilson(3, 30)
    assert 0.03 < lo < 0.1 and 0.2 < hi < 0.3 and wilson(0, 0) == (0.0, 1.0)
    assert shrunk(30, 30, 0.125, k=100) < 1.0   # 30판 100% 승률도 기준값 쪽으로 크게 당겨짐
    old = FakeApi({gid: _game() for gid in range(1, 40)})
    report = asyncio.run(MetaCollector(old, meta_db, daily_games=200, pause=0).run(100))
    refresh_summaries(meta_db, sorted(report.patches))
    meta_db.execute("INSERT INTO mt_char_summary SELECT '9.9', character, weapon, rp_bucket, games, wins, top3,"
                    " rank_sum, tk_sum, damage_sum, rp_gain_sum, rp_gain_n FROM mt_char_summary WHERE patch = '3.0'")
    scope = MetaStats(meta_db).scope(None, None)
    assert scope.patches == ["3.0"] and "9.9 패치는 아직" in scope.label   # 새 패치가 적으면 직전 패치


def test_final_builds_survival_adjusted_and_late_items(meta_db):
    meta_db.execute("UPDATE gd_item SET grade = 'Legend' WHERE code = 200")
    meta_db.execute("INSERT INTO gd_item(code, kind, grade, material1, material2) VALUES (401401, 'Material',"
                    " 'Epic', NULL, NULL) ON CONFLICT DO NOTHING")
    meta_db.execute("UPDATE gd_item SET material2 = 401401 WHERE code = 200")

    def game():
        g = _game()
        for i, p in enumerate(g):
            p["playTime"] = 1500 if p["gameRank"] == 1 else 900 + i * 10
            if p["nickname"].startswith("x"):
                p["equipment"] = {"0": 100, "1": 300}   # 최종 무기가 다른 사람(미보유)
        return g

    api = FakeApi({gid: game() for gid in range(1, 41)})
    report = asyncio.run(MetaCollector(api, meta_db, daily_games=100, pause=0).run(60))
    refresh_summaries(meta_db, sorted(report.patches))
    stats = MetaStats(meta_db)
    assert 200 in stats.late_items
    text = stats.builds("다른맨", kind="final", slot="무기")
    assert "시험 투척기 [후반 재료 장비: 혈템(= VF 혈액 샘플)]" in text and "생존 보정 승률:" in text
    assert "이름에 '혈'이 들어간 장비라는 뜻이 아닙니다" in text          # 혈무기를 이름으로 찾지 않게
    blood = stats.builds("다른맨", slot="전체", material="혈무기")       # 재료로 추리면 최종 장비에서 그 장비만
    assert "시험 투척기" in blood and "혈템(= VF 혈액 샘플) 재료가 들어간 장비만" in blood
    assert "시험 투척기" not in stats.builds("다른맨", slot="무기", material="운석")
    assert "material은" in stats.builds("다른맨", material="없는재료")


def test_tips_put_early_exits_first_and_final_items_are_listed():
    """초반 탈락이 뚜렷이 많으면 그것이 첫 조언이고(교전에 더 합류하라는 조언 대신), 전적에 최종 장비 줄이 붙습니다."""
    from types import SimpleNamespace

    from erbot.records import diagnosis, views

    phases = [("초반(9분 전)", 10, 35, 0.14, 2.6), ("미들 전반(9~13분)", 5, 35, 0.2, -0.8)]
    tips = diagnosis._tips(None, [], [], [], phases)
    assert tips[0].startswith("9분 전에 끝나는 판부터 줄이세요. 탈락한 35판 중 10판(29%)") and "평균 14%" in tips[0]
    calm = diagnosis._tips(None, [], [], [], [("초반(9분 전)", 5, 35, 0.14, 0.1)])
    assert "뚜렷하게 뒤처지는 요인이 없어요" in calm[0]

    def match(character, weapon, grade):
        return SimpleNamespace(character=character, raw={"equipment": {"0": 1, "4": 2}}, item_codes=[1, 2],
                               items=[weapon, "부츠"], item_grades=[grade, "Epic"], first_items={"무기": "첫검"})

    ms = [match("피오라", "노스페라투", "Mythic"), match("피오라", "레드 팬서", "Epic"),
          match("재키", "도끼", "Legend")]
    line = views.final_items_line(ms, "피오라")
    assert "피오라 칸별 최종 장비(전설 이상 완성 장비, 최근 2판 중 가장 많이): 무기 노스페라투 1/2" in line
    assert "다리" not in line                                             # 영웅 등급은 완성 장비가 아니라 뺌
    chars = [SimpleNamespace(name="재키"), SimpleNamespace(name="피오라")]
    assert sum("최종 장비" in x for x in views.build_lines(ms, chars)) == 2   # 주 실험체가 아니어도 줄이 나옴


def test_player_style(meta_db):
    from dataclasses import replace

    from erbot.records.service import PlayerReport, PlayerSummary, summarize
    from erbot.records.style import analyze_style
    from tests.test_records import _match

    def game():
        g = _game()
        for p in g:   # 기준: 킬 3, TK 8, 데스 1, 딜 20000/20분
            p.update(playerDeaths=1, monsterKill=40, damageFromPlayer=9000, playTime=1200, viewContribution=20)
        return g

    api = FakeApi({gid: game() for gid in range(1, 36)})
    asyncio.run(MetaCollector(api, meta_db, daily_games=100, pause=0).run(50))
    # 이 플레이어: 다른맨(글러브)으로 킬·딜은 많은데 등수는 나쁨 -> 공격형
    mine = [replace(_match(8, "다른맨", damage=40000), character_code=2, weapon_code=1, kills=8, team_kills=16,
                    view_score=10, monster_kill=40, damage_taken=9000, deaths=1) for _ in range(6)]
    season = PlayerSummary("닉", SEASON, "현재 시즌", 6, 0, 0.0, 0.0, 6.0, 8.0, 40000, mmr=6200)
    text = analyze_style(meta_db, PlayerReport("닉", season, mine, summarize(mine), summarize(mine)))
    assert "공격형" in text and "시야 관리가 부족함" in text and "분당 딜" in text and "보완 후보" in text
    few = analyze_style(meta_db, PlayerReport("닉", season, mine[:2], summarize(mine[:2]), None))
    assert "판단하기 어렵습니다" in few


@pytest.fixture
def normal_db(meta_db):
    """일반 게임 스키마: mt_ 테이블만 따로 만들고 게임 데이터·패치노트는 meta_db 스키마에서 읽음."""
    from erbot.common.db import connect_normal

    db = connect_normal(meta_db.url, base=meta_db.schema, schema=meta_db.schema + "_n")
    yield db
    db.execute(f'DROP SCHEMA "{meta_db.schema}_n" CASCADE')
    db.close()


def _normal_game(start: str = "2025-03-02T15:00:00.000+0900") -> list[dict]:
    rows = _game(start)
    for p in rows:
        p.update(matchingMode=2, seasonId=0, mmrBefore=None, mmrGain=None)
    return rows


class NormalApi(FakeApi):
    async def user_games(self, uid, cursor=None):
        await self._maybe_fail()
        return [{"gameId": gid, "matchingMode": 2, "matchingTeamMode": 3, "seasonId": 0,
                 "startDtm": g[0]["startDtm"]} for gid, g in self.games.items()], None


def test_normal_games_go_to_their_own_schema(meta_db, normal_db):
    from erbot.meta.collector import NORMAL

    old = "2024-12-01T15:00:00.000+0900"   # 시즌 시작(2025-01-01) 전 일반 경기는 뺌
    api = NormalApi({201: _normal_game(), 202: _normal_game(), 203: _normal_game(old)})
    report = asyncio.run(MetaCollector(api, normal_db, daily_games=10, pause=0, mode=NORMAL).run(5))
    assert report.games == 2 and report.mode == "일반"
    refresh_summaries(normal_db, sorted(report.patches))
    # 랭크 표본에는 하나도 안 들어가고, 일반 스키마에는 게임 데이터 테이블을 따로 만들지 않음
    assert meta_db.execute("SELECT count(*) FROM mt_game").fetchone()[0] == 0
    assert normal_db.execute("SELECT count(*) FROM mt_game").fetchone()[0] == 2
    tables = {r[0] for r in normal_db.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (normal_db.schema,)).fetchall()}
    assert tables and all(t.startswith("mt_") for t in tables)
    stats = MetaStats(normal_db, "일반")
    out = stats.character_stats("테스트맨")       # 이름은 공용 스키마의 게임 데이터에서 읽음
    assert "일반 스쿼드" in out and "RP 구분 없음" in out
    assert "티어·RP로 나눠 볼 수 없습니다" in stats.character_stats("테스트맨", tier="골드")
    ranked = MetaStats(meta_db).character_stats("테스트맨")
    assert "일반 스쿼드" not in ranked


def test_ranked_by_default_and_normal_when_ranked_has_none(meta_db, normal_db, monkeypatch):
    from erbot.meta import server
    from erbot.meta.collector import NORMAL

    api = NormalApi({201: _normal_game(), 202: _normal_game()})
    report = asyncio.run(MetaCollector(api, normal_db, daily_games=10, pause=0, mode=NORMAL).run(5))
    refresh_summaries(normal_db, sorted(report.patches))
    monkeypatch.setattr(server, "_stats", lambda mode="랭크": MetaStats(normal_db, "일반") if mode == "일반"
                        else MetaStats(meta_db))
    _load(meta_db, {101: "2025-03-02T15:00:00.000+0900"})   # 랭크에는 다른맨만 남기고 테스트맨은 0판으로
    meta_db.execute("DELETE FROM mt_char_summary WHERE character = 1")

    fallback = server.get_character_stats("테스트맨")
    assert fallback.startswith("랭크 게임 기록이 0판이라 일반 게임 기준")
    assert "📌 기준: 일반 게임(점수 구분 없음)" in fallback
    ranked = server.get_character_stats("다른맨")                 # 랭크에 있으면 랭크 그대로, 기본은 다이아몬드 이상
    assert "📌 기준: 랭크 게임(점수 기준: 다이아몬드 이상" in ranked and "일반 게임" not in ranked
    everyone = server.get_character_stats("다른맨", tier="전체")   # '전체'라고 하면 모든 점수대
    assert "📌 기준: 랭크 게임(모든 점수대)" in everyone
    tiered = server.get_character_stats("다른맨", tier="다이아몬드 이상")
    assert "랭크 게임(점수 기준: 다이아몬드 이상" in tiered
    asked = server.get_character_stats("다른맨", mode="일반")      # 요청하면 일반
    assert "📌 기준: 일반 게임(점수 구분 없음)" in asked


def test_new_character_only_in_latest_patch_is_found(meta_db, normal_db, monkeypatch):
    from erbot.meta import server
    from erbot.meta.collector import NORMAL

    older = _normal_game("2025-02-10T15:00:00.000+0900")
    for p in older:
        p["characterNum"] = 1                      # 2.0 패치 판에는 다른맨이 없음
    api = NormalApi({301: older, 302: _normal_game()})   # 3.0 패치 판(1경기)에만 다른맨
    report = asyncio.run(MetaCollector(api, normal_db, daily_games=10, pause=0, mode=NORMAL).run(5))
    refresh_summaries(normal_db, sorted(report.patches))
    monkeypatch.setattr(server, "_stats", lambda mode="랭크": MetaStats(normal_db, "일반") if mode == "일반"
                        else MetaStats(meta_db))
    stats = MetaStats(normal_db, "일반")
    assert stats.games_for("다른맨") == 0 and stats.pick_version("다른맨", None) == "3.0"
    out = server.get_character_stats("다른맨")
    assert out.startswith("랭크 게임 기록이 0판이라 일반 게임 기준") and "3.0 패치 통계" in out


class MixedApi(FakeApi):
    """랭크·일반 경기를 섞어서 돌려줌(경기마다 첫 참가자의 모드로)."""

    async def user_games(self, uid, cursor=None):
        await self._maybe_fail()
        return [{"gameId": gid, "matchingMode": g[0]["matchingMode"], "matchingTeamMode": g[0]["matchingTeamMode"],
                 "seasonId": g[0]["seasonId"], "startDtm": g[0]["startDtm"]} for gid, g in self.games.items()], None


def test_runner_rotates_modes_and_refreshes_hourly(meta_db, normal_db):
    from erbot.meta.collector import NORMAL, RANKED
    from erbot.meta.runner import MetaRunner

    now = [0.0]
    api = MixedApi({101: _game(), 201: _normal_game()})
    runner = MetaRunner(api, meta_db, "unused", daily={RANKED: 3, NORMAL: 3}, keep_patches=3, batch=1,
                        refresh_seconds=3600, connect=lambda url, schema: normal_db, clock=lambda: now[0], pause=0)
    first = asyncio.run(runner.step())
    assert [r.games for r in first] == [1, 1] and [r.mode for r in first] == ["랭크", "일반"]
    count = "SELECT count(*) FROM mt_char_summary"
    assert meta_db.execute(count).fetchone()[0] and normal_db.execute(count).fetchone()[0]   # 처음엔 바로 요약

    api.games.update({102: _game(), 202: _normal_game()})
    meta_db.execute("DELETE FROM mt_char_summary")
    now[0] = 60
    asyncio.run(runner.step())
    assert meta_db.execute(count).fetchone()[0] == 0            # 1시간이 안 지나 요약은 미룸
    assert runner.states[0].pending
    now[0] = 3700
    api.games.update({103: _game()})
    asyncio.run(runner.step())
    assert meta_db.execute(count).fetchone()[0] and not runner.states[0].pending

    logs = meta_db.execute("SELECT count(*) FROM mt_collect_log").fetchone()[0]
    done = asyncio.run(MetaCollector(api, meta_db, daily_games=3, pause=0).run(5))   # 오늘 한도(3판)를 채움
    assert done.status == "budget"
    assert meta_db.execute("SELECT count(*) FROM mt_collect_log").fetchone()[0] == logs   # 한도면 기록도 안 남김


def test_cobalt_stats_use_two_team_base(normal_db):
    from erbot.meta.stats import basis, verdict

    stats = MetaStats(normal_db, "코발트")
    assert stats.base_win == 0.5 and "승률 50%" in stats.base_note and "4인 2팀" in stats.mode_label
    assert verdict(52, 100, 0.5) == "승률이 기준값(50%) 수준" and verdict(80, 100, 0.5) == "승률이 기준값(50%)보다 높음"

    class S:
        mode, rp_label = "코발트", "RP 구분 없음"

    assert basis(S) == "코발트 프로토콜(점수 구분 없음)"


def test_collector_stops_at_call_cap(meta_db):
    api = FakeApi({gid: _game() for gid in range(101, 110)})
    report = asyncio.run(MetaCollector(api, meta_db, daily_games=100, pause=0).run(50, max_calls=4))
    assert report.calls <= 5 and report.games < 9 and "호출 상한" in report.message


def test_style_labels_follow_rank_and_mode():
    from erbot.records.style import Metric, _styles

    def ms(rank, top3, kills=3.0, base_kills=3.0):
        return {"평균 등수": Metric("평균 등수", rank, 4.0, False), "TOP3 비율": Metric("TOP3 비율", top3, 0.4, True),
                "킬": Metric("킬", kills, base_kills, True), "TK(팀 킬 관여)": Metric("TK(팀 킬 관여)", 10, 10, True),
                "분당 딜": Metric("분당 딜", 900, 900, True)}

    assert _styles(ms(2.6, 0.75))[0].startswith("운영형")        # 교전 평균 + 등수 좋음 -> 균형형이 아님
    assert _styles(ms(4.7, 0.29))[0].startswith("마무리 아쉬움")   # 교전 평균 + 등수 나쁨
    assert _styles(ms(4.0, 0.4))[0].startswith("균형형")
    cobalt = {"승률": Metric("승률", 0.7, 0.5, True), "킬": Metric("킬", 6, 4, True),
              "TK(팀 킬 관여)": Metric("TK(팀 킬 관여)", 14, 10, True), "분당 딜": Metric("분당 딜", 1200, 900, True)}
    assert _styles(cobalt, "코발트")[0] == "캐리형: 교전 지표와 승률 모두 기준보다 좋음"


def test_ranking_low_order_and_sort_value(meta_db):
    _load(meta_db, {101: "2025-03-02T15:00:00.000+0900", 102: "2025-03-02T16:00:00.000+0900"})
    stats = MetaStats(meta_db)
    high = stats.ranking("win", min_games=1, tier="전체")
    low = stats.ranking("win", min_games=1, tier="전체", order="low")
    first = lambda text: next(line for line in text.splitlines() if line.startswith("1. "))  # noqa: E731
    assert "실제 값 순서" in high and "하위(낮은 쪽부터)" in low and "승률 판정: " in high
    from erbot.meta.stats import verdict_short

    assert verdict_short(30, 100) == "기준보다 높음" and verdict_short(2, 100) == "기준보다 낮음"
    assert verdict_short(15, 100) == "기준 수준"
    assert first(high).split(":")[0] != first(low).split(":")[0]
    import re

    rates = [float(m) for m in re.findall(r"· 승률 ([\d.]+)%", high)]
    assert rates == sorted(rates, reverse=True)                # 보이는 숫자 순서와 줄 순서가 같음


def test_win_loss_drops_zero_parts():
    from erbot.records.views import win_loss

    assert (win_loss(0, 1), win_loss(2, 1), win_loss(3, 0)) == ("1패", "2승 1패", "3승")


def test_style_ignores_differences_within_noise():
    """판수가 적어 흔들리는 폭 안의 차이는 강점·보완·성향으로 치지 않고, 뚜렷한 차이만 칩니다."""
    from erbot.records.style import Metric, _styles

    noisy = Metric.from_values("킬", [0, 12, 1, 11, 2, 10], 4.0, True)   # 평균 6(기준의 1.5배)이지만 들쭉날쭉
    steady = Metric.from_values("킬", [6, 6, 7, 5, 6, 6], 4.0, True)      # 평균 6, 고르게 높음
    assert noisy.ratio == steady.ratio == 1.5
    assert not noisy.clear() and not noisy.good() and "흔들리는 폭 안" in noisy.line()
    assert steady.clear() and steady.good() and "흔들리는 폭" not in steady.line()

    def ms(kills):
        return {"평균 등수": Metric("평균 등수", 4.0, 4.0, False), "TOP3 비율": Metric("TOP3 비율", 0.4, 0.4, True),
                "킬": kills, "TK(팀 킬 관여)": Metric("TK(팀 킬 관여)", 12, 10, True),
                "분당 딜": Metric("분당 딜", 1200, 900, True)}

    assert _styles(ms(steady))[0].startswith("공격형")
    noisy_all = {k: Metric.from_values(k, [v * 0.2, v * 1.8, v * 0.1, v * 1.9], v / 1.0, True)
                 for k, v in (("킬", 6.0), ("TK(팀 킬 관여)", 12.0), ("분당 딜", 1200.0))}
    noisy_all = {k: Metric(k, m.mine * 1.3, m.base, True, m.se) for k, m in noisy_all.items()}
    assert _styles({**ms(steady), **noisy_all})[0].startswith("균형형")


def _rich_player(rng, char: int, weapon: int, rank: int, *, credit_bonus: float = 0.0) -> dict:
    """등수가 좋을수록 오래 살고 분당 크레딧이 많은 가짜 참가자(분 단위 기록 포함). RP는 공식 점수표대로."""
    from erbot.gamedata.rank_rules import ELIMINATION_POINTS, SURVIVAL_POINTS

    seconds = int(1380 - (rank - 1) * 140 + rng.uniform(-60, 60))
    minutes = seconds // 60
    per_min = 62 + (4.5 - rank) * 2.5 + credit_bonus
    credits = [max(0, int(rng.gauss(per_min, 6))) for _ in range(minutes)] + [0] * (30 - minutes)
    tk = [min(20, int(i * (0.7 - rank * 0.03) + rng.uniform(0, 1.5))) for i in range(1, minutes + 1)]
    tk = [max(tk[: i + 1]) for i in range(len(tk))] + [0] * (20 - min(20, minutes))
    deaths = rng.randint(1, 4)
    team_kill = tk[min(19, minutes - 1)]
    eliminations = team_kill // 2
    in_game = SURVIVAL_POINTS[rank] + eliminations * ELIMINATION_POINTS[rank]
    p = _player(char, rank, weapon=weapon)
    p.update(
        playTime=seconds, duration=seconds, totalVFCredits=credits, totalTKPerMin=tk[:20], playerDeaths=deaths,
        creditRevivalCount=rng.randint(0, 1), equipmentGrade={str(i): 4 + (minutes > 12 + i) for i in range(5)},
        totalGainVFCredit=sum(credits), crGetAnimal=int(sum(credits) * 0.3), crGetMutant=0, monsterKill=30,
        mmrGainInGame=in_game, mmrLossEntryCost=-45, mmrGain=in_game - 45, teamElimination=eliminations,
        teamDownCanEliminate=0, teamDownCanNotEliminate=team_kill - eliminations,
        damageToPlayer=int(seconds * rng.uniform(10, 16)), damageFromPlayer=int(seconds * rng.uniform(12, 16)),
        viewContribution=int(seconds / 60 * rng.uniform(0.8, 1.6)), teamKill=team_kill,
        killer="player", killerCharacter="Tester", killerWeapon="Rapier", causeOfDeath="basicAttack", placeOfDeath="60",
    )
    return p


def test_play_diagnosis_report(meta_db, monkeypatch):
    """분석 리포트: RP 구조(생존 + 처치 - 입장료), 플레이스타일, RP 영향률이 높은 순서의 요인, 올리는 방법."""
    import random
    from dataclasses import replace

    from erbot.meta import factors
    from erbot.records import diagnosis
    from erbot.records.service import PlayerReport, PlayerSummary, summarize
    from tests.test_records import _match

    season = PlayerSummary("닉", SEASON, "현재 시즌", 30, 3, 0.1, 0.3, 4.6, 8.0, 3.0, mmr=6200, tier="메테오라이트")

    def mine(rng, n, bonus):
        out = []
        for i in range(n):
            raw = _rich_player(rng, 1, 5, 2 + i % 6, credit_bonus=bonus)
            out.append(replace(_match(raw["gameRank"], "테스트맨"), raw=raw, character_code=1, weapon_code=5,
                               play_seconds=raw["playTime"], deaths=raw["playerDeaths"], mmr_gain=raw["mmrGain"],
                               team_kills=raw["teamKill"]))
        return out

    rng = random.Random(7)
    games = mine(rng, 20, -9.0)
    report = PlayerReport("닉", season, games, summarize(games), summarize(games), "랭크", 20)
    assert diagnosis.diagnose(meta_db, report) is None          # 비교 기준이 없으면 분석하지 않음(예전 분석으로)

    def game():
        rows = []
        for rank in range(1, 9):
            rows += [_rich_player(rng, 1 + (i % 2), 5 if i % 2 == 0 else 1, rank) for i in range(3)]
        return rows

    api = FakeApi({gid: game() for gid in range(1, 91)})
    asyncio.run(MetaCollector(api, meta_db, daily_games=200, pause=0).run(120))
    monkeypatch.setattr(factors, "ROLE_FACTOR_MIN", 100)
    refresh_summaries(meta_db, force_factors=True)
    band, patch, weights = factors.importance(meta_db, 6200)
    credit, view = weights.one("credit_8m", None), weights.one("view_pm", None)
    assert band == "다이아몬드~메테오라이트" and credit.gap > 0.5                 # 크레딧이 많을수록 등수가 좋은 자료
    assert credit.rp_gap > diagnosis.RP_REFERENCE                                # 그래서 판 안에서 버는 RP도 많음
    assert abs(view.rp_gap) < diagnosis.RP_REFERENCE                             # 시야는 성적과 무관하게 만든 자료
    monkeypatch.setattr(diagnosis, "MIN_POPULATION", 1000)
    result = diagnosis.diagnose(meta_db, report)
    text, detail = result.report, result.details
    assert text.startswith("**닉 · 랭크 최근 20판 · 메테오라이트 (6,200 RP)**\n**🧭 ")
    assert "평균 수준이라 RP가 제자리** (1등 0번 · 6등 이하 6번)" in text.splitlines()[1]
    assert len(text) < 1900                                                      # 디스코드 메시지 하나에 들어감
    rp = text[text.index("**💰 RP가 벌리는 곳, 새는 곳**"):text.index("**🎭 플레이스타일: ")]
    assert "- 생존 점수 **" in rp and "- 처치 점수 **" in rp and "팀 킬 " in rp and "- 입장료 **-45** → 순 **" in rp
    style = text[text.index("**🎭 플레이스타일: "):text.index("**📊 RP 영향률이 높은 순서로 본 내 위치**")]
    assert "- 점수 출처: **" in style and "- 기복: **" in style and "- 교전 시점: **" in style
    assert "- 킬 관여: **" in style
    main = text[text.index("**📊 RP 영향률이 높은 순서로 본 내 위치**"):text.index("**🎯 RP 올리려면**")]
    assert "🔴 8분 크레딧 **" in main and "하위 약" in main and "· RP 영향률 높음 (" in main
    assert " RP\n" not in main and "괄호는 같은 실험체·같은 점수대 평균" in main      # 'N RP' 대신 영향률 점수
    assert "판당 RP 차이를 100점 만점으로 매긴 점수 (높음 50점 이상 · 보통 25점 이상)" in main
    assert "분당 시야 점수" not in main and "분당 딜" not in main               # 참고 지표는 리포트에 싣지 않음
    order = [line.split(" ")[2] for line in main.splitlines() if line[:1].isdigit()]
    assert len(order) >= 3
    tips = text[text.index("**🎯 RP 올리려면**"):text.index("**🎮 실험체**")]
    assert "8분 크레딧: " in tips and "시야" not in tips and "분당 딜" not in tips
    assert "**🎮 실험체** 테스트맨 20판 · 판당 " in text
    assert "**🛠 빌드(테스트맨)** 지금 빌드가 같은 점수대 정석이에요" in text
    assert "**💀 죽는 패턴** 판당 데스 " in text and "자주 잡힌 상대 Tester(레이피어) 20번" in text
    assert text.splitlines()[-1].startswith("📌 랭크 · 이번 시즌 최근 20판 · 비교: RP 5,200~7,200 구간")
    assert "중요도" not in text and "단정" not in text and "흔들리는 폭" not in text
    # 근거 자료: 요인 전체와 참고 지표, 그리고 한 줄로 줄였던 부분의 자세한 줄
    assert "[요인 전체]" in detail and "초반 성장(8분까지 번 크레딧)" in detail
    ref = detail[detail.index("[참고 지표"):detail.index("[킬 관여율]")]
    assert "분당 시야 점수" in ref and "분당 딜" in ref
    assert "[처치 구성]" in detail and "[최근 흐름]" in detail and "[실험체별 성적]" in detail
    assert "- 테스트맨 20판: 평균" in detail and "→ " in detail[detail.index("[실험체별 성적]"):]
    assert "[주 실험체 빌드: 테스트맨]" in detail and "첫 무기" in detail and "가장 많이 씀 시험 투척기" in detail
    assert "→ 제안: 지금 선택이 같은 점수대 정석" in detail
    assert "[탈락 시점]" in detail and "[사망 기록]" in detail and "나를 처치한 실험체" in detail
    # 기준과 같은 수준으로 번 사람은 크레딧이 보완으로 나오지 않음
    ok = mine(random.Random(11), 20, 0.0)
    text2 = diagnosis.diagnose(meta_db, PlayerReport("닉", season, ok, summarize(ok), summarize(ok), "랭크", 20)).report
    assert "🔴 8분 크레딧" not in text2 and "8분 크레딧: " not in text2[text2.index("**🎯 RP 올리려면**"):]
    # 일반 게임은 RP가 없어 RP 구조와 스타일을 빼고, 등수 영향으로 봄
    normal = diagnosis.diagnose(meta_db, PlayerReport("닉", season, games, summarize(games), summarize(games),
                                                     "일반", 20), "일반").report
    assert "💰" not in normal and "🎭" not in normal and "**🎯 먼저 해 볼 것**" in normal
    assert normal.startswith("**닉 · 일반 최근 20판**")
    assert "· 등수 영향률 " in normal and "평균 등수 차이를 100점 만점으로 매긴 점수" in normal


def test_parse_role_aliases():
    from erbot.gamedata.constants import parse_role

    assert parse_role("서포터") == parse_role("서폿") == parse_role("지원가 실험체") == ("Supporter",)
    assert parse_role("브루저") == ("Warrior",) and parse_role("원딜") == ("Marksman",)
    assert parse_role("딜러") == ("Mage", "Marksman") and parse_role("") is None
    assert "역할군을 모릅니다" in parse_role("정글")


def test_stats_by_role(meta_db):
    """테스트맨: 주 역할 스킬 딜러·보조 역할 지원가, 다른맨: 전사(브루저)."""
    from erbot.meta.vision import vision_stats

    _load(meta_db, {101: "2025-03-02T15:00:00.000+0900", 102: "2025-03-02T16:00:00.000+0900"})
    stats = MetaStats(meta_db)
    brawler = stats.ranking("pick", min_games=1, tier="전체", role="브루저")
    assert "역할군 전사(브루저)" in brawler and "다른맨" in brawler and "테스트맨" not in brawler
    support = stats.ranking("pick", min_games=1, tier="전체", role="서포터")
    assert "테스트맨(투척) [보조 역할]" in support and "다른맨" not in support
    assert "보조 역할 1명(테스트맨)" in support and "무기군에 따라" in support
    assert "역할군을 모릅니다" in stats.ranking(role="정글")
    assert "실제 값 순서" in stats.ranking("pick", min_games=1, tier="전체")   # role 없으면 그대로

    roles = stats.role_stats(tier="전체")
    lines = {ln.split(" (")[0]: ln for ln in roles.splitlines() if ln.startswith("- ")}
    assert set(lines) == {"- 스킬 딜러", "- 전사(브루저)"}           # 주 역할 기준: 한 판은 한 역할군에만
    assert "2판" in lines["- 스킬 딜러"] and "14판" in lines["- 전사(브루저)"]
    assert "픽 비중 12.5%" in lines["- 스킬 딜러"] and "많이 한 실험체: 테스트맨" in lines["- 스킬 딜러"]

    one = stats.character_stats("테스트맨", tier="전체")
    assert "- 역할군: 스킬 딜러(보조: 지원가(서포터))" in one

    meta_db.execute("UPDATE mt_player SET view_score = 30 - game_rank, play_seconds = 1200")
    text = vision_stats(stats, tier="전체")
    assert "[역할군별 평균 (주 역할 기준)]" in text and "스킬 딜러: 시야 점수 29.0" in text
    only = vision_stats(stats, tier="전체", role="서포터")
    assert only.startswith("역할군 지원가(서포터) 시야 점수와 성적") and "플레이어 기록 2개" in only
    assert "[역할군별 평균" not in only


def test_role_stats_without_role_data(meta_db):
    _load(meta_db, {101: "2025-03-02T15:00:00.000+0900"})
    meta_db.execute("UPDATE gd_character SET role1 = NULL, role2 = NULL")
    stats = MetaStats(meta_db)
    assert "역할군 정보가 아직 없습니다" in stats.role_stats(tier="전체")
    assert "역할군 정보가 아직 없습니다" in stats.ranking(role="탱커", tier="전체")


def test_runner_rests_when_new_games_are_scarce(meta_db, normal_db, monkeypatch):
    """호출만 많이 쓰고 새 경기가 거의 안 나오면 그 모드는 한동안 건너뜁니다."""
    from erbot.meta import runner as runner_mod
    from erbot.meta.collector import RANKED, CollectReport

    now = [0.0]
    reports = [CollectReport(mode="랭크", games=3, calls=400), CollectReport(mode="랭크", games=200, calls=400)]
    runs = []

    class FakeCollector:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, batch, max_calls):
            runs.append(now[0])
            return reports[min(len(runs) - 1, 1)]

    monkeypatch.setattr(runner_mod, "MetaCollector", FakeCollector)
    runner = runner_mod.MetaRunner(None, meta_db, "unused", daily={RANKED: 100}, keep_patches=3,
                                   clock=lambda: now[0], rest_seconds=900)
    asyncio.run(runner.step())                 # 400번 불러 3판: 쉬기 시작
    now[0] = 300
    assert asyncio.run(runner.step()) == []    # 쉬는 중이라 건너뜀
    now[0] = 901
    assert len(asyncio.run(runner.step())) == 1 and runs == [0.0, 901]
    now[0] = 1000
    assert len(asyncio.run(runner.step())) == 1   # 400번에 200판이면 쉬지 않음


def test_verdict_uses_contrast_when_cause_and_rp_direction_disagree():
    from types import SimpleNamespace

    from erbot.records.diagnosis import _verdict

    def verdict(surv, kill, net):
        return _verdict(SimpleNamespace(surv=surv, kill=kill, base_surv=14, base_kill=50, net=net, tk=10, base_tk=9))

    # 까닭과 결과가 같은 쪽이면 '~해서'
    assert verdict(8, 40, -11) == "생존 점수와 처치 점수 모두 같은 점수대보다 낮아 RP가 내려가는 중"
    assert verdict(8, 51, 0) == "킬은 내는데 하위권 마감이 잦아 RP가 제자리"
    assert verdict(17, 56, 12) == "생존 점수와 처치 점수 모두 같은 점수대보다 높아 RP가 오르는 중"
    # 어긋나면 '~하지만'(입장료가 싼 낮은 티어는 평균보다 덜 벌어도 오름)
    assert verdict(8, 40, 12) == "생존 점수와 처치 점수 모두 같은 점수대보다 낮지만 RP는 오르는 중"
    assert verdict(17, 50, -7) == "등수를 같은 점수대보다 잘 지키지만 RP는 내려가는 중"
    assert verdict(14, 50, 9) == "생존 점수와 처치 점수 모두 같은 점수대 평균 수준이고 RP는 오르는 중"


def test_runner_opens_its_own_ranked_connection(meta_db):
    """봇은 랭크 수집에 답변용 연결을 넘기지 않습니다(None). 순환이 전용 연결을 열어 씁니다."""
    from erbot.meta.collector import RANKED
    from erbot.meta.runner import MetaRunner

    opened = []

    def connect_ranked(url):
        opened.append(url)
        return meta_db

    runner = MetaRunner(MixedApi({101: _game()}), None, "db-url", daily={RANKED: 3}, keep_patches=3, batch=1,
                        connect_ranked=connect_ranked, pause=0)
    assert [r.games for r in asyncio.run(runner.step())] == [1]
    asyncio.run(runner.step())
    assert opened == ["db-url"]                                  # 한 번 열어 계속 씀


def test_factors_are_recomputed_only_after_enough_new_games(meta_db):
    from erbot.meta import factors

    def add_games(first_id, count, collected):
        meta_db.executemany(
            "INSERT INTO mt_game(game_id, season_id, patch, started_at, players, collected_at)"
            f" VALUES (%s, %s, '9.9', now(), 24, now() - interval '{collected}')",
            [(gid, SEASON) for gid in range(first_id, first_id + count)])

    def computed(ago):
        meta_db.execute("DELETE FROM mt_role_factor WHERE patch = '9.9'")
        meta_db.execute(
            "INSERT INTO mt_role_factor(patch, band, role, key, n, lo_rank, hi_rank, lo_top3, hi_top3, sd,"
            f" computed_at) VALUES ('9.9', '전체', '', 'credit_8m', 500, 5, 4, 0.3, 0.4, 1, now() - interval '{ago}')")

    assert factors._factors_due(meta_db, "9.9")                  # 계산한 적 없음
    add_games(1000, 100, "2 days")
    computed("1 hour")
    add_games(2000, 50, "1 minute")
    assert not factors._factors_due(meta_db, "9.9")              # 방금 계산함: 새 경기가 많아도 기다림
    computed("7 hours")
    assert factors._factors_due(meta_db, "9.9")                  # 오래됐고 새 경기 50/150
    meta_db.execute("DELETE FROM mt_game WHERE game_id >= 2003")
    assert not factors._factors_due(meta_db, "9.9")              # 오래됐어도 새 경기 3/103이면 그대로 둠


def test_role_contribution_fields_are_stored_from_the_game_record():
    """군중 제어 시간, 아군 회복량, 보호막이 막은 피해는 DETAIL_COLUMNS 끝의 세 칸으로 저장됩니다."""
    from erbot.meta.collector import DETAIL_COLUMNS, detail

    row = dict(zip(DETAIL_COLUMNS, detail({
        "totalVFCredits": [10] * 15, "totalTKPerMin": [0] * 15, "ccTimeToPlayer": 31.2, "teamRecover": 7786,
        "damageOffsetedByShield_Player": 2504, "protectAbsorb": 3382}), strict=True))
    assert (row["cc_time"], row["team_heal"], row["shield_absorb"]) == (31.2, 7786, 2504)
    empty = dict(zip(DETAIL_COLUMNS, detail({"totalVFCredits": [10] * 15}), strict=True))
    assert (empty["cc_time"], empty["team_heal"], empty["shield_absorb"]) == (0, 0, 0)


def _role_case():
    """지원가(실험체 1)와 원거리 딜러(실험체 2)의 비교 기준과 역할군별 무게."""
    from types import SimpleNamespace

    from erbot.meta.factors import Grid, Importance, Weights

    def cell(dmg, heal, cc):
        return {"dmg_pm": (100, dmg * 100.0), "team_heal_pm": (100, heal * 100.0), "cc_pm": (100, cc * 100.0),
                "credit_revive": (100, 50.0)}

    grid = Grid({(1, tb): cell(300, 400, 3.0) for tb in range(8, 30)}
                | {(2, tb): cell(900, 0, 1.5) for tb in range(8, 30)})

    def imp(key, rp_gap, sd):
        return Importance(key, 5000, 5.0, 4.0, 0.3, 0.4, sd, 0.0, rp_gap)

    weights = Weights("전체", {
        ("전체", "Supporter", "dmg_pm"): imp("dmg_pm", 24, 150), ("전체", "Marksman", "dmg_pm"): imp("dmg_pm", 40, 300),
        ("전체", "Supporter", "team_heal_pm"): imp("team_heal_pm", 30, 150),
        ("전체", "Marksman", "team_heal_pm"): imp("team_heal_pm", 30, 150),
        ("전체", "Supporter", "cc_pm"): imp("cc_pm", 20, 1.0),
        ("전체", "", "credit_revive"): imp("credit_revive", -26, 0.7)})

    def match(character, dmg, heal=0, cc=0.0, minutes=15):
        raw = {"playTime": minutes * 60, "damageToPlayer": dmg * minutes, "teamRecover": heal * minutes,
               "ccTimeToPlayer": cc * minutes, "creditRevivalCount": 0}
        return SimpleNamespace(raw=raw, character_code=character, play_seconds=minutes * 60)

    return grid, weights, match, {1: "Supporter", 2: "Marksman"}


def test_metrics_are_chosen_and_weighted_by_role():
    """지원가는 같은 지원가 평균과 비교하고, 회복·군중 제어는 그 역할군의 판에서만 잽니다. 딜러에게는 싣지 않습니다."""
    from erbot.records import diagnosis

    grid, weights, match, roles = _role_case()
    support = [match(1, 200, heal=200, cc=3.0) for _ in range(8)]        # 딜은 지원가 평균보다 낮고, 회복은 절반
    got = {x.factor.key: x for x in diagnosis.evaluate(grid, weights, support, roles)}
    assert got["dmg_pm"].base == 300                                      # 딜러 평균(900)이 아니라 같은 실험체 평균
    assert got["dmg_pm"].reference                                        # 지원가의 딜은 낮아도 약점으로 지목하지 않음
    assert got["team_heal_pm"].verdict == "보완" and not got["team_heal_pm"].reference
    assert "cc_pm" in got and got["cc_pm"].role == "Supporter"
    assert diagnosis.role_basis(support, roles) == "지원가"
    low_cc = [match(1, 300, heal=400, cc=1.0) for _ in range(8)]         # 군중 제어만 뚜렷하게 낮음(영향률 20점)
    got = {x.factor.key: x for x in diagnosis.evaluate(grid, weights, low_cc, roles)}
    assert got["cc_pm"].clear and got["cc_pm"].verdict == "보완 경향"    # 영향률이 낮은 지표는 🔴까지 주지 않음

    dealer = [match(2, 600, cc=0.5) for _ in range(8)]
    got = {x.factor.key: x for x in diagnosis.evaluate(grid, weights, dealer, roles)}
    assert got["dmg_pm"].verdict == "보완" and not got["dmg_pm"].reference
    assert "team_heal_pm" not in got and "cc_pm" not in got               # 딜러에게는 회복·군중 제어를 싣지 않음
    assert got["credit_revive"].imp.rp_gap == 26                          # 역할군 줄이 없으면 전체 값을 씀
    weights.rows[("전체", "Marksman", "dmg_pm")].hi_rp = -40.0            # 좋은 쪽이 오히려 덜 버는 지표는 참고로만
    assert diagnosis.evaluate(grid, weights, dealer, roles)[-1].factor.key and all(
        x.reference for x in diagnosis.evaluate(grid, weights, dealer, roles) if x.factor.key == "dmg_pm")
    weights.rows[("전체", "Marksman", "dmg_pm")].hi_rp = 40.0

    # 여러 역할군을 하면 판 수대로 섞고, 회복은 지원가 판만 잽니다. 판이 5판이 안 되면 싣지 않습니다
    mixed = [match(1, 300, heal=400, cc=3.0) for _ in range(6)] + [match(2, 900) for _ in range(18)]
    got = {x.factor.key: x for x in diagnosis.evaluate(grid, weights, mixed, roles)}
    assert got["dmg_pm"].imp.rp_gap == 36 and got["team_heal_pm"].games == 6      # (24*6 + 40*18) / 24
    assert not got["dmg_pm"].reference                                             # 주로 딜러를 했으니 딜은 그대로 봄
    assert diagnosis.role_basis(mixed, roles) == "원거리 딜러"                      # 25% 이하인 역할군은 기준에 안 적음
    few = [match(1, 300, heal=400) for _ in range(3)] + [match(2, 900) for _ in range(18)]
    assert "team_heal_pm" not in {x.factor.key for x in diagnosis.evaluate(grid, weights, few, roles)}


def test_tips_follow_the_role():
    from erbot.meta.factors import FACTOR_BY_KEY

    dmg, trade = FACTOR_BY_KEY["dmg_pm"], FACTOR_BY_KEY["trade"]
    assert "진입한 뒤에도" in dmg.tip_for("Tanker") and "딜을 더 넣으세요" in dmg.tip_for("Mage")
    assert "먼저 맞고 시작하는" not in trade.tip_for("Tanker") and "먼저 맞고 시작하는" in trade.tip_for(None)
    assert dmg.aside == trade.aside == ("Supporter",)
    assert FACTOR_BY_KEY["team_heal_pm"].roles == ("Supporter", "Tanker")
