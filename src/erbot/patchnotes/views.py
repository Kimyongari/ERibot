"""조회 결과를 LLM과 사람이 함께 읽기 좋은 텍스트로 만듭니다."""

from collections import OrderedDict

from erbot.common.db import Row
from erbot.patchnotes.classifier import ENTITY_LABELS, is_mode_category


def _patch_label(row: Row) -> str:
    version = row["version"] or "?"
    kind = "핫픽스" if row["kind"] == "hotfix" else "패치"
    return f"{version} {kind} ({row['published_at']})"


def _line(row: Row) -> str:
    target = f"[{row['target']}] " if row["target"] else ""
    return f"- {target}{row['text']}"


def render_patch_list(rows: list[Row]) -> str:
    if not rows:
        return "저장된 패치노트가 없습니다. 먼저 `erbot sync`로 수집해야 합니다."
    out = ["최근 패치노트 목록 (최신순):"]
    for r in rows:
        out.append(f"- {_patch_label(r)}: {r['title']} | 변경 {r['changes']}줄 | {r['url']}")
    return "\n".join(out)


def _is_mode_adjustment(row: Row) -> bool:
    """코발트 프로토콜, 럼블 아웃 같은 모드 전용 실험체 보정인지."""
    return row["entity_type"] == "character" and is_mode_category(row["category"])


def render_patch(articles: list[Row], changes: list[Row],
                 comments: dict[tuple[int, int], str], max_lines: int) -> str:
    if not articles:
        return "해당 버전의 패치노트를 찾지 못했습니다. list_patches로 버전을 확인하세요."
    out = [f"# {a['title']} ({a['published_at']}) {a['url']}" for a in articles]
    main: OrderedDict[tuple[str, str], list[Row]] = OrderedDict()
    modes: OrderedDict[str, OrderedDict[str, list[str]]] = OrderedDict()
    for c in changes:
        if _is_mode_adjustment(c):
            modes.setdefault(c["category"], OrderedDict()).setdefault(c["entity_name"], []).append(c["text"])
        else:
            main.setdefault((c["entity_type"], c["entity_name"]), []).append(c)

    shown = 0
    order = list(ENTITY_LABELS)
    for (etype, name), rows in sorted(main.items(), key=lambda kv: order.index(kv[0][0])):
        if shown >= max_lines:
            out.append(f"... (줄 수 제한 {max_lines}에 걸려 생략. entity_type으로 좁혀 다시 조회하세요)")
            break
        out.append(f"\n## [{ENTITY_LABELS.get(etype, etype)}] {name}")
        comment = comments.get((rows[0]["article_id"], rows[0]["entity_id"]))
        if comment:
            out.append(f"개발자 코멘트: {comment}")
        for r in rows:
            out.append(_line(r))
            shown += 1

    for mode, per_character in modes.items():
        out.append(f"\n## 모드 전용 보정: {mode} (일반 랭크 대전에는 적용되지 않음)")
        for name, texts in list(per_character.items())[:40]:
            out.append(f"- {name}: {'; '.join(texts)}")
        if len(per_character) > 40:
            out.append(f"- 그 밖에 {len(per_character) - 40}명")
    return "\n".join(out)


def render_history(entity: Row, history: list, total_patches: int, skill: str | None) -> str:
    label = ENTITY_LABELS.get(entity["type"], entity["type"])
    head = f"[{label}] {entity['name']} 변경 이력"
    if skill:
        head += f" (스킬 '{skill}' 관련만)"
    out = [f"{head}: 전체 {total_patches}개 패치 중 최근 {len(history)}개 (최신순)"]
    if not history:
        out.append("조건에 맞는 변경 기록이 없습니다.")
    for patch, rows, comment in history:
        out.append(f"\n## {_patch_label(patch)} {patch['title']} {patch['url']}")
        if comment:
            out.append(f"개발자 코멘트: {comment}")
        for r in rows:
            mode = f"(모드 전용: {r['category']}) " if is_mode_category(r["category"]) else ""
            out.append(f"- {mode}{('[' + r['target'] + '] ') if r['target'] else ''}{r['text']}")
    return "\n".join(out)


def render_candidates(query: str, candidates: list[Row]) -> str:
    if not candidates:
        return f"'{query}'에 해당하는 실험체/아이템/특성을 찾지 못했습니다. find_entities로 이름을 확인하세요."
    names = ", ".join(f"{c['name']}({ENTITY_LABELS.get(c['type'], c['type'])})" for c in candidates)
    return f"'{query}'이(가) 여러 대상과 비슷합니다. 다음 중 하나로 다시 조회하세요: {names}"


def render_search(keyword: str, rows: list[Row]) -> str:
    if not rows:
        return f"'{keyword}'가 들어간 변경 기록이 없습니다."
    out = [f"'{keyword}' 검색 결과 {len(rows)}건 (최신순):"]
    for r in rows:
        label = ENTITY_LABELS.get(r["entity_type"], r["entity_type"])
        slot = r["item_slot"] if "item_slot" in r.columns else None
        if slot:
            label += f"·{slot}" + ("(신발)" if slot == "다리" else "")
        target = f"[{r['target']}] " if r["target"] else ""
        place = f"{r['category']} {r['section']}".strip()
        mode = f"(모드 전용: {place}) " if is_mode_category(place) else ""
        out.append(f"- {r['version'] or '?'} ({r['published_at']}) [{label}] {r['entity_name']}: "
                   f"{mode}{target}{r['text']}")
    return "\n".join(out)
