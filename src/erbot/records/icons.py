"""전적 카드에 쓰는 이터널 리턴 공식 팬키트 이미지.

이미지는 playeternalreturn.com/fankit(구글 드라이브)에서 128px로 받아 서버의 자산 폴더에만 둡니다(저장소에는 넣지 않음).
팬키트 파일은 영어 이름으로 되어 있어서, ER API의 영어 이름표(l10n English)로 게임 코드와 짝을 맞춘
index.json을 만들어 둡니다(`erbot icons-index`). 팬키트에 오타가 있어("Miltary Suit") 이름이 정확히 같지 않으면
아주 비슷한 이름까지 찾습니다.
팬키트에 아직 없는 새 장비는 패치노트의 '이름 (신규 전설 등급)' 줄 옆에 붙은 공식 아이콘을 받아
patchnotes/{코드}.png로 저장해 채웁니다(`patch_item_icons`).
그래도 없으면 None을 돌려주고, 카드는 이름 글자로 대신 그립니다.
"""

import difflib
import io
import json
import logging
import os
import re
from functools import cache
from pathlib import Path

import httpx
from bs4 import BeautifulSoup
from PIL import Image

log = logging.getLogger(__name__)
INDEX = "index.json"
FUZZY_CUTOFF = 0.85
# 서버 티어 이름 -> 팬키트 파일 이름(데미갓 = Titan, 이터니티 = Immortal)
TIER_EN = {"아이언": "Iron", "브론즈": "Bronze", "실버": "Silver", "골드": "Gold", "플래티넘": "Platinum",
           "다이아몬드": "Diamond", "메테오라이트": "Meteorite", "미스릴": "Mithril", "데미갓": "Titan",
           "이터니티": "Immortal"}
# 팬키트가 예전 영어 이름을 쓰는 장비(한글 이름으로 확인: 폴라로이드 카메라 = Polaroid Camera)
ALIASES = {"Black Butterfly": "Deadly Butterfly", "Fencing Rapier": "Rapier", "Instant Camera": "Polaroid Camera"}
PATCH_DIR = "patchnotes"
PATCH_ICON_HOSTS = ("cdn.playeternalreturn.com",)
NEW_ITEM = re.compile(r"^(?P<name>.+?)\s*\(신규 [가-힣]{1,3} 등급\)")
TRAIT_GROUP_EN = {"파괴": "Havoc", "저항": "Fortification", "지원": "Support", "혼돈": "Chaos"}


def asset_dir() -> Path:
    env = os.getenv("ERBOT_ASSET_DIR")
    if env:
        return Path(env)
    for p in (Path("/app/assets/er"), Path(__file__).resolve().parents[3] / "assets" / "er"):
        if p.exists():
            return p
    return Path("assets/er")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _strip_number(stem: str) -> str:
    return re.sub(r"^\d+\.\s*", "", stem)


def _files(root: Path, top: str) -> dict[str, str]:
    """정규화한 이름 -> 자산 폴더 기준 경로."""
    out: dict[str, str] = {}
    base = root / top
    if not base.exists():
        return out
    for path in sorted(base.rglob("*.png")):
        rel = path.relative_to(root).as_posix()
        name = _strip_number(path.stem)
        out[_norm(name)] = rel
        out.setdefault(_norm(re.sub(r"\s*\(.*?\)", "", name)), rel)   # 'SCV (Self-Controlled Vehicle)'도 'SCV'로
    return out


def _lookup(pool: dict[str, str], name: str) -> str | None:
    name = ALIASES.get(name, name)
    key = _norm(name)
    if not key:
        return None
    if key in pool:
        return pool[key]
    # 'Scarlet Dagger - Crimson' 같은 변형은 기본 이름 그림을 씀, 'SCV (…)' 같은 괄호 설명은 뗌
    for variant in (name.split(" - ")[0], re.sub(r"\s*\(.*?\)", "", name)):
        if _norm(variant) in pool:
            return pool[_norm(variant)]
    close = difflib.get_close_matches(key, list(pool), n=1, cutoff=FUZZY_CUTOFF)
    return pool[close[0]] if close else None


def build_index(root: Path, english: dict[str, str]) -> dict:
    """english: l10n 키('Item/Name/101101') -> 영어 이름."""
    pools = {"character": _files(root, "character"),
             "item": {**_files(root, "Weapons"), **_files(root, "Armor")},
             "trait": _files(root, "Loadout")}
    prefixes = {"character": "Character/Name/", "item": "Item/Name/", "trait": "Trait/Name/"}
    index: dict[str, dict[str, str]] = {k: {} for k in pools}
    for key, name in english.items():
        for kind, prefix in prefixes.items():
            if key.startswith(prefix):
                code = key[len(prefix):]
                if code.isdigit() and (hit := _lookup(pools[kind], name)):
                    index[kind][code] = hit
    index["trait_group"] = {}
    for ko, en in TRAIT_GROUP_EN.items():
        path = next(iter(sorted((root / "Loadout").glob(f"*{en}/{en}1.png"))), None)
        if path:
            index["trait_group"][ko] = path.relative_to(root).as_posix()
    index["tier"] = {}
    for ko, en in TIER_EN.items():
        path = next(iter(sorted((root / "RankTier").glob(f"*{en}.png"))), None)
        if path:
            index["tier"][ko] = path.relative_to(root).as_posix()
    return index


def new_item_images(htmls: list[str]) -> dict[str, str]:
    """패치노트 HTML(최신 글 먼저)에서 '이름 (신규 OO 등급)' 줄과 같은 칸에 있는 그림 주소. 이름 -> 주소."""
    out: dict[str, str] = {}
    for html in htmls:
        soup = BeautifulSoup(html, "html.parser")
        for node in soup.find_all(string=NEW_ITEM):
            m = NEW_ITEM.match(node.strip())
            if not m:
                continue
            name = m.group("name").strip()
            src = ""
            # 같은 칸에서 위로 몇 단계까지 그림을 찾되, 다른 신규 장비 줄이 섞인 범위면 짝을 단정하지 않음
            for depth, scope in enumerate(node.parents):
                if depth >= 4 or scope.name in ("body", "[document]"):
                    break
                img = scope.find("img")
                if img is not None:
                    if len(scope.find_all(string=NEW_ITEM)) == 1:
                        src = img.get("src", "")
                    break
            if name and src and httpx.URL(src).host in PATCH_ICON_HOSTS:
                out.setdefault(name, src)
    return out


def patch_item_icons(root: Path, htmls: list[str], korean: dict[int, str], have: set[str],
                     size: int = 128) -> dict[str, str]:
    """팬키트에 없는 장비(have에 없는 코드)만 패치노트 그림을 받아 저장. 코드 -> 자산 폴더 기준 경로."""
    by_name: dict[str, list[int]] = {}
    for code, name in korean.items():
        by_name.setdefault(name, []).append(code)
    out: dict[str, str] = {}
    with httpx.Client(timeout=30, follow_redirects=True) as http:
        for name, url in new_item_images(htmls).items():
            codes = [c for c in by_name.get(name, []) if str(c) not in have]
            if not codes:
                continue
            path = root / PATCH_DIR / f"{codes[0]}.png"
            if not path.exists():
                try:
                    response = http.get(url)
                    response.raise_for_status()
                    img = Image.open(io.BytesIO(response.content)).convert("RGBA")
                except (httpx.HTTPError, OSError):
                    log.warning("패치노트 아이콘을 받지 못함: %s", name)
                    continue
                img.thumbnail((size, size), Image.LANCZOS)
                path.parent.mkdir(parents=True, exist_ok=True)
                img.save(path)
            for c in codes:
                out[str(c)] = path.relative_to(root).as_posix()
    return out


def write_index(root: Path, english: dict[str, str], htmls: list[str] | None = None,
                korean: dict[int, str] | None = None) -> dict[str, int]:
    index = build_index(root, english)
    if htmls and korean:
        index["item"].update(patch_item_icons(root, htmls, korean, set(index["item"])))
    (root / INDEX).write_text(json.dumps(index, ensure_ascii=False, indent=0), encoding="utf-8")
    return {k: len(v) for k, v in index.items()}


class Icons:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or asset_dir()
        try:
            self.index = json.loads((self.root / INDEX).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.index = {}
        self._cache: dict[tuple[str, str, int, bool], Image.Image | None] = {}

    @property
    def available(self) -> bool:
        return bool(self.index)

    def get(self, kind: str, key: int | str | None, size: int, cover: bool = False) -> Image.Image | None:
        """size x size 칸에 맞춘 RGBA 그림. cover면 칸을 꽉 채우고(위쪽 기준으로 자름), 아니면 칸 안에 들어가게 줄임."""
        if key is None:
            return None
        ck = (kind, str(key), size, cover)
        if ck not in self._cache:
            self._cache[ck] = self._load(kind, str(key), size, cover)
        return self._cache[ck]

    def _load(self, kind: str, key: str, size: int, cover: bool) -> Image.Image | None:
        rel = self.index.get(kind, {}).get(key)
        if not rel:
            return None
        try:
            img = Image.open(self.root / rel).convert("RGBA")
        except OSError:
            log.warning("아이콘을 열지 못함: %s", rel)
            return None
        bbox = img.getbbox()   # 투명 여백 잘라 냄
        if bbox:
            img = img.crop(bbox)
        if cover:
            side = min(img.width, img.height)
            left = (img.width - side) // 2
            img = img.crop((left, 0, left + side, side))
            return img.resize((size, size), Image.LANCZOS)
        scale = size / max(img.width, img.height)
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
        out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        out.paste(img, ((size - img.width) // 2, (size - img.height) // 2), img)
        return out


@cache
def icons() -> Icons:
    return Icons()
