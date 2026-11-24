"""게임 데이터 동기화.

/v2/data/hash로 테이블 해시를 비교해 바뀐 테이블만 다시 받습니다.
언어 파일은 테이블이 바뀌었거나 하루가 지났을 때 다시 받습니다.
"""

import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta

from erbot.common.er_api import ErApiClient
from erbot.gamedata.constants import ITEM_TABLES, L10N_PREFIXES, SYNC_TABLES

log = logging.getLogger(__name__)
L10N_MAX_AGE = timedelta(hours=24)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _l10n_is_stale(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM gd_meta WHERE key = 'l10n_synced_at'").fetchone()
    if not row:
        return True
    return datetime.now(UTC) - datetime.fromisoformat(row["value"]) > L10N_MAX_AGE


async def sync_gamedata(conn: sqlite3.Connection, api: ErApiClient, *, force: bool = False) -> dict:
    hashes = await api.data_hash()
    stored = {r["name"]: r["hash"] for r in conn.execute("SELECT name, hash FROM gd_table_hash")}
    changed = [t for t in SYNC_TABLES if force or hashes.get(t) != stored.get(t)]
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
    with conn:
        if l10n is not None:
            conn.execute("DELETE FROM gd_l10n")
            conn.executemany("INSERT INTO gd_l10n(key, value) VALUES (?, ?)", l10n.items())
            conn.execute(
                "INSERT OR REPLACE INTO gd_meta(key, value) VALUES ('l10n_synced_at', ?)", (_now(),)
            )
        _write_tables(conn, tables)
        for name in changed:
            conn.execute(
                "INSERT OR REPLACE INTO gd_table_hash(name, hash, synced_at) VALUES (?, ?, ?)",
                (name, hashes[name], _now()),
            )
    return {"changed_tables": changed, "l10n_refreshed": l10n is not None, "l10n_changed": l10n_changed}


def _write_tables(conn: sqlite3.Connection, tables: dict[str, list[dict]]) -> None:
    if "Character" in tables:
        rows = [(r["code"], r.get("name")) for r in tables["Character"]]
        conn.executemany(
            "INSERT INTO gd_character(code, name_en) VALUES (?, ?) "
            "ON CONFLICT(code) DO UPDATE SET name_en = excluded.name_en",
            rows,
        )
    if "CharacterMastery" in tables:
        for r in tables["CharacterMastery"]:
            weapons = [r[k] for k in ("weapon1", "weapon2", "weapon3", "weapon4") if r.get(k) not in (None, "", "None")]
            conn.execute(
                "INSERT INTO gd_character(code, weapon_codes) VALUES (?, ?) "
                "ON CONFLICT(code) DO UPDATE SET weapon_codes = excluded.weapon_codes",
                (r["code"], json.dumps(weapons)),
            )
    for kind in ITEM_TABLES:
        if kind not in tables:
            continue
        conn.execute("DELETE FROM gd_item WHERE kind = ?", (kind,))
        conn.executemany(
            "INSERT OR REPLACE INTO gd_item(code, kind, grade, weapon_type, material1, material2)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [(r["code"], kind, r.get("itemGrade"), r.get("weaponType"),
              r.get("makeMaterial1") or None, r.get("makeMaterial2") or None) for r in tables[kind]],
        )
    if "Trait" in tables:
        conn.execute("DELETE FROM gd_trait")
        conn.executemany(
            "INSERT INTO gd_trait(code, trait_group) VALUES (?, ?)",
            [(r["code"], r.get("traitGroup")) for r in tables["Trait"]],
        )
    if "Season" in tables:
        conn.execute("DELETE FROM gd_season")
        conn.executemany(
            "INSERT INTO gd_season(season_id, name, start_at, end_at, is_current) VALUES (?, ?, ?, ?, ?)",
            [
                (r["seasonID"], r.get("seasonName"), r.get("seasonStart"), r.get("seasonEnd"),
                 1 if r.get("isCurrent") in (1, True, "1") else 0)
                for r in tables["Season"]
            ],
        )
