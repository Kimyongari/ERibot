from datetime import UTC, datetime, timedelta

import pytest

from erbot.records import card, views
from erbot.records.service import MatchRecord, PlayerReport, PlayerSummary, summarize

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


def _match(rank: int, character: str, *, gain: int = 10, damage: int = 20000, hours: int = 1) -> MatchRecord:
    return MatchRecord(
        game_id=rank, started_at=NOW - timedelta(hours=hours), mode="랭크", ranked=True,
        character=character, weapon="투척", level=20, rank=rank, victory=rank == 1,
        team_kills=10, kills=3, assists=4, deaths=1, damage=damage, mmr_gain=gain, mmr_after=8000,
        play_seconds=1200, core_trait="벽력", items=["체이서", "핏빛 망토"],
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
    return PlayerReport("닉", season, matches, summarize(matches))


def test_report_text_has_summary_and_rows():
    text = views.render_report(_report([_match(1, "아드리아나"), _match(5, "카티야")]))
    assert "최근 2게임" in text and "순위 흐름(최신순): 1 5" in text
    assert "#5 랭크" in text and "TK 10 / K 3 / A 4" in text


def test_card_renders_png():
    try:
        png = card.render_report_card(_report([_match(i % 8 + 1, "아드리아나") for i in range(20)]))
    except card.FontNotFound:
        pytest.skip("한글 폰트 없음")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
