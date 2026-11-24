"""시점 질의: '그 버전 때 값', '언제부터 이 값', '되돌린 조정'.

pn_fact(facts.py)의 유효 구간으로 답합니다. 버전을 안 주면 저장된 최신 패치 기준이고,
결과 끝에는 항상 어느 버전 기준인지 적습니다.
"""

import re
from dataclasses import dataclass

from erbot.common.db import Database, Row
from erbot.patchnotes import views
from erbot.patchnotes.classifier import ENTITY_LABELS
from erbot.patchnotes.facts import norm_key
from erbot.patchnotes.queries import _skill_owner_names
from erbot.patchnotes.repository import PatchNoteRepository

DIRECTION_KO = {"buff": "상향", "nerf": "하향", "change": "조정"}
_SLOT_RE = re.compile(r"^[QWERPD]\d?$", re.IGNORECASE)


@dataclass(frozen=True)
class PatchPoint:
    seq: int
    version: str
    published_at: str
    latest: bool

    @property
    def label(self) -> str:
        return f"{self.version} 패치 ({self.published_at})"

    def footer(self) -> str:
        return f"📌 기준: {self.version} 패치 ({self.published_at}{', 저장된 최신' if self.latest else ''})"


def _patch_rows(conn: Database) -> list[Row]:
    return conn.execute(
        "SELECT article_id, version, published_at FROM pn_patch ORDER BY published_at, article_id").fetchall()


def patch_labels(conn: Database) -> dict[int, tuple[str, str]]:
    """patch_seq -> (버전, 게시일)."""
    return {i: (r["version"] or "공지", r["published_at"]) for i, r in enumerate(_patch_rows(conn), 1)}


def resolve_point(conn: Database, version: str | None) -> PatchPoint | None:
    """버전 문자열 -> 그 버전이 적용된 뒤의 시점. 없거나 'latest'면 최신."""
    rows = _patch_rows(conn)
    if not rows:
        return None
    last_versioned = max((i for i, r in enumerate(rows, 1) if r["version"]), default=len(rows))
    v = (version or "").strip().lower().removesuffix("패치").strip()
    if v in ("", "latest", "최신", "현재", "지금"):
        r = rows[last_versioned - 1]
        return PatchPoint(len(rows), r["version"] or "최신", r["published_at"], True)
    matches = [i for i, r in enumerate(rows, 1) if (r["version"] or "").lower() == v]
    if not matches:
        return None
    seq = max(matches)
    r = rows[seq - 1]
    return PatchPoint(seq, r["version"], r["published_at"], seq >= last_versioned)


def _nearby_versions(conn: Database, version: str) -> str:
    head = version.split(".")[0]
    rows = conn.execute(
        "SELECT version FROM pn_patch WHERE version LIKE %s GROUP BY version"
        " ORDER BY MAX(published_at) DESC, version LIMIT 12",
        (f"{head}.%",)).fetchall()
    return ", ".join(r["version"] for r in rows) or "없음"


def _matches(fact: Row, tokens: list[str]) -> bool:
    haystack = norm_key(f"{fact['target']} {fact['attribute']}")
    for token in tokens:
        if _SLOT_RE.match(token):
            if f"({token.lower()})" not in fact["target"].lower() and token.lower() not in fact["target"].lower():
                return False
        elif norm_key(token) not in haystack:
            return False
    return True


def _entity_facts(conn: Database, name: str, attribute: str | None, mode: str
                  ) -> tuple[Row | None, list[Row], str | None]:
    repo = PatchNoteRepository(conn)
    resolution = repo.resolve(name, None, _skill_owner_names(conn))
    if resolution.entity is None:
        return None, [], views.render_candidates(name, resolution.candidates)
    entity = resolution.entity
    # fact_key는 한글이 섞인 키라서, DB의 정렬 규칙(collation)과 상관없이 바이트 순서("C")로 고정합니다
    rows = conn.execute(
        "SELECT f.*, p.version, p.published_at FROM pn_fact f JOIN pn_patch p ON p.article_id = f.article_id"
        ' WHERE f.entity_id = %s AND f.mode = %s ORDER BY f.fact_key COLLATE "C", f.patch_seq, f.change_id',
        (entity["id"], mode)).fetchall()
    tokens = [t for t in (attribute or "").split() if t]
    if resolution.skill:
        rows = [r for r in rows if norm_key(resolution.skill) in norm_key(r["target"] + r["attribute"])]
    if tokens:
        rows = [r for r in rows if _matches(r, tokens)]
    return entity, rows, None


def _chains(rows: list[Row]) -> dict[str, list[Row]]:
    chains: dict[str, list[Row]] = {}
    for r in rows:
        chains.setdefault(r["fact_key"], []).append(r)
    return chains


def _title(chain: list[Row]) -> str:
    last = chain[-1]
    target = f"[{last['target']}] " if last["target"] else ""
    return f"{target}{last['attribute']}"


def _when(r: Row) -> str:
    return f"{r['version'] or '공지'}({r['published_at']})"


def value_at(conn: Database, name: str, attribute: str | None = None, version: str | None = None,
             mode: str = "", limit: int = 25) -> str:
    point = resolve_point(conn, version)
    if point is None:
        return (f"'{version}' 버전을 저장된 패치노트에서 찾지 못했습니다. 비슷한 버전: "
                f"{_nearby_versions(conn, version or '')}")
    entity, rows, problem = _entity_facts(conn, name, attribute, mode)
    if problem:
        return problem
    label = f"{entity['name']} ({ENTITY_LABELS.get(entity['type'], entity['type'])})"
    if not rows:
        what = f" '{attribute}'" if attribute else ""
        return (f"{label}{what}의 수치 변경 기록(→ 형식)을 찾지 못했습니다. "
                f"get_change_history로 글 원문을 확인하세요.\n{point.footer()}")
    out = [f"{label} 수치 ({point.label} 시점){' · ' + mode + ' 모드' if mode else ''}"]
    for chain in list(_chains(rows).values())[:limit]:
        past = [r for r in chain if r["patch_seq"] <= point.seq]
        future = [r for r in chain if r["patch_seq"] > point.seq]
        if past:
            cur = past[-1]
            since = f"{_when(cur)}부터"
            nxt = f", 이후 {_when(future[0])}에 {future[0]['after']}로 바뀜" if future else ", 지금까지 유지"
            out.append(f"- {_title(chain)}: **{cur['after']}** ({since}{nxt})")
        else:
            first = chain[0]
            out.append(f"- {_title(chain)}: **{first['before']}** ({_when(first)} 이전 값, 그때 "
                       f"{first['after']}로 바뀜)")
    out.append(point.footer())
    return "\n".join(out)


def value_timeline(conn: Database, name: str, attribute: str | None = None, mode: str = "",
                   limit: int = 12) -> str:
    point = resolve_point(conn, None)
    entity, rows, problem = _entity_facts(conn, name, attribute, mode)
    if problem:
        return problem
    footer = point.footer() if point else ""
    label = f"{entity['name']} ({ENTITY_LABELS.get(entity['type'], entity['type'])})"
    if not rows:
        return f"{label}의 수치 변경 기록을 찾지 못했습니다.\n{footer}"
    chains = sorted(_chains(rows).values(), key=lambda c: -c[-1]["patch_seq"])  # 최근에 바뀐 속성부터
    out = [f"{label} 수치 변화 (오래된 순){' · ' + mode + ' 모드' if mode else ''}"]
    for chain in chains[:limit]:
        out.append(f"\n{_title(chain)}")
        for r in chain:
            tag = DIRECTION_KO[r["direction"]] + (", 예전 값으로 되돌림" if r["reverted"] else "")
            out.append(f"- {_when(r)}: {r['before']} → {r['after']} ({tag})")
        out.append(f"  현재 값: {chain[-1]['after']}")
    if len(chains) > limit:
        out.append(f"\n(그 밖에 {len(chains) - limit}개 속성. attribute로 좁혀 보세요)")
    out.append(footer)
    return "\n".join(out)


def reverted_changes(conn: Database, since_version: str | None = None, entity_type: str | None = None,
                     limit: int = 25) -> str:
    start = resolve_point(conn, since_version) if since_version else None
    if since_version and start is None:
        return f"'{since_version}' 버전을 찾지 못했습니다."
    params: list = [start.seq if start else 0]
    extra = ""
    if entity_type:
        extra = " AND e.type = %s"
        params.append(entity_type)
    params.append(limit)
    rows = conn.execute(
        "SELECT f.*, e.name, e.type, p.version, p.published_at FROM pn_fact f JOIN pn_entity e ON e.id = f.entity_id"
        " JOIN pn_patch p ON p.article_id = f.article_id"
        f" WHERE f.reverted = 1 AND f.mode = '' AND f.patch_seq >= %s{extra}"
        " ORDER BY f.patch_seq DESC, f.change_id LIMIT %s", params).fetchall()
    point = resolve_point(conn, None)
    if not rows:
        return f"되돌린 조정을 찾지 못했습니다.\n{point.footer() if point else ''}"
    out = [f"예전 값으로 되돌린 조정 (최신순{', ' + since_version + ' 이후' if since_version else ''})"]
    for r in rows:
        target = f"[{r['target']}] " if r["target"] else ""
        out.append(f"- {_when(r)} {r['name']} {target}{r['attribute']}: {r['before']} → {r['after']}")
    out.append(point.footer() if point else "")
    return "\n".join(out)
