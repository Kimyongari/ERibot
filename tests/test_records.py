from datetime import UTC, datetime, timedelta

import pytest

from erbot.common.er_api import ErApiNotFound
from erbot.records import card, views
from erbot.records.service import MatchRecord, PlayerReport, PlayerSummary, summarize

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


def _match(rank: int, character: str, *, gain: int = 10, damage: int = 20000, hours: int = 1,
           season: int | None = 43, first: str = "NTW-20") -> MatchRecord:
    return MatchRecord(
        game_id=rank, started_at=NOW - timedelta(hours=hours), mode="랭크", ranked=True,
        character=character, weapon="투척", level=20, rank=rank, victory=rank == 1,
        team_kills=10, kills=3, assists=4, deaths=1, damage=damage, mmr_gain=gain, mmr_after=8000,
        play_seconds=1200, core_trait="벽력", items=["체이서", "핏빛 망토"], season_id=season,
        first_items={"무기": first, "옷": "어사의"},
    )


def test_summarize_recent_games():
    matches = [_match(1, "아드리아나", gain=50), _match(3, "카티야", gain=20), _match(7, "아드리아나", gain=-40)]
    r = summarize(matches)
    assert (r.games, r.wins, r.top3, r.ranks) == (3, 1, 2, [1, 3, 7])
    assert r.avg_rank == pytest.approx(11 / 3)
    assert r.rp_change == 30
    top = r.characters[0]
    assert (top.name, top.games, top.wins, top.rp_change) == ("아드리아나", 2, 1, 10)


def test_text_helpers():
    assert views.ago(NOW - timedelta(minutes=5), NOW) == "5분 전"
    assert views.ago(NOW - timedelta(hours=3), NOW) == "3시간 전"
    assert views.ago(NOW - timedelta(days=2), NOW) == "2일 전"
    assert views.rank_strip([1, 2, 3, 7]) == "🥇 🥈 🥉 7"
    assert views.top_pct(0.0) == "0.1% 이내"
    assert views.signed(-46) == "-46"


def _report(matches):
    season = PlayerSummary("닉", 43, "현재 시즌", 10, 2, 0.2, 0.5, 3.5, 3.0, 4.0, mmr=8000, rank=10,
                           rank_percent=0.01)
    this_season = [m for m in matches if m.season_id in (None, 43)]
    return PlayerReport("닉", season, matches, summarize(matches), summarize(this_season) if this_season else None)


def test_report_text_has_summary_and_rows():
    text = views.render_report(_report([_match(1, "아드리아나"), _match(5, "카티야")]))
    assert "이번 시즌 2게임" in text and "순위 흐름(최신순): 1 5" in text
    assert "#5 랭크" in text and "TK 10 / K 3 / A 4" in text


def test_report_marks_last_season_and_first_items():
    matches = [_match(1, "루치아"), _match(5, "루치아", first="다른 총"), _match(3, "루치아"),
               _match(2, "피오라", season=42, hours=24 * 60)]
    text = views.render_report(_report(matches))
    assert "이번 시즌 3게임" in text and "지난 시즌 경기 1개" in text
    assert "[지난 시즌]" in text and text.count("[지난 시즌]") == 1
    assert "루치아 칸별 첫 장비(최근 3판 중 가장 많이): 무기 NTW-20 2/3, 옷 어사의 3/3" in text
    assert "첫 무기 NTW-20" in text
    only_old = views.render_report(_report([_match(2, "피오라", season=42)]))
    assert "모두 지난 시즌" in only_old


def test_summary_rank_precision():
    assert views.rank_text(4.0) == "약 4위(API 반올림 값)" and views.rank_text(3.84) == "3.84"


def test_card_renders_png():
    try:
        png = card.render_report_card(_report([_match(i % 8 + 1, "아드리아나") for i in range(20)]))
    except card.FontNotFound:
        pytest.skip("한글 폰트 없음")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def _icon_dir(tmp_path):
    from PIL import Image

    for rel in ("character/Jackie.png", "Weapons/01. Dagger/017. Scarlet Dagger.png",
                "Armor/01. Chest/006. Miltary Suit.png", "Armor/04. Leg/021. SCV (Self-Controlled Vehicle).png",
                "Loadout/01. Havoc/01. Frailty Infliction.png", "Loadout/01. Havoc/Havoc1.png",
                "RankTier/06. Diamond.png"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (60, 80), (200, 50, 50, 255)).save(path)
    return tmp_path


def test_icon_index_matches_english_names(tmp_path):
    from erbot.records.icons import Icons, build_index, write_index

    root = _icon_dir(tmp_path)
    english = {"Character/Name/1": "Jackie", "Item/Name/101701": "Scarlet Dagger - Crimson",
               "Item/Name/202205": "Military Suit", "Item/Name/204415": "SCV", "Item/Name/999": "Commander's Armor",
               "Trait/Name/7000201": "Frailty Infliction", "Item/Name/202415_D": "x"}
    index = build_index(root, english)
    assert index["character"] == {"1": "character/Jackie.png"}
    assert set(index["item"]) == {"101701", "202205", "204415"}   # 변형·오타·괄호는 맞추고, 없는 장비는 뺌
    assert index["trait"]["7000201"].endswith("Frailty Infliction.png")
    assert index["trait_group"]["파괴"].endswith("Havoc1.png") and index["tier"]["다이아몬드"].endswith("Diamond.png")
    write_index(root, english)
    ic = Icons(root)
    img = ic.get("character", 1, 48, cover=True)
    assert img is not None and img.size == (48, 48)
    assert ic.get("item", 202205, 40).size == (40, 40)
    assert ic.get("item", 12345, 40) is None and ic.get("item", None, 40) is None


def test_card_draws_icons_and_falls_back(tmp_path):
    from erbot.records.icons import Icons, write_index

    root = _icon_dir(tmp_path)
    write_index(root, {"Character/Name/1": "Jackie", "Item/Name/202205": "Military Suit"})
    m = _match(1, "재키")
    m.character_code, m.item_codes, m.item_grades = 1, [202205, 77777], ["Epic", "Legend"]
    m.core_trait_code, m.sub_trait_codes = 7000201, [7010101]
    try:
        with_icons = card.render_report_card(_report([m, _match(4, "카티야")]), Icons(root))
        without = card.render_report_card(_report([m]), Icons(tmp_path / "none"))
    except card.FontNotFound:
        pytest.skip("한글 폰트 없음")
    assert with_icons[:4] == without[:4] == b"\x89PNG"


def test_new_item_images_from_patch_notes():
    from erbot.records.icons import new_item_images

    html = ('<div><p><img src="https://cdn.playeternalreturn.com/2026/11/02.+Generator.png"/></p>'
            "<p>제너레이터 (신규 전설 등급)</p></div>"
            '<p><img src="https://evil.example/x.png"/>펄스 자켓 (신규 영웅 등급)</p>'
            "<p>공격력 10 (신규)</p>")
    assert new_item_images([html]) == {"제너레이터": "https://cdn.playeternalreturn.com/2026/11/02.+Generator.png"}


def test_game_review_compares_with_decimal_averages():
    from decimal import Decimal

    from erbot.records.game_review import _vs

    assert _vs(120.0, Decimal("100")) == " (평균 대비 +20%)" and _vs(5, None) == ""


class _NicknameApi:
    """닉네임 조회만 흉내: known에 있는 닉네임만 찾음. down이면 전부 없다고 함(점검 중)."""

    def __init__(self, known: set[str]) -> None:
        self.known, self.down, self.calls = known, False, []

    async def user_id(self, nickname: str) -> str:
        from erbot.common.er_api import ErApiNotFound

        self.calls.append(nickname)
        if self.down or nickname not in self.known:
            raise ErApiNotFound(nickname)
        return f"uid-{nickname}"


def test_lookup_blocked_during_maintenance_is_not_reported_as_missing(conn):
    import asyncio

    from erbot.records.service import PlayerNotFound, RecordsService, RecordsUnavailable

    api = _NicknameApi({"응가링가"})
    service = RecordsService(api, conn)
    with pytest.raises(PlayerNotFound):           # 확인할 닉네임이 아직 없으면 그냥 '없음'
        asyncio.run(service._user_id("없는사람"))
    assert asyncio.run(service._user_id("응가링가")) == "uid-응가링가"
    with pytest.raises(PlayerNotFound) as missing:  # 진짜 없는 닉네임: 아는 닉네임은 찾아지므로 '없음'
        asyncio.run(service._user_id("없는사람"))
    assert not isinstance(missing.value, RecordsUnavailable)
    api.down = True
    other = RecordsService(api, conn)               # 다른 프로세스도 DB에 남긴 닉네임으로 확인
    with pytest.raises(RecordsUnavailable):
        asyncio.run(other._user_id("코깜기니"))
    assert api.calls[-2:] == ["코깜기니", "응가링가"]


class _PagedApi:
    """최근 경기 목록을 10판씩 돌려주는 가짜 API. games는 최신 순 (모드, 시즌)."""

    def __init__(self, games: list[tuple[int, int]]) -> None:
        self.games, self.calls = games, 0

    async def user_games(self, uid, cursor=None):
        self.calls += 1
        start = cursor or 0
        page = [{"gameId": start + i + 1, "matchingMode": mode, "seasonId": sid, "gameRank": 3}
                for i, (mode, sid) in enumerate(self.games[start:start + 10])]
        nxt = start + 10 if start + 10 < len(self.games) else None
        return page, nxt


def _paged_service(conn, games):
    import asyncio  # noqa: F401

    from erbot.records.service import RecordsService

    api = _PagedApi(games)
    service = RecordsService(api, conn)

    async def summary(nickname):
        return PlayerSummary(nickname, 30, "현재 시즌", 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0)

    async def user_id(nickname):
        return "uid"

    service.summary, service._user_id = summary, user_id
    return api, service


def test_mode_report_reads_up_to_100_and_stops_at_last_season(conn):
    import asyncio

    # 랭크 120판(이번 시즌)과 일반 30판이 섞임: 100판을 채울 때까지만 훑음
    api, service = _paged_service(conn, [(3, 30), (3, 30), (3, 30), (2, 0)] * 40 + [(3, 29)] * 50)
    report = asyncio.run(service.mode_report("닉", "랭크", 100, max_pages=20))
    assert len(report.matches) == 100 and not report.complete and api.calls == 14
    # 이번 시즌 랭크가 23판뿐: 지난 시즌 경기가 나온 쪽에서 멈추고 '다 모음'으로 표시
    api, service = _paged_service(conn, [(3, 30)] * 23 + [(3, 29)] * 200)
    report = asyncio.run(service.mode_report("닉", "랭크", 100, max_pages=20))
    assert len(report.matches) == 23 and report.complete and api.calls == 3


class _EmptyAccountApi:
    """계정은 있는데 경기 기록이 없는 닉네임: 닉네임 조회는 되고 전적·경기 목록은 '없음'(404)으로 답함."""

    async def user_id(self, nickname):
        return "uid"

    async def data_table(self, name):
        return [{"seasonID": 43, "isCurrent": 1, "seasonStart": "2026-10-22 00:00:00"}]

    async def user_stats(self, uid, season_id, matching_mode=3):
        raise ErApiNotFound("Not Found")

    async def user_games(self, uid, cursor=None):
        raise ErApiNotFound("Not Found")


def test_account_without_games_is_an_empty_record_not_an_api_outage(conn):
    import asyncio

    from erbot.records.service import RecordsService

    service = RecordsService(_EmptyAccountApi(), conn)
    report = asyncio.run(service.mode_report("빈계정", "랭크", 40))
    assert report.matches == [] and report.complete and report.season.ranked_games == 0
    assert asyncio.run(service.recent_matches("빈계정")) == []
    text = views.render_mode_report(report, 20)
    assert "빈계정" in text and "응답하지" not in text
