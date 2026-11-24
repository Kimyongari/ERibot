"""패치노트 HTML -> 구조화된 블록.

공식 패치노트 본문 구조(2026-11 기준):
- h5.er-point-title        카테고리 (실험체, 무기, 방어구, 특성, 지역, 코발트 프로토콜 ...)
- h2/h3/h4                 섹션 제목
- <p><strong>이름</strong>  제목 문단 (실험체 이름, 방어구 부위, 무기군, 지역 ...)
- <p>일반 문단              제목 바로 뒤면 개발자 코멘트, 아니면 내용 줄
- <ul><li> 중첩 목록        상위 항목(스킬, 아이템)은 경로, 가장 안쪽 항목이 변경 줄
"""

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, NavigableString, Tag

CONTENT_SELECTOR = ".er-article-detail__content"
TITLE_SELECTOR = ".er-article-detail__title"
HEADING_MAX_LEN = 40
_WS = re.compile(r"\s+")
_SKIP_TAGS = {"img", "br", "hr", "iframe", "figure", "video", "script", "style"}


def clean(text: str) -> str:
    return _WS.sub(" ", text).strip()


@dataclass
class Line:
    path: tuple[str, ...]  # 상위 목록 항목들 (예: ("다운버스트(R)",))
    text: str              # 변경 내용 (예: "사거리 5m → 5.5m")


@dataclass
class Block:
    category: str
    section: str
    heading: str
    comments: list[str] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)


@dataclass
class ParsedArticle:
    title: str
    blocks: list[Block]

    @property
    def line_count(self) -> int:
        return sum(len(b.lines) for b in self.blocks)


def extract_content(html: str) -> tuple[str, str]:
    """글 페이지 HTML에서 (제목, 본문 HTML)을 꺼냅니다."""
    soup = BeautifulSoup(html, "html.parser")
    title_tag = soup.select_one(TITLE_SELECTOR)
    content = soup.select_one(CONTENT_SELECTOR)
    if content is None:
        raise ValueError("패치노트 본문을 찾지 못했습니다(사이트 구조 변경 가능성)")
    return (clean(title_tag.get_text(" ")) if title_tag else ""), str(content)


def parse_content(content_html: str, title: str = "") -> ParsedArticle:
    soup = BeautifulSoup(content_html, "html.parser")
    root = soup.select_one(CONTENT_SELECTOR) or soup
    builder = _Builder()
    _walk(root.children, builder)
    return ParsedArticle(title=title, blocks=[b for b in builder.blocks if b.lines or b.comments])


class _Builder:
    def __init__(self) -> None:
        self.category = ""
        self.section = ""
        self.subsection = ""
        self.heading = ""
        self.blocks: list[Block] = []
        self._current: Block | None = None

    @property
    def section_path(self) -> str:
        return " > ".join(s for s in (self.section, self.subsection) if s)

    def _block(self) -> Block:
        if self._current is None:
            self._current = Block(self.category or "기타", self.section_path, self.heading)
            self.blocks.append(self._current)
        return self._current

    def set_category(self, text: str) -> None:
        self.category, self.section, self.subsection, self.heading = text, "", "", ""
        self._current = None

    def set_section(self, level: int, text: str) -> None:
        if level <= 3:
            self.section, self.subsection = text, ""
        else:
            self.subsection = text
        self.heading = ""
        self._current = None

    def set_heading(self, text: str) -> None:
        self.heading = text
        self._current = None

    def add_paragraph(self, text: str) -> None:
        block = self._block()
        if block.heading and not block.lines:
            block.comments.append(text)
        else:
            block.lines.append(Line((), text))

    def add_line(self, path: tuple[str, ...], text: str) -> None:
        self._block().lines.append(Line(path, text))


def _is_heading_paragraph(p: Tag, text: str) -> bool:
    bold = clean(" ".join(s.get_text(" ") for s in p.find_all(["strong", "b"])))
    return bool(bold) and bold == text and len(text) <= HEADING_MAX_LEN


def _walk(nodes, builder: _Builder) -> None:
    for node in nodes:
        if isinstance(node, NavigableString):
            text = clean(str(node))
            if text:
                builder.add_paragraph(text)
            continue
        if not isinstance(node, Tag) or node.name in _SKIP_TAGS:
            continue
        name = node.name
        text = clean(node.get_text(" "))
        if name == "h5" or "er-point-title" in (node.get("class") or []):
            builder.set_category(text)
        elif name in ("h1", "h2", "h3"):
            builder.set_section(3, text)
        elif name in ("h4", "h6"):
            builder.set_section(4, text)
        elif name == "p":
            if not text:
                continue
            if _is_heading_paragraph(node, text):
                builder.set_heading(text)
            else:
                builder.add_paragraph(text)
        elif name in ("ul", "ol"):
            _walk_list(node, (), builder)
        elif name == "table":
            for tr in node.find_all("tr"):
                cells = [clean(td.get_text(" ")) for td in tr.find_all(["td", "th"])]
                row = " | ".join(c for c in cells if c)
                if row:
                    builder.add_line((), row)
        else:
            _walk(node.children, builder)


def _walk_list(lst: Tag, path: tuple[str, ...], builder: _Builder) -> None:
    for li in lst.find_all("li", recursive=False):
        sublists = [c for c in li.children if isinstance(c, Tag) and c.name in ("ul", "ol")]
        own = clean(" ".join(
            c.get_text(" ") if isinstance(c, Tag) else str(c)
            for c in li.children
            if not (isinstance(c, Tag) and c.name in ("ul", "ol"))
        ))
        if sublists:
            child_path = path + ((own,) if own else ())
            for sub in sublists:
                _walk_list(sub, child_path, builder)
        elif own:
            builder.add_line(path, own)
