"""GraphRAG 기능 3가지.

1. 맞춤 패치 브리핑: 내 최근 20게임(실험체·무기군·장비·증강)을 그래프의 출발점으로 삼아
   이번 패치 변경 중 나와 이어진 것을 경로와 함께 순위를 매깁니다.
2. 파급 효과: 바뀐 아이템·재료·고유 효과·무기 스킬에서 그 무기군을 쓰는 실험체까지 여러 단계로 따라갑니다.
3. 의미 검색: 벡터(의미)와 키워드 검색을 섞고(RRF), 찾은 문서에서 그래프로 이웃 변경과 이전·이후 변경을 붙입니다.
"""

import re
import string
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from erbot.common.db import Database
from erbot.gamedata.constants import WEAPON_ENUM_KO
from erbot.gamedata.repository import GameData
from erbot.graph.embeddings import Embedder
from erbot.graph.ontology import entity_key, weapon_key
from erbot.graph.queries import DocRow, GraphQueries, Hit, keyword_tokens
from erbot.patchnotes.classifier import ENTITY_LABELS, MODE_KEYWORDS
from erbot.patchnotes.facts import patch_order
from erbot.patchnotes.queries import _skill_owner_names
from erbot.patchnotes.repository import PatchNoteRepository
from erbot.records.service import PlayerReport

LABEL_KO = {"Character": "실험체", "Item": "아이템", "Weapon": "무기군", "Effect": "고유 효과", "Trait": "특성",
            "Skill": "스킬"}
RELATION_FACTOR = {"direct": 1.0, "item": 0.9, "trait": 0.8, "weapon": 0.8, "effect": 0.6, "material": 0.5,
                   "weapon_item": 0.3}
RELATION_KO = {"direct": "내 실험체", "item": "내 장비", "trait": "내 증강", "weapon": "내 무기군 스킬",
               "effect": "장비 고유 효과", "material": "장비 재료", "weapon_item": "같은 무기군 다른 무기"}
RRF_K = 60


# --- 버전 범위 ------------------------------------------------------------
@dataclass
class Scope:
    article_ids: list[int]
    label: str
    seq_min: int
    seq_max: int

    @property
    def patch_keys(self) -> list[str]:
        return [f"patch:{a}" for a in self.article_ids]

    def footer(self) -> str:
        return f"📌 기준: {self.label}"


def resolve_scope(conn: Database, version: str | None) -> Scope | None:
    """'latest'(기본)나 '13.0' -> 그 버전과 딸린 핫픽스(13.0a, 13.0b) 글 전부."""
    v = (version or "").strip().lower().removesuffix("패치").strip()
    if v in ("", "latest", "최신", "이번", "현재"):
        row = conn.execute("SELECT version FROM pn_patch WHERE version IS NOT NULL"
                           " ORDER BY published_at DESC, article_id DESC LIMIT 1").fetchone()
        if not row:
            return None
        v = row["version"]
    base = m.group(0) if (m := re.match(r"\d+\.\d+(?:\.\d+)?", v)) else v
    versions = [base, *(base + letter for letter in string.ascii_lowercase)]   # 13.0, 13.0a ~ 13.0z
    rows = conn.execute("SELECT article_id, version, published_at FROM pn_patch WHERE version = ANY(%s)"
                        " ORDER BY published_at, article_id", (versions,)).fetchall()
    if not rows:
        rows = conn.execute("SELECT article_id, version, published_at FROM pn_patch WHERE version = %s"
                            " ORDER BY article_id", (v,)).fetchall()
    if not rows:
        return None
    order = patch_order(conn)
    versions = list(dict.fromkeys(r["version"] for r in rows))
    extra = f" + 핫픽스 {', '.join(versions[1:])}" if len(versions) > 1 else ""
    label = f"{versions[0]} 패치 ({rows[0]['published_at']}){extra}"
    seqs = [order[r["article_id"]] for r in rows]
    return Scope([r["article_id"] for r in rows], label, min(seqs), max(seqs))


def since_seq(conn: Database, version: str | None) -> int | None:
    scope = resolve_scope(conn, version) if version else None
    return scope.seq_min if scope else None


# --- 이름 -> 그래프 노드 ----------------------------------------------------
class NodeResolver:
    def __init__(self, conn: Database) -> None:
        self.conn = conn
        gd = GameData(conn)
        self.characters = {n: f"character:{c}" for c, n in gd.character_names.items()}
        self.items = {n: f"item:{c}" for c, n in sorted(gd.item_names.items(), reverse=True)}
        self.traits = {n: f"trait:{c}" for c, n in gd.trait_names.items()}
        self.weapons = {ko: weapon_key(enum) for enum, ko in WEAPON_ENUM_KO.items()}

    def resolve(self, name: str) -> tuple[str | None, str, list[str]]:
        """(노드 key, 라벨, 후보 이름들)."""
        q = name.strip()
        for table, label in ((self.characters, "Character"), (self.weapons, "Weapon"), (self.items, "Item"),
                             (self.traits, "Trait")):
            if q in table:
                return table[q], label, []
        repo = PatchNoteRepository(self.conn)
        res = repo.resolve(q, None, _skill_owner_names(self.conn))
        if res.entity is not None:
            e = res.entity
            key = entity_key(e["type"], e["name"], e["code"])
            label = {"character": "Character", "item": "Item", "trait": "Trait", "item_skill": "Effect"}
            if key:
                return key, label.get(e["type"], ""), []
        return None, "", [c["name"] for c in res.candidates]


def _direction(buff: int, nerf: int) -> str:
    if buff and not nerf:
        return "상향"
    if nerf and not buff:
        return "하향"
    return "조정" if not (buff or nerf) else f"상향 {buff}·하향 {nerf}"


def _lines(doc: DocRow | None, n: int = 3, focus: str | None = None) -> list[str]:
    """문서의 변경 줄 앞부분. focus가 있으면 그 이름이 들어간 줄만(무기군·고유 효과처럼 여러 대상이 섞인 문서)."""
    if doc is None:
        return []
    lines = [ln for ln in doc.body.splitlines() if ln.startswith("- ")]
    if focus:
        focused = [ln for ln in lines if focus in ln]
        lines, n = (focused, n) if focused else (lines, 1)   # 여러 대상이 섞인 문서면 첫 줄만
    out = lines[:n]
    if len(lines) > n:
        out.append(f"  (그 밖에 {len(lines) - n}줄)")
    return out


# --- 1. 맞춤 패치 브리핑 -------------------------------------------------
@dataclass
class Ranked:
    hit: Hit
    score: float
    anchors: list[str] = field(default_factory=list)


def player_seeds(report: PlayerReport, resolver: NodeResolver) -> tuple[dict[str, list[str]], dict[str, Counter]]:
    usage = {
        "characters": Counter(m.character for m in report.matches),
        "weapons": Counter(m.weapon for m in report.matches),
        "items": Counter(i for m in report.matches for i in m.items),
        "traits": Counter(m.core_trait for m in report.matches if m.core_trait),
    }
    tables = {"characters": resolver.characters, "weapons": resolver.weapons, "items": resolver.items,
              "traits": resolver.traits}
    seeds = {kind: [tables[kind][n] for n in counter if n in tables[kind]] for kind, counter in usage.items()}
    return seeds, usage


def played_modes(report: PlayerReport) -> list[str]:
    return sorted({mode for m in report.matches for mode in MODE_KEYWORDS if mode in m.mode})


KIND_OF = {"direct": "characters", "weapon": "weapons", "weapon_item": "weapons", "item": "items",
           "material": "items", "effect": "items", "trait": "traits"}
UNIT = {"characters": "판", "weapons": "판", "items": "회 맞춤", "traits": "회"}


def rank_hits(hits: list[Hit], usage: dict[str, Counter], games: int) -> list[Ranked]:
    best: dict[str, Ranked] = {}
    for h in hits:
        kind = KIND_OF[h.relation]
        used = usage[kind].get(h.anchor, 0)
        if h.path and used:
            h.path[0] = f"{h.anchor}({used}{UNIT[kind]})"
        weight = used / max(games, 1)
        score = weight * RELATION_FACTOR[h.relation] * (1 + 0.05 * min(h.buff + h.nerf, 6))
        cur = best.get(h.doc)
        if cur is None or score > cur.score:
            anchors = (cur.anchors if cur else [])
            best[h.doc] = Ranked(h, score, anchors)
        if h.anchor not in best[h.doc].anchors:
            best[h.doc].anchors.append(h.anchor)
    return sorted(best.values(), key=lambda r: -r.score)


class GraphService:
    def __init__(self, conn: Database, queries: GraphQueries, embedder: Embedder | None) -> None:
        self.conn = conn
        self.q = queries
        self.embedder = embedder
        self.resolver = NodeResolver(conn)

    # 1 ---------------------------------------------------------------------
    def briefing(self, report: PlayerReport, version: str | None = None, limit: int = 10) -> str:
        scope = resolve_scope(self.conn, version)
        if scope is None:
            return f"'{version}' 버전을 저장된 패치노트에서 찾지 못했습니다."
        if not report.matches:
            return f"{report.nickname}: 최근 90일 경기 기록이 없어서 맞춤 브리핑을 만들 수 없어요.\n{scope.footer()}"
        seeds, usage = player_seeds(report, self.resolver)
        modes = played_modes(report)
        hits = self.q.briefing_hits(scope.patch_keys, seeds, modes)
        ranked = rank_hits(hits, usage, len(report.matches))
        docs = self.q.docs([r.hit.doc for r in ranked[:limit]])
        return render_briefing(report, usage, modes, ranked[:limit], docs, scope, len(ranked))

    # 2 ---------------------------------------------------------------------
    def patch_impact(self, version: str | None = None, limit: int = 12) -> str:
        scope = resolve_scope(self.conn, version)
        if scope is None:
            return f"'{version}' 버전을 저장된 패치노트에서 찾지 못했습니다."
        keys = scope.patch_keys
        direct = {r["name"]: r for r in self.q.patch_changes(keys, "Character")}
        rows = self.q.item_to_characters(keys) + self.q.effect_to_characters(keys) + self.q.weapon_to_characters(keys)
        per_char: dict[str, dict[str, dict]] = defaultdict(dict)
        for r in rows:
            per_char[r["ch"]].setdefault(r["doc"], r)   # 같은 변경은 한 번만
        armor = [r for r in self.q.patch_changes(keys, "Item") if r["kind"] == "ItemArmor"]
        return render_impact(scope, direct, per_char, armor, limit)

    def target_impact(self, name: str, version: str | None = None) -> str:
        key, label, candidates = self.resolver.resolve(name)
        if key is None:
            hint = f" 비슷한 이름: {', '.join(candidates)}" if candidates else ""
            return f"'{name}'을(를) 그래프에서 찾지 못했습니다.{hint}"
        node = self.q.node(key) or {"name": name, "lbl": label}
        out = [f"{node['name']} ({LABEL_KO.get(node['lbl'], node['lbl'])})의 연결과 파급 범위"]
        if node["lbl"] == "Item":
            mats = [r["name"] for r in self.q.item_materials(key)]
            products = self.q.item_products(key)
            chars = self.q.item_characters(key)
            effects = self.q.item_effects(key)
            if node.get("weapon"):
                out.append(f"- 무기군: {node['weapon']}")
            if mats:
                out.append(f"- 재료: {', '.join(mats)}")
            if products:
                done = [p for p in products if p["grade"] in ("Epic", "Legend", "Mythic")]
                out.append(f"- 이걸 재료로 쓰는 상위 아이템 {len(products)}개"
                           f" (완성 장비 {len(done)}개): {', '.join(p['name'] for p in done[:12])}")
            if effects:
                for e in effects:
                    out.append(f"- 고유 효과 '{e['effect']}'를 공유하는 아이템: {', '.join(e['items'][:10])}")
            if chars:
                by_char: dict[str, set[str]] = defaultdict(set)
                for r in chars:
                    by_char[r["ch"]].add(f"{r['weapon']}·{r['via']}")
                out.append(f"- 영향 받을 수 있는 실험체 {len(by_char)}명 (무기군을 거친 경로):")
                for ch, vias in sorted(by_char.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:15]:
                    out.append(f"  {ch} ← {', '.join(sorted(vias)[:3])}")
            elif node.get("weapon") == "" and not products:
                out.append("- 무기군과 이어지지 않는 아이템(방어구·소모품 등)이라 모든 실험체가 함께 영향을 받습니다.")
        elif node["lbl"] == "Weapon":
            chars = [r["name"] for r in self.q.weapon_characters(key)]
            out.append(f"- 이 무기군을 쓰는 실험체 {len(chars)}명: {', '.join(sorted(chars))}")
        elif node["lbl"] == "Effect":
            items = self.q.effect_items(key)
            out.append(f"- 이 효과를 가진 아이템 {len(items)}개: "
                       + ", ".join(f"{r['item']}({r['weapon'] or '공용'})" for r in items[:15]))
        elif node["lbl"] == "Character":
            weapons = self.q.character_weapons(key)
            out.append(f"- 무기군: {', '.join(w['name'] for w in weapons)}")
            scope = resolve_scope(self.conn, version)
            if scope:
                weapon_keys = [w["key"] for w in weapons]
                hits = self.q.briefing_hits(scope.patch_keys, {"characters": [key], "weapons": weapon_keys}, [])
                if hits:
                    out.append(f"- {scope.label}에 이 실험체와 이어진 변경:")
                    seen = set()
                    for h in hits:
                        if h.doc in seen:
                            continue
                        seen.add(h.doc)
                        out.append(f"  {' → '.join(h.path)} ({LABEL_KO.get(h.changed_label)}, "
                                   f"{_direction(h.buff, h.nerf)})")
        timeline = self.q.change_timeline(key)
        if timeline:
            recent = timeline[-3:][::-1]
            docs = self.q.docs([t["doc"] for t in recent])
            out.append("- 최근 변경:")
            for t in recent:
                out.append(f"  {t['version'] or '공지'}({t['date']}) {_direction(t['buff'], t['nerf'])}")
                focus = node["name"] if node["lbl"] in ("Weapon", "Effect") else None
                out += [f"    {ln}" for ln in _lines(docs.get(t["doc"]), 2, focus)]
        scope = resolve_scope(self.conn, None)
        if scope:
            out.append(scope.footer())
        return "\n".join(out)

    # 3 ---------------------------------------------------------------------
    def retrieve(self, query: str, method: str = "graph", k: int = 8, since_version: str | None = None,
                 entity_type: str | None = None, direction: str | None = None,
                 include_modes: bool = False) -> tuple[list[DocRow], dict[str, list[str]]]:
        """method: keyword(BM25) / vector / hybrid(BM25+벡터, RRF) / graph(hybrid + 그래프 확장).
        평가 비교용: like(예전 LIKE 키워드) / hybrid_like(LIKE+벡터)."""
        filters = {"since_seq": since_seq(self.conn, since_version), "until_seq": None,
                   "entity_type": entity_type, "direction": direction, "include_modes": include_modes}
        vec_hits = kw_hits = []
        if method in ("vector", "hybrid", "graph", "hybrid_like"):
            if self.embedder is None:
                raise RuntimeError("임베딩 설정(OPENROUTER_KEY)이 없습니다.")
            vec_hits = self.q.vector_search(self.embedder.embed_query(query), 40, **filters)
        if method in ("keyword", "hybrid", "graph"):
            kw_hits = self.q.bm25_search(query, 40, **filters)
        elif method in ("like", "hybrid_like"):
            kw_hits = self.q.keyword_search(keyword_tokens(query), 40, **filters)
        if method == "vector":
            return vec_hits[:k], {}
        if method in ("keyword", "like"):
            return kw_hits[:k], {}
        fused = rrf([vec_hits, kw_hits])[:k]
        if method in ("hybrid", "hybrid_like"):
            return fused, {}
        return fused, self._expand(fused[:5])

    def _expand(self, docs: list[DocRow]) -> dict[str, list[str]]:
        """찾은 문서마다: 같은 패치에서 함께 바뀐 연결 대상 + 같은 대상의 바로 전·다음 변경."""
        notes: dict[str, list[str]] = {}
        for d in docs:
            if not d.node_key:
                continue
            lines = []
            for n in self.q.same_patch_neighbors(d.node_key, f"patch:{d.article_id}", d.doc_id)[:4]:
                lines.append(f"같은 패치에서 함께 바뀐 연결 대상: {n['name']}({LABEL_KO.get(n['lbl'], n['lbl'])}, "
                             f"{_relation_ko(n['rel'])}) {_direction(n['buff'], n['nerf'])}")
            timeline = self.q.change_timeline(d.node_key)
            seqs = [t["seq"] for t in timeline]
            if d.patch_seq in seqs:
                i = seqs.index(d.patch_seq)
                if i > 0:
                    t = timeline[i - 1]
                    lines.append(f"이전 변경: {t['version'] or '공지'}({t['date']}) {_direction(t['buff'], t['nerf'])}")
                if i + 1 < len(timeline):
                    t = timeline[i + 1]
                    lines.append(f"이후 변경: {t['version'] or '공지'}({t['date']}) {_direction(t['buff'], t['nerf'])}")
            if lines:
                notes[d.doc_id] = lines
        return notes

    def text_search(self, query: str, method: str = "hybrid", limit: int = 8) -> str:
        """그래프 확장 없는 순수 검색(평가의 'RAG' 비교군). method: hybrid(BM25+벡터) / vector."""
        docs, _ = self.retrieve(query, method, max(3, min(limit, 15)))
        return render_search(query, docs, {}, None, resolve_scope(self.conn, None))

    def semantic_search(self, query: str, since_version: str | None = None, entity_type: str | None = None,
                        direction: str | None = None, include_modes: bool = False, limit: int = 8) -> str:
        docs, notes = self.retrieve(query, "graph", max(3, min(limit, 15)), since_version, entity_type, direction,
                                    include_modes)
        scope = resolve_scope(self.conn, None)
        return render_search(query, docs, notes, since_version, scope)


def rrf(rankings: list[list[DocRow]]) -> list[DocRow]:
    scores: dict[str, float] = defaultdict(float)
    rows: dict[str, DocRow] = {}
    for ranking in rankings:
        for rank, d in enumerate(ranking):
            scores[d.doc_id] += 1 / (RRF_K + rank + 1)
            rows.setdefault(d.doc_id, d)
    for doc_id, d in rows.items():
        d.score = scores[doc_id]
    return sorted(rows.values(), key=lambda d: (-d.score, -d.patch_seq))


def _snippet(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n] + "…"


def _relation_ko(rel: str) -> str:
    return {"USES_WEAPON": "쓰는 무기군", "FOR_WEAPON": "같은 무기군", "MATERIAL_OF": "조합 재료·완성품",
            "HAS_EFFECT": "고유 효과", "HAS_SKILL": "보유 스킬"}.get(rel, rel)


# --- 글 만들기 ----------------------------------------------------------
def render_briefing(report: PlayerReport, usage: dict[str, Counter], modes: list[str], ranked: list[Ranked],
                    docs: dict[str, DocRow], scope: Scope, total: int) -> str:
    n = len(report.matches)
    chars = ", ".join(f"{c} {g}판" for c, g in usage["characters"].most_common(3))
    weapons = ", ".join(f"{w} {g}판" for w, g in usage["weapons"].most_common(2))
    items = ", ".join(f"{i} {g}회" for i, g in usage["items"].most_common(4))
    traits = ", ".join(f"{t} {g}회" for t, g in usage["traits"].most_common(2))
    out = [f"{report.nickname} 맞춤 패치 브리핑 ({scope.label})",
           f"최근 {n}게임 맥락: 실험체 {chars} / 무기군 {weapons}",
           f"자주 맞춘 장비: {items or '-'} / 핵심 증강: {traits or '-'}"]
    if modes:
        out.append(f"플레이한 모드: {', '.join(modes)} (그 모드 전용 보정도 포함)")
    if not ranked:
        out.append("\n이번 패치에는 최근에 쓴 실험체·무기군·장비·증강과 이어진 변경이 없습니다.")
        out.append(scope.footer())
        return "\n".join(out)
    out.append(f"\n나와 이어진 변경 {total}건 중 영향이 큰 순서 (경로 = 왜 나와 관련 있는지)")
    for i, r in enumerate(ranked, 1):
        h = r.hit
        mode = f" · {h.mode} 모드 전용" if h.mode else ""
        path = " → ".join(h.path)
        others = [a for a in r.anchors if a != h.anchor]
        also = f" (다른 연결: {', '.join(others[:4])}{' 외' if len(others) > 4 else ''})" if others else ""
        out.append(f"{i}. [{RELATION_KO[h.relation]}] {h.changed} ({LABEL_KO.get(h.changed_label, '')}) · "
                   f"{_direction(h.buff, h.nerf)}{mode}")
        out.append(f"   경로: {path}{also}")
        focus = h.changed if h.changed_label in ("Weapon", "Effect") else None
        out += [f"   {ln}" for ln in _lines(docs.get(h.doc), 3, focus)]
        if (doc := docs.get(h.doc)) and doc.comment:
            out.append(f"   개발자 코멘트: {_snippet(doc.comment, 160)}")
    out.append(scope.footer())
    return "\n".join(out)


def render_impact(scope: Scope, direct: dict[str, dict], per_char: dict[str, dict[str, dict]], armor: list[dict],
                  limit: int) -> str:
    out = [f"{scope.label} 파급 효과 (아이템·재료·고유 효과·무기 스킬 → 무기군 → 실험체)"]
    if direct:
        out.append(f"직접 조정된 실험체 {len(direct)}명: "
                   + ", ".join(f"{n}({_direction(r['buff'], r['nerf'])})" for n, r in list(direct.items())[:20]))
    ranked = sorted(per_char.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    indirect_only = [(c, v) for c, v in ranked if c not in direct]
    out.append(f"\n간접 영향 실험체 {len(per_char)}명 (그중 직접 조정 없이 간접만 {len(indirect_only)}명)."
               " 간접 변경이 많은 순:")
    for ch, changes in ranked[:limit]:
        buff = sum(1 for r in changes.values() if r["buff"] > r["nerf"])
        nerf = sum(1 for r in changes.values() if r["nerf"] > r["buff"])
        tag = " · 직접 조정도 있음" if ch in direct else ""
        paths = []
        for r in list(changes.values())[:3]:
            via = r["changed"] if r["top"] == r["changed"] else f"{r['changed']} → {r['top']}"
            paths.append(f"{r['weapon']}: {via} {_direction(r['buff'], r['nerf'])}")
        out.append(f"- {ch}: 간접 {len(changes)}건 (상향 {buff}, 하향 {nerf}){tag}")
        out.append(f"  경로 예: {' / '.join(paths)}")
    if armor:
        names = ", ".join(r["name"] for r in armor[:12])
        out.append(f"\n무기군과 무관한 방어구 변경 {len(armor)}개(모든 실험체 공통): {names}")
    out.append(scope.footer())
    return "\n".join(out)


def render_search(query: str, docs: list[DocRow], notes: dict[str, list[str]], since_version: str | None,
                  scope: Scope | None) -> str:
    if not docs:
        return f"'{query}'와 비슷한 변경을 찾지 못했습니다.\n{scope.footer() if scope else ''}"
    since = f", {since_version} 이후" if since_version else ""
    out = [f"'{query}' 의미 검색 결과 (벡터+키워드+그래프{since})"]
    for i, d in enumerate(docs, 1):
        label = ENTITY_LABELS.get(d.entity_type, d.entity_type)
        mode = f" · {d.mode} 모드 전용" if d.mode else ""
        out.append(f"{i}. {d.version}({d.published_at}) {d.entity_name} ({label}) · {_direction(d.buff, d.nerf)}{mode}")
        if d.comment:
            out.append(f"   개발자 코멘트: {_snippet(d.comment, 180)}")
        out += [f"   {ln}" for ln in _lines(d, 3)]
        out += [f"   ↳ {n}" for n in notes.get(d.doc_id, [])]
    if scope:
        out.append(f"📌 최신 저장 패치: {scope.label}")
    return "\n".join(out)
