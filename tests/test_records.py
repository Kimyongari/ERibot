from datetime import UTC, datetime, timedelta

import pytest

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
