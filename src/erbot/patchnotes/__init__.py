"""패치노트: 공식 사이트에서 수집 -> 구조 파싱 -> 실험체·아이템·특성별로 분류해 저장 -> MCP 도구로 조회.

흐름: crawler -> parser -> classifier -> repository (service가 묶음), 조회는 repository + views, 노출은 server.
"""
