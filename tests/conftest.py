import os
import uuid
from pathlib import Path

import pytest

from erbot.common.db import DatabaseUnavailable, connect
from erbot.patchnotes.classifier import EntityDictionary

FIXTURES = Path(__file__).parent / "fixtures"
# 테스트용 PostgreSQL. AGE·pgvector가 없는 보통 PostgreSQL이면 됩니다(그래프 테스트는 GRAPH_DB_URL을 따로 씁니다).
DEFAULT_TEST_DATABASE_URL = "postgresql://postgres:dev@127.0.0.1:55432/postgres"


@pytest.fixture
def sample_html() -> str:
    return (FIXTURES / "patchnote_sample.html").read_text(encoding="utf-8")


@pytest.fixture
def dictionary() -> EntityDictionary:
    return EntityDictionary(
        characters={"테스트맨": 101},
        items={"시험의 팔찌": 2001, "시험 반지": 2002, "시험 반지-진홍": 2003},
        traits={"시험 특성": 7001},
        skills={"시험 타격": 101},
    )


@pytest.fixture
def conn():
    """테스트마다 새 스키마에 빈 테이블을 만들고, 끝나면 스키마를 통째로 지웁니다."""
    schema = f"test_{uuid.uuid4().hex[:12]}"
    try:
        db = connect(os.getenv("TEST_DATABASE_URL") or DEFAULT_TEST_DATABASE_URL, schema=schema)
    except DatabaseUnavailable as exc:
        pytest.skip(f"테스트용 PostgreSQL에 연결할 수 없음(TEST_DATABASE_URL 확인): {exc}")
    yield db
    db.execute(f'DROP SCHEMA "{schema}" CASCADE')
    db.close()
