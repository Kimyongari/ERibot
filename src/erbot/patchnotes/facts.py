"""시점 사실(temporal facts).

패치노트의 "속성 이전값 → 새값" 줄을 (대상, 세부 대상, 속성, 이전값, 새값, 패치 순번)으로 쪼개고,
같은 속성의 변경을 시간순으로 이어 유효 구간(valid_from ~ valid_to)을 만듭니다.
이걸로 "9.5 때 값", "언제부터 이 값", "되돌린 조정" 같은 시점 질문에 답합니다.
"""

import re
from dataclasses import dataclass

from erbot.common.db import Database
from erbot.patchnotes.classifier import MODE_KEYWORDS

_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
_VALUE_START = re.compile(r"(?:(?<=\s)|^)[-+]?\d")   # 공백 뒤에서 숫자로 시작하는 첫 토큰
_GENERIC_ATTRS = {"기존", "변경", "변경 전", "이전", "수정"}

# 값이 작을수록 플레이어에게 좋은 속성. 단, '감소'가 붙은 효과(치유 감소, 받는 피해 감소)는 클수록 좋음
_LOWER_BETTER = ("쿨다운", "재사용 대기", "재사용대기", "소모", "시전 시간", "선딜", "후딜", "딜레이",
                 "받는 피해", "가격", "충전 시간", "준비 시간", "요구", "필요")


@dataclass(frozen=True)
class ParsedFact:
    attribute: str
    before: str
    after: str
    direction: str  # buff / nerf / change


def mode_of(category: str, section: str = "") -> str:
    text = f"{category} {section}"
    return next((m for m in MODE_KEYWORDS if m in text), "")


def norm_key(text: str) -> str:
    text = re.sub(r"\(신규\)|\[.*?\]", "", text)
    return re.sub(r"[\s:·]+", "", text).lower()


def _numbers(text: str) -> list[float]:
    return [float(n) for n in _NUM_RE.findall(text)]


def direction_of(attribute: str, before: str, after: str) -> str:
    a, b = _numbers(before), _numbers(after)
    if not a or not b:
        return "change"
    if len(a) == len(b):
        diffs = [y - x for x, y in zip(a, b, strict=True)]
        if all(d >= 0 for d in diffs) and any(d > 0 for d in diffs):
            up = True
        elif all(d <= 0 for d in diffs) and any(d < 0 for d in diffs):
            up = False
        else:
            return "change"
    else:
        return "change"
    if "조건" in attribute:   # '발동 조건 체력 60% 이상 → 70% 이상'처럼 숫자 방향만으로는 판단할 수 없음
        return "change"
    # '쿨다운 감소', '쿨다운 회복 속도 증가', '받는 피해 감소'처럼 효과 이름이면 클수록 좋음
    lower_better = any(k in attribute for k in _LOWER_BETTER) and not any(
        w in attribute for w in ("감소", "증가", "회복"))
    return "buff" if up != lower_better else "nerf"


def parse_fact(text: str) -> ParsedFact | None:
    """'쿨다운 11/10초 → 13/12초' -> ('쿨다운', '11/10초', '13/12초', 'nerf'). 화살표가 정확히 하나일 때만."""
    parts = text.split("→")
    if len(parts) != 2:
        return None
    left, after = parts[0].strip(), parts[1].strip()
    if not left or not after:
        return None
    head, sep, tail = left.partition(":")
    if sep and head.strip() and not _NUM_RE.search(head) and tail.strip():
        attribute, before = head.strip(), tail.strip()
    else:
        m = _VALUE_START.search(left)
        if not m or m.start() == 0:
            return None
        attribute, before = left[:m.start()].strip(), left[m.start():].strip()
    if not attribute or attribute in _GENERIC_ATTRS or len(attribute) > 60:
        return None
    return ParsedFact(attribute, before, after, direction_of(attribute, before, after))


def patch_order(conn: Database) -> dict[int, int]:
    """article_id -> 게시 순번(1부터)."""
    rows = conn.execute("SELECT article_id FROM pn_patch ORDER BY published_at, article_id").fetchall()
    return {r["article_id"]: i for i, r in enumerate(rows, 1)}


def build_facts(conn: Database) -> int:
    """pn_fact를 전부 다시 만듭니다(수만 줄, 1초 안팎)."""
    order = patch_order(conn)
    rows = conn.execute(
        "SELECT id, article_id, entity_id, category, section, target, text FROM pn_change"
        " WHERE text LIKE %s ORDER BY id", ("%→%",)).fetchall()
    facts: list[dict] = []
    for r in rows:
        parsed = parse_fact(r["text"])
        if parsed is None or r["article_id"] not in order:
            continue
        mode = mode_of(r["category"], r["section"])
        key = f"{mode}|{norm_key(r['target'])}|{norm_key(parsed.attribute)}"
        facts.append({
            "change_id": r["id"], "entity_id": r["entity_id"], "article_id": r["article_id"],
            "patch_seq": order[r["article_id"]], "mode": mode, "target": r["target"],
            "attribute": parsed.attribute, "fact_key": key, "before": parsed.before, "after": parsed.after,
            "direction": parsed.direction, "valid_to_seq": None, "reverted": 0,
        })
    _link_timelines(facts)
    with conn.transaction():
        conn.execute("DELETE FROM pn_fact")
        conn.executemany(
            "INSERT INTO pn_fact(change_id, entity_id, article_id, patch_seq, mode, target, attribute, fact_key,"
            " before, after, direction, valid_to_seq, reverted) VALUES (%(change_id)s, %(entity_id)s,"
            " %(article_id)s, %(patch_seq)s, %(mode)s, %(target)s, %(attribute)s, %(fact_key)s, %(before)s,"
            " %(after)s, %(direction)s, %(valid_to_seq)s, %(reverted)s)", facts)
    return len(facts)


def _link_timelines(facts: list[dict]) -> None:
    """같은 (대상, 키)끼리 시간순으로 이어 유효 구간과 되돌림 여부를 채웁니다."""
    timelines: dict[tuple[int, str], list[dict]] = {}
    for f in facts:
        timelines.setdefault((f["entity_id"], f["fact_key"]), []).append(f)
    for chain in timelines.values():
        chain.sort(key=lambda f: (f["patch_seq"], f["change_id"]))
        seen: set[str] = set()
        for i, f in enumerate(chain):
            seen.add(norm_key(f["before"]))
            later = next((g["patch_seq"] for g in chain[i + 1:] if g["patch_seq"] > f["patch_seq"]), None)
            f["valid_to_seq"] = later
            after = norm_key(f["after"])
            if after != norm_key(f["before"]) and after in seen - {norm_key(f["before"])}:
                f["reverted"] = 1
