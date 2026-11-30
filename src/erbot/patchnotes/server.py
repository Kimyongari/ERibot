"""패치노트 MCP 서버.

단독 실행: python -m erbot.patchnotes.server   (stdio)
에이전트(erbot.agent)가 이 서버의 도구를 골라 부릅니다. Claude Desktop 같은 다른 MCP 클라이언트에도 붙일 수 있습니다.
"""

from functools import cache
from typing import Literal

from mcp.server.mcpserver import MCPServer

from erbot.common.db import Database, connect
from erbot.config import get_settings
from erbot.patchnotes import queries, temporal

EntityType = Literal["character", "item", "trait", "item_skill", "area", "system"]

mcp = MCPServer(
    "erbot-patchnotes",
    instructions=(
        "이터널 리턴 공식 패치노트를 버전별, 실험체·아이템·특성별로 조회합니다. "
        "수치는 반드시 이 도구 결과에 있는 값만 인용하세요."
    ),
)


@cache
def _conn() -> Database:
    return connect(get_settings().graph_db_url)


@mcp.tool()
def list_patches(limit: int = 10, include_hotfix: bool = True) -> str:
    """최근 패치노트 목록(버전, 날짜, 제목, 변경 줄 수, 링크)을 최신순으로 보여줍니다.
    '최신 패치가 뭐야', '최근 패치들' 같은 질문이나 버전 번호를 확인할 때 씁니다."""
    return queries.list_patches(_conn(), limit, include_hotfix)


@mcp.tool()
def get_patch_notes(version: str = "latest", entity_type: EntityType | None = None, max_lines: int = 120) -> str:
    """특정 버전 패치노트의 변경 내용을 대상별(실험체/아이템/특성/시스템...)로 묶어 보여줍니다.
    version: '13.1', '12.5a' 같은 버전 또는 'latest'. 한 버전이 여러 글(Part.1/2)이면 모두 합칩니다.
    entity_type으로 좁힐 수 있습니다. 예) 이번 패치 실험체 변경만 -> entity_type='character'."""
    return queries.patch_notes(_conn(), version, entity_type, max_lines)


@mcp.tool()
def get_change_history(name: str, entity_type: EntityType | None = None, limit_patches: int = 6,
                       version: str | None = None, skill: str | None = None) -> str:
    """실험체, 아이템, 특성 하나의 패치별 변경 이력을 최신순으로 보여줍니다(개발자 코멘트 포함).
    name: '미르카', '아흐라만의 손길', '취약' 같은 한국어 이름. 스킬 이름('다운버스트')을 넣으면
    그 스킬을 가진 실험체의 해당 스킬 변경만 보여줍니다.
    skill: 스킬 칸('Q','W','E','R','P','D') 또는 스킬 이름으로 좁힙니다. 예) '재키 Q' -> name='재키', skill='Q'.
    version을 주면 그 버전만 봅니다. 대상이 분명하면 이 도구 한 번으로 충분합니다."""
    return queries.change_history(_conn(), name, entity_type, limit_patches, version, skill)


@mcp.tool()
def search_changes(keyword: str, entity_type: EntityType | None = None, version: str | None = None,
                   limit: int = 30, slot: Literal["무기", "옷", "머리", "팔", "다리"] | None = None) -> str:
    """변경 내용(본문, 세부 대상, 대상 이름, 분류·섹션)에 키워드가 들어간 줄을 찾습니다.
    예) '쿨다운', '이동 속도', '삭제'. 어떤 대상인지 모르는 질문(예: '이동 속도 너프된 거 뭐 있어?')에 씁니다.
    모드 전용 보정은 모드 이름('코발트 프로토콜', '럼블 아웃')으로 찾고 version으로 좁히세요.
    결과의 '(모드 전용: …)'은 일반 랭크에 적용되지 않는 줄입니다.
    slot: 장비 부위로 거름. 신발 = '다리', 모자·투구 = '머리', 팔찌·장신구 = '팔', 갑옷·옷 = '옷'.
    예) '방관 올라간 신발' -> keyword='방어 관통', slot='다리'. 결과의 [아이템·다리] 표시가 그 장비의 부위입니다."""
    return queries.search_changes(_conn(), keyword, entity_type, version, limit, slot)


@mcp.tool()
def find_entities(query: str, entity_type: EntityType | None = None) -> str:
    """이름 일부나 오타로 실험체·아이템·특성의 정확한 이름 후보를 찾습니다(변경 기록 수 포함)."""
    return queries.find_entities(_conn(), query, entity_type)


@mcp.tool()
def get_character_info(name: str) -> str:
    """실험체의 사용 무기군과 스킬 이름, 마지막 변경 패치를 알려줍니다."""
    return queries.character_info(_conn(), name)


@mcp.tool()
def get_value_at(name: str, attribute: str | None = None, version: str | None = None, mode: str = "") -> str:
    """특정 버전 시점의 수치(그때 값, 언제부터 그 값인지)를 알려줍니다. version을 비우면 저장된 최신 패치 기준.
    name: 실험체·아이템·특성 이름 또는 스킬 이름. attribute: '쿨다운', 'E 피해량', '기본 체력'처럼 띄어 쓴 단어
    (모두 포함된 속성만 고름, Q/W/E/R/P는 스킬 칸). mode: ''(일반 대전) 또는 '코발트 프로토콜', '럼블 아웃' 등.
    예) '9.5 때 가넷 E 쿨다운' -> name='가넷', attribute='E 쿨다운', version='9.5'."""
    return temporal.value_at(_conn(), name, attribute, version, mode)


@mcp.tool()
def get_value_timeline(name: str, attribute: str | None = None, mode: str = "") -> str:
    """한 대상의 수치가 패치마다 어떻게 바뀌어 왔는지(이전값 → 새값, 상향/하향, 되돌림) 시간순으로 보여줍니다.
    '언제부터 이 값이야?', '이 수치 몇 번 바뀌었어?', '원래대로 돌아간 거야?' 같은 질문에 씁니다."""
    return temporal.value_timeline(_conn(), name, attribute, mode)


@mcp.tool()
def find_reverted_changes(since_version: str | None = None, entity_type: EntityType | None = None,
                          limit: int = 25) -> str:
    """예전 값으로 되돌린 수치 조정(롤백)을 최신순으로 찾습니다. since_version 이후만 볼 수 있습니다."""
    return temporal.reverted_changes(_conn(), since_version, entity_type, limit)


if __name__ == "__main__":
    mcp.run()
