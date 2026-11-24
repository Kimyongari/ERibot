from pathlib import Path

import pytest

from erbot.common.db import connect
from erbot.patchnotes.classifier import EntityDictionary

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def sample_html() -> str:
    return (FIXTURES / "patchnote_sample.html").read_text(encoding="utf-8")


@pytest.fixture
def dictionary() -> EntityDictionary:
    return EntityDictionary(
        characters={"테스트맨": 101},
        items={"시험의 팔찌": 2001, "시험 반지": 2002},
        traits={"시험 특성": 7001},
        skills={"시험 타격": 101},
    )


@pytest.fixture
def conn(tmp_path):
    connection = connect(tmp_path / "test.sqlite3")
    yield connection
    connection.close()
