"""환경변수 설정.

저장소 루트의 .env와 현재 폴더의 .env를 읽습니다. 값은 로그에 남기지 않습니다.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")
load_dotenv()

DEFAULT_MODEL = "claude-haiku-5-5"        # Claude API 모델 ID. 저렴하고 도구 호출이 안정적
DEFAULT_EFFORT = "medium"
DEFAULT_EMBEDDING_MODEL = "baai/bge-m3"   # 다국어(한국어) 임베딩, 1024차원


@dataclass(frozen=True)
class Settings:
    discord_token: str | None
    claude_api_key: str | None      # 답변 LLM (Claude API)
    claude_model: str
    claude_effort: str
    openrouter_key: str | None      # 임베딩 전용 (OpenRouter)
    er_api_key: str | None
    data_dir: Path                  # DB가 아닌 파일만 둡니다(ER API 요청 간격 기록)
    graph_db_url: str | None = None  # PostgreSQL 주소. 관계형 데이터(common/db.py)와 지식그래프가 함께 씁니다
    embedding_model: str = DEFAULT_EMBEDDING_MODEL
    meta_collect: bool = True         # 봇이 메타 통계용 경기를 모을지
    meta_daily_games: int = 30000     # 랭크 하루(한국 시간) 최대 수집 경기 수(통계·진단 기준이라 가장 많이)
    meta_keep_patches: int = 3        # 경기 단위로 남길 최근 패치 수. 그 이전은 요약표만
    meta_normal_daily_games: int = 10000  # 일반 게임 하루 최대(0이면 안 모음)
    meta_cobalt_daily_games: int = 10000  # 코발트 프로토콜 하루 최대(0이면 안 모음)

    @property
    def rate_limit_file(self) -> Path:
        """ER API 호출 시각을 프로세스끼리 공유하는 파일."""
        return self.data_dir / ".er_api_last_call"


def _env(*names: str) -> str | None:
    for name in names:
        value = os.getenv(name)
        if value and value.strip():
            return value.strip()
    return None


def _graph_db_url() -> str | None:
    """PostgreSQL 주소. GRAPH_DB_URL이 있으면 그대로, 없으면 GRAPH_DB_PASSWORD로 만듭니다(로컬 기본 127.0.0.1:5433)."""
    if url := _env("GRAPH_DB_URL"):
        return url
    password = _env("GRAPH_DB_PASSWORD")
    if not password:
        return None
    host = _env("GRAPH_DB_HOST") or "127.0.0.1"
    port = _env("GRAPH_DB_PORT") or "5433"
    return f"postgresql://erbot:{password}@{host}:{port}/erbot"


def get_settings() -> Settings:
    data_dir = Path(_env("ERBOT_DATA_DIR") or PROJECT_ROOT / "data")
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        discord_token=_env("DISCORD_TOKEN"),
        claude_api_key=_env("CLAUDE_API_KEY", "ANTHROPIC_API_KEY"),
        claude_model=_env("CLAUDE_MODEL") or DEFAULT_MODEL,
        claude_effort=_env("CLAUDE_EFFORT") or DEFAULT_EFFORT,
        openrouter_key=_env("OPENROUTER_KEY", "OPENROUTER_API_KEY"),
        er_api_key=_env("ER_API_KEY"),
        data_dir=data_dir,
        graph_db_url=_graph_db_url(),
        embedding_model=_env("EMBEDDING_MODEL") or DEFAULT_EMBEDDING_MODEL,
        meta_collect=(_env("META_COLLECT") or "1").lower() not in ("0", "false", "off", "no"),
        meta_daily_games=int(_env("META_DAILY_GAMES") or 30000),
        meta_keep_patches=int(_env("META_KEEP_PATCHES") or 3),
        meta_normal_daily_games=int(_env("META_NORMAL_DAILY_GAMES") or 10000),
        meta_cobalt_daily_games=int(_env("META_COBALT_DAILY_GAMES") or 10000),
    )


def require(value: str | None, env_name: str) -> str:
    if not value:
        raise SystemExit(f"{env_name} 환경변수가 필요합니다. .env를 확인하세요.")
    return value
