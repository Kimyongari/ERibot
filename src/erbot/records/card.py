"""최근 경기 전적 카드(PNG).

dak.gg 매치 히스토리처럼 한 경기를 한 줄로 보여 줍니다. 그림은 이터널 리턴 공식 팬키트(records/icons.py)의
실험체 초상, 장비, 특성, 티어 아이콘을 씁니다. 아이콘이 없으면(자산 폴더가 없거나 새 장비) 글자 표시로 대신합니다.
한글 폰트가 없으면 FontNotFound를 내고, 호출한 쪽이 텍스트로 대신 보여 줍니다.
"""

import io
import os
from dataclasses import dataclass
from functools import cache

from PIL import Image, ImageDraw, ImageFont

from erbot.records.icons import Icons, icons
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

WIDTH = 1150
PAD = 24
HEADER_H = 200
COLUMNS = ((PAD, "순위"), (100, "모드 · 언제"), (232, "실험체"), (400, "특성"), (498, "TK / K / A"), (600, "딜량"),
           (740, "RP"), (840, "최종 장비"))
ROW_H = 64
PORTRAIT = 48
ITEM = 44
TRAIT = 40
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
GRADE_COLOR = {"Mythic": "#ef4444", "Legend": "#f59e0b", "Epic": "#a855f7", "Rare": "#3b82f6",
               "Uncommon": "#22c55e", "Common": "#6b7280"}
GRADE_KO = {"Mythic": "신화", "Legend": "전설", "Epic": "영웅", "Rare": "희귀", "Uncommon": "고급", "Common": "일반"}
TRAIT_COLOR = {"파괴": "#ef4444", "저항": "#eab308", "지원": "#22c55e", "혼돈": "#a855f7"}
BADGE_COLORS = ("#2563eb", "#7c3aed", "#db2777", "#ea580c", "#0d9488", "#65a30d", "#0891b2", "#9333ea")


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


def render_report_card(report: PlayerReport, icon_set: Icons | None = None) -> bytes:
    fonts = _fonts()
    ic = icon_set if icon_set is not None else icons()
    f = {
        "title": fonts.get(30, True), "big": fonts.get(24, True), "mid_b": fonts.get(18, True),
        "mid": fonts.get(16), "small": fonts.get(14), "tiny": fonts.get(12), "tiny_b": fonts.get(12, True),
    }
    matches = report.matches
    height = HEADER_H + ROW_H * max(1, len(matches)) + PAD + 18
    img = Image.new("RGBA", (WIDTH, height), BG)
    d = ImageDraw.Draw(img)
    _draw_header(img, d, report, f, ic)
    max_damage = max((m.damage for m in matches), default=1) or 1
    for i, m in enumerate(matches):
        _draw_row(img, d, m, HEADER_H + i * ROW_H, i, max_damage, f, ic)
    if not matches:
        d.text((PAD, HEADER_H + 18), "최근 90일 경기 기록이 없어요.", font=f["mid"], fill=SUB)
    d.text((PAD, height - 22), "이미지: 이터널 리턴 공식 팬키트 · 에리봇은 님블뉴런과 관련 없는 팬 프로젝트입니다",
           font=f["tiny"], fill=GRAY)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _paste(img: Image.Image, icon: Image.Image | None, x: int, y: int) -> bool:
    if icon is None:
        return False
    img.paste(icon, (int(x), int(y)), icon)
    return True


def _rounded(icon: Image.Image, radius: int) -> Image.Image:
    mask = Image.new("L", icon.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, icon.width - 1, icon.height - 1), radius=radius, fill=255)
    out = icon.copy()
    out.putalpha(Image.composite(icon.getchannel("A"), mask, mask))
    return out


def _mix(color: str, weight: float, base: str = "#1b1e24") -> str:
    """color를 base 위에 weight만큼 섞은 색(장비 칸 배경)."""
    c = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(base[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(b[k] + (c[k] - b[k]) * weight):02x}" for k in range(3))


def _box_label(d: ImageDraw.ImageDraw, name: str, x: int, y: int, size: int, font) -> None:
    """아이콘이 없는 장비: 이름을 칸 안에 두 줄까지 가운데 정렬(넘치면 말줄임)."""
    words = name.replace("-", " ").split()
    lines: list[str] = []
    for w in words or [name]:
        if lines and d.textlength(lines[-1] + " " + w, font=font) <= size - 4:
            lines[-1] += " " + w
        else:
            lines.append(w)
    if len(lines) == 1 and d.textlength(lines[0], font=font) > size - 4:   # 띄어쓰기 없는 긴 이름은 글자 단위로 나눔
        text, lines = lines[0], [""]
        for ch in text:
            if d.textlength(lines[-1] + ch, font=font) > size - 4:
                lines.append("")
            lines[-1] += ch
    if len(lines) > 2:
        lines = [lines[0], _fit(d, " ".join(lines[1:]), font, size - 4)]
    lh = font.size + 2
    top = y + (size - lh * len(lines)) / 2
    for k, line in enumerate(lines):
        line = _fit(d, line, font, size - 4)
        d.text((x + (size - d.textlength(line, font=font)) / 2, top + k * lh), line, font=font, fill=TEXT)


def _draw_header(img: Image.Image, d: ImageDraw.ImageDraw, report: PlayerReport, f: dict, ic: Icons) -> None:
    s, r = report.season, report.recent
    x0 = PAD
    if s.tier and _paste(img, ic.get("tier", s.tier.split()[0], 72), PAD - 6, 10):
        x0 = PAD + 74
    d.text((x0, 16), report.nickname, font=f["title"], fill=TEXT)
    x = x0 + d.textlength(report.nickname, font=f["title"]) + 16
    if s.mmr is not None:
        tier = f"{s.tier} · " if s.tier else ""
        rank = f"{tier}{s.mmr:,} RP · {s.rank or '-'}위 (상위 {top_pct(s.rank_percent)})"
        d.text((x, 26), rank, font=f["mid_b"], fill=GOLD)
    season = (f"{s.season_label} 랭크  {s.ranked_games}게임 · 승률 {pct(s.win_rate)} · "
              f"TOP3 {pct(s.top3_rate)} · 평균 #{s.avg_rank:.1f}") if s.ranked_games else "이번 시즌 랭크 기록 없음"
    d.text((x0, 58), season, font=f["mid"], fill=SUB)
    if not report.matches:
        return
    recent = (f"최근 {r.games}게임  평균 #{r.avg_rank:.1f} · {r.wins}승 · TOP3 {r.top3}회 · "
              f"평균 TK {r.avg_team_kills:.1f} · 평균 딜 {r.avg_damage:,.0f} · RP {signed(r.rp_change)}")
    d.text((PAD, 96), recent, font=f["mid"], fill=TEXT)
    for x, label in COLUMNS:
        d.text((x, HEADER_H - 22), label, font=f["tiny"], fill=SUB)
    # 순위 흐름: 최신이 왼쪽. 순위는 3인 1팀의 팀 순위
    bx = PAD
    for rank, m in zip(r.ranks, report.matches, strict=False):
        color = _rank_color(m)
        d.rounded_rectangle((bx, 128, bx + 30, 156), radius=6, fill=color if color != GRAY else "#2b2f37")
        label = str(rank)
        tw = d.textlength(label, font=f["small"])
        d.text((bx + 15 - tw / 2, 133), label, font=f["small"], fill=BG if color != GRAY else TEXT)
        bx += 36


def _draw_row(img: Image.Image, d: ImageDraw.ImageDraw, m: MatchRecord, y: int, i: int, max_damage: int,
              f: dict, ic: Icons) -> None:
    d.rectangle((0, y, WIDTH, y + ROW_H - 2), fill=ROW_BG[i % 2])
    color = _rank_color(m)
    d.rectangle((0, y, 6, y + ROW_H - 2), fill=color)
    top, bottom = y + 11, y + 36

    d.text((PAD, y + 7), f"#{m.rank}", font=f["big"], fill=color if color != GRAY else TEXT)
    if m.game_id:   # 경기 번호: '/대화 68159308 피드백해줘'로 한 판 분석에 씀
        d.text((PAD, y + 40), str(m.game_id), font=f["tiny"], fill=SUB)
    d.text((100, top), m.mode, font=f["mid_b"], fill=TEXT)
    d.text((100, bottom), f"{ago(m.started_at)} · {m.minutes}분", font=f["small"], fill=SUB)

    # 실험체 초상(없으면 이니셜 배지) + 레벨
    py = y + (ROW_H - PORTRAIT) // 2 - 1
    portrait = ic.get("character", m.character_code, PORTRAIT, cover=True)
    if portrait is not None:
        d.rounded_rectangle((232, py, 232 + PORTRAIT, py + PORTRAIT), radius=8, fill="#2b2f37")
        _paste(img, _rounded(portrait, 8), 232, py)
        d.rounded_rectangle((232, py, 232 + PORTRAIT, py + PORTRAIT), radius=8, outline=color, width=2)
    else:
        badge = BADGE_COLORS[(m.character_code or len(m.character)) % len(BADGE_COLORS)]
        d.ellipse((232, py, 232 + PORTRAIT, py + PORTRAIT), fill=badge)
        initial = m.character[:1]
        tw = d.textlength(initial, font=f["mid_b"])
        d.text((232 + PORTRAIT / 2 - tw / 2, py + 13), initial, font=f["mid_b"], fill="#ffffff")
    lv = str(m.level)
    lw = d.textlength(lv, font=f["tiny_b"]) + 8
    d.rounded_rectangle((232 + PORTRAIT - lw + 4, py + PORTRAIT - 14, 232 + PORTRAIT + 4, py + PORTRAIT + 2),
                        radius=4, fill="#0f1115")
    d.text((232 + PORTRAIT - lw + 8, py + PORTRAIT - 14), lv, font=f["tiny_b"], fill=TEXT)
    d.text((290, top), _fit(d, m.character, f["mid_b"], 104), font=f["mid_b"], fill=TEXT)
    d.text((290, bottom), _fit(d, m.weapon, f["small"], 104), font=f["small"], fill=SUB)

    # 핵심 특성(크게) + 보조 특성 계열(작게)
    ty = y + (ROW_H - TRAIT) // 2 - 1
    group_color = TRAIT_COLOR.get(m.core_trait_group or "", GRAY)
    d.ellipse((400, ty, 400 + TRAIT, ty + TRAIT), fill="#0f1115", outline=group_color, width=2)
    if not _paste(img, ic.get("trait", m.core_trait_code, TRAIT - 8), 404, ty + 4):
        d.text((404, ty + 12), _fit(d, m.core_trait or "-", f["tiny"], TRAIT - 8), font=f["tiny"], fill=TEXT)
    for k, code in enumerate(m.sub_trait_codes[:4]):
        _paste(img, ic.get("trait", code, 18), 446 + (k % 2) * 20, ty + (k // 2) * 21)

    tka = f"{m.team_kills} / {m.kills} / {m.assists}"
    if d.textlength(tka, font=f["mid_b"]) > 94:   # 두 자리 수가 많으면 띄어쓰기를 빼서 딜량 칸과 겹치지 않게
        tka = tka.replace(" ", "")
    d.text((498, top), tka, font=f["mid_b"], fill=TEXT)
    d.text((498, bottom), "TK / K / A", font=f["small"], fill=SUB)

    d.text((600, top), f"{m.damage:,}", font=f["mid_b"], fill=TEXT)
    bar = int(120 * m.damage / max_damage)
    d.rounded_rectangle((600, bottom + 6, 600 + 120, bottom + 12), radius=3, fill="#2b2f37")
    if bar > 0:
        d.rounded_rectangle((600, bottom + 6, 600 + bar, bottom + 12), radius=3, fill=BAR)

    if m.mmr_gain is not None:
        d.text((740, top), signed(m.mmr_gain), font=f["mid_b"], fill=GREEN if m.mmr_gain >= 0 else RED)
        d.text((740, bottom), f"{m.mmr_after:,} RP" if m.mmr_after else "RP", font=f["small"], fill=SUB)
    else:
        d.text((740, top), "-", font=f["mid_b"], fill=SUB)

    # 최종 장비: 등급 색 칸 위에 장비 그림(없으면 이름 글자)
    iy = y + (ROW_H - ITEM) // 2 - 1
    for k, name in enumerate(m.items[:5]):
        x = 840 + k * (ITEM + 6)
        grade = m.item_grades[k] if k < len(m.item_grades) else None
        gcolor = GRADE_COLOR.get(grade or "", GRAY)
        d.rounded_rectangle((x, iy, x + ITEM, iy + ITEM), radius=6, fill=_mix(gcolor, 0.45), outline=gcolor, width=1)
        code = m.item_codes[k] if k < len(m.item_codes) else None
        if not _paste(img, ic.get("item", code, ITEM - 6), x + 3, iy + 3):
            _box_label(d, name, x, iy, ITEM, f["tiny"])
