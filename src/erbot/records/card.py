"""최근 경기 전적 카드(PNG).

dak.gg 매치 히스토리처럼 한 경기를 한 줄로 보여 줍니다. 게임 그림 없이 글자와 색만 씁니다.
한글 폰트가 없으면 FontNotFound를 내고, 호출한 쪽이 텍스트로 대신 보여 줍니다.
"""

import io
import os
from dataclasses import dataclass
from functools import cache

from PIL import Image, ImageDraw, ImageFont

from erbot.records.service import MatchRecord, PlayerReport
from erbot.records.views import ago, pct, signed, top_pct

# (경로, 보통 굵기 index, 굵게 index 또는 굵은 파일)
_NANUM = "/usr/share/fonts/truetype/nanum/"
_NOTO = "/usr/share/fonts/opentype/noto/"
FONT_CANDIDATES: list[tuple[str, int, str | int]] = [
    (_NANUM + "NanumGothic.ttf", 0, _NANUM + "NanumGothicBold.ttf"),       # Docker(fonts-nanum)
    ("/System/Library/Fonts/AppleSDGothicNeo.ttc", 0, 6),                    # macOS
    (_NOTO + "NotoSansCJK-Regular.ttc", 1, _NOTO + "NotoSansCJK-Bold.ttc"),  # 그 밖의 Linux
]

WIDTH = 1160
PAD = 24
HEADER_H = 192
COLUMNS = ((PAD, "순위"), (96, "모드 · 언제"), (230, "실험체"), (410, "TK / K / A"), (540, "딜량"),
           (700, "RP"), (810, "핵심 증강 / 최종 장비"))
ROW_H = 60
BG = "#16181d"
ROW_BG = ("#1f2229", "#1b1e24")
TEXT = "#e8eaed"
SUB = "#9aa0a6"
GOLD = "#f5c542"
BLUE = "#4ea1ff"
GRAY = "#5f6368"
GREEN = "#34d399"
RED = "#f87171"
BAR = "#3b82f6"


class FontNotFound(RuntimeError):
    pass


@dataclass(frozen=True)
class _Fonts:
    regular: str
    regular_index: int
    bold: str
    bold_index: int

    def get(self, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
        if bold:
            return ImageFont.truetype(self.bold, size, index=self.bold_index)
        return ImageFont.truetype(self.regular, size, index=self.regular_index)


@cache
def _fonts() -> _Fonts:
    override = os.getenv("ERBOT_FONT")
    if override and os.path.exists(override):
        return _Fonts(override, 0, override, 0)
    for path, idx, bold in FONT_CANDIDATES:
        if os.path.exists(path):
            if isinstance(bold, int):
                return _Fonts(path, idx, path, bold)
            return _Fonts(path, idx, bold if os.path.exists(bold) else path, 0 if os.path.exists(bold) else idx)
    raise FontNotFound("한글 폰트를 찾지 못했습니다(ERBOT_FONT로 지정 가능)")


def _rank_color(m: MatchRecord) -> str:
    if m.victory or m.rank == 1:
        return GOLD
    return BLUE if m.rank <= 3 else GRAY


def _fit(draw: ImageDraw.ImageDraw, text: str, font, width: int) -> str:
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def render_report_card(report: PlayerReport) -> bytes:
    fonts = _fonts()
    f = {
        "title": fonts.get(30, True), "big": fonts.get(24, True), "mid_b": fonts.get(18, True),
        "mid": fonts.get(16), "small": fonts.get(14), "tiny": fonts.get(12),
    }
    matches = report.matches
    height = HEADER_H + ROW_H * max(1, len(matches)) + PAD
    img = Image.new("RGB", (WIDTH, height), BG)
    d = ImageDraw.Draw(img)
    _draw_header(d, report, f)
    max_damage = max((m.damage for m in matches), default=1) or 1
    for i, m in enumerate(matches):
        _draw_row(d, m, HEADER_H + i * ROW_H, i, max_damage, f)
    if not matches:
        d.text((PAD, HEADER_H + 18), "최근 90일 경기 기록이 없어요.", font=f["mid"], fill=SUB)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _draw_header(d: ImageDraw.ImageDraw, report: PlayerReport, f: dict) -> None:
    s, r = report.season, report.recent
    d.text((PAD, 18), report.nickname, font=f["title"], fill=TEXT)
    x = PAD + d.textlength(report.nickname, font=f["title"]) + 16
    if s.mmr is not None:
        rank = f"{s.mmr:,} RP · {s.rank or '-'}위 (상위 {top_pct(s.rank_percent)})"
        d.text((x, 28), rank, font=f["mid_b"], fill=GOLD)
    season = (f"{s.season_label} 랭크  {s.ranked_games}게임 · 승률 {pct(s.win_rate)} · "
              f"TOP3 {pct(s.top3_rate)} · 평균 #{s.avg_rank:.1f}") if s.ranked_games else "이번 시즌 랭크 기록 없음"
    d.text((PAD, 64), season, font=f["mid"], fill=SUB)
    if not report.matches:
        return
    recent = (f"최근 {r.games}게임  평균 #{r.avg_rank:.1f} · {r.wins}승 · TOP3 {r.top3}회 · "
              f"평균 TK {r.avg_team_kills:.1f} · 평균 딜 {r.avg_damage:,.0f} · RP {signed(r.rp_change)}")
    d.text((PAD, 92), recent, font=f["mid"], fill=TEXT)
    for x, label in COLUMNS:
        d.text((x, HEADER_H - 22), label, font=f["tiny"], fill=SUB)
    # 순위 흐름: 최신이 왼쪽
    bx = PAD
    for rank, m in zip(r.ranks, report.matches, strict=False):
        color = _rank_color(m)
        d.rounded_rectangle((bx, 124, bx + 30, 152), radius=6, fill=color if color != GRAY else "#2b2f37")
        label = str(rank)
        tw = d.textlength(label, font=f["small"])
        d.text((bx + 15 - tw / 2, 129), label, font=f["small"], fill=BG if color != GRAY else TEXT)
        bx += 36


def _draw_row(d: ImageDraw.ImageDraw, m: MatchRecord, y: int, i: int, max_damage: int, f: dict) -> None:
    d.rectangle((0, y, WIDTH, y + ROW_H - 2), fill=ROW_BG[i % 2])
    color = _rank_color(m)
    d.rectangle((0, y, 6, y + ROW_H - 2), fill=color)
    top, bottom = y + 9, y + 34

    d.text((PAD, y + 15), f"#{m.rank}", font=f["big"], fill=color if color != GRAY else TEXT)
    d.text((96, top), m.mode, font=f["mid_b"], fill=TEXT)
    d.text((96, bottom), f"{ago(m.started_at)} · {m.minutes}분", font=f["small"], fill=SUB)

    d.text((230, top), _fit(d, m.character, f["mid_b"], 170), font=f["mid_b"], fill=TEXT)
    d.text((230, bottom), f"{m.weapon} · Lv.{m.level}", font=f["small"], fill=SUB)

    d.text((410, top), f"{m.team_kills} / {m.kills} / {m.assists}", font=f["mid_b"], fill=TEXT)
    d.text((410, bottom), "TK / K / A", font=f["small"], fill=SUB)

    d.text((540, top), f"{m.damage:,}", font=f["mid_b"], fill=TEXT)
    bar = int(130 * m.damage / max_damage)
    d.rounded_rectangle((540, bottom + 6, 540 + 130, bottom + 12), radius=3, fill="#2b2f37")
    if bar > 0:
        d.rounded_rectangle((540, bottom + 6, 540 + bar, bottom + 12), radius=3, fill=BAR)

    if m.mmr_gain is not None:
        d.text((700, top), signed(m.mmr_gain), font=f["mid_b"], fill=GREEN if m.mmr_gain >= 0 else RED)
        d.text((700, bottom), f"{m.mmr_after:,} RP" if m.mmr_after else "RP", font=f["small"], fill=SUB)
    else:
        d.text((700, top), "-", font=f["mid_b"], fill=SUB)

    d.text((810, top), _fit(d, m.core_trait or "-", f["mid"], 330), font=f["mid"], fill=TEXT)
    d.text((810, bottom), _fit(d, " · ".join(m.items) or "-", f["tiny"], 330), font=f["tiny"], fill=SUB)
