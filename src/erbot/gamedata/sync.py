"""게임 데이터 동기화.

/v2/data/hash로 테이블 해시를 비교해 바뀐 테이블만 다시 받습니다.
언어 파일은 테이블이 바뀌었거나 하루가 지났을 때 다시 받습니다.
"""

import json
import logging
from datetime import UTC, datetime, timedelta

from erbot.common.db import Database
from erbot.common.er_api import ErApiClient
from erbot.gamedata.constants import ITEM_TABLES, L10N_PREFIXES, SYNC_TABLES

log = logging.getLogger(__name__)
L10N_MAX_AGE = timedelta(hours=24)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _l10n_is_stale(conn: Database) -> bool:
    row = conn.execute("SELECT value FROM gd_meta WHERE key = 'l10n_synced_at'").fetchone()
    if not row:
        return True
    return datetime.now(UTC) - datetime.fromisoformat(row["value"]) > L10N_MAX_AGE


async def sync_gamedata(conn: Database, api: ErApiClient, *, force: bool = False) -> dict:
    hashes = await api.data_hash()
    stored = {r["name"]: r["hash"] for r in conn.execute("SELECT name, hash FROM gd_table_hash")}
    changed = [t for t in SYNC_TABLES if force or hashes.get(t) != stored.get(t)]
    # 방어구 부위 칸을 나중에 추가해서, 비어 있으면 해시가 같아도 방어구 표를 다시 받음
    if "ItemArmor" not in changed and conn.execute(
            "SELECT 1 FROM gd_item WHERE kind = 'ItemArmor' AND armor_type IS NULL LIMIT 1").fetchone():
        changed.append("ItemArmor")
    # 역할군 칸도 나중에 추가해서, 하나도 안 채워졌으면 Character 표를 다시 받음
    # (역할군이 없는 실험체가 하나라도 있을 때마다 받으면 동기화 때마다 언어 파일까지 다시 받게 됨)
    if "Character" not in changed and conn.execute(
            "SELECT 1 FROM gd_character HAVING count(*) > 0 AND count(role1) = 0").fetchone():
        changed.append("Character")
    refresh_l10n = force or bool(changed) or _l10n_is_stale(conn)

    tables = {}
    for name in changed:
        tables[name] = await api.data_table(name)
        log.info("게임 데이터 %s: %d행", name, len(tables[name]))
    l10n = None
    if refresh_l10n:
        full = await api.l10n("Korean")
        l10n = {k: v for k, v in full.items() if k.startswith(L10N_PREFIXES)}

    l10n_changed = False
    if l10n is not None:
        old = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM gd_l10n")}
        l10n_changed = old != l10n
    with conn.transaction():
        if l10n is not None:
            conn.execute("DELETE FROM gd_l10n")
            conn.executemany("INSERT INTO gd_l10n(key, value) VALUES (%s, %s)", l10n.items())
            conn.execute(
                "INSERT INTO gd_meta(key, value) VALUES ('l10n_synced_at', %s)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (_now(),)
            )
        _write_tables(conn, tables)
        for name in changed:
            conn.execute(
                "INSERT INTO gd_table_hash(name, hash, synced_at) VALUES (%s, %s, %s)"
                " ON CONFLICT(name) DO UPDATE SET hash = excluded.hash, synced_at = excluded.synced_at",
                (name, hashes[name], _now()),
            )
    return {"changed_tables": changed, "l10n_refreshed": l10n is not None, "l10n_changed": l10n_changed}


def _role(value) -> str | None:
    return value if value and value != "None" else None


def _write_tables(conn: Database, tables: dict[str, list[dict]]) -> None:
    if "Character" in tables:
        rows = [(r["code"], r.get("name"), _role(r.get("charArcheType1")), _role(r.get("charArcheType2")))
                for r in tables["Character"]]
        conn.executemany(
            "INSERT INTO gd_character(code, name_en, role1, role2) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT(code) DO UPDATE SET name_en = excluded.name_en, role1 = excluded.role1,"
            " role2 = excluded.role2",
            rows,
        )
    if "CharacterMastery" in tables:
        rows = []
        for r in tables["CharacterMastery"]:
            weapons = [r[k] for k in ("weapon1", "weapon2", "weapon3", "weapon4") if r.get(k) not in (None, "", "None")]
            rows.append((r["code"], json.dumps(weapons)))
        conn.executemany(
            "INSERT INTO gd_character(code, weapon_codes) VALUES (%s, %s) "
            "ON CONFLICT(code) DO UPDATE SET weapon_codes = excluded.weapon_codes",
            rows,
        )
    for kind in ITEM_TABLES:
        if kind not in tables:
            continue
        conn.execute("DELETE FROM gd_item WHERE kind = %s", (kind,))
        conn.executemany(
            "INSERT INTO gd_item(code, kind, grade, weapon_type, material1, material2, armor_type)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT(code) DO UPDATE SET kind = excluded.kind, grade = excluded.grade,"
            " weapon_type = excluded.weapon_type, material1 = excluded.material1, material2 = excluded.material2,"
            " armor_type = excluded.armor_type",
            [(r["code"], kind, r.get("itemGrade"), r.get("weaponType"),
              r.get("makeMaterial1") or None, r.get("makeMaterial2") or None, r.get("armorType") or None)
             for r in tables[kind]],
        )
    if "Trait" in tables:
        conn.execute("DELETE FROM gd_trait")
        conn.executemany(
            "INSERT INTO gd_trait(code, trait_group) VALUES (%s, %s)",
            [(r["code"], r.get("traitGroup")) for r in tables["Trait"]],
        )
    if "Season" in tables:
        conn.execute("DELETE FROM gd_season")
        conn.executemany(
            "INSERT INTO gd_season(season_id, name, start_at, end_at, is_current) VALUES (%s, %s, %s, %s, %s)",
            [
                (r["seasonID"], r.get("seasonName"), r.get("seasonStart"), r.get("seasonEnd"),
                 1 if r.get("isCurrent") in (1, True, "1") else 0)
                for r in tables["Season"]
            ],
        )
