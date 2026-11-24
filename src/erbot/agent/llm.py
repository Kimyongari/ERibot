"""OpenRouter(OpenAI 호환 API) 클라이언트."""

from openai import AsyncOpenAI

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def make_client(api_key: str) -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=api_key,
        base_url=OPENROUTER_BASE_URL,
        default_headers={"X-Title": "erbot"},
        timeout=60,
        max_retries=2,
    )
