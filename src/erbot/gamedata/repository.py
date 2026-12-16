"""게임 데이터 조회: 코드 <-> 한국어 이름."""

import json
from functools import cached_property

from erbot.common.db import Database, Row
from erbot.gamedata.constants import MASTERY_KO, TRAIT_GROUP_KO, WEAPON_ENUM_KO


class GameData:
    def __init__(self, conn: Database) -> None:
        self.conn = conn

    def _names(self, prefix: str) -> dict[int, str]:
        rows = self.conn.execute(
            "SELECT key, value FROM gd_l10n WHERE key LIKE %s", (prefix + "%",)
        ).fetchall()
        out = {}
        for r in rows:
            tail = r["key"][len(prefix):]
            if tail.isdigit() and r["value"].strip():
                out[int(tail)] = r["value"].strip()
        # 코드순으로 고정합니다. 같은 이름이 여럿일 때 어느 코드를 고를지가 DB가 돌려주는 순서에 좌우되지 않게 합니다.
        return dict(sorted(out.items()))

    # --- 코드 -> 이름 ----------------------------------------------------
    @cached_property
    def character_names(self) -> dict[int, str]:
        codes = {r["code"] for r in self.conn.execute("SELECT code FROM gd_character")}
        names = self._names("Character/Name/")
        return {c: n for c, n in names.items() if not codes or c in codes}

    def roster_sentence(self) -> str | None:
        """시스템 프롬프트에 넣는 한 문장: 실험체 수와 가장 최근에 나온 실험체(실험체 코드는 출시 순서)."""
        names = self.character_names
        if not names:
            return None
        return f"모두 {len(names)}명이고 가장 최근에 나온 실험체는 {names[max(names)]}입니다."

    @cached_property
    def item_names(self) -> dict[int, str]:
        codes = {r["code"] for r in self.conn.execute("SELECT code FROM gd_item")}
        names = self._names("Item/Name/")
        return {c: n for c, n in names.items() if not codes or c in codes}

    @cached_property
    def trait_names(self) -> dict[int, str]:
        codes = {r["code"] for r in self.conn.execute("SELECT code FROM gd_trait")}
        names = self._names("Trait/Name/")
        return {c: n for c, n in names.items() if not codes or c in codes}

    @cached_property
    def skill_owner(self) -> dict[str, int]:
        """스킬 이름 -> 실험체 코드. 스킬 그룹 코드 1CCCS00 의 CCC가 실험체 코드."""
        owners: dict[str, int] = {}
        for group, name in self._names("Skill/Group/Name/").items():
            text = str(group)
            if len(text) == 7 and text.startswith("1"):
                char = int(text[1:4])
                if char in self.character_names:
                    owners.setdefault(name, char)
        return owners

    @cached_property
    def character_roles(self) -> dict[int, tuple[str | None, str | None]]:
        """실험체 코드 -> (주 역할, 보조 역할). 게임 데이터 Character 표의 공식 역할군(ROLE_KO 키)."""
        return {r["code"]: (r["role1"], r["role2"])
                for r in self.conn.execute("SELECT code, role1, role2 FROM gd_character")}

    def characters_in_role(self, roles: tuple[str, ...]) -> tuple[list[int], list[int]]:
        """그 역할군이 주 역할인 실험체, 보조 역할인 실험체(코드 목록)."""
        main = [c for c, (r1, _) in self.character_roles.items() if r1 in roles and c in self.character_names]
        sub = [c for c, (r1, r2) in self.character_roles.items()
               if r1 not in roles and r2 in roles and c in self.character_names]
        return sorted(main, key=self.character_name), sorted(sub, key=self.character_name)

    def character_name(self, code: int | None) -> str:
        return self.character_names.get(code or -1, f"실험체#{code}")

    def item_name(self, code: int | None) -> str:
        return self.item_names.get(code or -1, f"아이템#{code}")

    @cached_property
    def item_grades(self) -> dict[int, str]:
        return {r["code"]: r["grade"] for r in self.conn.execute("SELECT code, grade FROM gd_item")}

    def item_grade(self, code: int | None) -> str | None:
        return self.item_grades.get(code or -1)

    def trait_name(self, code: int | None) -> str:
        return self.trait_names.get(code or -1, f"특성#{code}")

    @staticmethod
    def weapon_name(mastery_code: int | None) -> str:
        return MASTERY_KO.get(mastery_code or -1, "-")

    def character_weapons(self, code: int) -> list[str]:
        row = self.conn.execute("SELECT weapon_codes FROM gd_character WHERE code = %s", (code,)).fetchone()
        if not row:
            return []
        return [WEAPON_ENUM_KO.get(w, w) for w in json.loads(row["weapon_codes"])]

    def trait_group(self, code: int) -> str | None:
        row = self.conn.execute("SELECT trait_group FROM gd_trait WHERE code = %s", (code,)).fetchone()
        return TRAIT_GROUP_KO.get(row["trait_group"], row["trait_group"]) if row else None

    # --- 이름 -> 코드 (패치노트 분류용) -----------------------------------
    def name_index(self) -> dict[str, dict[str, int]]:
        def invert(d: dict[int, str]) -> dict[str, int]:
            out: dict[str, int] = {}
            for code, name in sorted(d.items()):
                out.setdefault(name, code)
            return out

        return {
            "character": invert(self.character_names),
            "item": invert(self.item_names),
            "trait": invert(self.trait_names),
            "skill": dict(self.skill_owner),
        }

    # --- 시즌 ------------------------------------------------------------
    def current_season(self) -> Row | None:
        return self.conn.execute(
            "SELECT * FROM gd_season WHERE is_current = 1 ORDER BY season_id DESC LIMIT 1"
        ).fetchone()

    def is_empty(self) -> bool:
        return self.conn.execute("SELECT COUNT(*) FROM gd_l10n").fetchone()[0] == 0
