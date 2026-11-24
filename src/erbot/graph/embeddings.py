"""문장 임베딩(OpenRouter의 OpenAI 호환 /embeddings). 기본 모델 baai/bge-m3(다국어, 1024차원)."""

import asyncio
import logging

from openai import AsyncOpenAI, OpenAI

log = logging.getLogger(__name__)
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"   # 임베딩만 OpenRouter (Claude API에는 임베딩이 없음)
BATCH = 64


class Embedder:
    def __init__(self, api_key: str, model: str) -> None:
        self.model = model
        self._sync = OpenAI(base_url=OPENROUTER_BASE_URL, api_key=api_key, timeout=60)
        self._async = AsyncOpenAI(base_url=OPENROUTER_BASE_URL, api_key=api_key, timeout=120)

    def embed_query(self, text: str) -> list[float]:
        return self._sync.embeddings.create(model=self.model, input=[text]).data[0].embedding

    async def embed_many(self, texts: list[str], concurrency: int = 4) -> list[list[float]]:
        """순서를 지켜 임베딩합니다. 배치 단위로 나눠 동시에 몇 개씩 보냅니다."""
        out: list[list[float] | None] = [None] * len(texts)
        sem = asyncio.Semaphore(concurrency)

        async def run(start: int) -> None:
            chunk = texts[start:start + BATCH]
            async with sem:
                for attempt in range(4):
                    try:
                        resp = await self._async.embeddings.create(model=self.model, input=chunk)
                        break
                    except Exception:
                        if attempt == 3:
                            raise
                        log.warning("임베딩 재시도 %d (%d번째 묶음)", attempt + 1, start // BATCH)
                        await asyncio.sleep(2 ** attempt)
            for i, item in enumerate(sorted(resp.data, key=lambda d: d.index)):
                out[start + i] = item.embedding

        await asyncio.gather(*(run(s) for s in range(0, len(texts), BATCH)))
        return out  # type: ignore[return-value]
