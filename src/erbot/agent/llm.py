"""Claude API(Anthropic) 클라이언트. 키는 CLAUDE_API_KEY에서 읽습니다."""

from anthropic import AsyncAnthropic


def make_client(api_key: str) -> AsyncAnthropic:
    return AsyncAnthropic(api_key=api_key, timeout=90, max_retries=2)
